import { handleBookmarkAction } from "../utils/bookmark-action.js";
import { markReadOnOpen } from "../utils/auto-read.js";
import { deleteWithUndo } from "../utils/bookmark-delete.js";
import { gettext } from "./bookmark-row-editor.js";

/** 状态动作的逆动作：回滚时用它把整行按钮恢复回去 */
const INVERT_ACTION = {
  share: "unshare",
  unshare: "share",
  mark_as_read: "mark_as_unread",
  mark_as_unread: "mark_as_read",
};

/** 行内动作按钮（分享/已读/归档/删除）：乐观更新，失败回滚。 */
export const bookmarkRowActions = {
  // ==========================================
  // Action 按钮（分享、已读、归档、删除）
  // 采用乐观更新：先改 DOM，再发 API，失败回滚
  // ==========================================

  _initActionButtons(root = this.element) {
    // 记在实例上而不是 DOM 上：Turbo 缓存回来重建行为时要能重新接线
    this._boundActionButtons = this._boundActionButtons || new WeakSet();
    const bound = this._boundActionButtons;
    const actionButtons = root.querySelectorAll("button[data-action]");
    actionButtons.forEach((button) => {
      if (!button.dataset.action) return;
      // 表格视图的操作栏水合后会再跑一次，接过的按钮跳过
      if (bound.has(button)) return;
      bound.add(button);

      if (button.hasAttribute("ld-confirm-button")) {
        button._onConfirm = () =>
          this._executeAction(button, button.dataset.action);
      } else {
        button.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          this._executeAction(button, button.dataset.action);
        });
      }

      // 确认气泡里折叠的「彻底删除」：只对显式声明的按钮生效
      const altAction = button.getAttribute("ld-confirm-alt-action");
      if (altAction) {
        button._onAltConfirm = () => this._executeAction(button, altAction);
      }
    });
  },

  /* 打开即已读：原站 URL、最新快照、阅读视图都算（开关开启时模板才挂 data-auto-read）。
     挂在行的捕获阶段：行内部分点击（标签、作者、描述展开）会被就地编辑逻辑
     stopPropagation，冒泡阶段会漏掉。
     属性是渲染期定死的，状态却会变（手动切回未读），所以每次点击现查行的 unread 类。 */
  _initAutoRead() {
    this.onAutoReadClick = (event) => {
      const link = event.target.closest?.("a[data-auto-read]");
      if (!link || !this.element.contains(link)) return;
      if (!this.element.classList.contains("unread")) return;

      this._applyStateToRow("mark_as_read", true);
      markReadOnOpen(this.bookmarkId).catch(() =>
        this._applyStateToRow("mark_as_read", false),
      );
    };
    this.element.addEventListener("click", this.onAutoReadClick, true);
  },

  _teardownAutoRead() {
    if (!this.onAutoReadClick) return;
    this.element.removeEventListener("click", this.onAutoReadClick, true);
    this.onAutoReadClick = null;
  },

  async _executeAction(button, action) {
    // 删除走可撤销流程：行状态由它接管（淡出、保留节点、5s 窗口）
    if (action === "trash" || action === "remove") {
      deleteWithUndo({
        bookmarkId: this.bookmarkId,
        action,
        element: this.element,
      });
      return;
    }

    handleBookmarkAction({
      bookmarkId: this.bookmarkId,
      action,
      onOptimistic: () => this._applyStateToRow(action, true),
      onRollback: () => this._applyStateToRow(action, false),
    });
  },

  /* 状态可能有多处入口（状态列、悬浮工具栏、列表状态按钮），
     乐观更新必须整行同步，否则另一处的按钮会停留在旧状态 */
  _applyStateToRow(action, optimistic) {
    const isShare = action === "share" || action === "unshare";
    const isRead = action === "mark_as_read" || action === "mark_as_unread";
    const target = optimistic ? action : INVERT_ACTION[action];
    if (!target) return;

    if (isRead) {
      this.element.classList.toggle("unread", target === "mark_as_unread");
      this.element
        .querySelectorAll(
          '[data-action="mark_as_read"], [data-action="mark_as_unread"]',
        )
        .forEach((btn) =>
          this._toggleReadButton(btn, target === "mark_as_read"),
        );
    }
    if (isShare) {
      this.element
        .querySelectorAll('[data-action="share"], [data-action="unshare"]')
        .forEach((btn) => this._toggleShareButton(btn, target === "share"));
    }
  },

  // ---- 图标 / 文案替换 ----

  _setIcon(button, href) {
    const oldUse = button.querySelector("svg.action-icon use");
    if (oldUse) {
      const newUse = document.createElementNS(
        "http://www.w3.org/2000/svg",
        "use",
      );
      newUse.setAttribute("href", href);
      oldUse.replaceWith(newUse);
    }
  },

  /* 文字模式的按钮没有 svg，只靠文案表达状态：模板把「另一种状态」的文案放在
     data-toggle-label 上，这里把两份文案对调（回滚时再对调一次即还原） */
  _setLabel(button) {
    if (button.querySelector("svg.action-icon")) return;
    const next = button.dataset.toggleLabel;
    if (!next) return;
    button.dataset.toggleLabel = button.textContent.trim();
    button.textContent = next;
  },

  _toggleShareButton(button, isShared) {
    this._setIcon(button, isShared ? "#ld-icon-share" : "#ld-icon-share-x");
    this._setLabel(button);
    button.name = isShared ? "unshare" : "share";
    button.dataset.action = isShared ? "unshare" : "share";
    button.title = isShared ? gettext("Shared") : gettext("Share");
    // 确认文案跟着按钮语义走，否则点过一次后再点会弹出去向相反的问题
    if (button.hasAttribute("ld-confirm-question")) {
      button.setAttribute(
        "ld-confirm-question",
        isShared ? gettext("Unshare?") : gettext("Share?"),
      );
    }
  },

  _toggleReadButton(button, isRead) {
    this._setIcon(button, isRead ? "#ld-icon-read-check" : "#ld-icon-unread-x");
    this._setLabel(button);
    button.dataset.action = isRead ? "mark_as_unread" : "mark_as_read";
    button.title = isRead ? gettext("Mark as unread") : gettext("Mark as read");
    this.element.classList.toggle("unread", !isRead);
  },
};
