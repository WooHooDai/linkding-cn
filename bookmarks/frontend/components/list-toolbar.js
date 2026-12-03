import { Behavior, registerBehavior } from "./runtime.js";
import { getCSRFToken } from "../utils/csrf.js";
import { gettext } from "../utils/i18n.js";
import { showToast } from "./toast.js";
import { refreshBookmarkList } from "../utils/list-refresh.js";

// 列表工具栏第二行（「更多」）：排序 / 分组 / 展开折叠等被拖进去的项。
// 开合状态只记在本地，不进 profile——它跟视口宽度和当下任务走，不是长期偏好。
// 默认收起：顺序可由用户自定义后，更多行是「可选的第二行」而不是默认的一行。
const EXPANDED_KEY = "ld:list-toolbar:expanded";

function readExpanded() {
  try {
    return localStorage.getItem(EXPANDED_KEY) === "true";
  } catch {
    return false;
  }
}

function writeExpanded(expanded) {
  try {
    localStorage.setItem(EXPANDED_KEY, expanded ? "true" : "false");
  } catch {}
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
    this.peeked = false;
    this.onChange = this.onChange.bind(this);
    this.onListUpdated = this.onListUpdated.bind(this);
    this.onPointerLeave = this.onPointerLeave.bind(this);
    this.init();
  }

  init() {
    this.element.addEventListener("change", this.onChange);
    // 片段刷新会重渲染列表，分组状态以容器上的 data-grouped 为准
    document.addEventListener("bookmark-list-updated", this.onListUpdated);
    this.toggle?.addEventListener("click", () => {
      this.setExpanded(!this.isExpanded());
      this.clearPeek();
    });
    // 悬浮临时展开：收起态下扫一眼第二行不用先点开
    this.toggle?.addEventListener("pointerenter", (event) => {
      if (event.pointerType === "mouse") this.peekOpen();
    });
    this.element.addEventListener("pointerleave", this.onPointerLeave);
    this.setExpanded(readExpanded(), { persist: false });
    this.syncGroupState();
  }

  destroy() {
    this.element.removeEventListener("change", this.onChange);
    this.element.removeEventListener("pointerleave", this.onPointerLeave);
    document.removeEventListener("bookmark-list-updated", this.onListUpdated);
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
    ).some((item) => {
      if (item.dataset.toolbarAction === "group_toggle") {
        return !item.querySelector(".header-group-actions[hidden]");
      }
      return !item.hasAttribute("hidden");
    });
  }

  setExpanded(expanded, { persist = true } = {}) {
    if (!this.tools || !this.toggle) return;
    const hasItems = this.toolsHasItems();
    this.toggle.hidden = !hasItems;
    this.applyVisibility(expanded && hasItems);
    this.toggle.setAttribute("aria-expanded", String(expanded && hasItems));
    this.element.classList.toggle("tools-collapsed", !(expanded && hasItems));
    if (persist) writeExpanded(expanded);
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
    this.setExpanded(this.isExpanded(), { persist: false });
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
