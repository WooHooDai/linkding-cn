import { Behavior, registerBehavior } from "./runtime.js";
import Sortable from "sortablejs";
import { getCSRFToken } from "../utils/csrf.js";
import { showToast } from "./toast.js";
import { gettext } from "../utils/i18n.js";

const GROUP_ICON = "ld-icon-folder";
const LEAF_ICON = "ld-icon-filter";

function getPresetIcons() {
  return window.__ldPresetIconNames || [];
}

function getApiBaseUrl() {
  return (document.documentElement.dataset.apiBaseUrl || "/api/").replace(
    /\/$/,
    "",
  );
}

function getCsrfToken() {
  return getCSRFToken();
}

export async function patchBundle(id, payload) {
  const response = await fetch(`${getApiBaseUrl()}/bundles/${id}/`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": getCsrfToken(),
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(`Request failed: ${response.status}`);
  }
  return response.json();
}

/**
 * 图标位的三种形态（iconify 图标 / 单字符 / 占位），
 * 与 templates/bundles/icon.html 保持一致，原地编辑后视觉不跳。
 */
export function renderBundleIcon(slot, { icon, iconName, hasChildren } = {}) {
  if (!slot) return;
  slot.classList.toggle("is-placeholder", !icon && !iconName);
  if (iconName) {
    slot.textContent = "";
    const element = document.createElement("iconify-icon");
    element.setAttribute("icon", iconName);
    slot.appendChild(element);
    return;
  }
  if (icon) {
    const glyph = document.createElement("span");
    glyph.className = "bundle-icon-glyph";
    glyph.textContent = icon;
    slot.replaceChildren(glyph);
    return;
  }
  const sprite = hasChildren ? GROUP_ICON : LEAF_ICON;
  slot.innerHTML = `<svg class="bundle-icon-glyph" width="14" height="14" aria-hidden="true"><use href="#${sprite}"></use></svg>`;
}

function buildPopup({
  currentIcon,
  currentIconName,
  withCharInput,
  isGroup = false,
  onSelect,
}) {
  const popup = document.createElement("div");
  popup.className = "bundle-icon-popup";
  popup.innerHTML = `
    <input type="text" class="form-input bundle-icon-search"
           placeholder="${gettext("Search for more icons")}" autocomplete="off">
    <div class="bundle-icon-popup-grid"></div>
    ${
      withCharInput
        ? `<div class="bundle-icon-char-row">
             <span>${gettext("Custom character/emoji")}</span>
             <input type="text" class="form-input input-sm" maxlength="4">
           </div>`
        : ""
    }
  `;

  const input = popup.querySelector(".bundle-icon-search");
  const grid = popup.querySelector(".bundle-icon-popup-grid");
  const charInput = popup.querySelector(".bundle-icon-char-row input");
  if (charInput) charInput.value = currentIcon || "";
  let debounceTimer = null;

  const renderItem = (iconName) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "bundle-icon-popup-item";
    if (iconName === currentIconName) item.classList.add("is-selected");
    item.innerHTML = `<iconify-icon icon="${iconName}"></iconify-icon>`;
    item.addEventListener("mousedown", (event) => event.preventDefault());
    item.addEventListener("click", () => {
      onSelect({ icon: "", iconName });
      popup.remove();
    });
    grid.appendChild(item);
  };

  /* 前两个是「分组 / 叶子」的默认图标。它们会把对应图标显式写进 icon_name，
     否则点占位图标只会被当成“恢复默认”，看起来像选不中 */
  const renderDefault = (sprite, kind) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "bundle-icon-popup-item";
    item.dataset.defaultKind = kind;
    const defaultName = kind === "group" ? "tabler:folder" : "tabler:filter";
    if (currentIconName === defaultName) {
      item.classList.add("is-selected");
    }
    // 用和树里一致的图标位包裹，面板里的样式/尺寸与真实显示完全对齐
    item.innerHTML = `
      <span class="bundle-icon-slot is-placeholder">
        <svg class="bundle-icon-glyph" width="16" height="16" aria-hidden="true"><use href="#${sprite}"></use></svg>
      </span>`;
    item.addEventListener("mousedown", (event) => event.preventDefault());
    item.addEventListener("click", () => {
      onSelect({ icon: "", iconName: defaultName });
      popup.remove();
    });
    grid.appendChild(item);
  };

  const showPresets = () => {
    grid.textContent = "";
    renderDefault(GROUP_ICON, "group");
    renderDefault(LEAF_ICON, "leaf");
    const presets = getPresetIcons();
    if (currentIconName && !presets.includes(currentIconName)) {
      renderItem(currentIconName);
    }
    presets.forEach((iconName) => renderItem(iconName));
  };

  const searchIcons = async (query) => {
    if (!query) {
      showPresets();
      return;
    }
    grid.innerHTML = `<div class="bundle-icon-popup-hint">${gettext("Loading...")}</div>`;
    try {
      const response = await fetch(
        `https://api.iconify.design/search?query=${encodeURIComponent(query)}&limit=48`,
      );
      const data = await response.json();
      if (!data.icons || data.icons.length === 0) {
        grid.innerHTML = `<div class="bundle-icon-popup-hint">${gettext("No icons found")}</div>`;
        return;
      }
      grid.textContent = "";
      data.icons.forEach((iconName) => renderItem(iconName));
    } catch {
      grid.innerHTML = `<div class="bundle-icon-popup-hint">${gettext("Search failed")}</div>`;
    }
  };

  showPresets();

  input.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => searchIcons(input.value.trim()), 300);
  });

  if (charInput) {
    charInput.addEventListener("mousedown", (event) => event.stopPropagation());
    charInput.addEventListener("keydown", (event) => event.stopPropagation());

    const applyChar = () => {
      const value = charInput.value.trim();
      // 允许组合 emoji（多码点），但拒绝一段文字
      if (Array.from(value).length <= 4) {
        onSelect({ icon: value, iconName: "" });
      }
    };

    // 拼音输入法拼写过程中的中间串（如 "nih"）不写回图标，
    // 否则图标被反复替换，面板也跟着被重绘/关闭
    charInput.addEventListener("compositionstart", () => {
      charInput.dataset.composing = "1";
    });
    charInput.addEventListener("compositionend", () => {
      delete charInput.dataset.composing;
      applyChar();
    });
    charInput.addEventListener("input", (event) => {
      if (charInput.dataset.composing || event.isComposing) return;
      applyChar();
    });
  }

  return popup;
}

export function openBundleIconPicker(anchor, options) {
  document
    .querySelectorAll(".bundle-icon-popup")
    .forEach((popup) => popup.remove());

  const popup = buildPopup(options);
  // 挂在 body 上并用 fixed 定位：表单/列表都有滚动容器，absolute 会被裁掉
  document.body.appendChild(popup);
  const rect = anchor.getBoundingClientRect();
  const width = Math.max(300, Math.min(rect.width, 360));
  popup.style.width = `${width}px`;
  popup.style.left = `${Math.min(rect.left, window.innerWidth - width - 12)}px`;
  const estimatedHeight = 210;
  popup.style.top =
    rect.bottom + estimatedHeight > window.innerHeight
      ? `${Math.max(8, rect.top - estimatedHeight - 6)}px`
      : `${rect.bottom + 4}px`;

  const search = popup.querySelector(".bundle-icon-search");
  if (search) search.focus();

  const close = (event) => {
    if (popup.contains(event.target) || anchor.contains(event.target)) return;
    // 输入法候选窗的点击会落到 body 上：此时焦点还在面板里，别当成外部点击
    if (
      event.target === document.body &&
      document.activeElement &&
      popup.contains(document.activeElement)
    ) {
      return;
    }
    popup.remove();
    document.removeEventListener("click", close, true);
    window.removeEventListener("resize", closeAll);
    window.removeEventListener("scroll", closeOnScroll, true);
  };
  const closeAll = () => popup.remove();
  const closeOnScroll = (event) => {
    if (popup.contains(event.target)) return;
    popup.remove();
  };
  setTimeout(() => document.addEventListener("click", close, true), 0);
  window.addEventListener("resize", closeAll);
  window.addEventListener("scroll", closeOnScroll, true);
  return popup;
}

const normalizePath = (value) =>
  String(value || "")
    .trim()
    .replace(/\s+/g, " ")
    .replace(/\/+/g, "/")
    .replace(/^\/|\/$/g, "")
    .toLowerCase();

class BundlesPageBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.init();
  }

  init() {
    this.sortables = [];
    this.initDragAndDrop();
    this.initInlineEditing();
    this.initFormIconPicker();
    this.initParentPicker();
    this.initFiltersToggle();
    this.initHelpPopovers();
  }

  initDragAndDrop() {
    // 每个可容纳子项的节点各有一个子树容器，共用同一个 group 才能跨层拖拽。
    // 带筛选条件的叶子节点不渲染容器，因此天然无法成为别人的父级。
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
          // 空分组也要能接住拖拽，否则用户只能拖到有子项的节点上
          emptyInsertThreshold: 24,
          onMove: (evt) => this.onMove(evt),
          onEnd: (evt) => this.onDragEnd(evt),
        }),
      );
    });
  }

  /* 管理页：点图标 / 点名称就原地改，不用跳编辑页 */
  initInlineEditing() {
    this.element.addEventListener("click", (event) => {
      const iconButton = event.target.closest("[data-edit-icon]");
      if (iconButton) {
        event.preventDefault();
        this.startIconEdit(iconButton);
        return;
      }

      const nameButton = event.target.closest("[data-edit-name]");
      if (nameButton) {
        event.preventDefault();
        this.startNameEdit(nameButton);
      }
    });
  }

  startIconEdit(button) {
    this.clearInlineError(button);
    const row = button.closest(".bundle-tree-item");
    const slot = button.querySelector(".bundle-icon-slot");
    const hasChildren = row
      ? !!row.querySelector(".bundle-tree-children")
      : false;

    openBundleIconPicker(button, {
      currentIcon: button.dataset.icon || "",
      currentIconName: button.dataset.iconName || "",
      withCharInput: true,
      isGroup: hasChildren,
      onSelect: async ({ icon, iconName }) => {
        renderBundleIcon(slot, { icon, iconName, hasChildren });
        button.dataset.icon = icon;
        button.dataset.iconName = iconName;
        try {
          await patchBundle(button.dataset.editIcon, {
            icon,
            icon_name: iconName,
          });
        } catch {
          this.showInlineError(button);
        }
      },
    });
  }

  startNameEdit(button) {
    this.clearInlineError(button);
    const input = document.createElement("input");
    input.type = "text";
    input.value = button.dataset.name;
    input.maxLength = 256;
    input.className = "form-input input-sm bundle-tree-name-input";

    button.replaceWith(input);
    input.focus();
    input.select();

    let finished = false;
    const restore = () => {
      if (finished) return;
      finished = true;
      input.replaceWith(button);
    };
    const commit = async () => {
      if (finished) return;
      const value = input.value.trim();
      if (!value || value === button.dataset.name) {
        restore();
        return;
      }

      // 同层级不允许重名：先在本地挡一道，避免一次注定被拒的往返
      const siblings = Array.from(
        button.closest("ul")?.querySelectorAll("[data-edit-name]") || [],
      ).filter((sibling) => sibling !== button);
      const duplicated = siblings.some(
        (sibling) =>
          sibling.dataset.name.trim().toLowerCase() === value.toLowerCase(),
      );
      if (duplicated) {
        restore();
        this.showInlineError(
          button,
          gettext("A bundle with this name already exists in this level."),
          { persistent: true },
        );
        return;
      }

      finished = true;
      const previousName = button.dataset.name;
      button.dataset.name = value;
      button.textContent = value;
      input.replaceWith(button);
      try {
        await patchBundle(button.dataset.editName, { name: value });
      } catch {
        // 改名没成功就把名字改回去，红字留在这里直到用户再次操作
        button.dataset.name = previousName;
        button.textContent = previousName;
        this.showInlineError(
          button,
          gettext("A bundle with this name already exists in this level."),
          { persistent: true },
        );
      }
    };

    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        commit();
      } else if (event.key === "Escape") {
        event.preventDefault();
        restore();
      }
    });
    input.addEventListener("blur", commit);
  }

  /* 新增 / 编辑页：图标位点开同一个选择器，支持搜索图标，也支持输入单个字符 */
  initFormIconPicker() {
    const field = this.element.querySelector("[data-bundle-icon-field]");
    if (!field) return;

    const slot = field.querySelector(".bundle-icon-slot");
    const iconInput = field.querySelector('input[name="icon"]');
    const iconNameInput = field.querySelector('input[name="icon_name"]');
    if (!slot || !iconInput || !iconNameInput) return;

    slot.addEventListener("click", () => {
      openBundleIconPicker(field, {
        currentIcon: iconInput.value,
        currentIconName: iconNameInput.value,
        withCharInput: true,
        onSelect: ({ icon, iconName }) => {
          iconInput.value = icon;
          iconNameInput.value = iconName;
          renderBundleIcon(slot, { icon, iconName });
          // 图标也参与预览，改完通知 form 的 change 监听
          iconInput.dispatchEvent(new Event("change", { bubbles: true }));
        },
      });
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

      /* 菜单项里的图标位每次打开都按数据重画一遍：
         面板被挪到 body 后，个别 iconify 图标在第二次打开时会丢渲染 */
      menu.querySelectorAll("[data-parent-path]").forEach((item) => {
        // 「清空选择」用的是固定图标，不参与重画
        if (item.classList.contains("bundle-parent-clear")) return;
        const slot = item.querySelector(".bundle-icon-slot");
        if (!slot) return;
        renderBundleIcon(slot, {
          icon: item.dataset.icon || "",
          iconName: item.dataset.iconName || "",
          hasChildren: item.dataset.hasChildren === "1",
        });
      });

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

  /* 编辑页的信息图标：和通用设置页同一套 —— 点击固定展开，再点收起 */
  initHelpPopovers() {
    const wrappers = Array.from(
      this.element.querySelectorAll("[data-bundle-help]"),
    );
    if (!wrappers.length) return;

    /* 表单左栏是滚动容器，绝对定位的浮层会被裁掉；改成按按钮位置 fixed 摆放，
       同时把宽度夹在容器与视口之间，避免右溢出 */
    const positionPopover = (wrapper) => {
      const button = wrapper.querySelector("[data-bundle-help-button]");
      const popover = wrapper.querySelector(".bundle-help-popover");
      if (!button || !popover) return;

      const rect = button.getBoundingClientRect();
      // 左栏是窄容器：宽度同时受表单栏和视口限制，避免压到右边的预览
      const main = wrapper.closest("main");
      const limit = Math.min(
        window.innerWidth - 8,
        main ? main.getBoundingClientRect().right - 8 : window.innerWidth - 8,
      );
      const width = Math.max(200, Math.min(300, limit - rect.left));
      let left = rect.left;
      if (left + width > limit) left = limit - width;
      left = Math.max(8, left);

      popover.style.position = "fixed";
      popover.style.width = `${width}px`;
      popover.style.minWidth = `${Math.min(200, width)}px`;
      popover.style.maxWidth = `${width}px`;
      popover.style.left = `${left}px`;

      const height = popover.offsetHeight || 96;
      popover.style.top =
        rect.bottom + 6 + height > window.innerHeight - 8
          ? `${Math.max(8, rect.top - height - 6)}px`
          : `${rect.bottom + 6}px`;
    };

    const setOpen = (wrapper, open) => {
      wrapper.classList.toggle("is-open", open);
      wrapper.dataset.open = String(open);
      wrapper
        .querySelector("[data-bundle-help-button]")
        ?.setAttribute("aria-expanded", String(open));
      if (open) positionPopover(wrapper);
    };
    const closeAll = (except) => {
      wrappers.forEach((wrapper) => {
        if (wrapper !== except) setOpen(wrapper, false);
      });
    };

    wrappers.forEach((wrapper) => {
      const button = wrapper.querySelector("[data-bundle-help-button]");
      button?.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        const open = wrapper.classList.contains("is-open");
        closeAll(wrapper);
        setOpen(wrapper, !open);
      });
      // hover / 聚焦浮出也是 fixed 定位，同样要先算好位置
      wrapper.addEventListener("mouseenter", () => {
        if (!wrapper.classList.contains("is-open")) positionPopover(wrapper);
      });
      wrapper.addEventListener("focusin", () => positionPopover(wrapper));
    });

    document.addEventListener("click", (event) => {
      if (!(event.target instanceof Node)) return;
      if (wrappers.some((wrapper) => wrapper.contains(event.target))) return;
      closeAll();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeAll();
    });
    // 页面滚动或改窗口大小时，浮层跟着按钮走
    const repositionOpen = () => {
      wrappers
        .filter((wrapper) => wrapper.classList.contains("is-open"))
        .forEach(positionPopover);
    };
    window.addEventListener("scroll", repositionOpen, true);
    window.addEventListener("resize", repositionOpen);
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

    const refreshHint = (forcedMessage) => {
      const message = forcedMessage || conflictMessage();
      if (hint) {
        hint.hidden = !message;
        if (message) hint.textContent = message;
      }
      toggle.classList.toggle("is-error", Boolean(message));
      return Boolean(message);
    };

    toggle.addEventListener("change", () => {
      // 有子过滤器时不能开筛选：开关直接回到关闭态，只留红字说明
      if (hasChildren && toggle.checked) {
        toggle.checked = false;
        syncPanel();
        // 开关不动，只把原因写在下方红字里
        refreshHint(
          gettext(
            "This bundle has child bundles, so filter conditions cannot be turned on. Move its children out first.",
          ),
        );
        return;
      }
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

  /* 原地编辑失败时描红 + 冒一句提示；persistent 时红字留到下次操作 */
  showInlineError(element, message, { persistent = false } = {}) {
    element.classList.add("bundle-inline-error");
    if (!persistent) {
      setTimeout(() => element.classList.remove("bundle-inline-error"), 1600);
    }

    if (!message) return;
    const host = element.closest(".bundle-tree-text") || element.parentElement;
    host.querySelector("[data-inline-error]")?.remove();
    const hint = document.createElement("span");
    hint.dataset.inlineError = "1";
    hint.className = "bundle-inline-error-hint";
    hint.textContent = message;
    host.appendChild(hint);
    if (!persistent) setTimeout(() => hint.remove(), 2400);
  }

  clearInlineError(element) {
    element.classList.remove("bundle-inline-error");
    const host = element.closest(".bundle-tree-text") || element.parentElement;
    host.querySelector("[data-inline-error]")?.remove();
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

    // 子树容器自带 data-parent-id；顶层列表没有该属性，即父级为空
    form.querySelector('input[name="parent_id"]').value =
      targetList.dataset.parentId || "";
    form.querySelector('input[name="position"]').value = String(evt.newIndex);

    const moveBundleInput = form.querySelector('input[name="move_bundle"]');
    moveBundleInput.value = evt.item.dataset.bundleId;
    form.requestSubmit(moveBundleInput);
  }

  destroy() {
    this.isDestroyed = true;
    (this.sortables || []).forEach((sortable) => sortable.destroy());
    this.sortables = [];
  }
}

registerBehavior("ld-bundles-page", BundlesPageBehavior);
