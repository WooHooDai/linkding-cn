/**
 * 阅读进度的纯逻辑：滚动指标、位置载荷比较、版本判定、是否提示。
 *
 * 这里不碰 DOM 事件、不发请求、不读写存储，只接收普通对象，
 * 因此可以在 Node 里直接测试（见 bookmarks/tests/test_reading_progress_controller.mjs）。
 */

// 低于这个滚动距离不认为"读起来了"（对应恢复提示、远端提示的有效性门槛）
export const MIN_RESUME_SCROLL_TOP = 600;
// 进度到这个比值就认为读完了
export const AT_END_PROGRESS = 0.98;
// 距底部多少像素算读完
export const AT_END_TOLERANCE_PX = 24;
// 远端提示的最低"可见位移"：不足 1/4 视口高时视口顶部还是同一段文字
export const REMOTE_JUMP_VIEWPORT_RATIO = 0.25;
// 视口极矮时的绝对兜底
export const REMOTE_JUMP_MIN_PX = 100;

// 参与"同一个阅读位置"比较的字段。scroll_height / client_* 属于布局，不参与。
const POSITION_FIELDS = [
  "article_asset",
  "text_position_start",
  "text_quote_exact",
  "text_quote_prefix",
  "text_quote_suffix",
  "element_selector",
  "progress",
  "scroll_top",
];

export function formatProgressPercent(ratio) {
  const pct = (Number(ratio) || 0) * 100;
  return pct < 1 ? pct.toFixed(1) : String(Math.round(pct));
}

export function getScrollableHeight(el) {
  return Math.max(0, el.scrollHeight - el.clientHeight);
}

export function isAtReadingEnd(el) {
  const h = getScrollableHeight(el);
  return h <= AT_END_TOLERANCE_PX || el.scrollTop >= h - AT_END_TOLERANCE_PX;
}

export function getScrollMetrics(el) {
  const h = getScrollableHeight(el);
  const raw = h > 0 ? Math.min(1, Math.max(0, el.scrollTop / h)) : 1;
  return {
    progress: isAtReadingEnd(el) ? 1 : raw,
    scroll_top: Math.round(el.scrollTop),
    scroll_height: Math.round(el.scrollHeight),
    client_width: Math.round(el.clientWidth),
    client_height: Math.round(el.clientHeight),
  };
}

function normalizeText(value) {
  return typeof value === "string" ? value : "";
}

function normalizeNumber(value, fallback = null) {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

/**
 * 位置指纹：只保留"读到哪"的字段，并把可空字段、浮点尾差归一化。
 * 服务端回包带 id/date_modified 等额外字段，也不影响比较。
 */
export function positionSignature(payload) {
  if (!payload) return null;
  const signature = {
    article_asset: payload.article_asset == null ? null : String(payload.article_asset),
    text_position_start: normalizeNumber(payload.text_position_start),
    text_quote_exact: normalizeText(payload.text_quote_exact),
    text_quote_prefix: normalizeText(payload.text_quote_prefix),
    text_quote_suffix: normalizeText(payload.text_quote_suffix),
    element_selector: payload.element_selector
      ? JSON.stringify(payload.element_selector)
      : null,
    // 浮点比值走一次 JSON/表单往返后可能有末位差异
    progress: Math.round((normalizeNumber(payload.progress, 0) || 0) * 1e6) / 1e6,
    scroll_top: Math.round(normalizeNumber(payload.scroll_top, 0) || 0),
  };
  const ordered = {};
  for (const key of POSITION_FIELDS) ordered[key] = signature[key];
  return JSON.stringify(ordered);
}

export function isSamePosition(a, b) {
  const left = positionSignature(a);
  if (left === null) return false;
  return left === positionSignature(b);
}

/**
 * 服务端版本是否比本机基准更新。
 * 两边都是服务端时钟（base 也来自上一次服务端回包），不受客户端时间影响。
 * 没有基准时不猜：先建立基准，下一次再判断，避免"服务端落后却当成最新"。
 */
export function isNewerVersion(candidate, base) {
  if (!candidate || !base) return false;
  const next = Date.parse(candidate);
  const prev = Date.parse(base);
  if (!Number.isFinite(next) || !Number.isFinite(prev)) return false;
  return next > prev;
}

export function remoteJumpThreshold(viewportHeight) {
  const height = Number.isFinite(viewportHeight) ? viewportHeight : 0;
  return Math.max(REMOTE_JUMP_MIN_PX, Math.round(height * REMOTE_JUMP_VIEWPORT_RATIO));
}

/**
 * 是否弹出"其他设备/其他标签页有进度"的提示。
 *
 * 四个条件全部成立才提示（与关系，缺一不可）：
 *  1. 远端本身有可恢复的位置：scroll_top ≥ 600px 且没读完；
 *  2. 版本前进了：服务端记录比我最后一次确认的写入更新（即"时间上是最新的"）；
 *  3. 不是我写的：服务端位置不等于我最后发出的位置
 *     （beacon 无回执、PATCH 超时但服务端已落库，都会命中这条）；
 *  4. 跳过去看得出来：落点与当前视口的位移 ≥ 1/4 屏，且这一版还没提示过
 *     （同一版本只提示一次：自动收起或用户点 × 都记为已提示）。
 *
 * @param {object}   options
 * @param {object}   options.server            服务端进度载荷
 * @param {object}   options.lastSent          本机最后一次发出的位置载荷
 * @param {boolean}  options.isNewer           版本是否前进
 * @param {number}   options.jumpDistance      "前往"会移动的像素数，null 表示算不出来
 * @param {number}   options.viewportHeight    视口高度
 * @param {string}   options.dismissedVersion  用户关掉提示时的服务端版本
 */
export function shouldPromptRemoteProgress({
  server,
  lastSent,
  isNewer,
  jumpDistance,
  viewportHeight,
  dismissedVersion,
}) {
  if (!server) return false;
  if (!isNewer) return false;
  if ((server.progress || 0) >= AT_END_PROGRESS) return false;
  if ((server.scroll_top || 0) < MIN_RESUME_SCROLL_TOP) return false;
  if (lastSent && isSamePosition(server, lastSent)) return false;
  if (dismissedVersion && server.date_modified === dismissedVersion) return false;
  if (typeof jumpDistance !== "number" || Number.isNaN(jumpDistance)) return false;
  return jumpDistance >= remoteJumpThreshold(viewportHeight);
}
