import { Behavior, registerBehavior } from "./runtime.js";
import { refreshBookmarkList } from "../utils/list-refresh.js";
import { refreshSidebarCounts } from "../utils/sidebar-refresh.js";

// 面板里改完即生效：控件只负责写自己那个参数，静默 300ms 后一次性写进地址栏
// 并刷新列表——日期这种几秒钟里要改四次的组合条件，因此只发一次请求。
// 面板不再有「应用」，也不再「保存为默认」：要长期保留就存成过滤器。
const DEBOUNCE_MS = 300;

// 面板负责的查询参数（与地址栏同名）。排序 / 分组不在此列：
// 它们属于「怎么看」，沿用工具栏那套写入路径。
const FILTER_PARAMS = [
  "shared",
  "unread",
  "health_status",
  "date_filter_by",
  "date_filter_type",
  "date_filter_start",
  "date_filter_end",
  "date_filter_relative_string",
];

// 这些控件由工具栏行为处理（排序存 profile、分组存 profile、bundle 页走导航）
const TOOLBAR_SELECTOR = "[data-sort-pref],[data-toolbar-pref],[data-toolbar-nav]";

class SearchPreferences extends Behavior {
  constructor(element) {
    super(element);
    this.timer = null;
    this.bind();
    this.syncCreateBundleLink();
  }

  bind() {
    this.element.addEventListener("change", (event) => this.schedule(event));
    this.element.addEventListener("input", (event) => this.schedule(event));
    this.element.addEventListener("click", (event) => {
      if (!event.target.closest("[data-clear-filters]")) return;
      event.preventDefault();
      this.clear();
    });
  }

  schedule(event) {
    // 工具栏链路自己会写偏好并刷新，别跟着再发一次
    if (event.target.closest?.(TOOLBAR_SELECTOR)) return;
    const name = event.target.name;
    if (!name) return;
    if (
      !FILTER_PARAMS.includes(name) &&
      ![
        "health_filter_mode",
        "relative_filter_mode",
        "date_filter_relative_preset",
        "date_filter_relative_value",
        "date_filter_relative_unit",
      ].includes(name)
    ) {
      return;
    }

    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.apply(), DEBOUNCE_MS);
  }

  radioValue(name) {
    return this.element.querySelector(`input[name="${name}"]:checked`)?.value || "";
  }

  selectValue(selector) {
    return this.element.querySelector(selector)?.value || "";
  }

  // 面板 → 查询参数。空值表示「这个条件不生效」，对应地址栏里删掉该项
  collect() {
    // 「不限」不写进地址栏：参数缺席即默认，地址栏短一些，也不会留下
    // `shared=off` 这种看起来像筛选的项
    const shared = this.radioValue("shared");
    const unread = this.radioValue("unread");
    const params = {
      shared: shared === "off" ? "" : shared,
      unread: unread === "off" ? "" : unread,
    };

    if (this.element.querySelector("[ld-health-filter]")) {
      if (this.radioValue("health_filter_mode") === "on") {
        const values = Array.from(
          this.element.querySelectorAll('input[name="health_status"]:checked'),
        ).map((input) => input.value);
        if (values.length) params.health_status = values.join(",");
      }
    }

    const dateBy = this.selectValue('[name="date_filter_by"]');
    if (dateBy && dateBy !== "off") {
      params.date_filter_by = dateBy;
      const type = this.radioValue("date_filter_type");
      if (type) params.date_filter_type = type;

      if (type === "relative") {
        const relative = this.selectValue('[name="date_filter_relative_string"]');
        if (relative) params.date_filter_relative_string = relative;
      } else {
        const start = this.selectValue('[name="date_filter_start"]');
        const end = this.selectValue('[name="date_filter_end"]');
        if (start) params.date_filter_start = start;
        if (end) params.date_filter_end = end;
      }
    }

    return params;
  }

  async apply() {
    const url = new URL(window.location.href);
    const values = this.collect();
    for (const key of FILTER_PARAMS) {
      if (values[key]) url.searchParams.set(key, values[key]);
      else url.searchParams.delete(key);
    }
    url.searchParams.delete("page");

    const next = url.pathname + url.search;
    const current = window.location.pathname + window.location.search;
    if (next !== current) window.history.replaceState({}, "", next);

    await Promise.all([
      refreshBookmarkList({ resetPage: true }),
      refreshSidebarCounts(),
    ]);
    this.syncCreateBundleLink();
  }

  // 清除筛选：只清筛选面板负责的那些，搜索词、排序、当前过滤器都保留
  clear() {
    const url = new URL(window.location.href);
    for (const key of FILTER_PARAMS) url.searchParams.delete(key);
    url.searchParams.delete("page");
    url.searchParams.delete("layout");
    const next = url.pathname + url.search;
    // 控件状态与地址栏必须一起回到初始：原样重载比逐个复位控件更不容易错
    if (window.Turbo) window.Turbo.visit(next);
    else window.location.assign(next);
  }

  // 「存为过滤器」随时可以带走当下的全部条件，替代原来的「保存为默认」
  syncCreateBundleLink() {
    const link = this.element.querySelector("[data-create-bundle]");
    if (!link) return;
    if (!this.bundleUrl) this.bundleUrl = link.getAttribute("href") || "";
    const url = new URL(window.location.href);
    ["page", "layout", "bundle", "details"].forEach((key) =>
      url.searchParams.delete(key),
    );
    const query = url.searchParams.toString();
    link.href = query ? `${this.bundleUrl}?${query}` : this.bundleUrl;
  }
}

registerBehavior("ld-search-preferences", SearchPreferences);
