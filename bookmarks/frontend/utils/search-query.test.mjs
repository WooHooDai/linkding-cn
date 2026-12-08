import { test } from "node:test";
import assert from "node:assert/strict";
import { buildSync } from "esbuild";

// 字段名与关键词在生产环境由 head.html 注入，node 里没有 DOM：
// 造一个最小替身，内容对齐 bookmarks/services/search_syntax.py。
globalThis.document = {
  getElementById: (id) =>
    id === "ld-search-syntax"
      ? {
          textContent: JSON.stringify({
            fields: [
              { name: "title", label: "标题", value_source: null },
              { name: "desc", label: "描述", value_source: null },
              { name: "note", label: "笔记", value_source: null },
              { name: "url", label: "URL", value_source: null },
              { name: "domain", label: "域名", value_source: "domains" },
              { name: "author", label: "作者", value_source: "authors" },
              { name: "hl", label: "高亮文本", value_source: null },
              { name: "ann", label: "批注", value_source: null },
            ],
            keywords: [
              { name: "unread", label: "未读" },
              { name: "untagged", label: "无标签" },
            ],
            presence: [
              { name: "tag", label: "标签" },
              { name: "snapshot", label: "快照" },
              { name: "favicon", label: "图标" },
              { name: "title", label: "标题" },
            ],
          }),
        }
      : null,
};

// search-query.js 是 ESM 语法（.js 扩展名），项目默认 CommonJS：
// 先打成独立 ESM 再经 data URL 加载。
function loadBundled(entryPoint) {
  const result = buildSync({
    entryPoints: [entryPoint],
    bundle: true,
    format: "esm",
    platform: "node",
    write: false,
  });
  const code = result.outputFiles[0].text;
  return import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
}

const {
  tokenizeQuery,
  resolveTokens,
  serializeTokens,
  splitTokenText,
  phraseBoundsAt,
  openPhraseAt,
  quotePhrase,
  analyzeTokens,
  chipSeparatorPositions,
  formatFieldTerm,
  insertGapsAt,
  insertionBetween,
  separatorFlagsAt,
  shiftIndex,
  isPresenceCommand,
  presenceNames,
  matchPresenceFields,
  matchBundleWord,
  resolveBundleWord,
  duplicateBundleNames,
  bundleDisplayName,
} = await loadBundled("bookmarks/frontend/utils/search-query.js");

const texts = (tokens) => tokens.map((token) => token.text);

// ---------- tokenizeQuery ----------

test("tokenizeQuery: 标签与字段词各自成段", () => {
  assert.deepEqual(texts(tokenizeQuery("#笔记 author:青蛙王子")), [
    "#笔记",
    "author:青蛙王子",
  ]);
});

test("tokenizeQuery: 字段名前缀区分大小写", () => {
  const tokens = tokenizeQuery("Author:青蛙王子");
  assert.equal(tokens.length, 1);
  assert.equal(tokens[0].type, "term");
});

test("tokenizeQuery: 字段值带空格的引号写法整体成段", () => {
  const tokens = tokenizeQuery('title:"hello world" 关键词');
  assert.deepEqual(texts(tokens), ['title:"hello world"', "关键词"]);
  assert.equal(tokens[0].type, "field");
});

test("tokenizeQuery: field:(...) 里整段是字段值", () => {
  const tokens = tokenizeQuery("title:(hello world) 关键词");
  assert.deepEqual(texts(tokens), ["title:(hello world)", "关键词"]);
  assert.equal(tokens[0].type, "field");
});

test("tokenizeQuery: field:(...) 支持嵌套与转义括号", () => {
  assert.deepEqual(texts(tokenizeQuery("title:(a (b) c)")), ["title:(a (b) c)"]);
  assert.deepEqual(texts(tokenizeQuery("title:(a\\)b)")), ["title:(a\\)b)"]);
});

test("tokenizeQuery: 未闭合的 field:( 不切段，按普通词处理", () => {
  const tokens = tokenizeQuery("title:(hello");
  assert.deepEqual(texts(tokens), ["title:", "(", "hello"]);
  assert.equal(tokens[0].type, "term");
});

test("tokenizeQuery: 空括号不切段", () => {
  const tokens = tokenizeQuery("title:()");
  assert.deepEqual(texts(tokens), ["title:", "(", ")"]);
});

test("tokenizeQuery: 未闭合引号不切段，且不算完整", () => {
  const tokens = tokenizeQuery('"hello world');
  assert.deepEqual(texts(tokens), ['"hello world']);
  assert.equal(tokens[0].type, "phrase");
  assert.equal(tokens[0].closed, false);
  assert.equal(tokens[0].complete, false);
});

test("tokenizeQuery: 引号里的空格不断词，整段是短语", () => {
  const tokens = tokenizeQuery('"小红书 - 你访问的页面不见了" 关键词');
  assert.deepEqual(texts(tokens), ['"小红书 - 你访问的页面不见了"', "关键词"]);
  assert.equal(tokens[0].type, "phrase");
  assert.equal(tokens[0].closed, true);
  assert.equal(tokens[1].type, "term");
});

// ---------- phraseBoundsAt / openPhraseAt / quotePhrase ----------

test("phraseBoundsAt: 引号短语中间不能定型", () => {
  assert.deepEqual(phraseBoundsAt('"小红书 ', 4), { start: 0, end: 5 });
  assert.deepEqual(phraseBoundsAt('"小红书 - 你访问" ', 4), { start: 0, end: 11 });
});

test("phraseBoundsAt: 短语之外的空白照常定型", () => {
  assert.equal(phraseBoundsAt('"小红书" ', 5), null);
  assert.equal(phraseBoundsAt("#a #b ", 3), null);
  assert.equal(phraseBoundsAt("", 0), null);
});

test("openPhraseAt: 未闭合短语的末尾也算在里面", () => {
  assert.ok(openPhraseAt('"小红', 3));
  assert.ok(openPhraseAt('"小红书 ', 4));
  assert.equal(openPhraseAt('"小红书"', 4), null);
  assert.equal(openPhraseAt("#a ", 3), null);
});

test("quotePhrase: 整段普通词补成引号短语", () => {
  assert.equal(
    quotePhrase("小红书 - 你访问的页面不见了"),
    '"小红书 - 你访问的页面不见了"',
  );
});

test("quotePhrase: 单个词与带语法的粘贴保持原样", () => {
  assert.equal(quotePhrase("小红"), "小红");
  assert.equal(quotePhrase("#笔记 青蛙"), "#笔记 青蛙");
  assert.equal(quotePhrase("author:青蛙 王子"), "author:青蛙 王子");
  assert.equal(quotePhrase("a or b"), "a or b");
  assert.equal(quotePhrase("a\\b c"), "a\\b c");
});

test("tokenizeQuery: 尾部没有空白的片段不算完整", () => {
  const tokens = tokenizeQuery("#笔记 关键");
  assert.deepEqual(
    tokens.map((token) => token.complete),
    [true, false],
  );
});

test("tokenizeQuery: and/or/not 识别为操作符，保留原大小写", () => {
  const tokens = tokenizeQuery("#a AND #b");
  assert.equal(tokens[1].type, "operator");
  assert.equal(tokens[1].text, "AND");
});

test("tokenizeQuery: 括号单独成段", () => {
  assert.deepEqual(texts(tokenizeQuery("(#a or #b)")), ["(", "#a", "or", "#b", ")"]);
});

test("tokenizeQuery: 字段没有值时退回普通词", () => {
  const tokens = tokenizeQuery("author:");
  assert.equal(tokens[0].type, "term");
  assert.equal(tokens[0].text, "author:");
});

test("tokenizeQuery: 转义字符原样保留在片段里", () => {
  assert.deepEqual(texts(tokenizeQuery("has\\#hash")), ["has\\#hash"]);
});

// ---------- resolveTokens ----------

const build = (specs) =>
  specs.map(([type, text, off = false], index) => ({
    id: index,
    type,
    text,
    off,
  }));

test("resolveTokens: 全部启用时原样保留", () => {
  const tokens = build([
    ["tag", "#a"],
    ["tag", "#b"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a", "#b"]);
});

test("resolveTokens: 关掉右操作数后悬空的 and 一起丢弃", () => {
  const tokens = build([
    ["tag", "#a"],
    ["operator", "and"],
    ["tag", "#b", true],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a"]);
});

test("resolveTokens: 恢复右操作数后 and 自动回来（不是被记住的状态）", () => {
  const tokens = build([
    ["tag", "#a"],
    ["operator", "and"],
    ["tag", "#b"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a", "and", "#b"]);
});

test("resolveTokens: 句首的 and 丢弃", () => {
  const tokens = build([
    ["operator", "and"],
    ["tag", "#a"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a"]);
});

test("resolveTokens: 句首的 not 保留", () => {
  const tokens = build([
    ["operator", "not"],
    ["tag", "#a"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["not", "#a"]);
});

test("resolveTokens: 末尾连续的 not/and 逐层退掉", () => {
  const tokens = build([
    ["tag", "#a"],
    ["operator", "and"],
    ["operator", "not"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a"]);
});

test("resolveTokens: 少一个右括号时丢弃未闭合的左括号", () => {
  const tokens = build([
    ["paren", "("],
    ["tag", "#a"],
    ["operator", "or"],
    ["tag", "#b"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a", "or", "#b"]);
});

test("resolveTokens: 多余的右括号丢弃", () => {
  const tokens = build([
    ["tag", "#a"],
    ["paren", ")"],
    ["tag", "#b"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["#a", "#b"]);
});

test("resolveTokens: 括号内的 or 链断开后仍保持配对", () => {
  const tokens = build([
    ["paren", "("],
    ["tag", "#a"],
    ["operator", "or"],
    ["tag", "#b", true],
    ["paren", ")"],
    ["operator", "and"],
    ["tag", "#c"],
  ]);
  assert.deepEqual(texts(resolveTokens(tokens).active), ["(", "#a", ")", "and", "#c"]);
});

// ---------- serializeTokens / splitTokenText ----------

test("serializeTokens: 用单空格连接", () => {
  const tokens = build([
    ["tag", "#a"],
    ["operator", "or"],
    ["field", "author:青蛙"],
  ]);
  assert.equal(serializeTokens(tokens), "#a or author:青蛙");
});

test("splitTokenText: 字段前缀与值分开", () => {
  assert.deepEqual(splitTokenText({ type: "field", text: "author:青蛙王子" }), {
    key: "author:",
    value: "青蛙王子",
  });
});

test("splitTokenText: 标签与感叹词前缀", () => {
  assert.deepEqual(splitTokenText({ type: "tag", text: "#笔记" }), {
    key: "#",
    value: "笔记",
  });
  assert.deepEqual(splitTokenText({ type: "keyword", text: "!unread" }), {
    key: "!",
    value: "unread",
  });
});

test("splitTokenText: 普通词没有前缀", () => {
  assert.deepEqual(splitTokenText({ type: "term", text: "关键词" }), {
    key: "",
    value: "关键词",
  });
});

test("splitTokenText: 短语把开头引号当前缀", () => {
  assert.deepEqual(splitTokenText({ type: "phrase", text: '"小红书 - 你访问"' }), {
    key: '"',
    value: "小红书 - 你访问\"",
  });
  assert.deepEqual(splitTokenText({ type: "phrase", text: "'未闭合" }), {
    key: "'",
    value: "未闭合",
  });
});

// ---------- analyzeTokens ----------

const analyze = (text) => analyzeTokens(tokenizeQuery(text));

test("analyzeTokens: 未知关键词被标为无效，已知的不标", () => {
  const { invalid } = analyze("!unread !unraed");
  assert.deepEqual([...invalid], [1]);
});

test("analyzeTokens: 关键词大小写不敏感", () => {
  assert.equal(analyze("!UNREAD").invalid.size, 0);
});

test("analyzeTokens: not 只作用于紧随其后的操作数", () => {
  const { negated } = analyze("not #a or #b");
  assert.deepEqual([...negated], [1]);
});

test("analyzeTokens: not 接括号时整组都被否定", () => {
  const { negated } = analyze("not (#a or #b) and #c");
  assert.deepEqual([...negated].sort((x, y) => x - y), [2, 4]);
});

test("analyzeTokens: 嵌套括号里的否定同样生效", () => {
  const { negated } = analyze("not (a (b) c)");
  assert.deepEqual([...negated].sort((x, y) => x - y), [2, 4, 6]);
});

test("analyzeTokens: 悬空的 and 与不配对的括号被丢弃", () => {
  const { dropped } = analyze("#a and");
  assert.deepEqual([...dropped], [1]);
  assert.deepEqual([...(analyze("(#a").dropped)], [0]);
});

// ---------- formatFieldTerm ----------

test("formatFieldTerm: 普通值直接拼", () => {
  assert.equal(formatFieldTerm("domain", "github.com"), "domain:github.com");
  assert.equal(formatFieldTerm("title", "react"), "title:react");
});

test("formatFieldTerm: 空格与语法字符要加引号并转义", () => {
  assert.equal(formatFieldTerm("author", "张 三"), 'author:"张 三"');
  assert.equal(formatFieldTerm("title", 'a "b"'), 'title:"a \\"b\\""');
  assert.equal(formatFieldTerm("title", "#a"), 'title:"#a"');
});

test("formatFieldTerm: 空值只剩冒号", () => {
  assert.equal(formatFieldTerm("domain", ""), "domain:");
});

// ---------- 边界分隔：差异 → 标志 → 补空白 ----------

const seg = (type, value) => ({ type, value });
// "#software" 共 9 个字符
const CHIP = seg("chip", "#software");

test("insertionBetween: 纯插入给出插入区间与内容", () => {
  assert.deepEqual(insertionBetween("#software", "#softwareone"), {
    start: 9,
    end: 12,
    text: "one",
  });
  assert.deepEqual(insertionBetween("#software one", "#software twoone"), {
    start: 10,
    end: 13,
    text: "two",
  });
});

test("insertionBetween: 无变化、首次输入、带删除都不算纯插入", () => {
  assert.equal(insertionBetween("#a", "#a"), null);
  assert.equal(insertionBetween("", "#a"), null);
  assert.equal(insertionBetween("#a one", "#a two"), null);
});

test("separatorFlagsAt: 贴着 chip 末尾打字，左侧要补空白", () => {
  assert.deepEqual(separatorFlagsAt([CHIP], 9), { left: true, right: false });
});

test("separatorFlagsAt: 光标落在 chip 与分隔空白之间，左侧仍要补", () => {
  assert.deepEqual(separatorFlagsAt([CHIP, seg("gap", " "), seg("text", "one")], 9), {
    left: true,
    right: false,
  });
});

test("separatorFlagsAt: 光标落在已有词首，右侧要断开", () => {
  assert.deepEqual(separatorFlagsAt([CHIP, seg("gap", " "), seg("text", "one")], 10), {
    left: false,
    right: true,
  });
});

test("separatorFlagsAt: 词中间与开头不插手", () => {
  assert.deepEqual(separatorFlagsAt([seg("text", "software")], 4), {
    left: false,
    right: false,
  });
  assert.deepEqual(separatorFlagsAt([seg("text", "one")], 0), {
    left: false,
    right: false,
  });
});

test("separatorFlagsAt: 插在 chip 前面时右侧断开", () => {
  assert.deepEqual(separatorFlagsAt([seg("text", "one"), CHIP], 3), {
    left: false,
    right: true,
  });
});

test("chipSeparatorPositions: 只挑 chip 与紧邻文字的接缝", () => {
  assert.deepEqual(chipSeparatorPositions([CHIP, seg("text", "one")]), [9]);
  assert.deepEqual(
    chipSeparatorPositions([CHIP, seg("gap", " "), seg("text", "one")]),
    [],
  );
  // 化开的 chip 两截都是文本，接着写不算粘连
  assert.deepEqual(
    chipSeparatorPositions([seg("text", "soft"), seg("text", "ware")]),
    [],
  );
});

test("chipSeparatorPositions: 末尾是 chip 时也要留一个落点", () => {
  assert.deepEqual(chipSeparatorPositions([CHIP]), [9]);
  assert.deepEqual(chipSeparatorPositions([seg("text", "one"), CHIP]), [3, 12]);
  assert.deepEqual(chipSeparatorPositions([CHIP, seg("gap", " ")]), []);
});

test("insertGapsAt: 落在文本中间时把该段切开", () => {
  assert.deepEqual(insertGapsAt([seg("text", "twoone")], [3]), [
    seg("text", "two"),
    seg("gap", " "),
    seg("text", "one"),
  ]);
});

test("insertGapsAt: 落在片段边界时不切开邻居", () => {
  assert.deepEqual(insertGapsAt([CHIP, seg("text", "one")], [9]), [
    CHIP,
    seg("gap", " "),
    seg("text", "one"),
  ]);
});

test("shiftIndex: 只有光标之前的插入才让光标后移", () => {
  assert.equal(shiftIndex(10, [9]), 11);
  assert.equal(shiftIndex(9, [9]), 9);
  assert.equal(shiftIndex(3, [9]), 3);
  assert.equal(shiftIndex(null, [9]), null);
});

test("场景：在 #software 末尾接着打 one", () => {
  const segments = [CHIP, seg("text", "one")];
  const insertion = insertionBetween("#software", "#softwareone");
  assert.deepEqual(separatorFlagsAt(segments, insertion.start), {
    left: true,
    right: false,
  });
  assert.equal(
    insertGapsAt(segments, [insertion.start]).map((s) => s.value).join(""),
    "#software one",
  );
});

test("场景：把 two 插到 #software 与 one 之间（光标在空白之后）", () => {
  const segments = [CHIP, seg("gap", " "), seg("text", "twoone")];
  const insertion = insertionBetween("#software one", "#software twoone");
  assert.deepEqual(separatorFlagsAt(segments, insertion.start), {
    left: false,
    right: true,
  });
  assert.equal(
    insertGapsAt(segments, [insertion.end]).map((s) => s.value).join(""),
    "#software two one",
  );
});

test("场景：把 two 插到 #software 之后（光标在空白之前）", () => {
  const segments = [CHIP, seg("text", "two"), seg("gap", " "), seg("text", "one")];
  const insertion = insertionBetween("#software one", "#softwaretwo one");
  assert.deepEqual(separatorFlagsAt(segments, insertion.start), {
    left: true,
    right: false,
  });
  assert.equal(
    insertGapsAt(segments, [insertion.start]).map((s) => s.value).join(""),
    "#software two one",
  );
});

test("presence tokens: +tag 与 -favicon 切成条件，-1 仍是普通词", () => {
  const tokens = tokenizeQuery("+tag -favicon -1 a+b");
  const types = tokens.map((token) => token.type);
  assert.deepEqual(types, ["presence", "presence", "term", "term"]);
  assert.equal(tokens[0].text, "+tag");
  assert.equal(tokens[1].text, "-favicon");
});

test("presence chip 把符号当前缀弱化", () => {
  const [token] = tokenizeQuery("+tag");
  assert.deepEqual(splitTokenText(token), { key: "+", value: "tag" });
});

test("isPresenceCommand 只认已知维度", () => {
  assert.equal(isPresenceCommand("+tag"), true);
  assert.equal(isPresenceCommand("-"), true);
  assert.equal(isPresenceCommand("+nope"), false);
  assert.deepEqual(presenceNames(), ["tag", "snapshot", "favicon", "title"]);
});

test("matchPresenceFields: 只认词首符号，名字大小写不敏感", () => {
  assert.equal(matchPresenceFields("tag"), null);
  assert.equal(matchPresenceFields(""), null);
  assert.equal(matchPresenceFields("+T").matches.map((item) => item.name).join(), "tag,title");
});

test("matchPresenceFields: 名字与译名都按前缀匹配，不认子串", () => {
  const names = (word) => matchPresenceFields(word).matches.map((item) => item.name);
  assert.deepEqual(names("+"), ["tag", "snapshot", "favicon", "title"]);
  assert.deepEqual(names("+t"), ["tag", "title"]);
  assert.deepEqual(names("+标"), ["tag", "title"]);
  // 「签」在译名中间，前缀匹配下不该命中
  assert.deepEqual(names("+签"), []);
  assert.deepEqual(names("-fav"), ["favicon"]);
});

test("matchPresenceFields: 没命中任何维度时不算条件", () => {
  // matches 为空表示「这确实是在写 +xxx，但没有一条维度对得上」；
  // 调用方据此收起候选，不必再拿 +aaa 去查书签
  const match = matchPresenceFields("+aaa");
  assert.ok(match);
  assert.deepEqual(match.matches, []);
  assert.equal(match.sign, "+");
});

// ---------- 全角符号 ----------

test("tokenizeQuery: 全角符号按半角识别，定型写成半角", () => {
  assert.deepEqual(texts(tokenizeQuery("＃标签")), ["#标签"]);
  assert.deepEqual(texts(tokenizeQuery("！untagged")), ["!untagged"]);
  const presence = tokenizeQuery("－tag");
  assert.equal(presence[0].type, "presence");
  assert.equal(presence[0].text, "-tag");
});

test("tokenizeQuery: 全角折半角不改变下标", () => {
  const tokens = tokenizeQuery("青蛙 ＋tag");
  assert.equal(tokens[1].start, 3);
  assert.equal(tokens[1].end, 7);
  assert.equal(tokens[1].text, "+tag");
});

test("splitTokenText: 过滤器胶囊把 ~ 当前缀，名字是主体", () => {
  assert.deepEqual(splitTokenText({ type: "bundle", text: "~精选" }), {
    key: "~",
    value: "精选",
  });
});

// ---------- matchBundleWord ----------

test("matchBundleWord: ~名字 与全角 ～名字 精确命中过滤器", () => {
  const bundles = [
    { id: 1, name: "精选" },
    { id: 2, name: "读书", path: "阅读/读书" },
    { id: 3, name: "精选集" },
  ];

  assert.equal(matchBundleWord("~精选", bundles).id, 1);
  assert.equal(matchBundleWord("～精选", bundles).id, 1);
  // 完整路径也是可以输入的写法
  assert.equal(matchBundleWord("~阅读/读书", bundles).id, 2);
  // 打了一半或者只多不少都不算命中：不能提前吞掉用户还没打完的名字
  assert.equal(matchBundleWord("~精", bundles), null);
  assert.equal(matchBundleWord("~精选集", bundles).id, 3);
  assert.equal(matchBundleWord("~不存在", bundles), null);
  assert.equal(matchBundleWord("~", bundles), null);
  assert.equal(matchBundleWord("精选", bundles), null);
});

test("matchBundleWord: 重名短名不猜，完整路径仍可命中", () => {
  const bundles = [
    { id: 1, name: "软件", path: "工作/软件", depth: 1 },
    { id: 2, name: "软件", path: "生活/软件", depth: 1 },
    { id: 3, name: "阅读", path: "生活/阅读", depth: 1 },
  ];

  assert.equal(matchBundleWord("~软件", bundles), null);
  const ambiguous = resolveBundleWord("~软件", bundles);
  assert.equal(ambiguous.ambiguous, true);
  assert.equal(ambiguous.matches.length, 2);
  assert.equal(matchBundleWord("~工作/软件", bundles).id, 1);
  assert.equal(matchBundleWord("~生活/软件", bundles).id, 2);
  assert.equal(matchBundleWord("~生活/阅读", bundles).id, 3);

  const duplicates = duplicateBundleNames(bundles);
  assert.deepEqual([...duplicates].sort(), ["软件"]);
  assert.equal(bundleDisplayName(bundles[0], duplicates), "工作/软件");
  assert.equal(bundleDisplayName(bundles[1], duplicates), "生活/软件");
  // 唯一名字仍然显示短名，底层路径不受影响
  assert.equal(bundleDisplayName(bundles[2], duplicates), "阅读");
});

test("matchBundleWord: 根级与子级同名时，根级路径本身仍可命中", () => {
  const bundles = [
    { id: 1, name: "AI", path: "AI", depth: 0 },
    { id: 2, name: "AI", path: "AI/AI", depth: 1 },
  ];

  assert.equal(matchBundleWord("~AI", bundles).id, 1);
  assert.equal(matchBundleWord("~ai", bundles).id, 1);
  const resolved = resolveBundleWord("~AI/AI", bundles);
  assert.equal(resolved.bundle.id, 2);
  assert.equal(resolved.ambiguous, false);
  const duplicates = duplicateBundleNames(bundles);
  assert.equal(bundleDisplayName(bundles[0], duplicates), "AI");
  assert.equal(bundleDisplayName(bundles[1], duplicates), "AI/AI");
});
