/**
 * 阅读进度同步的场景测试环境：linkedom DOM + 虚拟时钟 + 假服务端。
 *
 * 设计目标是"测行为、不测实现"：用例只通过用户动作（滚动、切标签页、点按钮）
 * 驱动，只断言三件可观测的事——
 *   1. 网络请求：发了什么、发了几次（GET / PATCH / beacon 分开计数）；
 *   2. 服务端落库状态：位置与版本号；
 *   3. 界面：恢复提示、被动提示条、视口位置。
 * 同步模型内部怎么改（节流窗口、状态机、判定条件），只要这些行为不变，用例就该通过。
 *
 * 浏览器垫片的取舍：
 *  - 布局是假的：scrollTop / scrollHeight / clientHeight 由用例直接给，
 *    "滚动" = 改 scrollTop + 派发 scroll 事件。
 *  - 不实现 caretRangeFromPoint：控制器走"无文字锚点"分支，位置完全由 scroll_top 决定，
 *    锚点策略本身由 anchoring 层自己的测试覆盖。
 *  - 每个标签页一个 document，同一时刻只有一个可见；只有可见标签页的定时器会被推进，
 *    相当于浏览器对后台标签页的节流。切走时会真的派发 visibilitychange。
 */
import { buildSync } from "esbuild";
import { parseHTML } from "linkedom";

const realSetImmediate = globalThis.setImmediate?.bind(globalThis);

// 与服务端 routes.py::ReadingProgressView.POSITION_FIELDS 保持一致
const POSITION_FIELDS = [
  "article_asset",
  "text_position_start",
  "text_quote_exact",
  "text_quote_prefix",
  "text_quote_suffix",
  "element_selector",
  "progress",
  "scroll_top",
  "scroll_height",
  "client_width",
  "client_height",
];

// ---------------------------------------------------------------- 虚拟时钟

/**
 * 控制 setTimeout / requestAnimationFrame / Date.now。
 * 定时器带 owner（标签页 id）：advance 时只推进指定标签页的定时器。
 */
export function createClock(start = Date.UTC(2026, 0, 1)) {
  let now = start;
  let seq = 1;
  const timers = new Map();
  const frames = new Map();

  return {
    now: () => now,
    setTimeout(fn, delay = 0, owner = null) {
      const id = seq++;
      timers.set(id, { at: now + Math.max(0, Number(delay) || 0), fn, owner });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    requestAnimationFrame(fn, owner = null) {
      const id = seq++;
      frames.set(id, { fn, owner });
      return id;
    },
    cancelAnimationFrame(id) {
      frames.delete(id);
    },
    /** 还有多少个待执行定时器（调试用） */
    pending: () => timers.size + frames.size,

    async advance(ms, { match = () => true, onRun = null } = {}) {
      const end = now + ms;
      let guard = 0;
      for (;;) {
        if (guard++ > 20000) throw new Error("clock.advance 死循环：定时器不断自我调度");
        await flushMicrotasks();

        const frame = [...frames.entries()].find(([, f]) => match(f.owner));
        if (frame) {
          frames.delete(frame[0]);
          if (onRun) onRun(frame[1].owner);
          frame[1].fn(now);
          continue;
        }

        let next = null;
        for (const [id, timer] of timers) {
          if (!match(timer.owner) || timer.at > end) continue;
          if (!next || timer.at < next.at || (timer.at === next.at && id < next.id)) {
            next = { id, ...timer };
          }
        }
        if (!next) break;

        timers.delete(next.id);
        now = Math.max(now, next.at);
        if (onRun) onRun(next.owner);
        next.fn();
      }
      now = end;
      await flushMicrotasks();
    },
  };
}

export function flushMicrotasks(rounds = 4) {
  const pending = Array.from({ length: rounds }, () => Promise.resolve());
  return Promise.all(pending).then(
    () => new Promise((resolve) => (realSetImmediate ? realSetImmediate(resolve) : resolve())),
  );
}

// ---------------------------------------------------------------- 假服务端

function defaultRecord(bookmarkId) {
  return {
    id: null,
    bookmark: bookmarkId,
    article_asset: null,
    text_position_start: null,
    text_quote_exact: "",
    text_quote_prefix: "",
    text_quote_suffix: "",
    element_selector: null,
    progress: 0,
    scroll_top: 0,
    scroll_height: 0,
    client_width: 0,
    client_height: 0,
    date_created: null,
    date_modified: null,
  };
}

/**
 * 按 bookmarks/api/routes.py::ReadingProgressView 的契约实现的内存服务端：
 *  - 带 base_date_modified 且落后于库中版本 → 409 + 当前日期
 *  - 位置没变 → 200，不推进 date_modified（P0 的服务端 no-op 短路）
 *  - 位置变了 → 写入并推进 date_modified
 */
export function createProgressServer({ bookmarkId = 5591, record = null } = {}) {
  let current = record ? { ...defaultRecord(bookmarkId), ...record, id: 1 } : null;
  let seq = 0;
  const requests = [];
  const base = Date.UTC(2026, 0, 1);
  const stamp = () => new Date(base + ++seq * 1000).toISOString();
  if (current) current.date_modified = stamp();

  const publicRecord = () => ({ ...(current || defaultRecord(bookmarkId)) });

  const sameValue = (a, b) => {
    const norm = (v) => {
      if (v === undefined || v === null || v === "") return null;
      if (typeof v === "object") return JSON.stringify(v);
      return v;
    };
    return norm(a) === norm(b);
  };

  function positionChanged(fields) {
    for (const field of POSITION_FIELDS) {
      if (!(field in fields)) continue;
      const incoming = fields[field];
      const previous = current[field] ?? null;
      if (field === "progress") {
        if (Math.abs((previous || 0) - (incoming || 0)) > 1e-9) return true;
      } else if (field === "article_asset") {
        const a = previous == null || previous === "" ? null : Number(previous);
        const b = incoming == null || incoming === "" ? null : Number(incoming);
        if (a !== b) return true;
      } else if (!sameValue(previous, incoming)) {
        return true;
      }
    }
    return false;
  }

  const NUMERIC_FIELDS = [
    "article_asset",
    "text_position_start",
    "progress",
    "scroll_top",
    "scroll_height",
    "client_width",
    "client_height",
  ];

  function write(raw) {
    const fields = {};
    for (const [key, value] of Object.entries(raw)) {
      if (key === "base_date_modified" || key === "csrfmiddlewaretoken") continue;
      fields[key] = value;
    }
    // beacon 走 form-urlencoded，数字都是字符串；Django 由 serializer 转成数字
    for (const key of NUMERIC_FIELDS) {
      if (!(key in fields)) continue;
      const value = fields[key];
      if (value === "" || value === null || value === undefined) {
        fields[key] = null;
      } else {
        fields[key] = Number(value);
      }
    }
    if (typeof fields.element_selector === "string") {
      fields.element_selector = fields.element_selector ? JSON.parse(fields.element_selector) : null;
    }

    if (
      current?.date_modified &&
      raw.base_date_modified &&
      Date.parse(current.date_modified) > Date.parse(raw.base_date_modified)
    ) {
      return {
        status: 409,
        body: {
          detail: "Reading progress has been updated elsewhere.",
          date_modified: current.date_modified,
        },
      };
    }

    if (current && !positionChanged(fields)) {
      return { status: 200, body: publicRecord() };
    }

    current = {
      ...(current || { ...defaultRecord(bookmarkId), id: 1, date_created: stamp() }),
      ...fields,
      date_modified: stamp(),
    };
    return { status: 200, body: publicRecord() };
  }

  return {
    requests,
    get record() {
      return publicRecord();
    },
    get version() {
      return current?.date_modified || null;
    },
    get scrollTop() {
      return current?.scroll_top ?? 0;
    },
    count(kind) {
      return requests.filter((r) => r.kind === kind).length;
    },
    /** 模拟"另一台设备"直接写库（不受乐观锁约束） */
    externalWrite(fields) {
      const result = write({ ...fields, base_date_modified: null });
      return result;
    },
    async handle(url, options = {}) {
      const method = (options.method || "GET").toUpperCase();
      if (method === "GET") {
        requests.push({ kind: "GET", url: String(url) });
        return { ok: true, status: 200, json: async () => publicRecord() };
      }
      const body = options.body ? JSON.parse(options.body) : {};
      const entry = { kind: "PATCH", body, status: null };
      requests.push(entry);
      const result = write(body);
      entry.status = result.status;
      return {
        ok: result.status === 200,
        status: result.status,
        json: async () => result.body,
      };
    },
    beacon(url, body) {
      const params = body instanceof URLSearchParams ? body : new URLSearchParams(String(body));
      const payload = {};
      for (const [key, value] of params.entries()) payload[key] = value;
      requests.push({ kind: "BEACON", body: payload });
      write(payload);
      return true;
    },
  };
}

// ---------------------------------------------------------------- localStorage

export function createStorage() {
  const store = new Map();
  return {
    get length() {
      return store.size;
    },
    key: (i) => [...store.keys()][i] ?? null,
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: (key) => store.delete(key),
    clear: () => store.clear(),
    dump: () => Object.fromEntries(store),
  };
}

// ---------------------------------------------------------------- 模块加载

let modulePromise = null;

/** 打包一次、所有用例复用：控制器本身没有模块级可变状态 */
function loadController() {
  if (!modulePromise) {
    const result = buildSync({
      stdin: {
        contents: 'export { ReadingProgressController } from "./bookmarks/frontend/reader/reading-progress.js";',
        resolveDir: process.cwd(),
        loader: "js",
      },
      bundle: true,
      format: "esm",
      platform: "node",
      write: false,
      logLevel: "silent",
    });
    const code = result.outputFiles[0].text;
    modulePromise = import(
      "data:text/javascript;base64," + Buffer.from(code).toString("base64")
    );
  }
  return modulePromise;
}

// ---------------------------------------------------------------- 环境

const ARTICLE_HTML = `
  <div id="reader-content">
    <article id="reader-root">
      <p>第一段用来占位，让阅读根节点有文本内容。</p>
      <p>第二段同样是占位文本。</p>
    </article>
  </div>
`;

/**
 * 建一个浏览器环境。
 * @param {object} options
 * @param {object} options.server    createProgressServer() 的返回值（多标签共享）
 * @param {object} options.storage   createStorage() 的返回值（同源共享）
 * @param {number} options.scrollHeight 文档高度（默认 10000）
 * @param {number} options.clientHeight 视口高度（默认 1000）
 */
export async function createEnv({
  server = createProgressServer(),
  storage = createStorage(),
  scrollHeight = 10000,
  clientHeight = 1000,
  clientWidth = 800,
  bookmarkId = 5591,
  assetId = 7,
} = {}) {
  const clock = createClock();
  const { ReadingProgressController } = await loadController();
  const tabs = new Map();
  let screen = null;
  let owner = null;

  // ---- 全局垫片（每个用例重置一次） ----
  globalThis.localStorage = storage;
  globalThis.Date.now = () => clock.now();
  globalThis.setTimeout = (fn, ms) => clock.setTimeout(fn, ms, owner);
  globalThis.clearTimeout = (id) => clock.clearTimeout(id);
  globalThis.requestAnimationFrame = (cb) => clock.requestAnimationFrame(cb, owner);
  globalThis.cancelAnimationFrame = (id) => clock.cancelAnimationFrame(id);
  globalThis.NodeFilter = { SHOW_ALL: 0xffffffff };
  Object.defineProperty(globalThis, "navigator", {
    value: {
      userAgent: "linkedom-test",
      sendBeacon: (url, body) => server.beacon(url, body),
    },
    configurable: true,
    writable: true,
  });
  globalThis.fetch = (url, options) => server.handle(url, options);

  function enter(id) {
    const tab = tabs.get(id);
    if (!tab) return;
    owner = id;
    globalThis.window = tab.window;
    globalThis.document = tab.document;
    // linkedom 的 window 会把未知属性透传到 globalThis，因此这里统一按"当前标签页"
    // 重新绑定时钟，控制器无论用 window.setTimeout 还是裸全局，定时器都归属正确的标签页。
    globalThis.setTimeout = (fn, ms) => clock.setTimeout(fn, ms, id);
    globalThis.clearTimeout = (timerId) => clock.clearTimeout(timerId);
    globalThis.requestAnimationFrame = (cb) => clock.requestAnimationFrame(cb, id);
    globalThis.cancelAnimationFrame = (frameId) => clock.cancelAnimationFrame(frameId);
    for (const name of ["Node", "Event", "CustomEvent", "Element", "HTMLElement"]) {
      if (tab.window[name]) globalThis[name] = tab.window[name];
    }
  }

  /** 打开一个标签页（一个独立 document） */
  async function openTab({
    id = "A",
    scrollTop = 0,
    height = scrollHeight,
    viewportHeight = clientHeight,
    viewportWidth = clientWidth,
  } = {}) {
    const { window } = parseHTML(
      `<!doctype html><html><head><meta name="csrfmiddlewaretoken" content="test-token"></head><body>${ARTICLE_HTML}</body></html>`,
    );
    const document = window.document;
    const contentEl = document.getElementById("reader-content");
    const readingRoot = document.getElementById("reader-root");

    const layout = {
      scrollTop: 0,
      scrollHeight: height,
      clientHeight: viewportHeight,
      clientWidth: viewportWidth,
    };
    const maxTop = () => Math.max(0, layout.scrollHeight - layout.clientHeight);
    const clamp = (value) => Math.max(0, Math.min(Math.round(value), maxTop()));

    Object.defineProperty(contentEl, "scrollHeight", {
      get: () => layout.scrollHeight,
      configurable: true,
    });
    Object.defineProperty(contentEl, "clientHeight", {
      get: () => layout.clientHeight,
      configurable: true,
    });
    Object.defineProperty(contentEl, "clientWidth", {
      get: () => layout.clientWidth,
      configurable: true,
    });
    Object.defineProperty(contentEl, "scrollTop", {
      get: () => layout.scrollTop,
      set: (value) => {
        layout.scrollTop = clamp(value);
      },
      configurable: true,
    });
    contentEl.getBoundingClientRect = () => ({
      top: -layout.scrollTop,
      left: 0,
      width: layout.clientWidth,
      height: layout.clientHeight,
      right: layout.clientWidth,
      bottom: layout.clientHeight - layout.scrollTop,
      x: 0,
      y: -layout.scrollTop,
    });
    layout.scrollTop = clamp(scrollTop);

    // 控制器用 window.gettext / document.cookie
    window.gettext = (message) => message;
    Object.defineProperty(document, "cookie", {
      value: "",
      configurable: true,
      writable: true,
    });

    const tab = {
      id,
      window,
      document,
      contentEl,
      readingRoot,
      layout,
      // 新开的标签页是后台标签页：只有第一个标签页默认可见
      visible: screen === null,
      maxTop,
      controller: null,
    };
    Object.defineProperty(document, "visibilityState", {
      get: () => (tab.visible ? "visible" : "hidden"),
      configurable: true,
    });
    tabs.set(id, tab);
    enter(id);
    if (!screen) screen = tab;

    tab.controller = new ReadingProgressController(
      contentEl,
      readingRoot,
      bookmarkId,
      assetId,
      "/api",
    );

    /** 滚动到某处：改 scrollTop + 派发 scroll，并让 rAF 里的 capture 跑掉 */
    tab.scrollTo = async (value) => {
      enter(id);
      layout.scrollTop = clamp(value);
      contentEl.dispatchEvent(new window.Event("scroll"));
      await advance(0, { tab: id });
    };
    /** 模拟用户继续滚动若干像素（累积） */
    tab.scrollBy = (delta) => tab.scrollTo(layout.scrollTop + delta);
    tab.hint = () => document.querySelector(".reader-resume-toast--hint");
    tab.hintText = () => tab.hint()?.querySelector(".reader-resume-toast-text")?.textContent ?? null;
    tab.resumeToast = () => document.querySelector(".reader-resume-toast--resume");
    /** "前往"按钮 */
    tab.goTo = async () => {
      const button = tab.hint()?.querySelector(".reader-resume-continue");
      if (!button) throw new Error("提示条上找不到前往按钮");
      enter(id);
      button.dispatchEvent(new window.Event("click"));
      await flushMicrotasks();
    };
    tab.dismiss = async () => {
      const button = tab.hint()?.querySelector(".reader-resume-dismiss");
      if (!button) throw new Error("提示条上找不到关闭按钮");
      enter(id);
      button.dispatchEvent(new window.Event("click"));
      await flushMicrotasks();
    };
    /** 恢复提示上的按钮：Continue / Cancel */
    tab.clickResume = async (kind) => {
      const selector = kind === "continue" ? ".reader-resume-continue" : ".reader-resume-cancel";
      const button = tab.resumeToast()?.querySelector(selector);
      if (!button) throw new Error(`恢复提示上找不到 ${selector}`);
      enter(id);
      button.dispatchEvent(new window.Event("click"));
      await flushMicrotasks();
    };

    await advance(0, { tab: id });
    await flushMicrotasks();
    return tab;
  }

  /** 切换可见性并派发 visibilitychange（真浏览器行为） */
  async function setVisible(id, visible) {
    const tab = tabs.get(id);
    if (!tab || tab.visible === visible) return;
    enter(id);
    tab.visible = visible;
    tab.document.dispatchEvent(new tab.window.Event("visibilitychange"));
    await flushMicrotasks();
  }

  /** 切到另一个标签页：旧页 hidden（发 beacon）、新页 visible（拉服务端） */
  async function switchTo(id) {
    if (!tabs.has(id)) throw new Error(`没有标签页 ${id}`);
    if (screen && screen.id !== id) await setVisible(screen.id, false);
    screen = tabs.get(id);
    await setVisible(id, true);
    enter(id);
    await flushMicrotasks();
    await advance(0, { tab: id });
  }

  async function hideTab(id) {
    await setVisible(id, false);
  }

  async function showTab(id) {
    await setVisible(id, true);
  }

  /**
   * 推进虚拟时间。默认只跑当前可见标签页的定时器。
   * @param {number} ms
   * @param {{tab?: string}} options
   */
  async function advance(ms, { tab } = {}) {
    const target = tab ?? screen?.id;
    await clock.advance(ms, {
      match: (timerOwner) =>
        timerOwner === null || timerOwner === undefined || target === undefined || timerOwner === target,
      onRun: (timerOwner) => {
        if (timerOwner) enter(timerOwner);
      },
    });
    if (screen) enter(screen.id);
  }

  return {
    clock,
    server,
    storage,
    tabs,
    openTab,
    switchTo,
    hideTab,
    showTab,
    advance,
    enter,
    /** 当前可见标签页 */
    get screen() {
      return screen;
    },
  };
}
