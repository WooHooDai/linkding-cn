import { html } from "lit";
import { api } from "../api.js";
import { TurboLitElement } from "../utils/element.js";
import { PositionController } from "../utils/position-controller.js";
import { SearchHistory } from "../utils/search-history.js";
import { swallowNextClickIn } from "../utils/swallow-click.js";
import { cache } from "../utils/tag-cache.js";
import { scoreTag } from "../utils/tag-match.js";
import { clampText, debounce } from "../utils/input.js";
import { gettext, interpolate } from "../utils/i18n.js";
import {
  openPhraseAt,
  phraseBoundsAt,
  quotePhrase,
  splitTokenText,
  tokenizeQuery,
} from "../utils/search-query.js";

const CHIP_CLASS = "search-chip";
const DRAFT_CLASS = "search-chip-draft";
const GAP_CLASS = "search-chip-gap";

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
 *   粘贴                 清成纯文本后插入；整段普通词自动补引号成一个短语
 *   空格 / 回车 / 失焦   确认（commit）：文本 → chip + gap
 *   点击 chip            先确认旧 draft，再把该 chip 化开为唯一 draft
 *   点击 ×               删除 chip 及一侧分隔空格
 *   删除键命中 chip/gap  化开相关 chip（不删字符）；命中 text 则交给浏览器
 *   连接处删除键 吃掉分隔空格，吞并前一个 chip，连成一个 draft
 *   Home / End          按绝对下标自己移动光标（浏览器默认会卡住）
 *   IME 组合期间        组件完全冻结（回车属于输入法，不是提交）
 *
 * 不变量：最多一个 draft；draft 不与相邻 text/gap 合并；gap 里不能放 caret；
 * 引号短语闭合之前，其中的空格不定型；任何会重建 DOM 的操作之前都要先 syncFromDom()。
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

// 搜索框里同时存在已定型的 chip 和还在编辑的文本，只有后者才参与联想补全
function wordBoundsInText(text, caret) {
  let start = caret;
  while (start > 0 && !/\s/.test(text[start - 1])) start -= 1;
  return { start, end: caret };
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
    this.isFocus = false;
    this.isOpen = false;
    this.suggestions = {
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
    this.hiddenInput = this.querySelector("input[name='q']");
    this.menu = this.querySelector(".menu");
    this.searchHistory.pushCurrent();

    // 地址栏里带来的查询一进来就是已确认的条件，直接全部定型
    this.setQuery(this.inputValue || "", { commit: true, caret: null });

    // 尾随空格只是分隔符，别跟着 q 一起进地址栏
    this.closest("form")?.addEventListener("submit", () => {
      this.hiddenInput.value = this.text.trim();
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
    this.close();
  }

  // --- 查询与片段 ---

  // 开关关闭时不切词：整条查询恒为一个普通文本段，空格照常可见，
  // 于是所有 chip/gap/draft 交互自然都不会被触发，候选补全与提交则不受影响
  toSegments(text) {
    if (!this.chipsEnabled) {
      return mergeSegments([{ type: "text", value: text }]);
    }
    return textToSegments(text);
  }

  queryLength() {
    return this.segments.reduce((total, segment) => total + segment.value.length, 0);
  }

  syncQuery() {
    this.text = this.segments.map((segment) => segment.value).join("");
    if (this.hiddenInput) this.hiddenInput.value = this.text;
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
        segments.push({
          type: "chip",
          value: node.dataset.value || "",
          tokenType: node.dataset.tokenType,
        });
      } else if (node.matches?.(`.${GAP_CLASS}`)) {
        segments.push({
          type: "gap",
          value: node.dataset.gap || node.textContent || "",
        });
      } else if (node.matches?.(`.${DRAFT_CLASS}`)) {
        segments.push({ type: "text", value: node.textContent || "", draft: true });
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

  createChipNode(segment) {
    const { key, value } = splitTokenText({
      type: segment.tokenType,
      text: segment.value,
    });
    const chip = document.createElement("span");
    chip.className = `${CHIP_CLASS} is-${segment.tokenType || "term"}`;
    chip.dataset.value = segment.value;
    chip.dataset.tokenType = segment.tokenType || "term";
    chip.setAttribute("contenteditable", "false");
    chip.title = gettext("Click to edit this filter");

    const label = document.createElement("span");
    label.className = "search-chip-label";
    if (key) {
      const keyNode = document.createElement("span");
      keyNode.className = "search-chip-key";
      keyNode.textContent = key;
      label.appendChild(keyNode);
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

  renderEditor(start, end) {
    const nodes = [];
    for (const segment of this.segments) {
      if (!segment.value) continue;
      if (segment.type === "chip") {
        nodes.push(this.createChipNode(segment));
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
        nodes.push(draft);
      } else {
        nodes.push(document.createTextNode(segment.value));
      }
    }
    // 编辑器内容由这里命令式维护：Lit 模板里它没有子节点绑定，重渲染不会动它
    this.editor.replaceChildren(...nodes);
    this.syncQuery();
    if (start !== null && start !== undefined) {
      this.setCaret(start, end ?? start);
    }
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
          return { type: "text", value: segment.value, draft: true };
        }
        return { ...segment };
      }),
    );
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

  afterEdit() {
    this.syncQuery();
    this.suggestionsDismissed = false;
    this.debouncedLoadSuggestions();
  }

  // --- 输入 ---

  handleCompositionStart() {
    this.isComposing = true;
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

  handleInput(event) {
    // 组合期间组件完全冻结：连读 DOM 都会让拼音混进片段，重建更会掐断输入法
    if (event.isComposing || this.isComposing) return;

    const { start } = this.syncFromDom();
    const caret = Math.min(start ?? this.queryLength(), this.queryLength());
    const inserted = event.data;
    const pasted = ["insertFromPaste", "insertFromDrop"].includes(event.inputType);
    const shouldCommit =
      (typeof inserted === "string" && /\s/.test(inserted)) || pasted;

    // 普通打字不重建 DOM，光标交给浏览器；只有定型才需要换渲染形态。
    // 粘贴则总要重建一次，把带进来的 HTML 标签清成纯文本节点。
    const draftsCommitted = shouldCommit ? this.commitDrafts() : false;
    const committed = shouldCommit ? this.commitBefore(caret) : false;
    if (committed || draftsCommitted || pasted) {
      this.renderEditor(caret);
    } else {
      this.syncQuery();
    }
    this.afterEdit();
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

  async loadSuggestions() {
    let suggestionIndex = 0;
    const nextIndex = () => suggestionIndex++;

    const tags = await cache.getTags();
    let tagSuggestions = [];
    const currentWord = this.getCurrentWord();
    if (currentWord && currentWord.length > 1 && currentWord[0] === "#") {
      const searchTag = currentWord.substring(1);
      const search = searchTag.toLowerCase();
      tagSuggestions = (tags || [])
        .map((tag) => ({ tag, score: scoreTag(tag, search) }))
        .filter((entry) => entry.score >= 0)
        // 稳定排序：同一分值层内保持 tag-cache 的频次降序
        .sort((a, b) => a.score - b.score)
        .slice(0, 5)
        .map((entry) => ({
          type: "tag",
          index: nextIndex(),
          label: `#${entry.tag.name}`,
          tagName: entry.tag.name,
        }));
    }

    const query = this.text.trim();
    const recentSearches = this.searchHistory
      .getRecentSearches(query, 5)
      .map((value) => ({
        type: "search",
        index: nextIndex(),
        label: value,
        value,
      }));

    let bookmarks = [];
    if (query && query.length >= 3) {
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

    this.updateSuggestions(recentSearches, bookmarks, tagSuggestions);

    if (this.suggestionsDismissed) return;
    if (this.hasSuggestions()) this.open();
    else this.close();
  }

  updateSuggestions(recentSearches, bookmarks, tagSuggestions) {
    this.suggestions = {
      recentSearches: recentSearches || [],
      bookmarks: bookmarks || [],
      tags: tagSuggestions || [],
      total: [...(tagSuggestions || []), ...(recentSearches || []), ...(bookmarks || [])],
    };
  }

  completeSuggestion(suggestion) {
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

  renderSuggestions(suggestions, title) {
    if (suggestions.length === 0) return "";

    return html`
      <li class="menu-item group-item">${title}</li>
      ${suggestions.map(
        (suggestion) => html`
          <li
            class="menu-item ${this.selectedIndex === suggestion.index
              ? "selected"
              : ""}"
          >
            <a
              href="#"
              @pointerdown=${(event) => {
                event.preventDefault();
                // 菜单马上收起，补发的 click 会按坐标落到下面的行上
                swallowNextClickIn(event.currentTarget.getBoundingClientRect());
                this.completeSuggestion(suggestion);
              }}
              @click=${(event) => event.preventDefault()}
            >
              ${suggestion.label}
            </a>
          </li>
        `,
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
        <ul class="menu ${this.isOpen ? "open" : ""}">
          ${this.renderSuggestions(this.suggestions.tags, "Tags")}
          ${this.renderSuggestions(
            this.suggestions.recentSearches,
            "Recent Searches",
          )}
          ${this.renderSuggestions(this.suggestions.bookmarks, "Bookmarks")}
        </ul>
      </div>
    `;
  }
}

customElements.define("ld-search-autocomplete", SearchAutocomplete);
