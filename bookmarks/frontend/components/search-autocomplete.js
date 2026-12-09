import { html } from "lit";
import { api } from "../api.js";
import { TurboLitElement } from "../utils/element.js";
import { PositionController } from "../utils/position-controller.js";
import { SearchHistory } from "../utils/search-history.js";
import { swallowNextClickIn } from "../utils/swallow-click.js";
import { loadRecents, orderByRecency, recordRecent } from "../utils/suggestion-recency.js";
import { cache } from "../utils/tag-cache.js";
import { DEFAULT_TAG_RULES, suggestTags } from "../utils/tag-kernel.mjs";
import { clampText, debounce } from "../utils/input.js";
import { gettext, interpolate } from "../utils/i18n.js";
import {
  analyzeTokens,
  bundleDisplayName,
  bundleNameKey,
  chipSeparatorPositions,
  duplicateBundleNames,
  formatFieldTerm,
  insertGapsAt,
  insertionBetween,
  matchPresenceFields,
  openPhraseAt,
  phraseBoundsAt,
  quotePhrase,
  resolveBundleWord,
  searchSyntax,
  separatorFlagsAt,
  shiftIndex,
  splitTokenText,
  tokenizeQuery,
} from "../utils/search-query.js";

const CHIP_CLASS = "search-chip";
const DRAFT_CLASS = "search-chip-draft";
const GAP_CLASS = "search-chip-gap";
const HISTORY_LIMIT = 50;

/**
 * 搜索框状态机
 *
 * 唯一真实来源是查询字符串 q：除明确删除外，所有变换都不改变它，片段只换
 * 渲染形态，因此顺序固定、光标可以用「绝对字符下标」精确还原。
 *
 * 片段只有三种角色，串成一条链拼出 q：
 *   chip  已定型条件   → contenteditable=false 的 span，点击/删除键可化开
 *   gap   分隔空白     → display:none 的 span，只为把空格留在 q 里，间距由 CSS 给
 *   text  可编辑文本   → 文本节点；draft=true 表示由 chip 化开的编辑焦点
 *
 * 事件 → 变换：
 *   打字                 同步片段；空格时把光标之前的文本定型
 *   候选弹出             补全型（条件 / 值 / 标签）第一条自动高亮，回车即上屏
 *   贴在 chip 边打字     先补一个分隔空白，否则会和 chip 的文本粘成一条条件
 *   输入 /               词首为 / 时只出条件（字段）候选，不查标签/历史/书签
 *   粘贴                 清成纯文本后插入；整段普通词自动补引号成一个短语
 *   空格 / 回车 / 失焦   确认（commit）：文本 → chip + gap
 *   点击 chip            先确认旧 draft，再把该 chip 化开为唯一 draft
 *   点击 ×               删除 chip 及一侧分隔空格
 *   删除键命中 chip/gap  有选区就直接删（撤销能拿回来）；光标贴着才化开让它可改
 *   连接处删除键 吃掉分隔空格，吞并前一个 chip，连成一个 draft
 *   Home / End          按绝对下标自己移动光标（浏览器默认会卡住）
 *   Ctrl/Cmd+A          全选整条查询，胶囊同时补一层「被选中」样式
 *   Ctrl/Cmd+Z (+Shift) 自维护的撤销 / 重做；Ctrl+Y 也认
 *   IME 组合期间        组件完全冻结（回车属于输入法，不是提交）
 *
 * 不变量：最多一个 draft；draft 不与相邻 text/gap 合并；gap 里不能放 caret；
 * 引号短语闭合之前，其中的空格不定型；chip 两侧必须有空白；
 * 任何会重建 DOM 的操作之前都要先 syncFromDom()。
 *
 * 分隔空白由两处收口，不按事件类型各写一套：
 *   写（renderEditor）  模型进 DOM 前保证「chip 两侧有空白」，所有路径都经过
 *   读（applyInsertionSeparators） 用「上次渲染的串 → DOM 现状」的差异判断这次
 *   插在哪里、插了什么，再决定要不要拆开；输入法、拖放、撤销都走同一条
 */
function pushSpace(segments, value) {
  if (!value) return;
  segments.push(
    /^\s+$/.test(value) ? { type: "gap", value } : { type: "text", value },
  );
}

function textToSegments(text) {
  const segments = [];
  let cursor = 0;
  for (const token of tokenizeQuery(text)) {
    if (token.start > cursor) {
      pushSpace(segments, text.slice(cursor, token.start));
    }
    segments.push({ type: "chip", value: token.text, tokenType: token.type });
    cursor = token.end;
  }
  if (cursor < text.length) {
    pushSpace(segments, text.slice(cursor));
  }
  return segments;
}

// 查询串里所有能解析成过滤器的 `~名字`，带上它们在串里的位置。
// 胶囊关着时这些词没有胶囊可点，只是普通文字，解析全靠这里按词扫
function bundleWordMatches(text, bundles = []) {
  const matches = [];
  if (!bundles.length) return matches;
  for (const found of text.matchAll(/(?:~|～)\S+/g)) {
    const resolved = resolveBundleWord(found[0], bundles);
    if (!resolved.bundle) continue;
    matches.push({
      start: found.index,
      end: found.index + found[0].length,
      bundle: resolved.bundle,
    });
  }
  return matches;
}

// 服务端一次只认一个 bundle 参数，所以最后写的那枚才算数：
// 用户边写边改，后面写的才是他想要的
function appliedBundleWord(text, bundles = []) {
  const matches = bundleWordMatches(text, bundles);
  return matches.length ? matches[matches.length - 1] : null;
}

// 摘掉这些 `~名字`，连带吃掉一侧的分隔空白，免得留下空串或双空格
function removeBundleWords(text, matches = []) {
  let next = text;
  for (const match of [...matches].reverse()) {
    let start = match.start;
    let end = match.end;
    if (start > 0) {
      while (start > 0 && /\s/.test(next[start - 1])) start -= 1;
    } else {
      while (end < next.length && /\s/.test(next[end])) end += 1;
    }
    next = next.slice(0, start) + next.slice(end);
  }
  return next;
}

// 编辑态文本是从 chip 化开的，必须单独成段：一旦和两侧的分隔空格合并，
// 用户看到的就成了「词 + 空格」，好像 chip 自带尾随空格，也没法再单独定型回去
function mergeSegments(segments) {
  const merged = [];
  for (const segment of segments) {
    if (!segment.value) continue;
    const previous = merged[merged.length - 1];
    const plainText =
      segment.type === "text" &&
      !segment.draft &&
      previous?.type === "text" &&
      !previous.draft;
    const adjacentGaps = segment.type === "gap" && previous?.type === "gap";
    if (plainText || adjacentGaps) {
      previous.value += segment.value;
    } else {
      merged.push({ ...segment });
    }
  }
  return merged;
}

// 说明文案里的反引号按 Markdown 的习惯理解：成对包住的部分作为 <code> 渲染，
// 其余保持普通文字。这样翻译文案里仍能一眼看出哪些是字面语法。
function renderInlineCode(text) {
  return String(text || "")
    .split("`")
    .map((part, index) => (index % 2 ? html`<code>${part}</code>` : part));
}

// 搜索框里同时存在已定型的 chip 和还在编辑的文本，只有后者才参与联想补全
function wordBoundsInText(text, caret) {
  let start = caret;
  while (start > 0 && !/\s/.test(text[start - 1])) start -= 1;
  return { start, end: caret };
}

// 补全要替换整个词：光标可能停在词中间（点了 chip 再补全），只替换光标左边会留下残字
function wholeWordBoundsInText(text, caret) {
  const { start } = wordBoundsInText(text, caret);
  let end = caret;
  while (end < text.length && !/\s/.test(text[end])) end += 1;
  return { start, end };
}

// 「/」是条件选择器：只在词首生效，url:/foo 里的斜杠不算
function isSlashCommand(word) {
  return word.startsWith("/");
}

// 字段值的候选直接取自页面上已有的侧边栏数据，不为它新增接口
const FILTER_VALUE_SELECTORS = {
  domains: {
    nodes: "#domain-tree-container li[data-domain-host]",
    read: (node) =>
      node.dataset.domainGroup === "true" ? null : node.dataset.domainHost,
  },
  authors: {
    nodes: "[data-author-name]",
    read: (node) => node.dataset.authorName,
  },
};

function filterValuePool(source) {
  const config = FILTER_VALUE_SELECTORS[source];
  if (!config) return [];
  const values = [];
  for (const node of document.querySelectorAll(config.nodes)) {
    const value = config.read(node)?.trim();
    if (value && !values.includes(value)) values.push(value);
  }
  return values;
}

function matchesNeedle(value, needle) {
  return !needle || value.toLowerCase().includes(needle);
}

// 词首是不是一个已知字段名（`title:`）。字段名区分大小写，与后端一致；
// 不校验的话 `http:` 这种普通词也会被当成条件去查值候选
function fieldNameAtWordStart(word) {
  const match = /^([a-z]+):/.exec(word);
  if (!match) return null;
  const name = match[1];
  return searchSyntax().fields.some((field) => field.name === name) ? name : null;
}

export class SearchAutocomplete extends TurboLitElement {
  static properties = {
    inputName: { type: String, attribute: "input-name" },
    inputPlaceholder: { type: String, attribute: "input-placeholder" },
    inputValue: { type: String, attribute: "input-value" },
    mode: { type: String },
    user: { type: String },
    shared: { type: String },
    unread: { type: String },
    target: { type: String },
    chipsEnabled: { type: Boolean, attribute: "chips-enabled" },
    // 候选作用域：page 是列表页那套（标签/历史/书签），form 只给表单用
    // 语法类候选（字段/维度/标签），不带历史与书签跳转
    suggestScope: { type: String, attribute: "suggest-scope" },
    // 当前页面已选中的过滤器：搜索框把它渲染成一枚胶囊，回车时连同 bundle 一起提交
    bundleId: { type: String, attribute: "bundle-id" },
    bundleValue: { state: true },
    isFocus: { state: true },
    isOpen: { state: true },
    suggestions: { state: true },
    selectedIndex: { state: true },
  };

  constructor() {
    super();
    this.inputName = "";
    this.inputPlaceholder = "";
    this.inputValue = "";
    this.mode = "";
    this.user = "";
    this.shared = "";
    this.unread = "";
    this.target = "_blank";
    this.chipsEnabled = false;
    this.suggestScope = "page";
    this.bundleId = "";
    this.bundleValue = "";
    this.bundlePayload = null;
    this.isFocus = false;
    this.isOpen = false;
    this.suggestions = {
      fields: [],
      values: [],
      hints: [],
      bundles: [],
      recentSearches: [],
      bookmarks: [],
      tags: [],
      total: [],
    };
    this.selectedIndex = undefined;
    this.text = "";
    this.segments = [];
    this.isComposing = false;
    this.suggestionsDismissed = false;
    // 撤销栈存的是「已定型」的查询串：每次定型记一步，Ctrl+Z / Ctrl+Shift+Z 前后走
    this.history = [];
    this.historyIndex = -1;
    this.editor = null;
    this.hiddenInput = null;
    this.field = null;
    this.menu = null;
    this.searchHistory = new SearchHistory();
    this.debouncedLoadSuggestions = debounce(() => this.loadSuggestions());
  }

  firstUpdated() {
    this.style.setProperty("--menu-max-height", "400px");
    this.field = this.querySelector(".form-autocomplete-input");
    this.editor = this.querySelector(".search-token-editor");
    // 隐藏字段按 input-name 找：同一套组件要能挂到 q，也要能挂到 bundle 表单的 search
    this.hiddenInput =
      this.querySelector(`input[name="${this.inputName || "q"}"]`) ||
      this.querySelector("input[name='q']");
    // 表单作用域没有 bundle 参数，查找结果为空即可
    this.bundleInput = this.querySelector('input[name="bundle"]');
    this.menu = this.querySelector(".menu");
    this.searchHistory.pushCurrent();

    // 移动端全选走系统菜单，没有按键可拦，只能听选区
    this.boundSelectionChange = () => this.handleSelectionChange();
    document.addEventListener("selectionchange", this.boundSelectionChange);

    // 地址栏里带来的查询一进来就是已确认的条件，直接全部定型
    this.setQuery(this.inputValue || "", { commit: true, caret: null });

    // 地址栏里的 bundle 也还原成看得见的一枚：q 里没有 `~名字`，条件得让人知道
    const bundle = this.bundleOptions().find(
      (item) => String(item.id) === String(this.bundleId),
    );
    if (bundle) {
      // 地址栏的 bundle 是这一页真正的筛选条件：q 里即使还写着 `~名字`
      // 也只保留这一枚，避免两个过滤器同名打架。胶囊关着时它写成纯文本，
      // 提交时再由 appliedBundleWord / currentBundle 解析回 bundle 参数
      const head = this.chipsEnabled
        ? this.bundleChip(bundle)
        : {
            type: "text",
            value: `~${bundleDisplayName(bundle, duplicateBundleNames(this.bundleOptions()))} `,
          };
      this.segments = mergeSegments([
        head,
        ...this.segments.filter((segment) => !segment.bundleId),
      ]);
      this.renderEditor(null);
    }

    // 提交前统一收口：点击搜索按钮、移动端「前往」这类路径不一定经过
    // 回车或失焦，`~名字` 得在这里定型，否则会原样进 q
    this.closest("form")?.addEventListener("submit", (event) => {
      this.syncFromDom();
      this.commitAll();
      // 结尾没打空格的那枚也算写完，一样是「后写的算数」
      this.collapseBundleWords({ includeTrailing: true });
      this.renderEditor(null);
      // 重名短名没有确定的过滤器，不能拿 `~软件` 当普通词去搜
      if (this.rejectAmbiguousBundle()) {
        event.preventDefault();
        return;
      }
      // 尾随空格只是分隔符，别跟着 q 一起进地址栏
      this.writeHiddenInput({ trim: true });
    });

    this.positionController = new PositionController({
      anchor: this.field,
      overlay: this.menu,
      autoWidth: true,
      placement: "bottom-start",
    });
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this.boundSelectionChange) {
      document.removeEventListener("selectionchange", this.boundSelectionChange);
    }
    this.close();
  }

  // --- 查询与片段 ---

  // 开关关闭时不切词：整条查询恒为一个普通文本段，空格照常可见，
  // 于是所有 chip/gap/draft 交互自然都不会被触发，候选补全与提交则不受影响
  toSegments(text) {
    if (!this.chipsEnabled) {
      return mergeSegments([{ type: "text", value: text }]);
    }
    return mergeSegments(this.resolveBundleSegments(textToSegments(text)));
  }

  // `~名字` 与胶囊是同一件事的两种呈现：提交（空格 / 回车 / 失焦）时，
  // 文本里精确命中过滤器名字的整词直接换成胶囊，走 bundle 参数提交。
  // 只在定型时做，打字过程中不抢字符——否则 `~精选` 会在打到 `精选集` 之前
  // 就被吞成过滤器。
  resolveBundleSegments(segments) {
    if (this.suggestScope === "form") return segments;
    const bundles = this.bundleOptions();
    if (!bundles.length) return segments;
    return segments.map((segment) => {
      if (segment.bundleId) {
        const selected = bundles.find(
          (bundle) => String(bundle.id) === String(segment.bundleId),
        );
        return selected ? this.bundleChip(selected) : segment;
      }
      if (segment.type !== "chip") return segment;
      const resolved = resolveBundleWord(segment.value, bundles);
      return resolved.bundle ? this.bundleChip(resolved.bundle) : segment;
    });
  }

  // 胶囊的规范值永远是完整路径；显示值按当前树里的重名情况现算。
  // 以后新增一个同名过滤器，页面重新渲染就会自动从短名切成路径。
  bundleChip(bundle) {
    const duplicates = duplicateBundleNames(this.bundleOptions());
    return {
      type: "chip",
      value: `~${bundleDisplayName(bundle, duplicates)}`,
      tokenType: "bundle",
      bundleId: String(bundle.id),
      bundlePath: String(bundle.path || bundle.name || ""),
      icon: bundle.icon || "",
    };
  }

  normalizeBundleSegments() {
    const bundles = this.bundleOptions();
    if (!bundles.length) return false;
    const duplicates = duplicateBundleNames(bundles);
    const byId = new Map(bundles.map((bundle) => [String(bundle.id), bundle]));
    let changed = false;
    const normalized = this.segments.map((segment) => {
      const bundleId = segment.bundleId || segment.originBundleId;
      if (!bundleId) return segment;
      const bundle = byId.get(String(bundleId));
      if (!bundle) return segment;
      const value = `~${bundleDisplayName(bundle, duplicates)}`;
      const bundlePath = String(bundle.path || bundle.name || "");
      if (!segment.bundleId) {
        if (segment.value === value) return segment;
        changed = true;
        return { ...segment, value, originBundlePath: bundlePath };
      }
      if (
        segment.value === value &&
        segment.bundlePath === bundlePath &&
        segment.icon === (bundle.icon || "")
      ) {
        return segment;
      }
      changed = true;
      return {
        ...segment,
        value,
        bundlePath,
        icon: bundle.icon || "",
      };
    });
    if (changed) this.segments = mergeSegments(normalized);
    return changed;
  }

  // 当前编辑器里有没有「只有短名、但全树有多项同名」的过滤器词。
  // 有就不能当成普通搜索词提交，必须继续选候选或写完整路径。
  // 胶囊关着时这些词也是文本，所以按词扫一遍，别只认胶囊
  ambiguousBundleWord() {
    const bundles = this.bundleOptions();
    if (!bundles.length) return "";
    for (const segment of this.segments) {
      if (segment.bundleId) continue;
      const words =
        segment.type === "text"
          ? segment.value.match(/(?:~|～)\S+/g) || []
          : [segment.value];
      for (const word of words) {
        const resolved = resolveBundleWord(word, bundles);
        if (resolved.ambiguous) return resolved.name;
      }
    }
    return "";
  }

  rejectAmbiguousBundle() {
    if (!this.ambiguousBundleWord()) return false;
    this.suggestionsDismissed = false;
    this.setCaret(this.queryLength());
    this.loadSuggestions();
    return true;
  }

  queryLength() {
    return this.segments.reduce((total, segment) => total + segment.value.length, 0);
  }

  // 真正提交到服务端的查询串。`~过滤器` 胶囊在编辑器里占一个位置，
  // 但它走的是 bundle 参数（整页渲染才带上视图模式与列配置），不进 q；
  // 胶囊关着时同理，只是过滤条件变成文本里的 `~名字`，提交前按词摘掉
  queryText() {
    const text = this.segments
      .filter((segment) => !segment.bundleId)
      .map((segment) => segment.value)
      .join("");
    if (this.chipsEnabled) return text;
    const applied = appliedBundleWord(text, this.bundleOptions());
    return applied ? removeBundleWords(text, [applied]) : text;
  }

  // 页面注入的过滤器候选（id/名字/层级/图标）。侧边栏是懒加载的，
  // 树里的节点未必都渲染了，所以不从 DOM 爬
  bundleOptions() {
    if (this.bundlePayload) return this.bundlePayload;
    let payload = [];
    try {
      const element = document.getElementById("ld-search-bundles");
      if (element?.textContent) payload = JSON.parse(element.textContent);
    } catch {
      payload = [];
    }
    this.bundlePayload = Array.isArray(payload) ? payload : [];
    return this.bundlePayload;
  }

  // 把查询串写回隐藏字段，值真变了才派发 input —— 表单预览、
  // 地址栏同步都靠这个事件，而不是靠调用方自己去调同步函数
  writeHiddenInput({ trim = false } = {}) {
    if (!this.hiddenInput) return;
    const value = trim ? this.queryText().trim() : this.queryText();
    if (this.hiddenInput.value === value) return;
    this.hiddenInput.value = value;
    this.hiddenInput.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // 服务端只收一个 bundle，写了好几枚时以最后一枚为准
  currentBundleChip() {
    const chips = this.segments.filter((segment) => segment.bundleId);
    return chips.length ? chips[chips.length - 1] : null;
  }

  // 当前生效的过滤器：开着胶囊时是那枚胶囊，关着时是文本里命中的 `~名字`。
  // 两种呈现走同一个 bundle 参数，开关只改长相
  currentBundle() {
    const chip = this.currentBundleChip();
    if (chip) return chip;
    if (this.chipsEnabled) return null;
    const text = this.segments.map((segment) => segment.value).join("");
    return appliedBundleWord(text, this.bundleOptions())?.bundle || null;
  }

  syncQuery() {
    this.text = this.segments.map((segment) => segment.value).join("");
    this.writeHiddenInput();
    // 胶囊化开或删除之后 bundle 参数必须同步清掉，
    // 否则会出现「q 里没有过滤器、URL 还按过滤器筛」的空结果
    const bundle = this.currentBundle();
    this.bundleValue = bundle ? String(bundle.bundleId ?? bundle.id ?? "") : "";
    // 回车是「定型 → 立即提交」，Lit 的模板更新还在微任务里，必须直接落 DOM，
    // 否则刚打出来的 `~名字` 会变成 q 里的文字而不是 bundle 参数
    if (this.bundleInput) {
      this.bundleInput.value = this.bundleValue;
      this.bundleInput.disabled = !this.bundleValue;
    }
    if (this.editor) {
      this.editor.dataset.empty = this.text.length ? "false" : "true";
    }
  }

  nodeLength(node) {
    if (node.nodeType === Node.TEXT_NODE) return node.nodeValue.length;
    if (node.matches?.(`.${CHIP_CLASS}`)) return (node.dataset.value || "").length;
    if (node.tagName === "BR") return 0;
    return (node.textContent || "").length;
  }

  // 编辑器里的节点是扁平的：文本节点 + 不可编辑的 chip。把 DOM 位置换算成
  // 查询字符串里的绝对下标，重建 DOM 之后才能把光标放回同一个字符。
  absoluteIndex(node, offset) {
    if (!node || !this.editor.contains(node)) return null;
    if (node === this.editor) {
      let index = 0;
      const children = Array.from(this.editor.childNodes);
      for (let i = 0; i < Math.min(offset, children.length); i += 1) {
        index += this.nodeLength(children[i]);
      }
      return index;
    }

    let child = node;
    while (child.parentNode && child.parentNode !== this.editor) {
      child = child.parentNode;
    }
    if (child.parentNode !== this.editor) return null;

    let index = 0;
    for (const sibling of Array.from(this.editor.childNodes)) {
      if (sibling === child) break;
      index += this.nodeLength(sibling);
    }
    if (child.nodeType === Node.TEXT_NODE) {
      return index + Math.min(offset, child.nodeValue.length);
    }
    if (child.matches?.(`.${CHIP_CLASS}`)) {
      return index + (offset > 0 ? this.nodeLength(child) : 0);
    }
    if (child.tagName === "BR") return index;
    return index + Math.min(offset, (child.textContent || "").length);
  }

  readEditor() {
    const segments = [];
    for (const node of Array.from(this.editor.childNodes)) {
      if (node.nodeType === Node.TEXT_NODE) {
        segments.push({ type: "text", value: node.nodeValue });
      } else if (node.matches?.(`.${CHIP_CLASS}`)) {
        // 全选后整块替换时，个别浏览器会留下空壳 span，别把它读成一条条件
        if (!node.textContent) continue;
        segments.push({
          type: "chip",
          value: node.dataset.value || "",
          tokenType: node.dataset.tokenType,
          // bundle 标记跟着胶囊走：同步回片段时丢了它，换个焦点 bundle 参数就没了
          bundleId: node.dataset.bundleId || "",
          bundlePath: node.dataset.bundlePath || "",
          icon: node.dataset.icon || "",
        });
      } else if (node.matches?.(`.${GAP_CLASS}`)) {
        // gap 现在有宽度、光标可以落进去打字：一旦掺进非空白，就按普通文本读，
        // 否则 dataset 里的旧值会把刚打的字吞掉
        const value = node.textContent || "";
        segments.push(
          /^\s+$/.test(value)
            ? { type: "gap", value }
            : { type: "text", value },
        );
      } else if (node.matches?.(`.${DRAFT_CLASS}`)) {
        const value = node.textContent || "";
        // 化开的过滤器只有文本没被改过才继续算原节点；用户一动字就丢掉来源，
        // 避免把改过的 `~软件` 又悄悄绑回旧过滤器
        const originBundleId = node.dataset.originBundleId || "";
        const unchanged = originBundleId && node.dataset.draftValue === value;
        segments.push({
          type: "text",
          value,
          draft: true,
          ...(unchanged
            ? {
                originBundleId,
                originBundlePath: node.dataset.originBundlePath || "",
              }
            : {}),
        });
      } else if (node.tagName !== "BR") {
        // 粘贴带格式的文本会被清理成纯文本，不让外部标签混进编辑器
        segments.push({ type: "text", value: node.textContent || "" });
      }
    }

    const selection = document.getSelection();
    let start = null;
    let end = null;
    let anchor = null;
    if (selection?.rangeCount) {
      const range = selection.getRangeAt(0);
      start = this.absoluteIndex(range.startContainer, range.startOffset);
      end = this.absoluteIndex(range.endContainer, range.endOffset);
      // 选区的活动端：Shift+Home/End 要从它延伸，不能用 range.start（反向选会塌成折叠）
      anchor = this.absoluteIndex(selection.anchorNode, selection.anchorOffset);
    }
    return { segments, start, end, anchor };
  }

  // DOM → segments 的唯一入口：编辑器内容会被用户和输入法直接改写，
  // 任何交互（尤其会重建 DOM 的）都要先同步回来，否则会基于过期片段算错光标
  syncFromDom() {
    const { segments, start, end, anchor } = this.readEditor();
    this.segments = mergeSegments(segments);
    return { start, end, anchor };
  }

  locate(index) {
    let remaining = Math.max(0, index);
    const children = Array.from(this.editor.childNodes);
    for (let i = 0; i < children.length; i += 1) {
      const child = children[i];
      const length = this.nodeLength(child);
      // gap 只承载查询字符串里的空格、不渲染，光标不能落进去
      if (child.matches?.(`.${GAP_CLASS}`)) {
        if (remaining <= 0) return { node: this.editor, offset: i };
        remaining -= length;
        continue;
      }
      if (remaining <= length) {
        if (child.nodeType === Node.TEXT_NODE) {
          return { node: child, offset: remaining };
        }
        if (child.matches?.(`.${CHIP_CLASS}`)) {
          // chip 不可编辑，光标只能落在它两侧
          return { node: this.editor, offset: i + (remaining >= length ? 1 : 0) };
        }
        // 编辑态是包着文本的 span，光标要真正落进文本里才能接着打字
        let innerOffset = remaining;
        for (const inner of Array.from(child.childNodes)) {
          if (inner.nodeType !== Node.TEXT_NODE) continue;
          if (innerOffset <= inner.nodeValue.length) {
            return { node: inner, offset: innerOffset };
          }
          innerOffset -= inner.nodeValue.length;
        }
        return { node: this.editor, offset: i };
      }
      remaining -= length;
    }
    const last = children[children.length - 1];
    if (last?.nodeType === Node.TEXT_NODE) {
      return { node: last, offset: last.nodeValue.length };
    }
    return { node: this.editor, offset: children.length };
  }

  setCaret(start, end = start) {
    const from = this.locate(start);
    const to = this.locate(Math.max(start, end));
    const range = document.createRange();
    range.setStart(from.node, from.offset);
    range.setEnd(to.node, to.offset);
    const selection = document.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  createChipNode(segment, state = {}) {
    const { key, value } = splitTokenText({
      type: segment.tokenType,
      text: segment.value,
    });
    const chip = document.createElement("span");
    chip.className = `${CHIP_CLASS} is-${segment.tokenType || "term"}${
      segment.bundleId ? " is-bundle" : ""
    }`;
    if (state.invalid) chip.classList.add("is-invalid");
    if (state.negated) chip.classList.add("is-negated");
    if (state.dropped) chip.classList.add("is-inactive");
    chip.dataset.value = segment.value;
    chip.dataset.tokenType = segment.tokenType || "term";
    if (segment.bundleId) chip.dataset.bundleId = segment.bundleId;
    if (segment.bundlePath) chip.dataset.bundlePath = segment.bundlePath;
    if (segment.icon) chip.dataset.icon = segment.icon;
    chip.setAttribute("contenteditable", "false");
    chip.title = state.invalid
      ? gettext("Unknown keyword, this condition is ignored")
      : state.dropped
        ? gettext("This symbol has no effect here")
        : gettext("Click to edit this filter");

    const label = document.createElement("span");
    label.className = "search-chip-label";
    if (key) {
      const keyNode = document.createElement("span");
      keyNode.className = "search-chip-key";
      keyNode.textContent = key;
      label.appendChild(keyNode);
    }
    if (segment.icon) {
      const iconNode = document.createElement("span");
      iconNode.className = "search-chip-icon";
      iconNode.textContent = segment.icon;
      label.appendChild(iconNode);
    }
    const valueNode = document.createElement("span");
    valueNode.className = "search-chip-value";
    valueNode.textContent = value;
    label.appendChild(valueNode);
    chip.appendChild(label);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "search-chip-remove";
    remove.tabIndex = -1;
    remove.setAttribute("contenteditable", "false");
    remove.setAttribute(
      "aria-label",
      interpolate(gettext("Remove %(filter)s"), { filter: segment.value }),
    );
    remove.title = gettext("Delete this filter");
    remove.innerHTML =
      '<svg width="9" height="9" viewBox="0 0 20 20" fill="none" aria-hidden="true">' +
      '<path d="M5 5l10 10M15 5L5 15" stroke="currentColor" stroke-width="2.6" ' +
      'stroke-linecap="round"/></svg>';
    chip.appendChild(remove);
    return chip;
  }

  // chip 与 token 一一对应（顺序相同），把语法状态按序挂到每个 chip 上
  chipStates() {
    const text = this.segments.map((segment) => segment.value).join("");
    const tokens = tokenizeQuery(text);
    const analysis = analyzeTokens(tokens);
    const states = [];
    let cursor = 0;
    for (const segment of this.segments) {
      if (segment.type !== "chip") continue;
      while (cursor < tokens.length && tokens[cursor].text !== segment.value) {
        cursor += 1;
      }
      states.push({
        invalid: analysis.invalid.has(cursor),
        negated: analysis.negated.has(cursor),
        dropped: analysis.dropped.has(cursor),
      });
      cursor += 1;
    }
    return states;
  }

  renderEditor(start, end) {
    // 模型写进 DOM 前的唯一收口：chip 两侧必须有空白。粘贴、补全、地址栏带入
    // 这些不经过输入事件的路径全靠这里兜住，光标跟着插入的位置一起后移
    this.normalizeBundleSegments();
    const length = this.segments.reduce(
      (total, segment) => total + segment.value.length,
      0,
    );
    const positions = chipSeparatorPositions(this.segments);
    const trailingGap = positions.includes(length);
    if (positions.length) {
      this.segments = mergeSegments(insertGapsAt(this.segments, positions));
    }

    // 末尾新补的那个空白要让光标越过去：它本来就是给光标留的落点，
    // 留在前面等于仍旧贴在胶囊边框上
    const shift = (index) => {
      const shifted = shiftIndex(index, positions);
      if (shifted === null || !trailingGap) return shifted;
      return index >= length ? shifted + 1 : shifted;
    };
    const from = shift(start);
    const to = shift(end ?? start);

    const nodes = [];
    const states = this.chipStates();
    let chipIndex = 0;
    for (const segment of this.segments) {
      if (!segment.value) continue;
      if (segment.type === "chip") {
        nodes.push(this.createChipNode(segment, states[chipIndex]));
        chipIndex += 1;
      } else if (segment.type === "gap") {
        const gap = document.createElement("span");
        gap.className = GAP_CLASS;
        gap.dataset.gap = segment.value;
        gap.setAttribute("aria-hidden", "true");
        gap.textContent = segment.value;
        nodes.push(gap);
      } else if (segment.draft) {
        const draft = document.createElement("span");
        draft.className = DRAFT_CLASS;
        draft.textContent = segment.value;
        if (segment.originBundleId) {
          draft.dataset.originBundleId = segment.originBundleId;
          draft.dataset.originBundlePath = segment.originBundlePath || "";
          draft.dataset.draftValue = segment.value;
        }
        nodes.push(draft);
      } else {
        nodes.push(document.createTextNode(segment.value));
      }
    }
    // 编辑器内容由这里命令式维护：Lit 模板里它没有子节点绑定，重渲染不会动它
    this.editor.replaceChildren(...nodes);
    this.syncQuery();
    this.recordHistory();
    if (from !== null && from !== undefined) {
      this.setCaret(from, to ?? from);
    }
  }

  // --- 撤销 ---

  // 只在结构稳定（没有正在编辑的 draft）时记一步：连续打字不压栈，定型一次算一步，
  // 于是 Ctrl+Z 的效果就是「退回上一个条件」
  recordHistory() {
    if (this.segments.some((segment) => segment.draft)) return;
    if (this.history[this.historyIndex] === this.text) return;

    // 撤销之后又有了新动作：后面的重做分支作废
    this.history = this.history.slice(0, this.historyIndex + 1);
    this.history.push(this.text);
    if (this.history.length > HISTORY_LIMIT) this.history.shift();
    this.historyIndex = this.history.length - 1;
  }

  // 自己维护撤销/重做栈：每次定型都重建了 DOM，浏览器原生撤销栈已经断掉了
  undo() {
    if (this.historyIndex < 0) return false;

    // 正在打、还没定型的内容不在栈里：先退回当前这一步，指针不动
    if (this.history[this.historyIndex] !== this.text) {
      this.restoreHistory(this.history[this.historyIndex]);
      return true;
    }

    if (this.historyIndex === 0) return false;
    this.historyIndex -= 1;
    this.restoreHistory(this.history[this.historyIndex]);
    return true;
  }

  redo() {
    if (this.historyIndex < 0) return false;
    // 当前文本和栈里这一步不一致，说明用户已经往前走过了，没有可重做的
    if (this.history[this.historyIndex] !== this.text) return false;
    if (this.historyIndex >= this.history.length - 1) return false;

    this.historyIndex += 1;
    this.restoreHistory(this.history[this.historyIndex]);
    return true;
  }

  restoreHistory(text) {
    this.setQuery(text, { commit: true });
    this.writeHiddenInput();
    this.editor.focus();
    this.setCaret(text.length);
    this.editor.scrollLeft = this.editor.scrollWidth;
    this.afterEdit();
  }

  // --- 片段变换（都不改动查询字符串本身，除非明确删除） ---

  // 把 [from, to) 里的文本按查询语法定型成 chip，已有的 chip 保持原样。
  // 相邻的可编辑片段要接着攒起来一次性切词：一个引号短语可能横跨几个片段
  // （比如化开的 draft 后面接着粘进来的文本），逐段切会把一个短语切成好几截。
  commitRange(from, to) {
    const next = [];
    let cursor = 0;
    let pending = "";
    const flush = () => {
      if (!pending) return;
      next.push(...this.toSegments(pending));
      pending = "";
    };

    for (const segment of this.segments) {
      const start = cursor;
      const end = cursor + segment.value.length;
      cursor = end;
      const overlapStart = Math.max(start, from);
      const overlapEnd = Math.min(end, to);
      if (overlapStart >= overlapEnd) {
        flush();
        next.push({ ...segment });
        continue;
      }
      // chip 是不拆的整体，两侧的文本到这里各切各的
      const head =
        overlapStart > start ? segment.value.slice(0, overlapStart - start) : "";
      if (head) {
        flush();
        next.push({ ...segment, value: head });
      }
      const overlap = segment.value.slice(overlapStart - start, overlapEnd - start);
      const fullOverlap = overlapStart === start && overlapEnd === end;
      if (segment.type === "text" && segment.originBundleId && fullOverlap) {
        const bundle = this.bundleOptions().find(
          (item) => String(item.id) === String(segment.originBundleId),
        );
        if (bundle) {
          flush();
          next.push(this.bundleChip(bundle));
          continue;
        }
      }
      if (segment.type === "chip") {
        flush();
        next.push({ ...segment, value: overlap });
      } else {
        pending += overlap;
      }
      if (overlapEnd < end) {
        flush();
        next.push({ ...segment, value: segment.value.slice(overlapEnd - start) });
      }
    }
    flush();

    const merged = mergeSegments(next);
    const changed =
      merged.length !== this.segments.length ||
      merged.some(
        (segment, index) =>
          segment.type !== this.segments[index]?.type ||
          segment.value !== this.segments[index]?.value ||
          !!segment.draft !== !!this.segments[index]?.draft,
      );
    this.segments = merged;
    return changed;
  }

  commitBefore(caret) {
    const query = this.segments.map((segment) => segment.value).join("");
    let boundary = -1;
    for (let index = Math.min(caret, query.length) - 1; index >= 0; index -= 1) {
      if (/\s/.test(query[index])) {
        boundary = index + 1;
        break;
      }
    }
    if (boundary <= 0) return false;
    // 这个空格在引号短语里面：这里定型会把一句话撕成几个条件，
    // 等短语闭合（或失焦整体定型）再说
    if (phraseBoundsAt(query, boundary - 1)) return false;
    return this.commitRange(0, boundary);
  }

  commitAll() {
    return this.commitRange(0, this.queryLength());
  }

  // 编辑焦点转移到别处时，把上一次化开的文本按当前内容重新定型。
  // 引号短语可能一直延续到这个 draft 后面的文本里（比如粘进来的半句），
  // 所以还在短语里时要把后面的片段一起算进去再切词。
  commitDrafts() {
    const first = this.segments.findIndex(
      (segment) => segment.type === "text" && segment.draft,
    );
    if (first < 0) return false;

    const query = this.segments.map((segment) => segment.value).join("");
    let start = 0;
    for (let index = 0; index < first; index += 1) {
      start += this.segments[index].value.length;
    }

    let end = start;
    for (let index = first; index < this.segments.length; index += 1) {
      const segment = this.segments[index];
      if (segment.type === "chip") break;
      end += segment.value.length;
      // 句尾还落在短语中间：短语延续到后面的片段里，接着算进来
      if (!phraseBoundsAt(query, end)) break;
    }

    return this.commitRange(start, end);
  }

  gapsInRange(from, to) {
    let cursor = 0;
    return this.segments.some((segment) => {
      const start = cursor;
      const end = cursor + segment.value.length;
      cursor = end;
      return segment.type === "gap" && start < to && end > from;
    });
  }

  // 删除落在 chip 上时化开该 chip；只落在不可见 gap 上时，浏览器删不动它，
  // 改向左侧（Backspace）或右侧（Delete）找最近的 chip 化开，保证删除有可见反馈。
  chipRangeForDelete(range, backward) {
    const hits = [];
    let gapIndex = -1;
    let cursor = 0;
    this.segments.forEach((segment, index) => {
      const start = cursor;
      const end = start + segment.value.length;
      cursor = end;
      if (start >= range.to || end <= range.from) return;
      if (segment.type === "chip") hits.push(index);
      if (segment.type === "gap" && gapIndex < 0) gapIndex = index;
    });

    if (hits.length === 0 && gapIndex >= 0) {
      const step = backward ? -1 : 1;
      for (
        let i = gapIndex + step;
        i >= 0 && i < this.segments.length;
        i += step
      ) {
        if (this.segments[i].type === "chip") {
          hits.push(i);
          break;
        }
        if (this.segments[i].type !== "gap") break;
      }
    }
    if (hits.length === 0) return null;

    let from = 0;
    for (let i = 0; i < hits[0]; i += 1) from += this.segments[i].value.length;
    let to = from;
    for (let i = hits[0]; i <= hits[hits.length - 1]; i += 1) {
      to += this.segments[i].value.length;
    }
    return { from, to };
  }

  // 化开 chip：整块退回编辑态文本，字符串长度不变，光标可以原样落回去
  unmakeChips(from, to) {
    let cursor = 0;
    this.segments = mergeSegments(
      this.segments.map((segment) => {
        const start = cursor;
        const end = cursor + segment.value.length;
        cursor = end;
        if (segment.type === "chip" && start < to && end > from) {
          // 化开的过滤器仍保留来源路径：文本没被编辑时重新定型能回到原节点，
          // 即使这时树里刚好新增了同名过滤器，也不会改指到别人
          if (segment.bundleId) {
            return {
              type: "text",
              value: segment.value,
              draft: true,
              originBundleId: segment.bundleId,
              originBundlePath: segment.bundlePath || "",
            };
          }
          return { type: "text", value: segment.value, draft: true };
        }
        return { ...segment };
      }),
    );
  }

  // 选区是否覆盖了整条查询。全选时要用它给胶囊补一层「被选中」的样式：
  // 胶囊是 contenteditable=false 的整块，原生高亮只画在文字上，看起来像没选上
  selectionCoversAll() {
    if (!this.queryLength()) return false;
    const selection = document.getSelection();
    if (!selection?.rangeCount) return false;
    const range = selection.getRangeAt(0);
    if (range.collapsed) return false;

    const start = this.absoluteIndex(range.startContainer, range.startOffset);
    const end = this.absoluteIndex(range.endContainer, range.endOffset);
    return start === 0 && end === this.queryLength();
  }

  syncSelectionState() {
    if (!this.editor) return;
    this.editor.classList.toggle("is-all-selected", this.selectionCoversAll());
  }

  // 移动端的全选走系统菜单，没有 keydown 可拦，只能跟着选区变化同步样式
  handleSelectionChange() {
    if (this.isComposing) return;
    this.syncSelectionState();
  }

  // 「chip + gap + draft」连接处按删除键：吃掉分隔空格，把前一个 chip 一起化开，
  // 两段连成一个 draft（一个编辑区能装任意多个词，不必放宽 draft 数量）。
  // gap 不可见，用户点「第二个词最前面」时 caret 常落在 gap 左侧的 chip 后缘，
  // 所以按结构判定命中区间，不要求严格等于 draft 起点。返回合并后的光标位置。
  mergeDraftAtGap(range) {
    let cursor = 0;
    let draftIndex = -1;
    let draftStart = 0;
    this.segments.forEach((segment, index) => {
      if (draftIndex < 0 && segment.type === "text" && segment.draft) {
        draftIndex = index;
        draftStart = cursor;
      }
      cursor += segment.value.length;
    });
    if (draftIndex < 2) return null;

    const gap = this.segments[draftIndex - 1];
    const previous = this.segments[draftIndex - 2];
    if (gap.type !== "gap" || previous.type !== "chip") return null;

    // 命中区间：gap 起点 → draft 起点（含两端）。再往左或往右都是正常删字
    if (range.to < draftStart - gap.value.length || range.to > draftStart) {
      return null;
    }

    const draft = this.segments[draftIndex];
    this.segments = mergeSegments([
      ...this.segments.slice(0, draftIndex - 2),
      { type: "text", draft: true, value: previous.value + draft.value },
      ...this.segments.slice(draftIndex + 1),
    ]);
    return { caret: draftStart - gap.value.length };
  }

  sliceSegments(from, to) {
    const next = [];
    let cursor = 0;
    for (const segment of this.segments) {
      const start = cursor;
      const end = cursor + segment.value.length;
      cursor = end;
      if (end <= from || start >= to) {
        next.push({ ...segment });
        continue;
      }
      const head = segment.value.slice(0, Math.max(0, from - start));
      const tail = segment.value.slice(Math.min(segment.value.length, to - start));
      if (head) next.push({ ...segment, value: head });
      if (tail) next.push({ ...segment, value: tail });
    }
    return mergeSegments(next);
  }

  replaceRange(from, to, value) {
    const next = [];
    let cursor = 0;
    let inserted = false;
    for (const segment of this.segments) {
      const start = cursor;
      const end = cursor + segment.value.length;
      cursor = end;
      if (end <= from || start >= to) {
        next.push({ ...segment });
        continue;
      }
      const head = segment.value.slice(0, Math.max(0, from - start));
      const tail = segment.value.slice(Math.min(segment.value.length, to - start));
      if (head) next.push({ ...segment, value: head });
      if (!inserted && value) {
        next.push({ type: "text", value });
        inserted = true;
      }
      if (tail) next.push({ ...segment, value: tail });
    }
    if (!inserted && value) next.push({ type: "text", value });
    this.segments = mergeSegments(next);
  }

  // 删 chip 时顺带吃掉一侧的分隔空格，避免 `a #tag b` 变成 `a  b`
  deleteChip(from, to) {
    const query = this.segments.map((segment) => segment.value).join("");
    if (/\s/.test(query[to] || "")) {
      to += 1;
    } else if (/\s/.test(query[from - 1] || "")) {
      from -= 1;
    }
    this.segments = this.sliceSegments(from, to);
  }

  setQuery(value, { commit = false, caret = null } = {}) {
    this.segments = commit
      ? mergeSegments(this.toSegments(value))
      : mergeSegments([{ type: "text", value }]);
    this.renderEditor(caret === null ? null : caret);
  }

  // 布局抽屉里的开关切过来：只换呈现方式，查询串本身不动。
  // 关掉就整条并回一段纯文本（`~名字` 仍在文本里，提交时解析），
  // 打开再按词切回胶囊，过滤器条件不移交、不丢失
  setChipsEnabled(enabled) {
    const next = Boolean(enabled);
    if (this.chipsEnabled === next) return;
    // 还没首帧渲染：只记下状态，firstUpdated 会按它把地址栏带来的查询切好
    if (!this.editor) {
      this.chipsEnabled = next;
      return;
    }
    this.syncFromDom();
    const text = this.segments.map((segment) => segment.value).join("");
    this.chipsEnabled = next;
    this.segments = next
      ? this.toSegments(text)
      : mergeSegments([{ type: "text", value: text }]);
    this.renderEditor(null);
    this.afterEdit();
  }

  // 服务端只认一枚过滤器，写了好几枚时后写的算数，先前那些让位。
  // 在输入过程中就做：文字模式下它们就是查询里的字符，胶囊模式下是胶囊，
  // 都当场清掉，免得提交后才变、看着像被悄悄吞了一截
  collapseBundleWords({ includeTrailing = false } = {}) {
    if (!this.bundleOptions().length) return false;

    if (this.chipsEnabled) {
      const chips = this.segments.filter((segment) => segment.bundleId);
      if (chips.length < 2) return false;
      const keep = chips[chips.length - 1];
      let kept = this.segments.filter(
        (segment) => !segment.bundleId || segment === keep,
      );
      // 被删掉的那枚留下的分隔空白一起带走，免得框里多出一个前导空格
      if (kept[0]?.type === "gap") kept = kept.slice(1);
      this.segments = mergeSegments(kept);
      this.renderEditor(this.queryLength());
      return true;
    }

    const bundles = this.bundleOptions();
    const text = this.segments.map((segment) => segment.value).join("");
    // 只有当这个词后面跟了分隔空白才算写完；还在打字中的最后一个词不动，
    // 否则 `~精选` 会在打到 `精选集` 之前就被当成过滤器
    const matches = bundleWordMatches(text, bundles).filter((match) =>
      match.end < text.length ? /\s/.test(text[match.end]) : includeTrailing,
    );
    if (matches.length < 2) return false;
    this.segments = mergeSegments([
      { type: "text", value: removeBundleWords(text, matches.slice(0, -1)) },
    ]);
    this.renderEditor(this.queryLength());
    return true;
  }

  // `committedWord`：这次编辑刚刚把一个词写完（打了空格 / 粘贴来一段词），
  // 只有这时才值得检查「是不是又写了一枚过滤器」
  afterEdit({ committedWord = false } = {}) {
    if (committedWord) this.collapseBundleWords();
    this.syncQuery();
    this.suggestionsDismissed = false;
    this.debouncedLoadSuggestions();
  }

  // --- 输入 ---

  handleCompositionStart() {
    this.isComposing = true;
    // 组合中的拼音还没进查询串，syncQuery 不会跑，data-empty 会一直停在 true，
    // placeholder 就一直挂在下面和字母叠着。先按「有内容」处理，
    // 等 compositionend 同步完再按实际长度恢复
    if (this.editor) this.editor.dataset.empty = "false";
  }

  handleCompositionEnd() {
    this.isComposing = false;
    // 多数输入法选定后只发 compositionend、不补 input，这里统一同步一次
    this.syncFromDom();
    this.afterEdit();
  }

  // 编辑器是单行的。IME 组合中按 Enter 时按键归输入法，组件不能拦，
  // 但浏览器自己仍可能顺手插一个段落，统一在 beforeinput 层挡掉换行
  handleBeforeInput(event) {
    if (
      event.inputType === "insertParagraph" ||
      event.inputType === "insertLineBreak"
    ) {
      event.preventDefault();
    }
  }

  // 这次输入插在会粘连的位置时补上分隔空白，返回修正后的光标；没改动返回 null。
  // 位置靠「上次渲染的串 → DOM 现状」的差异推断，输入法与拖放走的是同一条判定
  applyInsertionSeparators(caret) {
    const insertion = insertionBetween(
      this.text,
      this.segments.map((segment) => segment.value).join(""),
    );
    // 用户打的本来就是空白：空白本身就把两侧分开了，不该再补一个
    if (!insertion || /^\s/.test(insertion.text)) return null;

    const flags = separatorFlagsAt(this.segments, insertion.start);
    const positions = [];
    if (flags.left) positions.push(insertion.start);
    if (flags.right) positions.push(insertion.end);
    if (!positions.length) return null;

    this.segments = mergeSegments(insertGapsAt(this.segments, positions));
    return shiftIndex(caret, positions);
  }

  handleInput(event) {
    // 组合期间组件完全冻结：连读 DOM 都会让拼音混进片段，重建更会掐断输入法
    if (event.isComposing || this.isComposing) return;

    const { start } = this.syncFromDom();
    const caret = Math.min(start ?? this.queryLength(), this.queryLength());
    const inserted = event.data;
    const pasted = ["insertFromPaste", "insertFromDrop"].includes(event.inputType);
    const shouldCommit =
      (typeof inserted === "string" && /\s/.test(inserted)) || pasted;

    // 贴着 chip 或落在词首打下的内容：先补分隔空白再继续，否则会和相邻条件
    // 粘成一条（#software + one → #softwareone）
    const separatedCaret = this.applyInsertionSeparators(caret);
    if (separatedCaret !== null) {
      if (shouldCommit) {
        this.commitDrafts();
        this.commitBefore(separatedCaret);
      }
      this.renderEditor(separatedCaret);
      this.afterEdit({ committedWord: shouldCommit });
      return;
    }

    // 普通打字不重建 DOM，光标交给浏览器；只有定型才需要换渲染形态。
    // 粘贴则总要重建一次，把带进来的 HTML 标签清成纯文本节点。
    const draftsCommitted = shouldCommit ? this.commitDrafts() : false;
    const committed = shouldCommit ? this.commitBefore(caret) : false;
    if (committed || draftsCommitted || pasted) {
      this.renderEditor(caret);
    } else {
      this.syncQuery();
    }
    this.afterEdit({ committedWord: shouldCommit });
  }

  // 粘贴自己接手：要先把带进来的 HTML 清成纯文本、把整段标题补成引号短语，
  // 这两件事都得在内容写进 DOM 之前决定，所以拦下默认行为再按片段规则插入。
  handlePaste(event) {
    // 组合期间浏览器和输入法还在处理这次粘贴，不插手
    if (event.isComposing || this.isComposing) return;
    const pasted = event.clipboardData?.getData("text/plain");
    if (!pasted) return;
    event.preventDefault();

    // 搜索框只有一行：换行和连续空白都压成单个空格
    const text = pasted.replace(/\s+/g, " ").trim();
    if (!text) return;

    const { start, end } = this.syncFromDom();
    const from = start ?? this.queryLength();
    const to = Math.max(from, end ?? from);
    // 粘进还没打完的短语里时保持原样，等整段短语定型，别把半截短语切成 chip
    const insidePhrase = openPhraseAt(
      this.segments.map((segment) => segment.value).join(""),
      from,
    );
    if (!insidePhrase) {
      this.commitDrafts();
      this.commitBefore(from);
    }

    const inserted = insidePhrase
      ? // 短语已经在引号里，粘进来的内容只需要转义，不能再套一层引号
        text.replace(/\\/g, "\\\\").replace(/"/g, '\\"')
      : quotePhrase(text);
    this.replaceRange(from, to, inserted);
    const caret = from + inserted.length;
    if (!insidePhrase) this.commitRange(0, caret);
    this.renderEditor(caret);
    this.afterEdit();
  }

  handleKeyDown(event) {
    // 组合中的按键属于输入法（尤其 Enter 用来确认候选词），组件一律不介入：
    // 否则会把拼音定型成 chip 并重建 DOM，输入法随后又补一次文本 → chip + 重复文本
    if (event.isComposing || event.keyCode === 229 || this.isComposing) return;

    if (this.handleMenuKey(event)) return;

    // Ctrl/Cmd+Z 撤销、加 Shift 重做；Windows 习惯的 Ctrl+Y 也认
    // 原生栈已经被重建 DOM 打断，这里全由自维护的栈接管
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      if (event.shiftKey) this.redo();
      else this.undo();
      return;
    }
    if (event.ctrlKey && !event.metaKey && event.key.toLowerCase() === "y") {
      event.preventDefault();
      this.redo();
      return;
    }

    if (this.handleCaretKey(event)) return;
    if (event.key === "Backspace" || event.key === "Delete") {
      this.handleDeleteKey(event);
      return;
    }
    if (event.key === "Enter") this.handleEnter(event);
  }

  // 候选菜单的键盘操作，返回 true 表示按键已消费
  handleMenuKey(event) {
    if (
      this.isOpen &&
      this.selectedIndex !== undefined &&
      (event.keyCode === 13 || event.keyCode === 9)
    ) {
      const suggestion = this.suggestions.total[this.selectedIndex];
      if (suggestion) this.completeSuggestion(suggestion);
      event.preventDefault();
      return true;
    }
    if (event.keyCode === 27) {
      this.dismissSuggestions();
      event.preventDefault();
      return true;
    }
    if (event.keyCode === 38) {
      this.updateSelection(-1);
      event.preventDefault();
      return true;
    }
    if (event.keyCode === 40) {
      if (!this.isOpen) this.loadSuggestions();
      else this.updateSelection(1);
      event.preventDefault();
      return true;
    }
    return false;
  }

  // 编辑器里夹着不可编辑的 chip 和 display:none 的 gap，浏览器自带的
  // Home/End 和 Ctrl+A 都会卡在原地，按查询字符串的绝对下标自己移动/选中
  handleCaretKey(event) {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") {
      event.preventDefault();
      this.syncFromDom();
      this.setCaret(0, this.queryLength());
      // selectionchange 是异步的，这里先同步一次样式，全选立刻看得出反馈
      this.syncSelectionState();
      return true;
    }
    if (event.key !== "Home" && event.key !== "End") return false;
    event.preventDefault();
    const { start, anchor: selectionAnchor } = this.syncFromDom();
    const target = event.key === "Home" ? 0 : this.queryLength();
    if (event.shiftKey) {
      const anchor = selectionAnchor ?? start ?? target;
      this.setCaret(Math.min(anchor, target), Math.max(anchor, target));
    } else {
      this.setCaret(target);
    }
    this.editor.scrollLeft = event.key === "Home" ? 0 : this.editor.scrollWidth;
    return true;
  }

  // 回车确认：全部定型后提交，q 在 form 的 submit 监听里 trim
  handleEnter(event) {
    event.preventDefault();
    const { start } = this.syncFromDom();
    const caret = start ?? this.queryLength();
    this.commitAll();
    this.renderEditor(caret);
    // 重名短名未消歧：留在输入框里，把候选菜单重新拉出来，不提交
    if (this.rejectAmbiguousBundle()) return;
    this.dismissSuggestions();
    this.closest("form")?.requestSubmit();
  }

  // 删除键统一分派：编辑态连接处先合并，其余不可编辑片段（chip / gap）化开相关 chip，
  // 可编辑文本交给浏览器
  handleDeleteKey(event) {
    const { start, end } = this.syncFromDom();
    if (start === null) return;
    const backward = event.key === "Backspace";
    const collapsed = start === end;
    const length = this.queryLength();
    const range = collapsed
      ? backward
        ? { from: Math.max(0, start - 1), to: start }
        : { from: start, to: Math.min(length, start + 1) }
      : { from: start, to: end };

    if (collapsed) {
      const merged = this.mergeDraftAtGap(range);
      if (merged) {
        event.preventDefault();
        this.renderEditor(merged.caret);
        this.afterEdit();
        return;
      }
    }

    const target = this.chipRangeForDelete(range, backward);
    if (target) {
      event.preventDefault();
      // 有选区说明用户明确指着这几个条件要删：直接删掉（撤销栈里能拿回来）。
      // 光标只是贴着 chip 时才是「我要改这条」，化开比删掉安全
      if (!collapsed) {
        this.deleteChip(target.from, target.to);
        this.renderEditor(Math.min(target.from, this.queryLength()));
        this.afterEdit();
        return;
      }
      // 同一时间只保留一个编辑态：先确认上一段，再化开这一段
      this.commitDrafts();
      this.unmakeChips(target.from, target.to);
      this.renderEditor(start, end);
      this.afterEdit();
      return;
    }

    // 只剩不可见 gap、两侧也没有 chip：浏览器同样删不动，由组件删掉这段空白
    if (this.gapsInRange(range.from, range.to)) {
      event.preventDefault();
      this.segments = this.sliceSegments(range.from, range.to);
      this.renderEditor(range.from);
      this.afterEdit();
    }
  }

  handleFocus() {
    this.isFocus = true;
    // 上一次失焦把候选列表按下去过，重新聚焦后按方向键还得能拉出来
    this.suggestionsDismissed = false;
    // 空输入时才主动展开：这时菜单里放的是语法提示；已经写着条件时
    // 点进输入框不该立刻弹一堆候选
    if (!this.text.trim()) this.loadSuggestions();
  }

  // 程序化聚焦（快捷键）默认把光标放在 offset 0，接着打字会把新词并进第一个
  // 条件里，所以快捷键走这里：聚焦并把光标落到末尾
  focusEnd() {
    if (!this.editor) return;
    this.editor.focus();
    this.syncFromDom();
    this.setCaret(this.queryLength());
    this.editor.scrollLeft = this.editor.scrollWidth;
  }

  handleBlur(event) {
    // 焦点还在编辑器内部（比如 chip 上的按钮）时不算失焦
    if (
      event.relatedTarget &&
      (event.relatedTarget === this.editor || this.editor.contains(event.relatedTarget))
    ) {
      return;
    }
    this.isFocus = false;
    this.dismissSuggestions();
    // 组合期间失焦不能重建 DOM，等 compositionend 统一同步
    if (this.isComposing) return;
    const { start } = this.syncFromDom();
    const caret = start ?? this.queryLength();
    if (this.commitAll()) this.renderEditor(caret);
  }

  handleMouseDown(event) {
    // 不让 chip 抢焦点、也不让浏览器把 chip 整块选中
    if (event.target.closest?.(`.${CHIP_CLASS}`)) event.preventDefault();
  }

  handleClick(event) {
    const chip = event.target.closest?.(`.${CHIP_CLASS}`);
    if (!chip || !this.editor.contains(chip)) return;
    event.preventDefault();

    // 上一次化开的编辑态文本要跟着这次点击一起确认：先同步 DOM，再定型 drafts。
    // 两种操作都不改变查询字符串，下面按 DOM 算出的绝对范围依旧有效。
    this.syncFromDom();

    let from = 0;
    for (const child of Array.from(this.editor.childNodes)) {
      if (child === chip) break;
      from += this.nodeLength(child);
    }
    const to = from + this.nodeLength(chip);
    this.commitDrafts();

    if (event.target.closest(".search-chip-remove")) {
      this.deleteChip(from, to);
      this.editor.focus();
      this.renderEditor(Math.min(from, this.queryLength()));
    } else {
      const rect = chip.getBoundingClientRect();
      const ratio = rect.width
        ? Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width))
        : 1;
      const caret = Math.min(to, from + Math.round(ratio * (to - from)));
      this.unmakeChips(from, to);
      this.editor.focus();
      this.renderEditor(caret);
    }
    this.afterEdit();
  }

  dismissSuggestions() {
    this.suggestionsDismissed = true;
    this.debouncedLoadSuggestions.cancel?.();
    this.close();
  }

  // --- 候选 ---

  open() {
    this.isOpen = true;
    this.positionController?.enable();
  }

  close() {
    this.isOpen = false;
    this.updateSuggestions();
    this.selectedIndex = undefined;
    this.positionController?.disable();
  }

  hasSuggestions() {
    return this.suggestions.total.length > 0;
  }

  getCurrentWordBounds() {
    const { segments, start } = this.readEditor();
    const caret = start ?? this.queryLength();
    let cursor = 0;
    for (const segment of segments) {
      const startIndex = cursor;
      const endIndex = cursor + segment.value.length;
      cursor = endIndex;
      if (segment.type !== "text" || caret < startIndex || caret > endIndex) continue;
      const bounds = wordBoundsInText(segment.value, caret - startIndex);
      return { start: startIndex + bounds.start, end: startIndex + bounds.end };
    }
    return { start: caret, end: caret };
  }

  getCurrentWord() {
    const bounds = this.getCurrentWordBounds();
    return this.text.substring(bounds.start, bounds.end);
  }

  // 绝对下标落在哪个片段里：补全时整段替换，比按字符切更稳
  segmentIndexAt(index) {
    let cursor = 0;
    for (let i = 0; i < this.segments.length; i += 1) {
      const segment = this.segments[i];
      const end = cursor + segment.value.length;
      if (index >= cursor && index < end) return i;
      cursor = end;
    }
    return Math.max(0, this.segments.length - 1);
  }

  // 光标所在词的完整区间（左右都算满），补全时整词替换
  getWordRangeAtCaret() {
    const { segments, start } = this.readEditor();
    const caret = start ?? this.queryLength();
    let cursor = 0;
    for (const segment of segments) {
      const startIndex = cursor;
      const endIndex = cursor + segment.value.length;
      cursor = endIndex;
      if (segment.type !== "text" || caret < startIndex || caret > endIndex) {
        continue;
      }
      const bounds = wholeWordBoundsInText(segment.value, caret - startIndex);
      return { start: startIndex + bounds.start, end: startIndex + bounds.end };
    }
    return { start: caret, end: caret };
  }

  fieldSuggestions(needle, nextIndex) {
    const query = needle.toLowerCase();
    const matched = searchSyntax().fields.filter(
      (field) =>
        !query ||
        field.name.startsWith(query) ||
        field.label.toLowerCase().includes(query),
    );
    // 先按输入过滤，再按最近使用重排：用过的提到最前，没用过的
    // 仍按声明顺序跟在后面
    const ordered = orderByRecency(
      matched,
      (field) => field.name,
      loadRecents("field"),
    );
    return ordered.map((field) => ({
        type: "field",
        index: nextIndex(),
        name: field.name,
        label: `${field.name}:`,
        description: field.label,
      }));
  }

  // `~` / `～` 之后弹出过滤器候选，选中后只在搜索框里登记一枚胶囊、不跳转，
  // 按下回车才连同已有条件一起提交。不是 `~` 开头的词返回 null，交给后续流程
  bundleSuggestions(word, nextIndex) {
    const sign = word?.[0];
    if (sign !== "~" && sign !== "～") return null;
    // 表单里没有 bundle 这个参数，选了也无处安放
    if (this.suggestScope === "form") return null;

    const needle = word.slice(1).toLowerCase();
    const bundles = this.bundleOptions();
    const duplicates = duplicateBundleNames(bundles);
    const resolution = resolveBundleWord(word, bundles);
    const candidates = bundles
      .filter(
        (item) =>
          !needle ||
          String(item.name).toLowerCase().includes(needle) ||
          String(item.path || "")
            .toLowerCase()
            .includes(needle),
      )
      .map((item) => {
        const duplicated = duplicates.has(bundleNameKey(item.name));
        const display = bundleDisplayName(item, duplicates);
        return {
          type: "bundle",
          index: nextIndex(),
          id: item.id,
          name: item.name,
          path: item.path,
          depth: item.depth || 0,
          icon: item.icon || "",
          label: item.icon ? `${item.icon} ${display}` : display,
          // 重名的 label 已经是完整路径，再重复一遍路径只是噪音；
          // 唯一的层级节点仍然把路径放在右侧做定位提示
          description: duplicated ? "" : item.depth ? item.path : "",
        };
      });

    // 短名命中多个节点时不猜，直接告诉用户必须选一个或写完整路径
    if (resolution.ambiguous) {
      candidates.unshift({
        type: "hint-note",
        label: gettext(
          "Multiple filters share this name; choose one below or type the full path",
        ),
      });
    }
    return candidates;
  }

  // 空输入时展开的菜单：把能打的东西列一遍。点一下只是把符号填进去，
  // 真正的候选（标签、条件、过滤器）紧接着由同一条流程弹出来
  syntaxHints(nextIndex) {
    const rows = [
      { insert: "#", label: "#", description: gettext("Tag") },
      { insert: "/", label: "/", description: gettext("Search scope") },
      { insert: "+", label: "+", description: gettext("Field has a value") },
      { insert: "-", label: "-", description: gettext("Field has no value") },
    ];
    // 表单里的这条查询只是一个字段，`~` 既没有候选也没有 bundle 参数可写
    if (this.suggestScope !== "form") {
      rows.splice(1, 0, {
        insert: "~",
        label: "~",
        description: gettext("Smart filter"),
      });
    }
    rows.forEach((row) => {
      row.type = "hint";
      row.index = nextIndex();
    });
    // 最后一条只讲组合方式与引号，不可点选，也就没有 index（方向键会跳过它）。
    // 反引号片段在 renderSyntaxNote 里渲染成 <code>，和普通说明文字区分开。
    rows.push({
      type: "hint-note",
      label: gettext(
        'Supports: grouping `()`; logical operators `and`, `or`, `not`; keywords with spaces, e.g. `"hello world"`',
      ),
    });
    return rows;
  }

  // `+` / `-` 的候选：符号决定「有」还是「没有」，但两边是同一份维度清单。
  // 输入不匹配任何维度时返回 null，让 `-1` 这种普通词继续走搜索流程
  presenceSuggestions(word, nextIndex) {
    const match = matchPresenceFields(word);
    if (!match || match.matches.length === 0) return null;

    // 与 `/` 同一套习惯：用过的排前面，`-favicon` 与 `+favicon` 各记各的
    const ordered = orderByRecency(
      match.matches,
      (item) => `${match.sign}${item.name}`,
      loadRecents("presence"),
    );
    return ordered.map((item) => ({
      type: "presence",
      index: nextIndex(),
      name: item.name,
      sign: match.sign,
      label: `${match.sign}${item.name}`,
      // 极性只由符号决定：`+hl` 说「有高亮」、`-hl` 说「无高亮」，
      // 两种说法都由服务端按中性名词生成，前端不再自己拼「有」
      description:
        (match.sign === "+" ? item.has_label : item.none_label) || item.label,
    }));
  }

  // 只有声明了 value_source 的字段才有值候选：域名与作者名是最长的两个值
  valueSuggestions(word, nextIndex) {
    const match = /^([a-z]+):(.*)$/.exec(word);
    if (!match) return [];
    const [, fieldName, needle] = match;
    const field = searchSyntax().fields.find((item) => item.name === fieldName);
    if (!field?.value_source) return [];
    return filterValuePool(field.value_source)
      .filter((value) => matchesNeedle(value, needle.toLowerCase()))
      .slice(0, 6)
      .map((value) => ({
        type: "value",
        index: nextIndex(),
        field: field.name,
        value,
        label: value,
      }));
  }

  async loadSuggestions() {
    let suggestionIndex = 0;
    const nextIndex = () => suggestionIndex++;

    const currentWord = this.getCurrentWord();

    // 空输入时菜单只放语法提示：帮助文案放在这里而不是 placeholder，
    // 一行放不下的内容正好摊成几行
    if (!this.text.trim()) {
      this.updateSuggestions([], [], [], [], [], [], this.syntaxHints(nextIndex));
      this.toggleSuggestions();
      return;
    }

    // 定型后光标可能已经落到分隔空格后面，当前词为空；重名短名仍要
    // 把「选一个或写完整路径」的候选重新顶出来，不能因为词结束就消失
    const ambiguous = this.ambiguousBundleWord();
    if (ambiguous) {
      const bundleCandidates = this.bundleSuggestions(`~${ambiguous}`, nextIndex);
      this.updateSuggestions([], [], [], [], [], bundleCandidates || [], []);
      this.toggleSuggestions();
      return;
    }

    // `~` 的本意是「挑一个过滤器」，此时标签与历史都是噪音
    const bundleCandidates = this.bundleSuggestions(currentWord, nextIndex);
    if (bundleCandidates) {
      this.updateSuggestions([], [], [], [], [], bundleCandidates, []);
      this.toggleSuggestions();
      return;
    }

    // `+` / `-` 同理：本意是「挑一个维度」，符号决定方向
    const presence = this.presenceSuggestions(currentWord, nextIndex);
    if (presence) {
      this.updateSuggestions([], [], [], presence, []);
      this.toggleSuggestions();
      return;
    }

    // 「/」的本意就是「我要挑一个条件」：此时混进标签与历史反而是噪音，
    // 也就不必等标签缓存和书签接口
    if (isSlashCommand(currentWord)) {
      this.updateSuggestions(
        [],
        [],
        [],
        this.fieldSuggestions(currentWord.slice(1), nextIndex),
        [],
      );
      this.toggleSuggestions();
      return;
    }

    // 光标停在 `字段:` 后面时正在写这个条件的值，候选只该是值本身；
    // 把它当普通查询去查书签，出来的是一堆不相干的结果
    if (fieldNameAtWordStart(currentWord)) {
      this.updateSuggestions(
        [],
        [],
        [],
        [],
        this.valueSuggestions(currentWord, nextIndex),
      );
      this.toggleSuggestions();
      return;
    }

    const tags = await cache.getTags();
    let tagSuggestions = [];
    if (currentWord && currentWord.length > 1 && currentWord[0] === "#") {
      // 打分/排序/截断在内核；搜索建议用更小的上限
      const search = currentWord.substring(1).toLowerCase();
      const matches = suggestTags(tags || [], search, {
        ...DEFAULT_TAG_RULES,
        max_suggestions: DEFAULT_TAG_RULES.max_suggestions_search,
      });
      tagSuggestions = matches.map((tag) => ({
        type: "tag",
        index: nextIndex(),
        label: `#${tag.name}`,
        tagName: tag.name,
      }));
    }

    const query = this.queryText().trim();
    // 表单里这条查询只是过滤器的一个字段，历史与书签跳转既帮不上忙
    // （选了书签会跳出表单），也没有对应的整条查询可记
    const formScope = this.suggestScope === "form";
    const recentSearches = formScope
      ? []
      : this.searchHistory.getRecentSearches(query, 5).map((value) => ({
          type: "search",
          index: nextIndex(),
          label: value,
          value,
        }));

    let bookmarks = [];
    if (!formScope && query && query.length >= 3) {
      const path = this.mode ? `/${this.mode}` : "";
      const suggestionSearch = {
        user: this.user,
        shared: this.shared,
        unread: this.unread,
        q: query,
      };
      const fetchedBookmarks = await api.listBookmarks(suggestionSearch, {
        limit: 5,
        offset: 0,
        path,
      });
      bookmarks = fetchedBookmarks.map((bookmark) => {
        const fullLabel = bookmark.title || bookmark.url;
        return {
          type: "bookmark",
          index: nextIndex(),
          label: clampText(fullLabel, 60),
          bookmark,
        };
      });
    }

    this.updateSuggestions(recentSearches, bookmarks, tagSuggestions, [], []);

    this.toggleSuggestions();
  }

  toggleSuggestions() {
    if (this.suggestionsDismissed) return;
    if (this.hasSuggestions()) this.open();
    else this.close();
  }

  updateSuggestions(
    recentSearches,
    bookmarks,
    tagSuggestions,
    fieldSuggestions,
    valueSuggestions,
    bundleSuggestions = [],
    hintSuggestions = [],
  ) {
    const fields = fieldSuggestions || [];
    const values = valueSuggestions || [];
    const tags = tagSuggestions || [];
    const hints = hintSuggestions || [];
    const bundles = bundleSuggestions || [];
    // 只有带 index 的条目能被方向键选中：纯说明性的语法提示行不参与
    const selectable = (list) => list.filter((item) => item.index !== undefined);
    this.suggestions = {
      fields,
      values,
      hints,
      bundles,
      recentSearches: recentSearches || [],
      bookmarks: bookmarks || [],
      tags,
      // 条件优先：`/` 之后这几项本来就是空的，值补全则直接顶在第一条等着回车
      total: [
        ...selectable(hints),
        ...fields,
        ...values,
        ...selectable(bundles),
        ...tags,
        ...(recentSearches || []),
        ...(bookmarks || []),
      ],
    };

    // 补全型候选（条件 / 字段值 / 标签）第一条直接高亮，回车即上屏。
    // 历史与书签不抢回车：历史是整条替换当前输入，书签会打开新标签页——
    // 让它们吃掉回车就毁掉了「打完词按回车就搜」这条最常走的路，所以只由
    // 方向键显式选中。补全型候选都排在 total 前面，所以只需看前三条组是否为空。
    // 语法提示与过滤器也不抢回车：空输入时回车就该提交，选了过滤器也该先看结果
    this.selectedIndex =
      fields.length || values.length || tags.length ? 0 : undefined;
  }

  completeSuggestion(suggestion) {
    if (suggestion.type === "field") {
      recordRecent("field", suggestion.name);
      // 只补到冒号，值留给用户接着打（或由值候选接上）
      const bounds = this.getWordRangeAtCaret();
      this.syncFromDom();
      this.commitDrafts();
      const inserted = `${suggestion.name}:`;
      this.replaceRange(bounds.start, bounds.end, inserted);
      const caret = bounds.start + inserted.length;
      this.renderEditor(caret);
      // 不定型：`domain:` 单独成为一个 chip 没有意义，等值打完再连成一条
      this.afterEdit();
      return;
    }
    if (suggestion.type === "value") {
      const bounds = this.getWordRangeAtCaret();
      this.syncFromDom();
      this.commitDrafts();
      const inserted = `${formatFieldTerm(suggestion.field, suggestion.value)} `;
      this.replaceRange(bounds.start, bounds.end, inserted);
      const caret = bounds.start + inserted.length;
      this.commitRange(0, caret);
      this.renderEditor(caret);
      this.close();
      this.afterEdit();
      return;
    }
    if (suggestion.type === "search") {
      this.setQuery(suggestion.value, {
        commit: true,
        caret: suggestion.value.length,
      });
      this.close();
    }
    if (suggestion.type === "bookmark") {
      window.open(suggestion.bookmark.url, this.target);
      this.close();
    }
    if (suggestion.type === "hint") {
      // 纯说明性的那几行没有 insert，点了不动
      if (!suggestion.insert) return;
      const bounds = this.getCurrentWordBounds();
      this.syncFromDom();
      this.replaceRange(bounds.start, bounds.end, suggestion.insert);
      const caret = bounds.start + suggestion.insert.length;
      this.renderEditor(caret);
      // 填完符号立刻接上对应的候选（# 标签、/ 条件、+ 有无、~ 过滤器）
      this.afterEdit();
      return;
    }
    if (suggestion.type === "bundle") {
      const bounds = this.getWordRangeAtCaret();
      this.syncFromDom();
      this.commitDrafts();
      const display = `~${bundleDisplayName(suggestion, duplicateBundleNames(this.bundleOptions()))}`;
      // 胶囊关着时整条查询只有一段文本：按字符区间换掉触发词就够了，
      // 按片段下标切（胶囊那套）会把它前后的条件一起丢掉
      if (!this.chipsEnabled) {
        const inserted = `${display} `;
        this.replaceRange(bounds.start, bounds.end, inserted);
        const caret = bounds.start + inserted.length;
        this.renderEditor(caret);
        // 这枚过滤器已经上屏，先前写的那几枚当场让位
        this.collapseBundleWords();
        this.close();
        return;
      }
      // 整个触发词所在的片段一起换掉：`~`、打了一半的名字、全角波浪号
      // 都在同一个片段里，按字符区间切很容易留下一截 `~`
      const index = this.segmentIndexAt(bounds.start);
      const before = this.segments
        .slice(0, index)
        .filter((segment) => !segment.bundleId);
      const after = this.segments
        .slice(index + 1)
        .filter((segment) => !segment.bundleId);
      const picked = this.bundleChip(suggestion);
      this.segments = mergeSegments([...before, picked, ...after]);
      const caret =
        before.reduce((total, segment) => total + segment.value.length, 0) +
        picked.value.length;
      // 只登记在搜索框里，不跳转：回车才带着已有条件一起提交
      this.renderEditor(caret);
      // 这枚过滤器已经上屏，先前写的那几枚当场让位
      this.collapseBundleWords();
      this.close();
      return;
    }
    if (suggestion.type === "presence") {
      recordRecent("presence", `${suggestion.sign}${suggestion.name}`);
      const bounds = this.getCurrentWordBounds();
      this.syncFromDom();
      this.commitDrafts();
      // 定型成胶囊：条件已完整，不需要再补值
      const inserted = `${suggestion.sign}${suggestion.name} `;
      this.replaceRange(bounds.start, bounds.end, inserted);
      const caret = bounds.start + inserted.length;
      this.commitRange(0, caret);
      this.renderEditor(caret);
      this.close();
      return;
    }
    if (suggestion.type === "tag") {
      const bounds = this.getCurrentWordBounds();
      this.syncFromDom();
      this.commitDrafts();
      const inserted = `#${suggestion.tagName} `;
      this.replaceRange(bounds.start, bounds.end, inserted);
      const caret = bounds.start + inserted.length;
      this.commitRange(0, caret);
      this.renderEditor(caret);
      this.close();
    }
  }

  updateSelection(dir) {
    const length = this.suggestions.total.length;
    if (length === 0) return;

    if (this.selectedIndex === undefined) {
      this.selectedIndex = dir > 0 ? 0 : Math.max(length - 1, 0);
      return;
    }

    let newIndex = this.selectedIndex + dir;
    if (newIndex < 0) newIndex = Math.max(length - 1, 0);
    if (newIndex >= length) newIndex = 0;
    this.selectedIndex = newIndex;
  }

  valueGroupTitle() {
    const fieldName = this.suggestions.values[0]?.field;
    if (!fieldName) return "";
    const field = searchSyntax().fields.find((item) => item.name === fieldName);
    return field ? field.label : "";
  }

  renderSyntaxNote(suggestion) {
    return html`<li class="menu-item search-syntax-note">
      ${renderInlineCode(suggestion.label)}
    </li>`;
  }

  renderSuggestion(suggestion) {
    return html`<li
      class="menu-item ${suggestion.index !== undefined &&
      this.selectedIndex === suggestion.index
        ? "selected"
        : ""}"
    >
      <a
        class="search-suggestion is-${suggestion.type}${suggestion.description
          ? " has-hint"
          : ""}"
        href="#"
        style="padding-left: calc(var(--unit-4) + ${(suggestion.depth || 0) *
        14}px)"
        @pointerdown=${(event) => {
          event.preventDefault();
          // 菜单马上收起，补发的 click 会按坐标落到下面的行上
          swallowNextClickIn(event.currentTarget.getBoundingClientRect());
          this.completeSuggestion(suggestion);
        }}
        @click=${(event) => event.preventDefault()}
      >
        <span class="search-suggestion-label">${suggestion.label}</span>
        ${suggestion.description
          ? html`<span class="search-suggestion-hint"
              >${suggestion.description}</span
            >`
          : ""}
      </a>
    </li>`;
  }

  renderSuggestions(suggestions, title) {
    if (suggestions.length === 0) return "";

    return html`
      ${title ? html`<li class="menu-item group-item">${title}</li>` : ""}
      ${suggestions.map((suggestion) =>
        suggestion.type === "hint-note"
          ? this.renderSyntaxNote(suggestion)
          : this.renderSuggestion(suggestion),
      )}
    `;
  }

  render() {
    return html`
      <div class="form-autocomplete">
        <div
          class="form-autocomplete-input form-input ${this.isFocus
            ? "is-focused"
            : ""}"
        >
          <div
            class="search-token-editor"
            contenteditable="true"
            role="textbox"
            aria-label="${this.inputPlaceholder}"
            data-placeholder="${this.inputPlaceholder}"
            data-empty="true"
            spellcheck="false"
            @beforeinput=${this.handleBeforeInput}
            @input=${this.handleInput}
            @paste=${this.handlePaste}
            @compositionstart=${this.handleCompositionStart}
            @compositionend=${this.handleCompositionEnd}
            @keydown=${this.handleKeyDown}
            @focus=${this.handleFocus}
            @blur=${this.handleBlur}
            @click=${this.handleClick}
            @mousedown=${this.handleMouseDown}
          ></div>
        </div>
        <input type="hidden" name="${this.inputName}" value="" />
        ${this.suggestScope === "form"
          ? ""
          : html`<input
              type="hidden"
              name="bundle"
              .value=${this.bundleValue}
              ?disabled=${!this.bundleValue}
            />`}
        <ul class="menu ${this.isOpen ? "open" : ""}">
          ${this.renderSuggestions(this.suggestions.hints, gettext("Syntax"))}
          ${this.renderSuggestions(this.suggestions.bundles, gettext("Filters"))}
          ${this.renderSuggestions(
            this.suggestions.fields,
            gettext("Conditions"),
          )}
          ${this.renderSuggestions(
            this.suggestions.values,
            this.valueGroupTitle(),
          )}
          ${this.renderSuggestions(this.suggestions.tags, gettext("Tags"))}
          ${this.renderSuggestions(
            this.suggestions.recentSearches,
            gettext("Recent searches"),
          )}
          ${this.renderSuggestions(
            this.suggestions.bookmarks,
            gettext("Bookmarks"),
          )}
        </ul>
      </div>
    `;
  }
}

customElements.define("ld-search-autocomplete", SearchAutocomplete);
