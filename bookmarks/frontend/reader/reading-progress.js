/**
 * Reading progress — save/restore scroll position across sessions.
 *
 * 三层职责：
 *  - reading-progress-core.js：纯逻辑（滚动指标、位置比较、版本判定、是否提示）
 *  - reading-progress.js（本文件）：DOM 锚点、localStorage、服务端同步、提示条
 *
 * 同步模型：
 *  1. 滚动时只写 localStorage（节流 1s）——崩溃恢复不依赖网络。
 *  2. 服务端写只发生在三个时刻：停止滚动 2s（且距上次写 ≥20s）、页面隐藏（beacon）、
 *     回到前台时发现服务端不是"我最后发出的位置"。
 *  3. 服务端读只在 init 和 visibility→visible 时各一次，没有轮询。
 *  4. 提示 = 版本前进 + 不是我写的 + 落点差 ≥ 1/4 屏；提示不阻塞保存。
 *
 * 状态机：
 *   "loading" — 初始化中，不写服务端、不提示
 *   "resume"  — 恢复提示中，不写服务端、滚动超阈值自动转 active
 *   "active"  — 正常保存与提示
 * 远端提示不再是状态，只是一个可关闭的提示条。
 */
import { TextPositionAnchor, TextQuoteAnchor } from "./anchoring/index.js";
import {
  fetchReadingProgress,
  patchReadingProgress,
  sendReadingProgressBeacon,
} from "./reader-api.js";
import { gettext, interpolate } from "../utils/i18n.js";
import {
  AT_END_PROGRESS,
  MIN_RESUME_SCROLL_TOP,
  formatProgressPercent,
  getScrollMetrics,
  isAtReadingEnd,
  isNewerVersion,
  isSamePosition,
  shouldPromptRemoteProgress,
} from "./reading-progress-core.js";

export { getScrollMetrics } from "./reading-progress-core.js";

// 无内容元素 + 媒体元素：对其使用 element_selector（tag+index+offset）定位。
const VOID_OR_MEDIA_TAGS = new Set([
  "IMG", "VIDEO", "AUDIO", "CANVAS", "SVG", "MATH",
  "IFRAME", "EMBED", "OBJECT", "HR",
]);

/**
 * 管理单个书签的阅读进度保存与恢复。
 *
 * 恢复策略（按优先级）：
 * 1. 已读完 → 直接滚到底部
 * 2. 同布局 → scroll_top 像素级精确恢复
 * 3. 跨布局 + 有文字锚点 → TextQuoteSelector 精确定位
 * 4. 跨布局 + 有元素锚点（IMG 等）→ tag+index 找到元素，offset 在内部精确定位
 * 5. 跨布局 + 无锚点 → progress 比值近似恢复
 */
export class ReadingProgressController {
  static IDLE_SAVE_MS = 2000;
  static LOCAL_SAVE_MS = 1000;
  static SERVER_SAVE_MIN_MS = 20000;
  static SCROLL_CANCEL_PX = 600;
  static HINT_AUTO_HIDE_MS = 8000;

  constructor(contentEl, readingRoot, bookmarkId, assetId, apiBase) {
    this.contentEl = contentEl;
    this.readingRoot = readingRoot;
    this.bookmarkId = bookmarkId;
    this.assetId = assetId;
    this.apiBase = apiBase;

    // 当前位置载荷（caputre 得到，落盘和同步都用它）
    this.lastPayload = null;
    // 服务端已确认的位置；用来判断"这次滚动有没有真的产生新位置"
    this._confirmed = null;
    // 本机最后一次发出去的位置（PATCH 或 beacon）；用来识别"服务端这条是我自己写的"
    this._lastSent = null;
    this._dirty = false;
    // 服务端版本（date_modified）。只和服务端时钟比较，不受客户端时间影响
    this._baseDateModified = null;
    // 远端提示
    this._remoteProgress = null;
    this._dismissedVersion = null;
    this._hintEl = null;
    this._hintTimer = null;

    this.toast = null;
    this.suppressScrollUntil = 0;
    this.initialScrollTop = contentEl.scrollTop;

    this._localSaveTimer = null;
    this._localSavedAt = 0;
    this.idleSaveTimer = null;
    this._lastServerSaveAt = 0;
    this.scrollTicking = false;
    this._syncInFlight = false;
    this._exiting = false;
    this._lastViewport = null;

    this.state = "loading";

    this._bindEvents();
    this._init();
  }

  // ---- Capture ----

  capture() {
    if (document.visibilityState !== "visible") return;
    const metrics = getScrollMetrics(this.contentEl);
    const payload = { article_asset: this.assetId, ...metrics };
    if (!isAtReadingEnd(this.contentEl)) {
      // 先清空所有锚点字段，防止滚动到新类型元素时残留旧数据
      payload.text_position_start = null;
      payload.text_quote_exact = "";
      payload.text_quote_prefix = "";
      payload.text_quote_suffix = "";
      payload.element_selector = null;
      const anchor = this._buildAnchor();
      Object.assign(payload, anchor);
    }
    this.lastPayload = payload;
    this._dirty = !isSamePosition(payload, this._confirmed);
    this._scheduleLocalSave();
  }

  /*
   * 采集视口顶部的定位锚点：
   * - 文字：caretRangeFromPoint 精确定位字符偏移 → TextQuoteSelector
   * - void/media 元素（IMG、VIDEO 等）：tag + index + offset 定位
   */
  _buildAnchor() {
    try {
      const root = this.readingRoot;
      const containerRect = this.contentEl.getBoundingClientRect();
      const top = containerRect.top;
      // 优先用 caretRangeFromPoint 精确定位文字：浏览器直接告诉我们
      // "屏幕坐标 (x, y) 处是哪个文本节点的第几个字符"，比 getClientRects 估算精确。
      if (document.caretRangeFromPoint) {
        const caret = document.caretRangeFromPoint(
          containerRect.left + containerRect.width / 2,
          top + 2, // +2px 避免取到行顶的边界歧义
        );
        if (
          caret &&
          caret.startContainer.nodeType === Node.TEXT_NODE &&
          root.contains(caret.startContainer)
        ) {
          // 计算 caret 在 root 全文中的字符偏移
          const preCaret = document.createRange();
          preCaret.setStart(root, 0);
          preCaret.setEnd(caret.startContainer, caret.startOffset);
          const charOffset = preCaret.toString().length;
          return this._buildQuotePayload(root, charOffset);
        }
      }
      // 视口顶部不是文字（图片、视频等）→ 遍历 DOM 找第一个有高度的 void/media 元素
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_ALL);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (
          node.nodeType === Node.ELEMENT_NODE &&
          VOID_OR_MEDIA_TAGS.has(node.nodeName)
        ) {
          const rect = node.getBoundingClientRect();
          if (rect.height > 0 && rect.bottom > top) {
            const tag = node.nodeName;
            const sameTags = root.querySelectorAll(tag);
            const index = Array.prototype.indexOf.call(sameTags, node);
            if (index < 0) continue;
            const elOffset = Math.max(0, Math.min(1,
              (top - rect.top) / rect.height,
            ));
            return { element_selector: { tag, index, offset: elOffset } };
          }
        }
      }
      return null;
    } catch (err) {
      console.warn("Failed to build reading anchor:", err);
      return null;
    }
  }

  _buildQuotePayload(root, charOffset) {
    const end = Math.min(charOffset + 160, root.textContent.length);
    const snippet = root.textContent.slice(charOffset, end);
    if (!snippet.trim()) return null;
    try {
      const anchor = TextPositionAnchor.fromSelector(root, {
        start: charOffset,
        end,
      });
      const quote = TextQuoteAnchor.fromRange(
        root,
        anchor.toRange(),
      ).toSelector();
      return {
        text_position_start: charOffset,
        text_quote_exact: quote.exact,
        text_quote_prefix: quote.prefix || "",
        text_quote_suffix: quote.suffix || "",
      };
    } catch {
      return null;
    }
  }

  // ---- Restore ----

  restore(progress) {
    const target = this._resolveTargetScrollTop(progress);
    if (typeof target === "number") {
      this.contentEl.scrollTop = target;
      // 跳转后必须按新位置刷新 lastPayload：随后的保存 / beacon 都读它，
      // 不刷新就会把跳转前的旧位置带上新时间戳写回服务端，另一处又会提示回来。
      this.capture();
    }
  }

  /*
   * 计算某个进度快照会落到哪个 scrollTop —— 与 restore 完全同一套策略，但不写 DOM。
   * 用于在弹提示前判断"点前往到底会不会移动视口"。
   * 返回 null 表示快照无效；返回数值时可能超出可滚动范围（由 scrollTop 赋值时自行裁剪）。
   */
  _resolveTargetScrollTop(progress) {
    if (!progress) return null;
    const el = this.contentEl;
    const maxTop = Math.max(0, el.scrollHeight - el.clientHeight);

    if (isAtReadingEnd(el)) return maxTop;
    // 同布局 → scroll_top 像素级精确恢复
    // 布局不变时 scroll_top 是最精确的策略；TextQuoteSelector 的 getBoundingClientRect()
    // 会产生小数偏移，多次保存-恢复后会导致 scrollTop 漂移
    const sameW = Math.abs(el.clientWidth - (progress.client_width || 0)) <= 4;
    const sameH = Math.abs(el.clientHeight - (progress.client_height || 0)) <= 4;
    if (sameW && sameH && progress.scroll_top) {
      return Math.min(progress.scroll_top, maxTop);
    }
    // 跨布局 + 有文字锚点 → TextQuoteSelector 精确定位
    if (progress.text_quote_exact) {
      try {
        const selector = {
          type: "TextQuoteSelector",
          exact: progress.text_quote_exact,
        };
        if (progress.text_quote_prefix) selector.prefix = progress.text_quote_prefix;
        if (progress.text_quote_suffix) selector.suffix = progress.text_quote_suffix;
        const hint = typeof progress.text_position_start === "number"
          ? progress.text_position_start : undefined;
        const range = TextQuoteAnchor.fromSelector(
          this.readingRoot, selector,
        ).toRange({ hint });
        const rect = range.getClientRects()[0] || range.getBoundingClientRect();
        if (rect) {
          const containerRect = el.getBoundingClientRect();
          return Math.max(0, el.scrollTop + rect.top - containerRect.top);
        }
      } catch { /* 回退到其他策略 */ }
    }
    // 跨布局 + 有元素锚点（IMG、VIDEO 等）→ 按 tag+index 找到元素，用 offset 精确定位
    if (progress.element_selector) {
      const { tag, index, offset } = progress.element_selector;
      if (typeof index === "number") {
        const sameTags = this.readingRoot.querySelectorAll(tag);
        const target = sameTags[index];
        if (target) {
          const rect = target.getBoundingClientRect();
          const containerRect = el.getBoundingClientRect();
          // 元素顶部滚到视口顶部，再叠加 offset 在元素内部定位
          let top = Math.max(0, el.scrollTop + rect.top - containerRect.top);
          if (typeof offset === "number" && rect.height > 0) {
            top += Math.round(rect.height * offset);
          }
          return top;
        }
      }
    }
    // 跨布局 + 无锚点 → progress 比值近似恢复
    return Math.round(
      maxTop * Math.min(1, Math.max(0, progress.progress || 0)),
    );
  }

  // ---- localStorage（崩溃恢复用，服务端确认后即清理）----

  static _LS_KEY = "ld:reader:progress";
  static _LS_MAX_ENTRIES = 1000;
  static _LS_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;  // 7天

  // 滚动中节流写本地：崩溃恢复靠它，不靠网络
  _scheduleLocalSave() {
    if (this._localSaveTimer) return;
    const elapsed = Date.now() - this._localSavedAt;
    const wait = Math.max(0, ReadingProgressController.LOCAL_SAVE_MS - elapsed);
    this._localSaveTimer = window.setTimeout(() => {
      this._localSaveTimer = null;
      this._writeLocalStorage();
    }, wait);
  }

  _writeLocalStorage() {
    if (this._localSaveTimer) {
      window.clearTimeout(this._localSaveTimer);
      this._localSaveTimer = null;
    }
    if (!this.lastPayload) return;
    try {
      const map = this._readStorageMap();
      map[String(this.bookmarkId)] = {
        ...this.lastPayload,
        ...(this._baseDateModified ? { base_date_modified: this._baseDateModified } : {}),
        ts: Date.now(),
      };
      this._expireStorageMap(map);
      localStorage.setItem(ReadingProgressController._LS_KEY, JSON.stringify(map));
    } catch {
      /* quota exceeded, private mode, etc. */
    }
    this._localSavedAt = Date.now();
  }

  _readLocalStorage() {
    try {
      const map = this._readStorageMap();
      return map[String(this.bookmarkId)] || null;
    } catch {
      return null;
    }
  }

  _clearLocalStorage() {
    try {
      const map = this._readStorageMap();
      delete map[String(this.bookmarkId)];
      if (Object.keys(map).length === 0) {
        localStorage.removeItem(ReadingProgressController._LS_KEY);
      } else {
        localStorage.setItem(ReadingProgressController._LS_KEY, JSON.stringify(map));
      }
    } catch {
      // 静默忽略
    }
  }

  _readStorageMap() {
    try {
      const raw = localStorage.getItem(ReadingProgressController._LS_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch {
      return {};
    }
  }

  // 写入时：O(n) 只清理过期条目，不排序不限量
  _expireStorageMap(map) {
    const cutoff = Date.now() - ReadingProgressController._LS_MAX_AGE_MS;
    for (const [k, v] of Object.entries(map)) {
      if ((v.ts || 0) < cutoff) delete map[k];
    }
  }

  // 页面加载时：完整清理（过期 + 排序 + 截断到上限）
  _trimStorageMap() {
    try {
      const raw = localStorage.getItem(ReadingProgressController._LS_KEY);
      if (!raw) return;
      const map = JSON.parse(raw);
      const now = Date.now();
      const entries = Object.entries(map)
        .filter(([, v]) => now - (v.ts || 0) < ReadingProgressController._LS_MAX_AGE_MS)
        .sort((a, b) => (b[1].ts || 0) - (a[1].ts || 0));
      const trimmed = {};
      for (const [k, v] of entries.slice(0, ReadingProgressController._LS_MAX_ENTRIES)) {
        trimmed[k] = v;
      }
      localStorage.setItem(ReadingProgressController._LS_KEY, JSON.stringify(trimmed));
    } catch {
      // 静默忽略
    }
  }

  // ---- 服务端保存 ----

  // 停止滚动 2s 后写服务端，且距上次写至少 SERVER_SAVE_MIN_MS
  _scheduleServerSave() {
    if (this.state !== "active") return;
    if (this.idleSaveTimer) window.clearTimeout(this.idleSaveTimer);
    const throttle = this._lastServerSaveAt
      ? Math.max(0, this._lastServerSaveAt + ReadingProgressController.SERVER_SAVE_MIN_MS - Date.now())
      : 0;
    const delay = Math.max(ReadingProgressController.IDLE_SAVE_MS, throttle);
    this.idleSaveTimer = window.setTimeout(() => {
      this.idleSaveTimer = null;
      void this._saveServer();
    }, delay);
  }

  /**
   * PATCH 当前进度。调用方：停止滚动、恢复/前往后。
   * 位置没变（与服务端已确认的位置一致）就不发请求。
   * 成功：记下确认位置与新版本，清 localStorage。
   * 409：拉最新数据 → 是自己写的就静默采纳版本；是别人写的且有明显位移才提示。
   */
  async _saveServer() {
    if (this.state !== "active" || !this.lastPayload) return;
    // 隐藏时不发网络：退出路径由 beacon 负责，避免同一位置被写两次
    if (document.visibilityState !== "visible") return;
    if (this._syncInFlight) return;
    if (isSamePosition(this.lastPayload, this._confirmed)) {
      this._dirty = false;
      return;
    }
    const payload = { ...this.lastPayload };
    this._syncInFlight = true;
    this._lastSent = payload;
    try {
      const saved = await this._withTimeout(
        patchReadingProgress(
          this.apiBase,
          this.bookmarkId,
          this._withBase(payload),
        ),
      );
      this._confirmed = payload;
      this._baseDateModified = saved.date_modified || null;
      this._dirty = !isSamePosition(this.lastPayload, this._confirmed);
      this._lastServerSaveAt = Date.now();
      this._clearLocalStorage();
    } catch (err) {
      if (err?.status === 409) {
        await this._handleConflict();
        return;
      }
      console.warn("Failed to sync reading progress:", err);
    } finally {
      this._syncInFlight = false;
    }
  }

  async _handleConflict() {
    const latest = await this._fetchServerProgress();
    if (!latest) return;
    const prevBase = this._baseDateModified;
    // 服务端这条就是本机发的（PATCH 超时但已落库 / beacon 先到）→ 静默采纳版本
    const own = this._lastSent && isSamePosition(latest, this._lastSent);
    this._baseDateModified = latest.date_modified || null;

    if (own) {
      this._confirmed = this._lastSent;
      this._dirty = !isSamePosition(this.lastPayload, this._confirmed);
      return;
    }
    if (isSamePosition(this.lastPayload, latest)) {
      // 位置一样、只是版本不同（别人也停在同一处）→ 采纳版本，不重发
      this._confirmed = latest;
      this._dirty = false;
      return;
    }
    // 别人在我之后写过：换 base，让后续保存能通过；值不值得提示交给提示条
    this._maybePrompt(latest, isNewerVersion(latest.date_modified, prevBase));
    // 保持 _dirty，节流后再试一次（20s 下限，不会打成请求风暴）
    this._dirty = true;
    this._scheduleServerSave();
  }

  _withBase(payload) {
    const next = { ...payload };
    if (this._baseDateModified) next.base_date_modified = this._baseDateModified;
    return next;
  }

  /**
   * 页面退出时发送 beacon（visibilitychange hidden + pagehide）。
   * 先落 localStorage（beacon 可能丢），再发网络。用 _exiting 守卫确保只发一次。
   * 位置与服务端已确认的一致时不发，避免每切一次标签页就制造一个新版本。
   */
  _beaconOnExit() {
    if (this._exiting) return;
    this._exiting = true;
    this._writeLocalStorage();
    if (this.state !== "active" || !this.lastPayload) return;
    if (isSamePosition(this.lastPayload, this._confirmed)) return;
    if (this._lastSent && isSamePosition(this.lastPayload, this._lastSent)) return;
    this._lastSent = { ...this.lastPayload };
    sendReadingProgressBeacon(
      this.apiBase,
      this.bookmarkId,
      this._withBase(this.lastPayload),
    );
  }

  // ---- 服务端读取 ----

  async _fetchServerProgress() {
    try {
      return await this._withTimeout(
        fetchReadingProgress(this.apiBase, this.bookmarkId),
        3000,
      );
    } catch (err) {
      console.warn("Failed to load reading progress:", err);
      return null;
    }
  }

  /**
   * visibilitychange visible 时调用：拉一次服务端最新进度，判断是"我写的"还是"别人写的"。
   * 版本条件在覆盖 base 之前算，否则拿不到"是否前进"。
   */
  async _syncFromServer() {
    this._exiting = false;
    const data = await this._fetchServerProgress();
    if (!data) return;

    const prevBase = this._baseDateModified;
    const isOwn = this._lastSent ? isSamePosition(data, this._lastSent) : false;
    if (data.date_modified) this._baseDateModified = data.date_modified;

    if (isOwn) {
      // 自己刚才的写（beacon 无回执）→ 静默采纳，不判断、不提示
      this._confirmed = data;
      this._dirty = !isSamePosition(this.lastPayload, this._confirmed);
    } else if (this.state === "active") {
      this._maybePrompt(data, isNewerVersion(data.date_modified, prevBase));
    }

    if (this._dirty) void this._saveServer();
  }

  _waitForDom() {
    return new Promise((resolve) => {
      requestAnimationFrame(() => {
        requestAnimationFrame(resolve);
      });
    });
  }

  // ---- 远端提示条 ----

  /** "前往"实际会把视口移动多少像素。解析失败时退回 scroll_top 差值。 */
  _remoteJumpDistance(serverData) {
    let target = null;
    try {
      target = this._resolveTargetScrollTop(serverData);
    } catch {
      target = null;
    }
    if (typeof target !== "number" || Number.isNaN(target)) {
      target = serverData?.scroll_top || 0;
    }
    return Math.abs(target - this.contentEl.scrollTop);
  }

  _maybePrompt(serverData, isNewer) {
    if (this.state !== "active") return;
    const prompt = shouldPromptRemoteProgress({
      server: serverData,
      lastSent: this._lastSent,
      isNewer,
      jumpDistance: this._remoteJumpDistance(serverData),
      viewportHeight: this.contentEl.clientHeight,
      dismissedVersion: this._dismissedVersion,
    });
    if (prompt) this._showHint(serverData);
  }

  /**
   * 被动提示条：只报告"另一处停在哪"，点击前往才跳转。
   * 不阻塞保存、不需要三选一、不轮询；同一版本只提示一次，8s 后自动收起。
   */
  _showHint(progress) {
    this._removeHint();
    this._remoteProgress = progress;
    // 记下版本：同一版本不再重复提示，用户点 × 只是提前收起
    this._dismissedVersion = progress?.date_modified || null;
    const pct = formatProgressPercent(progress?.progress || 0);

    const hint = document.createElement("div");
    hint.className = "reader-resume-toast reader-resume-toast--hint";
    hint.setAttribute("role", "status");
    hint.innerHTML = `
      <span class="reader-resume-toast-text"></span>
      <span class="reader-resume-toast-buttons">
        <button type="button" class="btn btn-sm btn-link reader-resume-cancel reader-resume-dismiss"></button>
        <button type="button" class="btn btn-sm reader-resume-continue"></button>
      </span>
    `;
    hint.querySelector(".reader-resume-toast-text").textContent = interpolate(
      gettext("Detected latest progress %(progress)s%"),
      { progress: pct },
    );
    const goBtn = hint.querySelector(".reader-resume-continue");
    goBtn.textContent = gettext("Go to");
    goBtn.addEventListener("click", () => this._goToRemoteProgress());

    const dismissBtn = hint.querySelector(".reader-resume-dismiss");
    dismissBtn.textContent = "×";
    dismissBtn.setAttribute("aria-label", gettext("Close"));
    dismissBtn.addEventListener("click", () => this._dismissHint());

    this._hintEl = hint;
    document.body.appendChild(hint);
    this._hintTimer = window.setTimeout(() => {
      this._hintTimer = null;
      this._removeHint();
    }, ReadingProgressController.HINT_AUTO_HIDE_MS);
  }

  _goToRemoteProgress() {
    const target = this._remoteProgress;
    this._removeHint();
    if (!target || this.state !== "active") return;
    // 服务端已经停在这个位置，本机跳过去只为看，不需要再写一次
    this._baseDateModified = target.date_modified || this._baseDateModified;
    this._confirmed = target;
    this.restore(target);
    this._enterSaving({ suppressScroll: true });
  }

  _dismissHint() {
    this._dismissedVersion = this._remoteProgress?.date_modified || null;
    this._removeHint();
  }

  _removeHint() {
    if (this._hintTimer) {
      window.clearTimeout(this._hintTimer);
      this._hintTimer = null;
    }
    if (this._hintEl) {
      this._hintEl.remove();
      this._hintEl = null;
    }
  }

  // ---- 恢复提示（打开页面时）----

  _hasMovedPastThreshold() {
    const delta = Math.abs(this.contentEl.scrollTop - this.initialScrollTop);
    return delta >= ReadingProgressController.SCROLL_CANCEL_PX;
  }

  /**
   * 恢复 toast：初始化时有可恢复进度（scroll_top ≥ 600px）时显示。
   * 文案："继续阅读（X%）"，按钮：Continue / Cancel。
   * 滚动超过 SCROLL_CANCEL_PX 自动消失并进入 active 状态。
   * 累积滚动 200px 后半透明，悬浮/点击恢复不透明。
   */
  _showResumeToast(progress) {
    this._removeToast();

    const pct = formatProgressPercent(progress?.progress || 0);
    const text = interpolate(
      gettext("Continue reading (%(progress)s%)"),
      { progress: pct },
    );

    const toast = document.createElement("div");
    toast.className = "reader-resume-toast reader-resume-toast--resume";
    toast.setAttribute("role", "status");
    toast.innerHTML = `
      <span class="reader-resume-toast-text"></span>
      <span class="reader-resume-toast-buttons">
        <button type="button" class="btn btn-sm btn-link reader-resume-cancel"></button>
        <button type="button" class="btn btn-sm reader-resume-continue"></button>
      </span>
    `;
    toast.querySelector(".reader-resume-toast-text").textContent = text;
    toast.querySelector(".reader-resume-continue").textContent =
      gettext("Continue");
    toast.querySelector(".reader-resume-cancel").textContent =
      gettext("Cancel");

    toast.querySelector(".reader-resume-continue").addEventListener("click", () => {
      if (progress) this.restore(progress);
      this._enterSaving({ suppressScroll: true });
      void this._saveServer();
    });

    toast.querySelector(".reader-resume-cancel").addEventListener("click", () => {
      this._dismissResumeToast();
    });

    // 悬浮/点击 toast 恢复透明度
    toast.addEventListener("mouseenter", () => toast.classList.remove("dimmed"));
    toast.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      toast.classList.remove("dimmed");
    });

    this.toast = toast;
    this.state = "resume";
    this.initialScrollTop = this.contentEl.scrollTop;
    this._toastScrollTop = this.contentEl.scrollTop;
    document.body.appendChild(toast);
  }

  _dismissResumeToast() {
    this._removeToast();
    this.state = "active";
    this.initialScrollTop = this.contentEl.scrollTop;
  }

  _removeToast() {
    if (this.toast) {
      this.toast.remove();
      this.toast = null;
    }
  }

  // ---- Init & events ----

  /**
   * 初始化：并行获取服务端进度 + 等待 DOM，完成后做状态决策。
   * 调用时机：构造函数、bfcache 恢复（pageshow persisted）。
   */
  async _init() {
    this._trimStorageMap();
    const [serverData] = await Promise.all([
      this._fetchServerProgress(),
      this._waitForDom(),
    ]);

    // 服务端版本 + 已确认位置，用于后续冲突检测与"是不是我写的"判断
    if (serverData?.date_modified) {
      this._baseDateModified = serverData.date_modified;
    }
    if (serverData?.id) {
      this._confirmed = serverData;
    }

    // 服务端无数据 / 进度为 0 → 尝试 localStorage 兜底（仅影响 toast 决策）
    let progressData = serverData;
    if (!progressData || progressData.progress === 0) {
      const cached = this._readLocalStorage();
      if (cached && cached.progress > 0) {
        progressData = { ...progressData, ...cached };
        if (cached.base_date_modified && !this._baseDateModified) {
          this._baseDateModified = cached.base_date_modified;
        }
      }
    }

    // 状态决策：用绝对滚动距离而非百分比（长文章 2% 可能是数千字）
    const scrollPos = progressData?.scroll_top || 0;
    const atEnd = (progressData?.progress || 0) >= AT_END_PROGRESS;
    if (this._hasMovedPastThreshold()) {
      // 用户在服务端响应前已大幅滚动 → 跳过 toast，直接保存
      this._enterSaving();
    } else if (scrollPos >= MIN_RESUME_SCROLL_TOP && !atEnd) {
      // 有可恢复进度 → 弹 toast
      this._showResumeToast(progressData);
    } else {
      // 无进度 / 已读完 → 直接保存
      this._enterSaving();
    }
  }

  /**
   * 进入 active 状态（正常保存模式）。
   * 移除恢复 toast，重置 initialScrollTop。suppressScroll 用于吞掉程序化跳转的滚动事件。
   */
  _enterSaving({ suppressScroll = false } = {}) {
    this._removeToast();
    this.state = "active";
    this.initialScrollTop = this.contentEl.scrollTop;
    if (suppressScroll) this.suppressScrollUntil = Date.now() + 800;
  }

  _bindEvents() {
    this.contentEl.addEventListener("scroll", () => {
      if (Date.now() < this.suppressScrollUntil || this.scrollTicking) return;
      this.scrollTicking = true;
      requestAnimationFrame(() => {
        this.scrollTicking = false;
        this.capture();

        // 恢复 toast：滚动超过阈值自动消失，开始保存
        if (this.state === "resume" && this._hasMovedPastThreshold()) {
          this._enterSaving();
        }
        this._scheduleServerSave();
        // toast 显示期间，累积滚动超过 200px 后降低透明度
        if (this.state === "resume" && this.toast) {
          const scrolled = Math.abs(this.contentEl.scrollTop - (this._toastScrollTop || 0));
          if (scrolled >= 200) this.toast.classList.add("dimmed");
        }
      });
    });

    // hidden → 记录视口尺寸 + 落本地 + beacon；visible → 拉一次服务端最新进度
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") {
        this._lastViewport = {
          w: this.contentEl.clientWidth,
          h: this.contentEl.clientHeight,
        };
        this._beaconOnExit();
      } else {
        void this._syncFromServer();
      }
    });

    window.addEventListener("pagehide", () => {
      this._beaconOnExit();
    });

    // bfcache 恢复时重新初始化（JS 状态是缓存的旧数据）
    // 视口尺寸未变化时跳过 _init()：bfcache 已精确恢复 DOM 和 scrollTop，
    // 无需重新定位或弹恢复提示
    window.addEventListener("pageshow", (e) => {
      if (!e.persisted) return;
      this._exiting = false;

      const prev = this._lastViewport;
      const curW = this.contentEl.clientWidth;
      const curH = this.contentEl.clientHeight;
      if (prev && Math.abs(curW - prev.w) <= 4 && Math.abs(curH - prev.h) <= 4) {
        // 视口未变 → 浏览器已精确恢复位置，直接进入保存状态
        this._enterSaving();
        this.capture();
        return;
      }

      this.state = "loading";
      this.initialScrollTop = this.contentEl.scrollTop;
      void this._init();
    });
  }

  _withTimeout(promise, ms = 5000) {
    return Promise.race([
      promise,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error("timeout")), ms),
      ),
    ]);
  }
}
