/**
 * 标签规则内核：网页端（标签补全 / 搜索建议）与浏览器扩展共用同一份实现。
 * 必须保持无依赖、纯函数、可被 node 直接 import。
 *
 * 改行为时同步 fixtures 并 bump 版本，再在扩展仓库跑 npm run sync:kernel。
 */

export const TAG_KERNEL_VERSION = "1.0.0";

/**
 * 默认规则，兼离线兜底；后端 /api/extension-meta/ 下发同一份，
 * 数值须与 extension_meta.TAG_RULES 一致（由后端测试校验）。
 */
export const DEFAULT_TAG_RULES = Object.freeze({
  max_suggestions: 100, // 网页下拉上限
  max_suggestions_compact: 10, // 弹窗等窄空间
  max_suggestions_search: 5, // 搜索框 #标签 建议
  // 频次相同时是否把 CJK 标签排到非 CJK 之后
  cjk_after_non_cjk: true,
});

const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;

// 一个「词」的边界：空白与中英文逗号都算分隔（输入框语义，不是入库格式）
const TOKEN_DELIMITERS = " \t\n\r,，";

export function hasCJK(name) {
  return CJK_RE.test(name || "");
}

/**
 * 候选匹配打分，越低越靠前；-1 表示不匹配。
 * pinyin_full / pinyin_first 只支持前缀：拼音子串（单个字母）几乎命中所有中文标签。
 */
export function scoreTag(tag, search) {
  const name = (tag && tag.name ? tag.name : "").toLowerCase();
  if (name.startsWith(search)) return 0;
  if (tag.pinyin_full && tag.pinyin_full.startsWith(search)) return 1;
  if (tag.pinyin_first && tag.pinyin_first.startsWith(search)) return 2;
  if (name.includes(search)) return 3;
  return -1;
}

/**
 * 展示顺序：频次降序；同频次非 CJK 在前；组内按名称。不修改入参。
 * 实例不提供 bookmark_count 时按 0 处理（上游 linkding 即如此），结果仍确定。
 */
export function sortTagsForAutocomplete(tags, rules = DEFAULT_TAG_RULES) {
  const cjkAfter = rules.cjk_after_non_cjk !== false;
  return [...tags].sort((left, right) => {
    const leftCount = left.bookmark_count || 0;
    const rightCount = right.bookmark_count || 0;
    if (leftCount !== rightCount) return rightCount - leftCount;
    if (cjkAfter) {
      const leftCJK = hasCJK(left.name) ? 1 : 0;
      const rightCJK = hasCJK(right.name) ? 1 : 0;
      if (leftCJK !== rightCJK) return leftCJK - rightCJK;
    }
    // 用码点比较而非 localeCompare：ICU 的 CJK 排序随 locale/版本变，契约样本会飘
    const leftName = (left.name || "").toLowerCase();
    const rightName = (right.name || "").toLowerCase();
    if (leftName === rightName) return 0;
    return leftName < rightName ? -1 : 1;
  });
}

/** 打分 -> 稳定排序（同层保持入参顺序）-> 截断。入参需已按 sortTagsForAutocomplete 排好。 */
export function suggestTags(tags, word, rules = DEFAULT_TAG_RULES) {
  if (!word) return [];
  const search = word.toLowerCase();
  const max =
    typeof rules.max_suggestions === "number"
      ? rules.max_suggestions
      : DEFAULT_TAG_RULES.max_suggestions;

  return tags
    .map((tag) => ({ tag, score: scoreTag(tag, search) }))
    .filter((entry) => entry.score >= 0)
    .sort((left, right) => left.score - right.score)
    .slice(0, max)
    .map((entry) => entry.tag);
}

/** 光标所在词边界：向前回溯到分隔符或开头。 */
export function getCurrentWordBounds(input) {
  const text = input.value || "";
  const end =
    typeof input.selectionStart === "number"
      ? input.selectionStart
      : text.length;
  let start = end;
  while (start > 0 && !TOKEN_DELIMITERS.includes(text.charAt(start - 1))) {
    start--;
  }
  return { start, end };
}

export function getCurrentWord(input) {
  const bounds = getCurrentWordBounds(input);
  return input.value.substring(bounds.start, bounds.end);
}

/**
 * 输入框字符串 -> 标签名数组：空白与中英文逗号都算分隔，去空、大小写不敏感去重、
 * 保持输入顺序。这是输入框语义，比入库格式切得更碎。
 */
export function parseTagInput(text) {
  if (!text) return [];
  const raw = text.split(/[ \t\n\r,，]+/);
  const seen = new Set();
  const names = [];
  for (const item of raw) {
    const name = item.trim();
    if (!name) continue;
    const key = name.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    names.push(name);
  }
  return names;
}
