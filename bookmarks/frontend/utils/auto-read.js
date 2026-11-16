/** 打开书签即已读：点击原站链接、打开快照、进入阅读视图都算「读过了」。
 *
 *  keepalive：点击后常常紧接整页跳转，普通请求会随文档销毁被取消。
 */
import { sendBookmarkAction } from "./bookmark-action.js";

export function markReadOnOpen(bookmarkId) {
  return sendBookmarkAction({
    bookmarkId,
    action: "mark_as_read",
    keepalive: true,
  });
}
