import { test } from "node:test";
import assert from "node:assert/strict";

import {
  loadRecents,
  orderByRecency,
  recordRecent,
} from "./suggestion-recency.js";

function fakeStorage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, value),
  };
}

test("orderByRecency 把最近的放最前，没用过的保持原顺序", () => {
  const items = [
    { name: "title" },
    { name: "desc" },
    { name: "note" },
    { name: "url" },
  ];
  const ordered = orderByRecency(items, (item) => item.name, ["url", "note"]);
  assert.deepEqual(
    ordered.map((item) => item.name),
    ["url", "note", "title", "desc"],
  );
});

test("orderByRecency 重复记录只算最近一次", () => {
  const ordered = orderByRecency(
    [{ name: "a" }, { name: "b" }, { name: "c" }],
    (item) => item.name,
    ["a", "c", "a"],
  );
  assert.deepEqual(
    ordered.map((item) => item.name),
    ["a", "c", "b"],
  );
});

test("recordRecent 提到队首并去重，不同 kind 互不干扰", () => {
  const storage = fakeStorage();
  recordRecent("field", "title", storage);
  recordRecent("field", "note", storage);
  recordRecent("field", "title", storage);
  recordRecent("atom", "preview", storage);

  assert.deepEqual(loadRecents("field", storage), ["title", "note"]);
  assert.deepEqual(loadRecents("atom", storage), ["preview"]);
  assert.deepEqual(loadRecents("unknown-kind", storage), []);
});

test("recordRecent 最多保留 20 条", () => {
  const storage = fakeStorage();
  for (let index = 0; index < 25; index += 1) {
    recordRecent("field", `field-${index}`, storage);
  }
  const recents = loadRecents("field", storage);
  assert.equal(recents.length, 20);
  assert.equal(recents[0], "field-24");
});

test("存储不可用时静默降级，排序仍按传入的 recents 生效", () => {
  const broken = {
    getItem: () => {
      throw new Error("blocked");
    },
    setItem: () => {
      throw new Error("blocked");
    },
  };
  assert.deepEqual(loadRecents("field", broken), []);
  assert.deepEqual(recordRecent("field", "title", broken), []);

  const ordered = orderByRecency(
    [{ name: "a" }, { name: "b" }],
    (item) => item.name,
    ["b"],
  );
  assert.deepEqual(
    ordered.map((item) => item.name),
    ["b", "a"],
  );
});
