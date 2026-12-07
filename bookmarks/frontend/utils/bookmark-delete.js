/**
 * 可撤销删除：移到回收站 / 彻底删除。
 *
 * 两个动作都立刻发请求，撤销再发一次反向请求：
 * - 移到回收站：trash，撤销时 restore；
 * - 彻底删除：服务端只写「待删时刻」（LD_HARD_DELETE_DELAY_SEC），窗口结束
 *   由后台任务硬删；撤销时 cancel_remove。
 *
 * 窗口只是撤销入口，删不删由服务端时间决定：关页、刷新、站内跳转都不改变
 * 结果，也不再需要 pagehide + keepalive 补发那一套。
 */

import { dismissToast, showToast } from "../components/toast.js";
import { gettext } from "./i18n.js";
import { sendBookmarkAction, updateBookmarkCount } from "./bookmark-action.js";

const UNDO_MS = 5000;
const FADE_MS = 200;

const pending = new Map();

function hideRow(entry) {
  if (!entry.element) return;
  entry.element.style.transition = `opacity ${FADE_MS}ms ease`;
  entry.element.style.opacity = "0";
  entry.hideTimer = window.setTimeout(() => {
    entry.element.replaceWith(entry.placeholder);
  }, FADE_MS);
}

function showRow(entry) {
  window.clearTimeout(entry.hideTimer);
  if (!entry.element) return;
  entry.element.style.opacity = "";
  entry.element.style.transition = "";
  // 淡出动画还没结束就撤销时，节点仍在原位，只要把透明度还原
  if (entry.placeholder.parentNode) {
    entry.placeholder.replaceWith(entry.element);
  }
}

function forget(entry) {
  if (pending.get(entry.bookmarkId) === entry) {
    pending.delete(entry.bookmarkId);
  }
}

function sendUndo(entry) {
  if (entry.action === "trash") {
    return sendBookmarkAction({ bookmarkId: entry.bookmarkId, action: "restore" });
  }
  // 从主列表直接彻底删除的撤销要回到原列表；从回收站删除的撤销只清待删标记，
  // 位置本来就是回收站，不能顺手 restore
  return sendBookmarkAction({
    bookmarkId: entry.bookmarkId,
    action: "cancel_remove",
    body: { restore: !entry.fromTrash },
  });
}

function undo(entry) {
  if (pending.get(entry.bookmarkId) !== entry) return;
  forget(entry);
  dismissToast(entry.toastId);
  showRow(entry);
  updateBookmarkCount(1);

  const fail = (error) => {
    // 撤销晚到：行已被硬删任务先一步删掉，把刚放回来的行收回并说明
    if (error && error.status === 404) {
      hideRow(entry);
      updateBookmarkCount(-1);
    }
    showToast(gettext("Could not undo"), { tone: "error" });
  };

  entry.request
    .then(
      () => sendUndo(entry).catch(fail),
      // 删除请求本身失败了：服务端没有变化，撤销无需再发
      () => {},
    )
    .finally(() => entry.onUndo?.());
}

export function deleteWithUndo({ bookmarkId, action, element, onUndo }) {
  if (pending.has(bookmarkId)) return null;

  const entry = {
    bookmarkId,
    action,
    element,
    onUndo,
    // 彻底删除的撤销是否要回到原列表，取决于它是不是从回收站里删的
    fromTrash: location.pathname.includes("/trash"),
    placeholder: document.createComment("deleted-bookmark"),
    hideTimer: null,
    toastId: null,
    request: null,
  };
  pending.set(bookmarkId, entry);

  hideRow(entry);
  updateBookmarkCount(-1);

  entry.toastId = showToast(
    action === "remove"
      ? gettext("Deleted permanently")
      : gettext("Moved to trash"),
    {
      duration: UNDO_MS,
      action: { label: gettext("Undo"), onClick: () => undo(entry) },
      onTimeout: () => forget(entry),
      onClose: () => forget(entry),
    },
  );

  // 立刻发，不等窗口结束：页面随时可能被关掉，而服务端已经有确定结果
  entry.request = sendBookmarkAction({
    bookmarkId,
    action,
    keepalive: true,
  });

  entry.request.catch((error) => {
    // 已经被别处删掉了：保持移除状态即可
    if (error.status === 404) {
      forget(entry);
      dismissToast(entry.toastId);
      return;
    }
    // 用户已经撤销：行由 undo 回填，这里不要再动
    if (pending.get(entry.bookmarkId) !== entry) return;
    forget(entry);
    dismissToast(entry.toastId);
    showRow(entry);
    updateBookmarkCount(1);
    showToast(gettext("Could not delete the bookmark"), { tone: "error" });
  });

  return entry;
}
