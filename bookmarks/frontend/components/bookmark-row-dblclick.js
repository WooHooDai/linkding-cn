/** 默认/紧凑视图：单击跳转（筛标签）、双击进入就地编辑。
 *
 * 判定用「第二次 click 的 detail」而不是 dblclick 事件：两次点击之间版面可能已经
 * 变了（描述第一下就展开、文字整体重排），此时 dblclick 的命中元素与第一下不同，
 * 甚至根本不触发。
 * 标题文字是纯链接，单击立即跳转，不给双击留口子；标题行剩下的空白没有别的语义，
 * 整个留给双击。作者相反——既要点进筛选又要能改，第一下先挂起跳转
 * （见 utils/deferred-link.js），窗口内没来第二下才跳。标签芯片同样挂起。
 */

import {
  bindDeferredFollowCancel,
  cancelDeferredFollow,
  deferFollow,
} from "../utils/deferred-link.js";

/** 作者的单击挂起窗口：作者比标签短、更容易被连点，取比 NAV_DELAY 短的窗口，
 *  再短就会吃掉慢一点的连击（第一下已经跳去筛选页，第二下就白点了） */
const AUTHOR_NAV_DELAY = 180;

/** 明确「这块不可编辑」：与「没判定出字段」(null) 分开，前者不许回退到第一下的字段 */
const NOT_EDITABLE = false;

export const bookmarkRowDblClick = {
  _initDblClickEdit() {
    // 格子行（表格视图）的双击由表格行为统一处理：同一个双击会开出两个编辑器
    if (this.element.querySelector(".cell")) return;
    bindDeferredFollowCancel();

    this.onRowClick = (event) => this._onRowClick(event);
    this.element.addEventListener("click", this.onRowClick, true);
  },

  _teardownDblClickEdit() {
    if (this.onRowClick) {
      this.element.removeEventListener("click", this.onRowClick, true);
      this.onRowClick = null;
    }
    this._firstClickField = null;
  },

  _onRowClick(event) {
    if (event.defaultPrevented || event.button !== 0) return;
    // 带修饰键是「新窗口打开」之类的系统手势，不接管
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }

    if (event.detail >= 2) {
      // 第二下按第一下记住的字段算：重排后当前落点可能已经换元素了。
      // 但判出 NOT_EDITABLE 时不许回退——第二下落回标题文字就是纯跳转
      const field = this._dblClickField(event) ?? this._firstClickField;
      if (field) {
        event.preventDefault();
        event.stopPropagation();
        cancelDeferredFollow();
        this._openEditor(field);
        return;
      }
    } else {
      this._firstClickField = this._dblClickField(event);
    }

    this._deferLinkNav(event);
  },

  _openEditor(field) {
    // 第一下已按单击语义把描述展开了：进编辑前还原，免得编辑完留个展开态
    if (field === "description") this._setDescriptionExpanded(false);
    // 双击顺带选中了词：进编辑前清掉，否则残留高亮跟着输入框一起显示
    const selection = window.getSelection?.();
    if (selection && !selection.isCollapsed) selection.removeAllRanges();
    this.startQuickEdit(field);
  },

  /** 作者链接的单击：先挂起，等双击窗口过去再跳筛选 */
  _deferLinkNav(event) {
    const authorLink = event.target.closest?.("a.author");
    if (authorLink && this.element.contains(authorLink)) {
      event.preventDefault();
      event.stopPropagation();
      deferFollow(authorLink, AUTHOR_NAV_DELAY);
      return;
    }

    const tagLink = event.target.closest?.(".tags a");
    if (tagLink && this._tagsEditable()) {
      event.preventDefault();
      event.stopPropagation();
      deferFollow(tagLink);
    }
  },

  /** 点击/双击目标 → 可编辑字段；null = 没判定出字段，NOT_EDITABLE = 明确不可编辑。
   *  笔记里的链接、待办勾选框是独立交互目标，不做转换 */
  _dblClickField(event) {
    const target = event?.target;
    if (!target?.closest) return null;
    // 编辑器自身（含标签补全）里的双击是选词，不是再进一次编辑
    if (target.closest("input, textarea, .quick-edit-tags-container")) {
      return null;
    }
    if (target.closest(".task-checkbox")) return null;

    // 标题文字只负责跳转
    if (target.closest(".title-link")) return NOT_EDITABLE;
    if (target.closest(".title .author")) return "author";
    // 标题行的剩余空白：没有链接语义，整个留给双击。
    // Safari 下标题链接被置为 pointer-events:none，文字也落在 .title 上，按坐标排除
    if (this._isTitleArea(target)) {
      return this._titleTextHit(event.clientX, event.clientY)
        ? NOT_EDITABLE
        : "title";
    }

    const link = target.closest("a");
    if (target.closest(".inline-edit-notes")) return link ? null : "notes";
    if (target.closest(".description")) {
      // 同行模式的标签芯片是筛选链接，双击不做编辑（分行模式标签另占一行，见下）
      return link?.closest(".tags") ? null : "description";
    }
    if (target.closest(".tags")) return this._tagsEditable() ? "tags" : null;
    return null;
  },

  /** 标题区里除图标、复选框、作者、链接文字以外的部分都算「标题空白」 */
  _isTitleArea(target) {
    const title = target.closest(".title");
    if (!title || !this.element.contains(title)) return false;
    return !target.closest(
      ".favicon-link, .bulk-edit-checkbox, .author, .title-link",
    );
  },

  /** 标签只在「分行」描述样式下才占独立一行，同行样式里它是描述的一部分 */
  _tagsEditable() {
    return !this.element.querySelector(".description.inline");
  },
};
