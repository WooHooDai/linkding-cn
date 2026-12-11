import { queryBookmarkList } from "./utils/bookmark-list.js";

/** 视图可自定义快捷键行为：在列表或行的 Behavior 上实现 handleShortcut(action, event)。
 *  返回 true 表示已处理，通用逻辑不再介入。 */
function handleByView(action, event, target) {
  const list = target.closest?.("ul.bookmark-list");
  const owner = list?.__behaviors?.find(
    (b) => typeof b.handleShortcut === "function",
  );
  if (!owner) return false;
  return owner.handleShortcut(action, event, target) === true;
}

// Track mouse position for elementFromPoint lookups
let _lastMouseX = 0;
let _lastMouseY = 0;

document.addEventListener(
  "mousemove",
  (e) => {
    _lastMouseX = e.clientX;
    _lastMouseY = e.clientY;
  },
  { passive: true },
);

// 默认按键：与 UserProfile.DEFAULT_SHORTCUT_KEYS 保持一致，
// 在服务端未注入配置（如静态缓存页）时作为兜底。
// 方向键导航（↑/↓）固定不变，不参与配置。
const DEFAULT_KEYS = {
  new_bookmark: "n",
  focus_search: "s",
  quick_edit: "q",
  toggle_notes: "e",
};

function loadShortcutKeys() {
  const el = document.getElementById("ld-shortcut-keys");
  if (!el) return { ...DEFAULT_KEYS };
  try {
    const parsed = JSON.parse(el.textContent);
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_KEYS };
    return { ...DEFAULT_KEYS, ...parsed };
  } catch {
    return { ...DEFAULT_KEYS };
  }
}

// 空字符串表示禁用。
const shortcutKeys = loadShortcutKeys();
const keyByAction = {};
for (const [action, key] of Object.entries(shortcutKeys)) {
  if (key) {
    keyByAction[key] = action;
  }
}

document.addEventListener("keydown", (event) => {
  const targetNodeName = event.target.nodeName;
  const isInputTarget =
    targetNodeName === "INPUT" ||
    targetNodeName === "SELECT" ||
    targetNodeName === "TEXTAREA" ||
    event.target.isContentEditable;

  if (isInputTarget) {
    return;
  }

  // 方向键导航：固定不变
  const isArrowUp = event.key === "ArrowUp";
  const isArrowDown = event.key === "ArrowDown";
  if (isArrowUp || isArrowDown) {
    event.preventDefault();

    const items = [
      ...document.querySelectorAll("ul.bookmark-list > li[ld-bookmark-item]"),
    ];
    const path = event.composedPath();
    const currentItem = path.find((item) => items.includes(item));

    let nextItem;
    if (currentItem) {
      nextItem = isArrowUp
        ? currentItem.previousElementSibling
        : currentItem.nextElementSibling;
    } else {
      nextItem = items[0];
    }
    nextItem?.querySelector("a.title-link")?.focus();
    return;
  }

  const action = keyByAction[event.key];
  if (!action) {
    return;
  }

  if (action === "toggle_notes") {
    const list = queryBookmarkList();
    if (!list) return;

    if (handleByView(action, event, list)) return;

    const current = list.dataset.notesGlobal === "true";
    const next = !current;
    list.dataset.notesGlobal = String(next);
    list.querySelectorAll("li[ld-bookmark-item]").forEach((item) => {
      item.dataset.notesEnabled = String(next);
      item.classList.toggle("show-notes", next);
    });
    return;
  }

  if (action === "focus_search") {
    const searchInput = document.querySelector(
      ".search-token-editor, input[type='search']",
    );
    if (searchInput) {
      // 有 chip 编辑器时把光标放到末尾：裸 focus() 会落在最前面，
      // 接着打字就把新词并进第一个条件了
      const search = searchInput.closest("ld-search-autocomplete");
      if (typeof search?.focusEnd === "function") search.focusEnd();
      else searchInput.focus();
      event.preventDefault();
    }
    return;
  }

  if (action === "quick_edit") {
    const target = document.elementFromPoint(_lastMouseX, _lastMouseY);
    if (!target) return;

    const li = target.closest("li[ld-bookmark-item]");
    if (!li) return;

    if (handleByView(action, event, target)) return;

    let fieldType;
    if (target.closest(".inline-edit-notes, .toggle-notes")) {
      fieldType = "notes";
    } else if (target.closest(".tags")) {
      // 内联描述里的标签也属于 .description-container，必须先判标签
      fieldType = "tags";
    } else if (target.closest(".author")) {
      fieldType = "author";
    } else if (target.closest(".description-container")) {
      fieldType = "description";
    } else if (target.closest(".title, .title-link")) {
      fieldType = "title";
    }
    if (!fieldType) return;

    const item = li.__behaviors?.find(
      (b) => typeof b.startQuickEdit === "function",
    );
    if (item) {
      event.preventDefault();
      item.startQuickEdit(fieldType);
    }
    return;
  }

  if (action === "new_bookmark") {
    // 子路径部署（LD_CONTEXT_PATH）下 /bookmarks/new 不存在，用模板注入的地址
    window.location.assign(
      document.documentElement.dataset.newBookmarkUrl || "/bookmarks/new",
    );
  }
});
