import { Behavior, registerBehavior } from "./runtime.js";
import Sortable from "sortablejs";

class BundlesPageBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.init();
  }

  init() {
    this.sortables = [];
    this.initParentPicker();
    this.initFiltersToggle();
  }

    // 每个层级各自是一个 Sortable，共用同一个 group 才能跨层拖拽
    const lists = [this.element.querySelector(".bundle-tree")];
    this.element.querySelectorAll(".bundle-tree-children").forEach((list) => {
      lists.push(list);
    });

    lists.filter(Boolean).forEach((list) => {
      this.sortables.push(
        new Sortable(list, {
          group: { name: "bundles", pull: true, put: true },
          handle: ".drag-handle",
          animation: 150,
          ghostClass: "sortable-ghost",
          fallbackOnBody: true,
          swapThreshold: 0.65,
          onEnd: (evt) => this.onDragEnd(evt),
        }),
      );
    });
  }





  /* 新增 / 编辑页：父级过滤器可从已有层级里挑，也能自己敲路径。
     面板挂 body + fixed 定位，避免被表单的滚动容器裁掉。 */
  initParentPicker() {
    const field = this.element.querySelector(".bundle-parent-field");
    if (!field) return;
    const input = field.querySelector('input[name="parent_path"]');
    const toggle = field.querySelector(".bundle-parent-toggle");
    const menu = field.querySelector(".bundle-parent-menu");
    if (!input || !toggle || !menu) return;

    let opened = false;
    const close = () => {
      if (!opened) return;
      opened = false;
      menu.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      document.removeEventListener("click", onOutside, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("wheel", onWheel, { capture: true });
    };
    const onOutside = (event) => {
      if (!menu.contains(event.target) && !field.contains(event.target)) {
        close();
      }
    };

    // 面板自己滚动时不要跟着关掉
    const onScroll = (event) => {
      if (menu.contains(event.target)) return;
      close();
    };

    /* 滚轮落在面板上时只滚面板，别把页面滚走（页面一滚面板就跟输入框错位） */
    const onWheel = (event) => {
      if (!menu.contains(event.target)) return;
      event.preventDefault();
      menu.scrollTop += event.deltaY;
    };

    /* 保存前预检：候选路径是否会撞上已有过滤器，或把父级指到带筛选的叶子上。
       这里用服务端给的全量路径（含带筛选的叶子），菜单里只列了能当父级的那部分。 */
    const nameInput = this.element.querySelector('input[name="name"]');
    const dupHint = this.element.querySelector(".bundle-dup-hint");
    const ownPath = normalizePath(field.dataset.ownPath || "");
    let existingPaths = [];
    try {
      existingPaths = JSON.parse(field.dataset.existingPaths || "[]");
    } catch {
      existingPaths = [];
    }
    existingPaths = existingPaths.map((item) => ({
      path: normalizePath(item.path),
      hasFilter: Boolean(item.has_filter),
    }));

    const candidatePath = () => {
      const name = (nameInput?.value || "").trim();
      if (!name) return "";
      const parent = normalizePath(input.value);
      return normalizePath(parent ? `${parent}/${name}` : name);
    };

    const ownSubtree = (candidate) =>
      Boolean(
        ownPath &&
        (candidate === ownPath || candidate.startsWith(`${ownPath}/`)),
      );

    /* 父级路径可以比已有层级更深（尾段会自动创建），所以要逐段回退，
       找到离它最近的已存在祖先，再判断这个祖先是否是带筛选的叶子 */
    const nearestExistingAncestor = (path) => {
      const segments = path.split("/").filter(Boolean);
      for (let length = segments.length; length >= 1; length -= 1) {
        const candidate = segments.slice(0, length).join("/");
        const entry = existingPaths.find((item) => item.path === candidate);
        if (entry) return entry;
      }
      return null;
    };

    const blockedReason = () => {
      // 父级落在带筛选条件的节点上：服务端会拒绝，先把原因说清楚（与名称无关）
      const parentPath = normalizePath(input.value);
      const parentEntry = parentPath
        ? nearestExistingAncestor(parentPath)
        : null;
      if (parentEntry?.hasFilter) {
        return {
          message: gettext(
            "This parent bundle has filter conditions and cannot hold child bundles. Convert it into a group first.",
          ),
        };
      }

      const candidate = candidatePath();
      if (!candidate || ownSubtree(candidate)) return null;
      if (existingPaths.some((item) => item.path === candidate)) {
        return {
          message: gettext(
            "A bundle with this name already exists at this level. Change the name or the parent level before saving.",
          ),
        };
      }
      return null;
    };

    const refreshDupHint = () => {
      if (!dupHint) return false;
      const reason = blockedReason();
      dupHint.hidden = !reason;
      if (reason) dupHint.textContent = reason.message;
      input.classList.toggle("is-error", Boolean(reason));
      return Boolean(reason);
    };

    nameInput?.addEventListener("input", refreshDupHint);
    input.addEventListener("input", refreshDupHint);
    refreshDupHint();

    const form = this.element.querySelector("form");
    form?.addEventListener("submit", (event) => {
      const reason = blockedReason();
      refreshDupHint();
      if (reason) {
        event.preventDefault();
        showToast(reason.message, { tone: "error" });
      }
    });

    const open = () => {
      if (opened) return;
      opened = true;
      document.body.appendChild(menu);
      menu.hidden = false;
      menu.style.position = "fixed";
      const rect = input.getBoundingClientRect();
      menu.style.width = `${Math.max(240, rect.width + toggle.offsetWidth + 6)}px`;
      const menuHeight = Math.min(menu.offsetHeight, 260);
      const below = rect.bottom + 4 + menuHeight;
      menu.style.top =
        below > window.innerHeight - 8
          ? `${Math.max(8, rect.top - menuHeight - 4)}px`
          : `${rect.bottom + 4}px`;
      menu.style.left = `${Math.min(rect.left, window.innerWidth - menu.offsetWidth - 12)}px`;
      toggle.setAttribute("aria-expanded", "true");
      document.addEventListener("click", onOutside, true);
      window.addEventListener("resize", close);
      window.addEventListener("scroll", onScroll, true);
      window.addEventListener("wheel", onWheel, {
        capture: true,
        passive: false,
      });
    };

    toggle.addEventListener("click", (event) => {
      event.preventDefault();
      opened ? close() : open();
    });

    menu.addEventListener("click", (event) => {
      const item = event.target.closest("[data-parent-path]");
      if (!item) return;
      event.preventDefault();
      input.value = item.dataset.parentPath || "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      close();
      field.appendChild(menu);
      menu.hidden = true;
    });

    this.closeParentPicker = close;
  }

  /* 编辑页：筛选条件开关决定下方条件是否生效；有子过滤器时不允许打开 */
  initFiltersToggle() {
    const section = this.element.querySelector("[data-filters-section]");
    if (!section) return;
    const toggle = section.querySelector('input[name="filters_enabled"]');
    const panel = section.querySelector("[data-filters-panel]");
    const hint = section.querySelector(".bundle-filters-hint");
    if (!toggle || !panel) return;

    const hasChildren = Number(section.dataset.hasChildren || 0) > 0;

    const conflictMessage = () =>
      hasChildren && toggle.checked
        ? gettext(
            "This bundle has child bundles, so filter conditions cannot be turned on. Move its children out first.",
          )
        : "";

    const syncPanel = () => {
      panel.hidden = !toggle.checked;
    };

    const refreshHint = () => {
      const message = conflictMessage();
      if (hint) {
        hint.hidden = !message;
        if (message) hint.textContent = message;
      }
      toggle.classList.toggle("is-error", Boolean(message));
      return Boolean(message);
    };

    toggle.addEventListener("change", () => {
      syncPanel();
      refreshHint();
    });
    syncPanel();
    if (toggle.checked) refreshHint();

    const form = this.element.querySelector("form");
    form?.addEventListener("submit", (event) => {
      const message = conflictMessage();
      if (!message) return;
      event.preventDefault();
      refreshHint();
      showToast(message, { tone: "error" });
    });
  }



  onMove(evt) {
    // 不允许把节点拖进自己或自己的子树
    if (evt.dragged && evt.to && evt.dragged.contains(evt.to)) {
      return false;
    }
    return true;
  }

  onDragEnd(evt) {
    const targetList = evt.to;
    if (!targetList) return;

    // 不允许把节点拖进自己的子树：服务端会拒绝，先在本地还原，省一次往返
    if (evt.item.contains(targetList)) {
      const reference = evt.from.children[evt.oldIndex] || null;
      evt.from.insertBefore(evt.item, reference);
      return;
    }

    const form = this.element.querySelector("form");
    if (!form) return;

    const parentItem = targetList.closest(".bundle-tree-item");
    form.querySelector('input[name="parent_id"]').value = parentItem
      ? parentItem.dataset.bundleId
      : "";
    form.querySelector('input[name="position"]').value = String(evt.newIndex);

    const moveBundleInput = form.querySelector('input[name="move_bundle"]');
    moveBundleInput.value = evt.item.dataset.bundleId;
    form.requestSubmit(moveBundleInput);
  }

  destroy() {
    (this.sortables || []).forEach((sortable) => sortable.destroy());
    this.sortables = [];
  }
}

registerBehavior("ld-bundles-page", BundlesPageBehavior);
