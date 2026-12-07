/**
 * 标签内核契约测试：零依赖最小脚本，主项目与扩展仓库各跑一遍。
 *
 *   node tag-kernel.contract.mjs [kernel.mjs] [fixtures.json]   # 默认取同目录
 *
 * 刻意不用 node:test / vitest：两边测试框架不同，只有「都能直接跑」才不会有人跳过。
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const kernelPath = resolve(process.argv[2] || resolve(here, "tag-kernel.mjs"));
const fixturesPath = resolve(
  process.argv[3] || resolve(here, "tag-kernel.fixtures.json"),
);

const kernel = await import(pathToFileURL(kernelPath).href);
const fixtures = JSON.parse(readFileSync(fixturesPath, "utf8"));
const failures = [];

function check(label, actual, expected) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) failures.push(`${label}\n  期望: ${e}\n  实际: ${a}`);
}

function assertKernel(kernel, fixtures) {
  const {
    TAG_KERNEL_VERSION,
    DEFAULT_TAG_RULES,
    scoreTag,
    sortTagsForAutocomplete,
    suggestTags,
    parseTagInput,
    getCurrentWord,
    getCurrentWordBounds,
  } = kernel;

  for (const [name, value] of Object.entries({
    TAG_KERNEL_VERSION,
    DEFAULT_TAG_RULES,
    scoreTag,
    sortTagsForAutocomplete,
    suggestTags,
    parseTagInput,
    getCurrentWord,
    getCurrentWordBounds,
  })) {
    if (typeof value === "undefined") {
      failures.push(`内核导出缺失：${name}`);
    }
  }
  if (failures.length) return;

  check(
    "kernel_version 与 fixtures 一致",
    TAG_KERNEL_VERSION,
    fixtures.kernel_version,
  );

  const rules = { ...DEFAULT_TAG_RULES };

  for (const c of fixtures.score_cases) {
    check(
      `scoreTag(${c.name}, ${c.search})`,
      scoreTag(c, c.search),
      c.expected,
    );
  }

  const sorted = sortTagsForAutocomplete(fixtures.tags, rules);
  check(
    "sortTagsForAutocomplete 顺序",
    sorted.map((t) => t.name),
    fixtures.sort_expected,
  );

  for (const c of fixtures.suggest_cases) {
    check(
      `suggestTags(${c.search})`,
      suggestTags(sorted, c.search, rules).map((t) => t.name),
      c.expected,
    );
  }

  // 窄空间上限必须真的截断（扩展弹窗依赖这个参数）。
  // 用合成数据保证候选数超过上限——fixtures 里的标签太少，直接拿它们验证会永远为真。
  const many = Array.from(
    { length: rules.max_suggestions_compact + 3 },
    (_, index) => ({
      name: `lt-${index}`,
      pinyin_full: `lt-${index}`,
      pinyin_first: "l",
      bookmark_count: 0,
    }),
  );
  check(
    "max_suggestions_compact 真的截断",
    suggestTags(many, "lt-", {
      ...rules,
      max_suggestions: rules.max_suggestions_compact,
    }).length,
    rules.max_suggestions_compact,
  );
  check(
    "max_suggestions 未超限时不截断",
    suggestTags(many, "lt-", {
      ...rules,
      max_suggestions: rules.max_suggestions,
    }).length,
    many.length,
  );

  for (const c of fixtures.parse_cases) {
    check(`parseTagInput(${c.input})`, parseTagInput(c.input), c.expected);
  }

  for (const c of fixtures.word_cases) {
    const input = { value: c.value, selectionStart: c.caret };
    check(
      `getCurrentWord(${JSON.stringify(c.value)}, ${c.caret})`,
      getCurrentWord(input),
      c.expected_word,
    );
    const bounds = getCurrentWordBounds(input);
    check(
      `getCurrentWordBounds(${JSON.stringify(c.value)}, ${c.caret})`,
      [bounds.start, bounds.end],
      [c.expected_start, c.expected_end],
    );
  }

  // 纯函数：排序不得修改入参
  const original = [...fixtures.tags];
  sortTagsForAutocomplete(fixtures.tags, rules);
  check("sortTagsForAutocomplete 不修改入参", fixtures.tags, original);
}

assertKernel(kernel, fixtures);

if (failures.length) {
  console.error(`标签内核契约测试失败（${failures.length} 项）：`);
  for (const failure of failures) console.error(" - " + failure);
  process.exit(1);
}

const total =
  fixtures.score_cases.length +
  fixtures.suggest_cases.length +
  fixtures.parse_cases.length +
  fixtures.word_cases.length +
  5;
console.log(
  `标签内核契约测试通过：${total} 项（kernel ${kernel.TAG_KERNEL_VERSION}，${kernelPath}）`,
);
