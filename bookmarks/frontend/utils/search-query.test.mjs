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

const { tokenizeQuery, resolveTokens, serializeTokens, splitTokenText } =
  await loadBundled("bookmarks/frontend/utils/search-query.js");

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
  assert.equal(tokens[0].complete, false);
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
