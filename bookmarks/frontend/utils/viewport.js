const VIEWPORT_HEIGHT_VAR = "--app-viewport-height";
const KEYBOARD_INSET_VAR = "--app-keyboard-inset";

// 软键盘占据的高度阈值，低于该值不认为是键盘弹出
const KEYBOARD_MIN_INSET = 80;

let started = false;
let rafId = null;

function resolveViewportHeight() {
  const visualHeight = window.visualViewport?.height;
  const innerHeight = window.innerHeight;

  if (visualHeight && visualHeight > 0) {
    return Math.round(visualHeight);
  }
  return Math.round(innerHeight);
}

// 计算软件键盘占据的高度，返回值为 0 时表示没有键盘弹出
function resolveKeyboardInset() {
  const viewport = window.visualViewport;
  if (!viewport || viewport.scale !== 1) {
    return 0;
  }
  const visibleBottom = viewport.offsetTop + viewport.height;
  const inset = Math.round(window.innerHeight - visibleBottom);
  return inset >= KEYBOARD_MIN_INSET ? inset : 0;
}

function updateViewportMetrics() {
  rafId = null;
  const root = document.documentElement;
  const height = resolveViewportHeight();
  if (height > 0) {
    root.style.setProperty(VIEWPORT_HEIGHT_VAR, `${height}px`);
  }
  root.style.setProperty(KEYBOARD_INSET_VAR, `${resolveKeyboardInset()}px`);
}

function scheduleViewportHeightVarUpdate() {
  if (rafId !== null) {
    cancelAnimationFrame(rafId);
  }
  rafId = requestAnimationFrame(updateViewportMetrics);
}

export function setupViewportHeightVar() {
  if (started || typeof window === "undefined") {
    return;
  }
  started = true;

  scheduleViewportHeightVarUpdate();
  window.addEventListener("resize", scheduleViewportHeightVarUpdate, { passive: true });
  window.addEventListener("orientationchange", scheduleViewportHeightVarUpdate, { passive: true });
  window.visualViewport?.addEventListener("resize", scheduleViewportHeightVarUpdate, {
    passive: true,
  });
  window.visualViewport?.addEventListener("scroll", scheduleViewportHeightVarUpdate, {
    passive: true,
  });
  document.addEventListener("turbo:load", scheduleViewportHeightVarUpdate);
}
