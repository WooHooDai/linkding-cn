import { Behavior, registerBehavior } from "./runtime.js";

// .header-break 只在 600px 以下参与换行（与 components.css 的断点保持一致）
const PHONE_QUERY = window.matchMedia("(max-width: 600px)");
import { getCSRFToken } from "../utils/csrf.js";
import { gettext } from "../utils/i18n.js";
import { showToast } from "./toast.js";
import { refreshBookmarkList } from "../utils/list-refresh.js";

// 列表工具栏第二行（「更多」）：排序 / 分组 / 展开折叠等被拖进去的项。
// 开合状态只记在本地，不进 profile——它跟视口宽度和当下任务走，不是长期偏好。
// 默认收起：顺序可由用户自定义后，更多行是「可选的第二行」而不是默认的一行。
// 首行放不下时尾部项会自动让位到这一行，那种「被动搬进来的项」默认摆出来，
// 免得按钮凭空消失；用户点过开合按钮之后，一切以他选的为准。
const EXPANDED_KEY = "ld:list-toolbar:expanded";

// null 表示用户还没点过开合按钮，视口变化时按需给默认值
function readExpanded() {
  try {
    const value = localStorage.getItem(EXPANDED_KEY);
    return value === null ? null : value === "true";
  } catch {
    return null;
  }
}

function writeExpanded(expanded) {
  try {
    localStorage.setItem(EXPANDED_KEY, expanded ? "true" : "false");
  } catch {}
}

// 项是否真的能被看见：随机模式的另一种形态、分组关着时的展开折叠都整个隐藏。
// 故意不看尺寸——更多行收起时里面的项照样算「有内容」，否则收起的行再也开不起来
function isItemShown(el) {
  if (el.hidden) return false;
  if (el.dataset.toolbarAction === "group_toggle") {
    return !el.querySelector(".header-group-actions[hidden]");
  }
  return true;
}

async function postPref(url, body) {
  try {
    const response = await fetch(url, {
      method: "POST",
      body,
      headers: {
        "X-CSRFToken": getCSRFToken(),
        "X-Requested-With": "XMLHttpRequest",
      },
    });
    return response.ok;
  } catch (error) {
    console.error(error);
    return false;
  }
}

async function savePref(url, field, value) {
  const body = new FormData();
  body.append("csrfmiddlewaretoken", getCSRFToken());
  body.append("form_id", "profile_quick");
  body.append("form_fields", field);
  // 布尔字段的空值不能提交（BooleanField 认不了空串），字段缺席即表示未勾选
  if (value !== "") body.append(field, value);

  return postPref(url, body);
}

class ListToolbar extends Behavior {
  constructor(element) {
    super(element);
    this.url = element.dataset.saveUrl;
    this.toggle = element.querySelector("[data-tools-toggle]");
    this.tools = element.querySelector("[data-tools-row]");
    this.primary = element.querySelector('[data-toolbar-zone="primary"]');
    // 只有主工具栏的「更多」行带 zone 标记；高亮页那行装的是筛选控件，不参与溢出下沉
    this.more = element.querySelector(
      '.header-row-tools[data-toolbar-zone="more"]',
    );
    // 由「工具管理」配置的分区，溢出下沉只改派这两行之间的临时归属
    this.zones = [];
    this.promoted = [];
    this.expandedChoice = readExpanded();
    this.rowWidth = 0;
    this.layoutFrame = null;
    this.peeked = false;
    this.onChange = this.onChange.bind(this);
    this.onListUpdated = this.onListUpdated.bind(this);
    this.onPointerLeave = this.onPointerLeave.bind(this);
    this.onOrderChanged = this.onOrderChanged.bind(this);
    this.onPhoneBreakpoint = this.onPhoneBreakpoint.bind(this);
    this.init();
  }

  init() {
    this.element.addEventListener("change", this.onChange);
    // 片段刷新会重渲染列表，分组状态以容器上的 data-grouped 为准
    document.addEventListener("bookmark-list-updated", this.onListUpdated);
    // 布局抽屉就地重排之后分区变了，溢出下沉要按新的分区重算
    document.addEventListener("ld:toolbar-order-changed", this.onOrderChanged);
    this.toggle?.addEventListener("click", () => {
      this.setExpanded(!this.isExpanded());
      this.clearPeek();
    });
    // 悬浮临时展开：收起态下扫一眼第二行不用先点开
    this.toggle?.addEventListener("pointerenter", (event) => {
      if (event.pointerType === "mouse") this.peekOpen();
    });
    this.element.addEventListener("pointerleave", this.onPointerLeave);
    this.captureZones();
    this.setExpanded(this.targetExpanded(), { persist: false });
    this.syncGroupState();
    this.observeRow();
  }

  destroy() {
    this.element.removeEventListener("change", this.onChange);
    this.element.removeEventListener("pointerleave", this.onPointerLeave);
    document.removeEventListener("bookmark-list-updated", this.onListUpdated);
    document.removeEventListener(
      "ld:toolbar-order-changed",
      this.onOrderChanged,
    );
    this.rowObserver?.disconnect();
    this.phoneQuery?.removeEventListener("change", this.onPhoneBreakpoint);
    if (this.layoutFrame !== null) cancelAnimationFrame(this.layoutFrame);
  }

  // ---------- 首行溢出：尾部项让位到「更多」行 ----------

  // 记下配置的分区：下沉只是临时改派，视口变宽要能原样搬回去
  captureZones() {
    this.zones = [];
    [this.primary, this.more].forEach((container) => {
      if (!container) return;
      Array.from(container.children).forEach((el) => {
        if (!el.hasAttribute("data-toolbar-action")) return;
        this.zones.push({
          el,
          zone: container === this.more ? "more" : "primary",
        });
      });
    });
  }

  // 窄屏靠 .header-break 把操作按钮整组推到第二行，那是有意的排版，不参与下沉
  forcedWrap() {
    const br = this.element.querySelector(".header-break");
    // .header-break 的显隐完全由 600px 断点决定，判媒体查询即可；
    // 读 computedStyle 会逼着整份文档重算样式，而这里每次列表刷新都要问一遍
    return Boolean(br) && PHONE_QUERY.matches;
  }

  // 首行放得下：搜索、操作组、开合的中心都在同一条线上；更多行本来就独占一行，不看
  rowFitsOnOneLine() {
    const children = Array.from(this.element.children).filter((el) => {
      if (el === this.tools) return false;
      if (el.classList.contains("header-break")) return false;
      return el.getClientRects().length > 0;
    });
    if (children.length < 2) return true;
    const centerOf = (el) => {
      const rect = el.getBoundingClientRect();
      return Math.round(rect.top + rect.height / 2);
    };
    const base = centerOf(children[0]);
    return children.every((el) => Math.abs(centerOf(el) - base) <= 2);
  }

  visiblePrimaryItems() {
    if (!this.primary) return [];
    return Array.from(this.primary.children).filter(
      (el) => el.hasAttribute("data-toolbar-action") && isItemShown(el),
    );
  }

  // 尾项先下沉，剩下的再判断放不放得下：一次只搬一项，少搬比多搬好
  promoteLastItem() {
    const items = this.visiblePrimaryItems();
    const last = items[items.length - 1];
    if (!last) return false;
    // 同一项的两种形态（随机模式的列表 / 单条）整组搬走，别把半个控件留在首行
    const group = Array.from(this.primary.children).filter(
      (el) => el.dataset.toolbarAction === last.dataset.toolbarAction,
    );
    group
      .slice()
      .reverse()
      .forEach((el) => {
        this.more.insertBefore(el, this.more.firstChild);
        el.dataset.toolbarZone = "more";
        this.promoted.push(el);
      });
    return true;
  }

  restorePromoted() {
    if (!this.promoted.length) return;
    this.promoted = [];
    this.zones.forEach(({ el, zone }) => {
      const target = zone === "more" && this.more ? this.more : this.primary;
      if (!target || el.parentElement === target) return;
      target.appendChild(el);
      el.dataset.toolbarZone = target === this.more ? "more" : "primary";
    });
  }

  layoutOverflow() {
    if (!this.primary || !this.more) return;
    if (this.forcedWrap()) {
      // 窄屏：分区回到配置态，换行交给 .header-break
      this.restorePromoted();
      this.setExpanded(this.targetExpanded(), { persist: false });
      return;
    }
    this.restorePromoted();
    // 一次一项地往下沉，每搬一次都要把开合摆回该有的样子：
    // 开合按钮自己也占首行的宽度，不算进它就会出现「判定放得下、实际却换行」
    let guard = 0;
    do {
      this.setExpanded(this.targetExpanded(), { persist: false });
      if (this.rowFitsOnOneLine()) break;
    } while (guard++ < 30 && this.promoteLastItem());
    this.setExpanded(this.targetExpanded(), { persist: false });
  }

  scheduleOverflowLayout() {
    if (this.layoutFrame !== null) return;
    this.layoutFrame = requestAnimationFrame(() => {
      this.layoutFrame = null;
      this.layoutOverflow();
    });
  }

  observeRow() {
    this.layoutOverflow();
    // 字体到位后按钮宽度会变，再算一次
    document.fonts?.ready?.then(() => this.layoutOverflow());
    // 视口缩放、侧边栏开合、详情面板都会改这一行的可用宽度
    this.rowWidth = Math.round(this.element.getBoundingClientRect().width);
    this.rowObserver = new ResizeObserver((entries) => {
      const width = Math.round(entries[0]?.contentRect?.width ?? 0);
      if (width === this.rowWidth) return;
      this.rowWidth = width;
      this.scheduleOverflowLayout();
    });
    this.rowObserver.observe(this.element);
    // 跨过窄屏断点会改换行方式，但行宽不一定跟着变（侧边栏同时开合时）
    this.phoneQuery = window.matchMedia("(max-width: 600px)");
    this.phoneQuery.addEventListener("change", this.onPhoneBreakpoint);
  }

  onOrderChanged() {
    this.promoted = [];
    this.captureZones();
    this.layoutOverflow();
  }

  onPhoneBreakpoint() {
    this.layoutOverflow();
  }

  // 用户点过开合按钮就听他的；没点过时，被动下沉的项先摆出来别凭空消失
  targetExpanded() {
    if (this.expandedChoice !== null) return this.expandedChoice;
    return this.promoted.length > 0 || this.wrappedActionsExist();
  }

  // 窄屏靠 .header-break 把整组操作按钮排到第二行：那一组就是这一行可收的内容。
  // 高亮页没有带 zone 的更多行，它那行的筛选控件不归这里管
  wrappedActionsExist() {
    return (
      Boolean(this.more) &&
      this.forcedWrap() &&
      this.visiblePrimaryItems().length > 0
    );
  }

  // 操作按钮在窄屏属于第二行，收起时一并隐藏——交给 CSS 按断点处理，
  // 免得视口跨断点时还要重新分配一遍。
  applyVisibility(visible) {
    if (this.tools) this.tools.hidden = !visible;
  }

  isExpanded() {
    return this.toggle?.getAttribute("aria-expanded") === "true";
  }

  // 更多行里是否有「实际能看见」的项：随机按钮关着、分组关着时的展开/折叠
  // 这类条件项不算，免得点开一个什么都没有的箭头
  toolsHasItems() {
    return Array.from(
      this.tools.querySelectorAll("[data-toolbar-action]"),
    ).some((item) => isItemShown(item));
  }

  // 能收起来的内容：更多行里的项，窄屏时还有整组排在第二行的操作按钮
  foldableContent() {
    if (this.toolsHasItems()) return true;
    return this.wrappedActionsExist();
  }

  setExpanded(expanded, { persist = true } = {}) {
    if (!this.tools || !this.toggle) return;
    const hasItems = this.foldableContent();
    this.toggle.hidden = !hasItems;
    this.applyVisibility(expanded && hasItems);
    this.toggle.setAttribute("aria-expanded", String(expanded && hasItems));
    this.element.classList.toggle("tools-collapsed", !(expanded && hasItems));
    if (persist) {
      this.expandedChoice = expanded;
      writeExpanded(expanded);
    }
  }

  peekOpen() {
    if (this.isExpanded() || !this.tools) return;
    this.peeked = true;
    this.applyVisibility(true);
    this.element.classList.add("tools-peek");
  }

  // 指针在标题/工具行内任意移动都算「还在看」，整体移出才收起
  onPointerLeave() {
    if (!this.peeked) return;
    this.clearPeek();
    if (this.isExpanded()) return;
    this.applyVisibility(false);
  }

  clearPeek() {
    this.peeked = false;
    this.element.classList.remove("tools-peek");
  }

  // 分组开关同时存在于布局抽屉与这里，两边都改同一份 profile 状态；
  // 列表换成新片段后以 data-grouped 回填控件，避免两处显示不一致。
  syncGroupState() {
    // 高亮页没有列表片段（分组在服务端渲染时已定），无需回填
    const container = document.getElementById("bookmark-list-container");
    if (!container) return;
    const grouped = container.hasAttribute("data-grouped");
    this.element
      .querySelectorAll('[data-toolbar-pref="group_by_date"]')
      .forEach((select) => (select.value = grouped ? "on" : ""));
    this.element
      .querySelectorAll(".header-group-actions")
      .forEach((actions) => (actions.hidden = !grouped));
    // 展开/折叠是条件项：分组开关变了，更多行可能从「有内容」变成「空」，重算一次
    this.setExpanded(this.targetExpanded(), { persist: false });
    // 分组开关也会改变首行的宽度占用，溢出下沉跟着重算
    this.scheduleOverflowLayout();
  }

  onListUpdated() {
    this.syncGroupState();
  }

  async saveSort(value) {
    const body = new FormData();
    body.append("csrfmiddlewaretoken", getCSRFToken());
    body.append("set_sort", value);

    const ok = await postPref(window.location.pathname, body);
    if (!ok) {
      showToast(gettext("Couldn't save settings. Please try again."), {
        tone: "error",
      });
      return;
    }

    // URL 上的 sort 是「本次覆盖」（随机按钮、bundle），会盖住刚存的偏好
    const url = new URL(window.location.href);
    if (url.searchParams.has("sort")) {
      url.searchParams.delete("sort");
      window.history.replaceState({}, "", `${url.pathname}${url.search}`);
    }
    await refreshBookmarkList({ resetPage: true });
  }

  async onChange(event) {
    const dropdown = event.target.closest("ld-dropdown");

    // 排序是「怎么看」的偏好：先落库，再按新偏好重取列表
    const sortPref = event.target.closest("[data-sort-pref]");
    if (sortPref) {
      dropdown?.close?.();
      await this.saveSort(sortPref.value);
      return;
    }

    // 排序 / 分组这类改完就走的导航：只换这一个参数，其余筛选原样带走
    const nav = event.target.closest("[data-toolbar-nav]");
    if (nav) {
      dropdown?.close?.();
      const url = new URL(window.location.href);
      url.searchParams.set(nav.dataset.toolbarNav, nav.value);
      url.searchParams.delete("page");
      if (window.Turbo) window.Turbo.visit(url.toString());
      else window.location.assign(url.toString());
      return;
    }

    const input = event.target.closest("[data-toolbar-pref]");
    if (!input) return;
    // 选项已经生效，弹层继续挡着列表没有意义
    dropdown?.close?.();

    const field = input.dataset.toolbarPref;
    const apply = input.dataset.toolbarPrefApply;
    const ok = await savePref(this.url, field, input.value);
    if (!ok) {
      showToast(gettext("Couldn't save settings. Please try again."), {
        tone: "error",
      });
      return;
    }
    // 布局抽屉里还有同一份设置，打开着的抽屉要跟着改
    document.dispatchEvent(
      new CustomEvent("ld:pref-changed", {
        detail: { field, value: input.value },
      }),
    );
    if (apply === "fragment") await refreshBookmarkList();
  }
}

registerBehavior("ld-list-toolbar", ListToolbar);
