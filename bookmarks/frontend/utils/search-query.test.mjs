import { test } from "node:test";
import assert from "node:assert/strict";
import { buildSync } from "esbuild";

// search-query.js 是 ESM 语法（.js 扩展名），项目默认 CommonJS：
// 与 tag-match.test.mjs 一样先打成独立 ESM 再经 data URL 加载。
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
