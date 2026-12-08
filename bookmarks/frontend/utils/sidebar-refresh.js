// 筛选面板改条件后，侧边栏各模块的计数也要跟着变。
// 复用 /sidebar-content：它按当前 URL 的查询参数重建标签、域名、作者、摘要、
// 过滤器树，正是整页刷新时侧边栏看到的那一份，只是不重载页面骨架。
const SIDEBAR_CONTENT_URL = "/sidebar-content";
const SKIP_PARAMS = new Set([
  "page",
  "layout",
  "node_id",
  "ctx",
  "modules",
  "details",
  "view_mode",
]);

let countsSeq = 0;
let activeController = null;

function pageContext() {
  return document.querySelector("[data-ctx]")?.dataset.ctx || "active";
}

function sidebarModules(sidebar) {
  return Array.from(
    sidebar.querySelectorAll("[data-sidebar-module]"),
    (wrapper) => wrapper.dataset.sidebarModule,
  ).filter(Boolean);
}

function buildParams(modules) {
  const params = new URLSearchParams();
  for (const [key, value] of new URLSearchParams(window.location.search)) {
    if (!SKIP_PARAMS.has(key) && value) params.set(key, value);
  }
  params.set("ctx", pageContext());
  params.set("modules", modules.join(","));
  return params;
}

// 过滤器树只换计数，保留展开状态与滚动位置；其余模块整块换掉，
// 让选中态、日期区间、作者/标签顺序都跟服务端重新对齐。
function updateBundleCounts(oldWrapper, newWrapper) {
  newWrapper.querySelectorAll('[id^="bundle-total-"]').forEach((fresh) => {
    const current = oldWrapper.querySelector(`#${CSS.escape(fresh.id)}`);
    if (current) current.textContent = fresh.textContent;
  });
}

function applyModules(sidebar, html) {
  const template = document.createElement("template");
  template.innerHTML = html.trim();
  const fresh = template.content;
  for (const wrapper of sidebar.querySelectorAll("[data-sidebar-module]")) {
    const key = wrapper.dataset.sidebarModule;
    const next = fresh.querySelector(`[data-sidebar-module="${key}"]`);
    if (!next) continue;
    if (key === "bundles") updateBundleCounts(wrapper, next);
    else wrapper.innerHTML = next.innerHTML;
  }
}

export async function refreshSidebarCounts() {
  const sidebar = document.querySelector(".sidebar");
  if (!sidebar) return false;
  // 侧边栏还没打开（只有懒加载占位）时计数不可见，等它自己加载即可
  if (sidebar.querySelector("[data-sidebar-lazy-placeholder]")) return false;

  const modules = sidebarModules(sidebar);
  if (!modules.length) return false;

  const seq = ++countsSeq;
  activeController?.abort();
  const controller = new AbortController();
  activeController = controller;

  let html;
  try {
    const response = await fetch(
      `${SIDEBAR_CONTENT_URL}?${buildParams(modules).toString()}`,
      {
        credentials: "same-origin",
        cache: "no-store",
        signal: controller.signal,
      },
    );
    if (!response.ok) return false;
    html = await response.text();
  } catch (error) {
    if (error.name !== "AbortError") console.error(error);
    return false;
  }

  if (seq !== countsSeq) return false;
  applyModules(sidebar, html);
  document.dispatchEvent(new CustomEvent("bookmark-counts-updated"));
  return true;
}
