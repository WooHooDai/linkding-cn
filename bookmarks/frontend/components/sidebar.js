import Sortable from "sortablejs";
import { Behavior, registerBehavior } from "./runtime.js";
import { getCSRFToken } from "../utils/csrf.js";
import { gettext } from "../utils/i18n.js";
import { showToast } from "./toast.js";
import { getSidebarScope, setSidebarState } from "../state/sidebar-state.js";
import { panelsFitTogether, syncPanelSpace } from "../utils/panel-space.js";

// ==========================================
// 展开折叠按钮
// ==========================================

// 模板 data-toggle-storage-key → ld:sidebar:collapse JSON 字段名
// 高亮页各模块单开一套字段：同一页面上的同名模块不跟着书签页一起收
const COLLAPSE_KEY_MAP = {
  userSummarySectionState: "summary",
  userSummaryActivityState: "activity",
  tagSectionState: "tags",
  authorSectionState: "authors",
  domainSectionState: "domains",
  bundleSectionState: "bundles",
  highlightsTagSectionState: "hlTags",
  highlightsColorsSectionState: "hlColors",
  highlightsAuthorSectionState: "hlAuthors",
  highlightsDomainSectionState: "hlDomains",
};

const COLLAPSE_STORAGE_KEY = "ld:sidebar:collapse";

function _readCollapseMap() {
  try {
    return JSON.parse(localStorage.getItem(COLLAPSE_STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

const BUNDLES_KEY = "ld:sidebar:bundles";
const DOMAINS_KEY = "ld:sidebar:domains";

class CollapseButtonBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.collapseField =
      COLLAPSE_KEY_MAP[element.dataset.toggleStorageKey] || null;
    this.targetSelector =
      element.dataset.toggleTargetSelector || ".section-content";
    // 标题行里设置菜单可能排在开合按钮前面，不能按「第一个按钮」认
    this.toggleBtn =
      element.querySelector(".section-toggle") ||
      element.querySelector("button");
    this.content = element.querySelector(this.targetSelector);

    this.onClick = this.onClick.bind(this);

    if (this.toggleBtn) {
      this.toggleBtn.addEventListener("click", this.onClick);
      this.restoreState();
    }
  }

  destroy() {
    if (this.toggleBtn)
      this.toggleBtn.removeEventListener("click", this.onClick);
  }

  onClick() {
    if (!this.toggleBtn || !this.content) return;

    const expanded = this.toggleBtn.getAttribute("aria-expanded") === "true";
    const newState = !expanded;
    this.toggleBtn.setAttribute("aria-expanded", newState);
    this.content.style.display = newState ? "" : "none";

    if (this.collapseField) {
      const map = _readCollapseMap();
      map[this.collapseField] = newState;
      localStorage.setItem(COLLAPSE_STORAGE_KEY, JSON.stringify(map));
    }
  }

  restoreState() {
    if (!this.toggleBtn || !this.content) return;
    const expanded = this.collapseField
      ? _readCollapseMap()[this.collapseField] !== false
      : true;
    this.toggleBtn.setAttribute("aria-expanded", expanded);
    this.content.style.display = expanded ? "" : "none";
  }
}
registerBehavior("ld-collapse-button", CollapseButtonBehavior);

// ==========================================
// 全部展开 / 全部折叠
// ==========================================

function sidebarSectionToggles() {
  const sidebar = document.querySelector(".sidebar");
  if (!sidebar) return [];
  return Array.from(
    sidebar.querySelectorAll(
      "[data-sidebar-module] > section > .section-header .section-toggle",
    ),
  );
}

// 没有可做的动作时置灰，与布局抽屉标题栏那两颗一致
function syncSidebarGroupActions() {
  const sidebar = document.querySelector(".sidebar");
  if (!sidebar) return;

  const states = sidebarSectionToggles().map(
    (toggle) => toggle.getAttribute("aria-expanded") === "true",
  );
  const expand = sidebar.querySelector("[data-sidebar-expand-all]");
  const collapse = sidebar.querySelector("[data-sidebar-collapse-all]");
  if (expand) expand.disabled = states.every((open) => open);
  if (collapse) collapse.disabled = states.every((open) => !open);
}

// 逐个点各自的按钮：开合状态与记忆都留在 CollapseButtonBehavior 里
function setAllSidebarSections(expanded) {
  sidebarSectionToggles().forEach((toggle) => {
    if ((toggle.getAttribute("aria-expanded") === "true") === expanded) return;
    toggle.click();
  });
  syncSidebarGroupActions();
}

function readBundleMenuState() {
  try {
    return JSON.parse(localStorage.getItem(BUNDLES_KEY) || "{}");
  } catch {
    return {};
  }
}

class BundleMenuBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.onClick = this.onClick.bind(this);
    this.onKeydown = this.onKeydown.bind(this);
    element.addEventListener("click", this.onClick);
    element.addEventListener("keydown", this.onKeydown);
    this.restoreState();
  }

  destroy() {
    this.element.removeEventListener("click", this.onClick);
    this.element.removeEventListener("keydown", this.onKeydown);
  }

  // 子树容器与折叠按钮只看"自己这一层"的直接子元素，
  // 层级信息来自服务端渲染的嵌套 <ul>，不再靠 data-folder 判相邻条目
  childrenContainer(item) {
    return item.querySelector(":scope > .bundle-menu-children");
  }

  toggleButton(item) {
    const row = item.querySelector(":scope > .bundle-row");
    return row ? row.querySelector(".folder-toggle") : null;
  }

  isExpanded(item) {
    const children = this.childrenContainer(item);
    return children ? children.style.display !== "none" : false;
  }

  setExpanded(item, expanded, { persist = false } = {}) {
    const children = this.childrenContainer(item);
    if (!children) return;
    children.style.display = expanded ? "" : "none";
    const button = this.toggleButton(item);
    if (button)
      button.setAttribute("aria-expanded", expanded ? "true" : "false");
    if (persist) this.persistState(item.dataset.bundleId, expanded);
  }

  persistState(bundleId, expanded) {
    if (!bundleId) return;
    const state = readBundleMenuState();
    state[bundleId] = expanded;
    localStorage.setItem(BUNDLES_KEY, JSON.stringify(state));
  }

  restoreState() {
    const state = readBundleMenuState();
    this.element.querySelectorAll(".bundle-menu-item").forEach((item) => {
      if (!this.childrenContainer(item)) return;
      const stored = state[item.dataset.bundleId];
      // 默认展开；存储里明确折叠的才折叠；选中节点的祖先强制展开（只影响渲染，不写回）
      const expanded =
        item.hasAttribute("data-foreopen") || stored === undefined
          ? true
          : stored;
      this.setExpanded(item, expanded);
    });
  }

  onClick(e) {
    const button = e.target.closest(".folder-toggle");
    if (!button || !this.element.contains(button)) return;

    const item = button.closest(".bundle-menu-item");
    const row = button.closest(".bundle-row");
    if (!item || item.querySelector(":scope > .bundle-row") !== row) return;

    this.setExpanded(item, !this.isExpanded(item), { persist: true });
  }

  // 树内键盘：↑↓ 移动、→ 展开、← 收起/回上级、Enter 选中（链接默认行为）
  onKeydown(e) {
    const link = e.target.closest(".bundle-content a");
    if (!link || !this.element.contains(link)) return;

    const item = link.closest(".bundle-menu-item");
    if (!item) return;

    if (e.key === "ArrowRight" && this.childrenContainer(item)) {
      this.setExpanded(item, true, { persist: true });
      e.preventDefault();
      return;
    }
    if (e.key === "ArrowLeft") {
      if (this.childrenContainer(item) && this.isExpanded(item)) {
        this.setExpanded(item, false, { persist: true });
      } else {
        const parent = item.parentElement.closest(".bundle-menu-item");
        const parentLink =
          parent &&
          parent.querySelector(":scope > .bundle-row .bundle-content a");
        if (parentLink) parentLink.focus();
      }
      e.preventDefault();
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;

    const links = [
      ...this.element.querySelectorAll(".bundle-content a"),
    ].filter((element) => element.offsetParent !== null);
    const index = links.indexOf(link);
    if (index === -1) return;
    const next = links[index + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) next.focus();
    e.preventDefault();
  }
}

registerBehavior("ld-bundle-menu", BundleMenuBehavior);

class DomainTreeBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.onTreeClick = this.onTreeClick.bind(this);
    this.element.addEventListener("click", this.onTreeClick);
    this.restoreTreeState();
  }

  destroy() {
    this.element.removeEventListener("click", this.onTreeClick);
  }

  onTreeClick(event) {
    const button = event.target.closest(".folder-toggle");
    if (button && this.element.contains(button)) {
      this.toggleTreeItem(button.closest(".domain-menu-item"), event);
      return;
    }

    const row = event.target.closest(".domain-row");
    if (row && this.element.contains(row)) {
      const item = row.closest(".domain-menu-item");
      if (
        item?.dataset.domainGroup === "true" &&
        item?.dataset.domainHasChildren === "true"
      ) {
        this.toggleTreeItem(item, event);
      }
    }
  }

  async toggleTreeItem(item, event) {
    if (!item) return;
    const button = item.querySelector(":scope > .domain-row .folder-toggle");
    if (!button) return;
    if (event) event.preventDefault();

    // P0: guard against rapid clicks while loading
    if (item.dataset.loading === "true") return;

    const expanded = button.getAttribute("aria-expanded") === "true";
    const newState = !expanded;

    button.setAttribute("aria-expanded", newState);

    const nodeId = item.dataset.domainNodeId;

    if (newState && item.dataset.loaded !== "true") {
      // Children not yet loaded — fetch from server.
      await this.loadChildren(item, nodeId);
    } else {
      // Already loaded — just show/hide.
      const childList = item.querySelector(":scope > ul.domain-children");
      if (childList) childList.style.display = newState ? "" : "none";
    }

    this.setNodeState(nodeId, newState);
  }

  _buildSearchParams(nodeId) {
    // Forward all search/filter params that affect bookmark querying (and thus domain counts).
    // Exclude pure UI state params that don't affect data: sort, details.
    const SKIP = new Set(["node_id", "ctx", "sort", "details", "view_mode"]);
    const sp = new URLSearchParams();
    sp.set("node_id", nodeId);
    const page = document.querySelector("[data-ctx]");
    sp.set("ctx", page?.dataset.ctx || "active");
    // Include view_mode so browser HTTP cache differentiates icon/full mode responses
    const viewMode = this.element?.dataset.domainViewMode || "full";
    sp.set("view_mode", viewMode);
    // Include domain config fingerprint to bust sessionStorage cache when
    // custom domain normalization rules change
    const fingerprint = this.element?.dataset.domainConfigFingerprint;
    if (fingerprint) sp.set("fp", fingerprint);
    for (const [key, val] of new URLSearchParams(window.location.search)) {
      if (!SKIP.has(key) && val) sp.set(key, val);
    }
    return sp;
  }

  async loadChildren(item, nodeId) {
    // P0: loading guard
    if (item.dataset.loading === "true") return;
    item.dataset.loading = "true";

    const sp = this._buildSearchParams(nodeId);
    // sessionStorage cache key matches the URL params (which now include view_mode)
    const cacheKey = `domain-tree:${sp.toString()}`;
    const button = item.querySelector(":scope > .domain-row .folder-toggle");

    // 1. Check sessionStorage cache first
    let html = null;
    try {
      html = sessionStorage.getItem(cacheKey);
    } catch {}

    if (html === null) {
      // 2. Cache miss — fetch from server
      try {
        const resp = await fetch(`/domain-tree/children?${sp.toString()}`);
        if (!resp.ok) {
          this._loadChildrenFailed(item, button);
          return;
        }
        html = await resp.text();
        try {
          sessionStorage.setItem(cacheKey, html);
        } catch {}
      } catch {
        this._loadChildrenFailed(item, button);
        return;
      }
    }

    item.dataset.loading = "false";

    // 3. Insert into DOM
    if (html && html.trim()) {
      const ul = document.createElement("ul");
      // Match icon mode: if the domain tree is in icon mode, add grid layout class
      const menu = item.closest(".domain-menu");
      const isIconMode = menu?.dataset.domainViewMode === "icon";
      ul.className = isIconMode
        ? "domain-children domain-children-icon"
        : "domain-children";
      ul.innerHTML = html;
      item.appendChild(ul);
      item.dataset.loaded = "true";
    } else {
      item.dataset.domainHasChildren = "false";
      if (button) button.remove();
    }
  }

  _loadChildrenFailed(item, button) {
    item.dataset.loading = "false";
    // Revert aria-expanded to collapsed state
    if (button) button.setAttribute("aria-expanded", "false");
  }

  setNodeState(nodeId, expanded) {
    if (!nodeId) return;
    let state = {};
    try {
      state = JSON.parse(localStorage.getItem(DOMAINS_KEY) || "{}");
    } catch {}
    state[nodeId] = expanded;
    localStorage.setItem(DOMAINS_KEY, JSON.stringify(state));
  }

  restoreTreeState() {
    let state = {};
    try {
      state = JSON.parse(localStorage.getItem(DOMAINS_KEY) || "{}");
    } catch {}

    this.element
      .querySelectorAll('.domain-menu-item[data-domain-has-children="true"]')
      .forEach((item) => {
        const button = item.querySelector(
          ":scope > .domain-row .folder-toggle",
        );
        if (!button) return;

        const nodeId = item.dataset.domainNodeId;
        const hasSelectedDescendant = item.querySelector(
          ".domain-menu-item.selected",
        );
        const expanded = hasSelectedDescendant ? true : state[nodeId] === true;

        button.setAttribute("aria-expanded", expanded);

        if (item.dataset.loaded === "true") {
          // Already loaded (server-rendered group nodes) — toggle display
          const childList = item.querySelector(":scope > ul.domain-children");
          if (childList) childList.style.display = expanded ? "" : "none";
        } else if (expanded) {
          // Not loaded yet but should be expanded — fetch from server
          this.loadChildren(item, nodeId);
        }
      });
  }
}
registerBehavior("ld-domain-tree", DomainTreeBehavior);

const TAG_TREE_KEY = "ld:sidebar:tag-tree";

/**
 * Build the ancestor path (root → … → this node) by walking up the DOM.
 * Returns a comma-separated string of tag names.
 */
function tagTreePath(node) {
  const parts = [];
  let el = node;
  while (el) {
    const name = el.dataset.tagName;
    if (name) parts.unshift(name);
    el = el.parentElement?.closest(".tag-tree-node");
  }
  return parts.join(",");
}

class TagTreeBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.onTreeClick = this.onTreeClick.bind(this);
    this.element.addEventListener("click", this.onTreeClick);
    this.restoreTreeState();
  }

  destroy() {
    this.element.removeEventListener("click", this.onTreeClick);
  }

  onTreeClick(event) {
    const button = event.target.closest(".tag-tree-toggle");
    if (button && this.element.contains(button)) {
      const node = button.closest(".tag-tree-node");
      if (node) {
        this.toggleNode(node);
        return;
      }
    }
    const row = event.target.closest(".tag-tree-row");
    if (row && this.element.contains(row)) {
      const node = row.closest(".tag-tree-node");
      if (node?.dataset.hasChildren === "true" && !event.target.closest("a")) {
        this.toggleNode(node);
      }
    }
  }

  async toggleNode(node) {
    const expanded = node.dataset.expanded === "true";
    const newState = !expanded;
    node.dataset.expanded = newState;

    const button = node.querySelector(
      ":scope > .tag-tree-row .tag-tree-toggle",
    );
    if (button) button.setAttribute("aria-expanded", newState);

    const path = tagTreePath(node);

    if (newState && node.dataset.loaded !== "true") {
      // Children not yet loaded — fetch from server.
      await this.loadChildren(node, path);
    } else {
      // Already loaded — just show/hide.
      const childList = node.querySelector(":scope > ul.tag-tree-children");
      if (childList) childList.style.display = newState ? "" : "none";
    }

    this.setNodeState(path, newState);
  }

  _buildSearchParams(path) {
    const sp = new URLSearchParams(window.location.search);
    sp.set("path", path);
    const p = window.location.pathname;
    let ctx = "active";
    if (p.includes("/highlights")) ctx = "highlights";
    else if (p.includes("/shared")) ctx = "shared";
    else if (p.includes("/archived")) ctx = "archived";
    else if (p.includes("/trash")) ctx = "trash";
    sp.set("ctx", ctx);
    return sp;
  }

  async loadChildren(node, path) {
    const sp = this._buildSearchParams(path);
    const cacheKey = `tag-tree:${sp.toString()}`;
    const button = node.querySelector(
      ":scope > .tag-tree-row .tag-tree-toggle",
    );

    // 1. Check sessionStorage cache first
    let html = null;
    try {
      html = sessionStorage.getItem(cacheKey);
    } catch {}

    if (html === null) {
      // 2. Cache miss — fetch from server
      try {
        const resp = await fetch(`/tag-tree/children?${sp.toString()}`);
        if (!resp.ok) return;
        html = await resp.text();
        try {
          sessionStorage.setItem(cacheKey, html);
        } catch {}
      } finally {
        // no-op
      }
    }

    // 3. Insert into DOM
    if (html && html.trim()) {
      const ul = document.createElement("ul");
      ul.className = "tag-tree-children";
      ul.innerHTML = html;
      node.appendChild(ul);
      node.dataset.loaded = "true";
    } else {
      node.dataset.hasChildren = "false";
      if (button) button.remove();
    }
  }

  setNodeState(path, expanded) {
    let state = {};
    try {
      state = JSON.parse(localStorage.getItem(TAG_TREE_KEY) || "{}");
    } catch {}
    state[path] = expanded;
    localStorage.setItem(TAG_TREE_KEY, JSON.stringify(state));
  }

  restoreTreeState() {
    let state = {};
    try {
      state = JSON.parse(localStorage.getItem(TAG_TREE_KEY) || "{}");
    } catch {}

    this.element
      .querySelectorAll(".tag-tree-node[data-has-children='true']")
      .forEach((node) => {
        const path = tagTreePath(node);
        if (state[path]) {
          node.dataset.expanded = "true";
          const button = node.querySelector(
            ":scope > .tag-tree-row .tag-tree-toggle",
          );
          if (button) button.setAttribute("aria-expanded", "true");
          this.loadChildren(node, path);
        }
      });
  }
}
registerBehavior("ld-tag-tree", TagTreeBehavior);

// ==========================================
// 侧边栏滚动位置记忆
// ==========================================

function readScrollData(key) {
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch {
    return null;
  }
}

function saveScrollPosition(key, selector) {
  const el = document.querySelector(selector);
  if (!el) return;

  const scrollTop = el.scrollTop;
  const scrollHeight = el.scrollHeight;
  const prev = readScrollData(key);
  const slots = prev?.slots || {};

  // 每个可滚动高度记录一个滚动位置
  // 滚动高度变化时，直接匹配得到滚动位置，实现精准匹配
  slots[scrollHeight] = scrollTop;

  // 最多保留 50 条，淘汰最早插入的
  const keys = Object.keys(slots);
  while (keys.length > 50) {
    delete slots[keys[0]];
    keys.shift();
  }

  localStorage.setItem(
    key,
    JSON.stringify({ s: scrollTop, h: scrollHeight, slots }),
  );
}

function applyScrollPosition(key, selector) {
  const el = document.querySelector(selector);
  if (!el) return;

  const data = readScrollData(key);
  if (!data) return;

  // 双重 rAF：第一帧绘制完成后再读 scrollHeight，此时布局已算完，无强制重排
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      const target = data.slots?.[el.scrollHeight] ?? data.s;
      el.scrollTop = Math.min(target, el.scrollHeight - el.clientHeight);
    });
  });
}

function createScrollHandler(saveFn, delay) {
  let timer;
  return () => {
    clearTimeout(timer);
    timer = setTimeout(saveFn, delay);
  };
}

const SIDEBAR_KEY = "ld:sidebar:scroll";
const SIDEBAR_SEL = ".sidebar";

// 问题 3 修复：独立变量替代在布尔值上挂属性
let sidebarRestoring = false;
let sidebarContentChanging = false;
let sidebarContentChangingTimer = null;

const saveSidebar = () => {
  // 恢复期间或内容变化期间，跳过保存
  if (sidebarRestoring || sidebarContentChanging) return;
  saveScrollPosition(SIDEBAR_KEY, SIDEBAR_SEL);
};
const restoreSidebar = () => {
  sidebarRestoring = true;
  applyScrollPosition(SIDEBAR_KEY, SIDEBAR_SEL);
  // 问题 6 修复：双重 rAF + setTimeout 兜底，确保 scrollTop 设置完成且对应 scroll 事件已处理
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      setTimeout(() => {
        sidebarRestoring = false;
      }, 50);
    });
  });
};
const onSidebarScroll = createScrollHandler(saveSidebar, 300);

function bindSidebarScrollListener() {
  const el = document.querySelector(SIDEBAR_SEL);
  if (el) el.addEventListener("scroll", onSidebarScroll, { passive: true });
}

function unbindSidebarScrollListener() {
  const el = document.querySelector(SIDEBAR_SEL);
  if (el) el.removeEventListener("scroll", onSidebarScroll);
}

// 监听侧边栏内容变化（如筛选/取消筛选），当内容变长时恢复滚动位置
let sidebarContentObserver = null;
let prevSidebarScrollHeight = 0;

function setupSidebarContentObserver() {
  const el = document.querySelector(SIDEBAR_SEL);
  if (!el) return;

  prevSidebarScrollHeight = el.scrollHeight;

  sidebarContentObserver = new MutationObserver(() => {
    // 模块增删（懒加载、从布局抽屉里重新启用）后，批量按钮的可点状态要跟上；
    // 等一帧让新模块的 CollapseButtonBehavior 先恢复自己的开合状态
    requestAnimationFrame(syncSidebarGroupActions);

    const newHeight = el.scrollHeight;
    const prevHeight = prevSidebarScrollHeight;
    prevSidebarScrollHeight = newHeight;

    if (newHeight === prevHeight) return;

    // 标记内容正在变化，阻止 scroll 事件覆盖已保存的滚动位置
    sidebarContentChanging = true;
    clearTimeout(sidebarContentChangingTimer);
    sidebarContentChangingTimer = setTimeout(() => {
      sidebarContentChanging = false;
    }, 500);

    // 内容变长 → 可能是取消筛选导致内容恢复，尝试恢复滚动位置
    if (newHeight > prevHeight) {
      restoreSidebar();
    }
  });

  sidebarContentObserver.observe(el, { childList: true, subtree: true });
}

function disconnectSidebarContentObserver() {
  if (sidebarContentObserver) {
    sidebarContentObserver.disconnect();
    sidebarContentObserver = null;
  }
  prevSidebarScrollHeight = 0;
  clearTimeout(sidebarContentChangingTimer);
  sidebarContentChanging = false;
}

// ==========================================
// 侧边栏模块：拖拽排序
// ==========================================

// 两种侧边栏字段名不同，保存入口相同
const SIDEBAR_PREF_FIELDS = {
  bookmarks: { modules: "sidebar_modules" },
  highlights: { modules: "highlights_sidebar_modules" },
};

function sidebarModuleWrappers(sidebar) {
  return Array.from(sidebar.children).filter((el) =>
    el.matches("[data-sidebar-module]"),
  );
}

function sidebarModuleKeys(sidebar) {
  return sidebarModuleWrappers(sidebar).map((el) => el.dataset.sidebarModule);
}

// 服务端把完整模块状态渲染在容器上：拖拽只改顺序，保存时要把没渲染出来的
// 模块（禁用、懒加载还没取回）按原状态带回去
function readModuleState(sidebar) {
  let known = [];
  try {
    known = JSON.parse(sidebar.dataset.sidebarModuleState || "[]");
  } catch {
    known = [];
  }
  const rendered = new Set(sidebarModuleKeys(sidebar));
  const ordered = sidebarModuleWrappers(sidebar).map((el) => {
    const key = el.dataset.sidebarModule;
    const item = known.find((entry) => entry.key === key);
    return { key, enabled: item ? item.enabled : true };
  });
  known.forEach((item) => {
    if (!rendered.has(item.key)) ordered.push(item);
  });
  return ordered;
}

async function saveSidebarPrefs(url, scope, fields) {
  const names = SIDEBAR_PREF_FIELDS[scope] || SIDEBAR_PREF_FIELDS.bookmarks;
  const body = new FormData();
  body.append("csrfmiddlewaretoken", getCSRFToken());
  body.append("form_id", "profile_quick");
  body.append(
    "form_fields",
    Object.keys(fields)
      .map((key) => names[key])
      .join(","),
  );
  Object.entries(fields).forEach(([key, value]) => {
    // 复选框未勾选不能提交空值，缺失即由服务端置为 False
    if (value === false || value === null || value === undefined) return;
    body.append(names[key], value);
  });

  const response = await fetch(url, {
    method: "POST",
    body,
    headers: {
      "X-CSRFToken": getCSRFToken(),
      "X-Requested-With": "XMLHttpRequest",
    },
  });
  if (!response.ok) {
    throw new Error(`sidebar settings save failed: ${response.status}`);
  }
}

function reportSaveFailure(error) {
  console.error(error);
  showToast(gettext("Couldn't save settings. Please try again."), {
    tone: "error",
  });
}

async function persistModuleState(sidebar, url, scope) {
  try {
    await saveSidebarPrefs(url, scope, {
      modules: JSON.stringify(readModuleState(sidebar)),
    });
  } catch (error) {
    reportSaveFailure(error);
  }
}

// 抽屉里是同一份模块顺序（另一个拖拽入口），拖完要让那边也换过来，
// 否则在抽屉里动一个开关就会把旧顺序写回去
function notifySidebarModuleOrder(sidebar) {
  document.dispatchEvent(
    new CustomEvent("sidebar-modules-reordered", {
      detail: { keys: sidebarModuleKeys(sidebar) },
    }),
  );
}

function initSidebarSortables(sidebar, url, scope) {
  const instances = [];

  // 拖模块本体：整条标题行都是抓手，排除其中的按钮与菜单，
  // 图标不再占位，标题才能和下方内容左对齐
  if (sidebarModuleWrappers(sidebar).length > 1) {
    instances.push(
      new Sortable(sidebar, {
        animation: 150,
        draggable: "[data-sidebar-module]",
        handle: ".section-header",
        filter: "button, a, input, select, label, ld-dropdown",
        delay: 200,
        delayOnTouchOnly: true,
        ghostClass: "sidebar-module-ghost",
        fallbackOnBody: true,
        onStart: () => sidebar.classList.add("is-sorting-modules"),
        onEnd: () => {
          sidebar.classList.remove("is-sorting-modules");
          persistModuleState(sidebar, url, scope);
          notifySidebarModuleOrder(sidebar);
        },
      }),
    );
  }

  sidebar.__sidebarSortables = instances;
}

function setupSidebarModules() {
  const sidebar = document.querySelector(".sidebar");
  if (!sidebar || sidebar.dataset.sidebarModulesReady === "1") return;

  const url = sidebar.dataset.sidebarSaveUrl;
  // 懒加载时模块尚未取回，等加载完成后再初始化
  if (!url) return;

  sidebar.dataset.sidebarModulesReady = "1";
  const scope = sidebar.dataset.sidebarScope || getSidebarScope();
  initSidebarSortables(sidebar, url, scope);
}

function teardownSidebarModules() {
  document
    .querySelectorAll(".sidebar[data-sidebar-modules-ready]")
    .forEach((sidebar) => {
      (sidebar.__sidebarSortables || []).forEach((instance) =>
        instance.destroy(),
      );
      sidebar.__sidebarSortables = [];
      delete sidebar.dataset.sidebarModulesReady;
    });
}

// ==========================================
// Sidebar Toggle
// ==========================================

function getSidebarPage() {
  return document.querySelector(".bookmarks-page, .highlights-page");
}

function isMobile() {
  return window.innerWidth <= 840;
}

// 面板是不是「浮层」：窄屏一律是；宽屏只有「不常驻」才是。
// 常驻模式下侧边栏是网格列、一直在位，没有开合，也就不该演滑动。
function isSidebarOverlay(page) {
  if (!page) return false;
  return isMobile() || page.dataset.sidebarDefault === "0";
}

// 开合动画的计时器与待执行帧：连点时只让最后一次生效
let sidebarCloseTimer = null;
let sidebarOpenFrame = null;
let sidebarAnimateTimer = null;
let sidebarCloseToken = 0;

// localStorage key 按页面区分：书签页和高亮页各自独立
function getSidebarStateKey() {
  const page = getSidebarPage();
  if (page && page.classList.contains("highlights-page"))
    return "ld:sidebar-state:highlights";
  return "ld:sidebar-state:bookmarks";
}

function saveSidebarState(isOpen) {
  try {
    localStorage.setItem(getSidebarStateKey(), isOpen ? "1" : "0");
  } catch {}
  // 同步到 Cookie，让服务端判断是否需要懒加载
  try {
    const page = getSidebarPage();
    const isHighlights = page && page.classList.contains("highlights-page");
    const cookieName = isHighlights
      ? "ld_sidebar_highlights"
      : "ld_sidebar_bookmarks";
    document.cookie = `${cookieName}=${isOpen ? "1" : "0"}; path=/; max-age=31536000; SameSite=Lax`;
  } catch {}
}

let sidebarLazyLoaded = false;

async function loadSidebarContent(page) {
  const sidebar = page.querySelector(".sidebar");
  if (!sidebar || sidebarLazyLoaded) return;

  const placeholder = sidebar.querySelector("[data-sidebar-lazy-placeholder]");
  if (!placeholder) return;

  sidebarLazyLoaded = true;

  const ctxEl = document.querySelector("[data-ctx]");
  const ctx = ctxEl?.dataset.ctx || "active";

  const modules =
    placeholder.dataset.sidebarLazyModules || "domains,tags,bundles,summary";
  const fingerprint = placeholder.dataset.domainConfigFingerprint || "";
  // 懒加载也要带上当前筛选条件：否则在带 q/日期/共享等条件的页面上
  // 第一次打开侧边栏，标签、域名、过滤器计数会按全量算。
  const sp = new URLSearchParams();
  for (const [key, value] of new URLSearchParams(window.location.search)) {
    if (
      ![
        "page",
        "layout",
        "node_id",
        "ctx",
        "modules",
        "details",
        "view_mode",
      ].includes(key) &&
      value
    ) {
      sp.set(key, value);
    }
  }
  sp.set("ctx", ctx);
  sp.set("modules", modules);
  const paramsKey = sp.toString();
  const cacheKey =
    `sidebar-content:${paramsKey}` + (fingerprint ? `:${fingerprint}` : "");

  let html = null;
  try {
    html = sessionStorage.getItem(cacheKey);
  } catch {}

  if (html === null) {
    try {
      const resp = await fetch(`/sidebar-content?${sp.toString()}`);
      if (!resp.ok) return;
      html = await resp.text();
      try {
        sessionStorage.setItem(cacheKey, html);
      } catch {}
    } catch (e) {
      console.error("Failed to load sidebar content:", e);
      return;
    }
  }

  if (html && html.trim()) {
    placeholder.outerHTML = html;
    document.querySelectorAll("[ld-domain-tree]").forEach((el) => {
      el.behaviors?.forEach(
        (b) => b instanceof DomainTreeBehavior && b.restoreTreeState(),
      );
    });
    setupSidebarModules();
  }
}

window.loadSidebarContent = loadSidebarContent;

function openSidebar(page) {
  // 上一次收起动画还没收尾就又被打开：作废它，否则收尾会把刚打开的面板切成关闭态
  sidebarCloseToken += 1;
  clearTimeout(sidebarCloseTimer);
  clearTimeout(sidebarAnimateTimer);
  cancelAnimationFrame(sidebarOpenFrame);
  sidebarOpenFrame = null;

  // 收起动画跑到一半又被打开：先留着 sidebar-closing（它提供 transform 过渡），
  // 等下一帧和 sidebar-visible 同一批摘掉/加上，过渡才不会断档回跳
  page.classList.remove("sidebar-closed");
  page.classList.add("sidebar-open");
  loadSidebarContent(page);
  restoreSidebar();

  // 与左侧布局抽屉互斥：放不下就只留一个
  if (!isMobile()) {
    const drawer = document.querySelector(".layout-drawer.is-open");
    if (drawer && !panelsFitTogether()) {
      drawer.querySelector("[data-layout-drawer-close]")?.click();
    }
  }

  // 记住这次开合，刷新后照旧
  setSidebarState(getSidebarScope(), true);

  if (!isSidebarOverlay(page)) {
    // 常驻模式：侧边栏本来就在位，只重算让位
    syncPanelSpace();
    return;
  }

  // 先把「停在贴边外」这一帧真正画出来，再开始过渡；
  // 否则首帧直接从「没有面板」跳到「已在位」，看起来是凭空出现而不是滑入
  void page.offsetWidth;
  page.classList.add("sidebar-animate");
  sidebarOpenFrame = requestAnimationFrame(() => {
    sidebarOpenFrame = null;
    // 让位与滑入同一帧起步，两段过渡才能同进同退
    syncPanelSpace();
    page.classList.remove("sidebar-closing");
    page.classList.add("sidebar-visible");
    if (isMobile()) document.body.classList.add("sidebar-overlay-active");
  });
  sidebarAnimateTimer = setTimeout(
    () => page.classList.remove("sidebar-animate"),
    400,
  );
}

function closeSidebar(page) {
  if (!isSidebarOverlay(page)) {
    // 常驻模式：不走动画，侧边栏本来也不会真的消失
    page.classList.remove("sidebar-open", "sidebar-visible");
    page.classList.add("sidebar-closed");
    document.body.classList.remove("sidebar-overlay-active");
    setSidebarState(getSidebarScope(), false);
    syncPanelSpace();
    return;
  }

  // 已经收起来了，或者收起动画正在跑：别重入
  if (
    !page.classList.contains("sidebar-open") ||
    page.classList.contains("sidebar-closing")
  ) {
    return;
  }

  cancelAnimationFrame(sidebarOpenFrame);
  sidebarOpenFrame = null;
  clearTimeout(sidebarAnimateTimer);
  clearTimeout(sidebarCloseTimer);

  const token = ++sidebarCloseToken;
  const sidebar = page.querySelector(".sidebar");

  // 保留 sidebar-open：面板还在屏幕上，靠过渡滑回右侧边缘，
  // 过渡走完才切成 sidebar-closed 让它真正消失
  page.classList.add("sidebar-closing");
  page.classList.remove("sidebar-visible");
  void page.offsetWidth;
  // 让位立刻还回去，内容与面板同帧回收
  syncPanelSpace();

  let done = false;
  const finalize = () => {
    if (done || token !== sidebarCloseToken) return;
    done = true;
    clearTimeout(sidebarCloseTimer);
    page.classList.remove("sidebar-open", "sidebar-closing", "sidebar-animate");
    page.classList.add("sidebar-closed");
    document.body.classList.remove("sidebar-overlay-active");
    setSidebarState(getSidebarScope(), false);
    syncPanelSpace();
  };

  // 子元素自己的过渡也会冒泡上来，只认面板本身的 transform
  const onTransitionEnd = (event) => {
    if (event.target !== sidebar || event.propertyName !== "transform") return;
    sidebar.removeEventListener("transitionend", onTransitionEnd);
    finalize();
  };
  sidebar?.addEventListener("transitionend", onTransitionEnd);
  // 过渡没有发生（减弱动态 / 时长被跳过）时不触发 transitionend，兜一个超时
  sidebarCloseTimer = setTimeout(() => {
    sidebar?.removeEventListener("transitionend", onTransitionEnd);
    finalize();
  }, 300);
}

// 交互 handler
function handleSidebarInteraction(e) {
  const page = getSidebarPage();
  if (!page) return;

  // Toggle 按钮
  if (e.target.closest("[data-sidebar-toggle]")) {
    if (e.type === "touchstart") {
      e.preventDefault();
    }
    // 收起动画进行中面板已经「算关上」了：这时再点应当是重新打开，
    // 否则连点会卡在 closing 态上无响应
    const wasOpen =
      page.classList.contains("sidebar-open") &&
      !page.classList.contains("sidebar-closing");
    wasOpen ? closeSidebar(page) : openSidebar(page);
    saveSidebarState(!wasOpen);
    return;
  }

  // 顶栏的全部展开 / 全部折叠
  if (e.target.closest("[data-sidebar-expand-all]")) {
    if (e.type === "click") setAllSidebarSections(true);
    return;
  }
  if (e.target.closest("[data-sidebar-collapse-all]")) {
    if (e.type === "click") setAllSidebarSections(false);
    return;
  }

  // 关闭按钮（移动端）
  if (e.target.closest("[data-sidebar-close]")) {
    if (e.type === "touchstart") {
      e.preventDefault();
    }
    closeSidebar(page);
    saveSidebarState(false);
    return;
  }
  // 点侧边栏以外不关闭：面板常驻更利于边看边改，收起只走关闭按钮 / 触发按钮

  // 单个分组开合后，两颗批量按钮的可点状态跟着变
  if (e.target.closest(".sidebar")) syncSidebarGroupActions();
}
document.addEventListener("click", handleSidebarInteraction);
document.addEventListener("touchstart", handleSidebarInteraction, {
  passive: false,
});

// Turbo 生命周期
document.addEventListener("turbo:before-cache", () => {
  saveSidebar();
  unbindSidebarScrollListener();
  disconnectSidebarContentObserver();
  teardownSidebarModules();
});
document.addEventListener("turbo:load", () => {
  bindSidebarScrollListener();
  setupSidebarContentObserver();
  restoreSidebar();
  setupSidebarModules();
  // 各模块自己的开合状态由 Behavior 恢复，晚一帧才读到
  requestAnimationFrame(syncSidebarGroupActions);
});
document.addEventListener("DOMContentLoaded", () => {
  bindSidebarScrollListener();
  setupSidebarContentObserver();
  restoreSidebar();
  setupSidebarModules();
  requestAnimationFrame(syncSidebarGroupActions);
});
