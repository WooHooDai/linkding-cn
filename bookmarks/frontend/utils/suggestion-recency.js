/**
 * 候选列表的「最近使用」排序。
 *
 * 排序规则与存储无关：只按使用顺序倒序，没用过的一律排在后面并保持原有顺序。
 * 存储按 kind 分桶（field / atom），互不干扰；换桶不会打乱各自的次序。
 */

const STORAGE_KEY = "ld:search:suggestion-recents";
const MAX_ENTRIES = 20;

function resolveStorage(storage) {
  if (storage) return storage;
  try {
    return globalThis.localStorage;
  } catch {
    return null;
  }
}

export function loadRecents(kind, storage) {
  const target = resolveStorage(storage);
  if (!target || !kind) return [];
  try {
    const raw = target.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    const list = parsed?.[kind];
    return Array.isArray(list) ? list : [];
  } catch {
    return [];
  }
}

export function recordRecent(kind, name, storage) {
  const target = resolveStorage(storage);
  if (!target || !kind || !name) return [];
  let store = {};
  try {
    store = JSON.parse(target.getItem(STORAGE_KEY) || "{}") || {};
  } catch {
    store = {};
  }
  const previous = Array.isArray(store[kind]) ? store[kind] : [];
  const next = [name, ...previous.filter((item) => item !== name)].slice(
    0,
    MAX_ENTRIES,
  );
  store[kind] = next;
  try {
    target.setItem(STORAGE_KEY, JSON.stringify(store));
  } catch {
    // 隐私模式下写不进去：返回空表示这次没记上，调用方不必当作已记住
    return [];
  }
  return next;
}

export function orderByRecency(items, keyOf, recents) {
  const rank = new Map();
  (recents || []).forEach((name, index) => {
    if (!rank.has(name)) rank.set(name, index);
  });

  return items
    .map((item, index) => ({
      item,
      index,
      rank: rank.has(keyOf(item)) ? rank.get(keyOf(item)) : Infinity,
    }))
    .sort((a, b) => (a.rank === b.rank ? a.index - b.index : a.rank - b.rank))
    .map(({ item }) => item);
}
