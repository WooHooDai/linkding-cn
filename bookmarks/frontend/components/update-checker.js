import { Behavior, registerBehavior } from "./runtime.js";
import { gettext } from "../utils/i18n.js";

const CHECK_INTERVAL = 24 * 60 * 60 * 1000; // 24 hours
const RETRY_INTERVAL = 60 * 60 * 1000; // 1 hour
const STORAGE_KEY = "ld:update-checker";
// 缓存结构变化时递增：旧缓存里的 release.html 可能是升级前的产物
// （例如被转义成源码的 SVG），丢掉重取一次，避免一直显示旧的坏数据。
const CACHE_VERSION = 2;

// 版本信息由服务端查（/api/release-info/），浏览器不直连 GitHub：
// 匿名 API 有频率限制，国内直连也不稳。
const RELEASE_API =
  (document.documentElement.dataset.apiBaseUrl || "/api/") + "release-info/";

// ── Storage (single key) ──

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const state = JSON.parse(raw) || {};
    if (state.v !== CACHE_VERSION) {
      // 保留"已读版本"，让红点保持已读状态；release 与检查时间清空以便立即重取
      return {
        v: CACHE_VERSION,
        dismissedVersion: state.dismissedVersion,
      };
    }
    return state;
  } catch {
    return {};
  }
}

function saveState(state) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...state, v: CACHE_VERSION }));
  } catch {
    // ignore
  }
}

// ── Versions ──

function getCurrentVersion() {
  return document.documentElement.dataset.appVersion || "";
}

function versionParts(version) {
  return String(version || "")
    .replace(/^v/i, "")
    .trim()
    .split(".")
    .map((part) => {
      const value = parseInt(part, 10);
      return Number.isNaN(value) ? 0 : value;
    });
}

function compareVersions(a, b) {
  const left = versionParts(a);
  const right = versionParts(b);
  const length = Math.max(left.length, right.length);
  for (let i = 0; i < length; i++) {
    const diff = (left[i] || 0) - (right[i] || 0);
    if (diff !== 0) return diff > 0 ? 1 : -1;
  }
  return 0;
}

function isNewer(candidate, base) {
  if (!candidate || !base) return false;
  return compareVersions(candidate, base) > 0;
}

function isSameVersion(a, b) {
  if (!a || !b) return false;
  return compareVersions(a, b) === 0;
}

function shouldCheck(state) {
  const now = Date.now();
  if (state.retryAt && now < state.retryAt) return false;
  if (!state.lastCheck) return true;
  return now - state.lastCheck > CHECK_INTERVAL;
}

// ── Network ──

async function fetchLatestRelease() {
  const resp = await fetch(RELEASE_API, { headers: { Accept: "application/json" } });
  if (!resp.ok) return null;
  const data = await resp.json();
  if (!data || !data.version) return null;
  return {
    version: data.version,
    name: data.name || data.version,
    html: data.html || "",
    url: data.url || "",
    publishedAt: data.published_at || "",
  };
}

function formatDate(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return "";
  }
}

// ── Modal ──

let activeEscapeHandler = null;

function escapeHtml(str) {
  const el = document.createElement("span");
  el.textContent = str;
  return el.innerHTML;
}

function showUpdateModal(release, onDismiss) {
  closeUpdateModal();

  const overlay = document.createElement("div");
  overlay.className = "ld-update-modal-overlay";
  overlay.innerHTML = `
    <div class="ld-update-modal">
      <div class="ld-update-modal-header">
        <h3>${escapeHtml(release.name || release.version)}</h3>
        <span class="ld-update-modal-date">${escapeHtml(formatDate(release.publishedAt))}</span>
      </div>
      <div class="ld-update-modal-body markdown">${
        release.html || `<p>${gettext("Unable to load release notes.")}</p>`
      }</div>
      <div class="ld-update-modal-footer">
        <a href="${escapeHtml(release.url)}" target="_blank" rel="noopener" class="btn btn-link">${gettext("View on GitHub")}</a>
        <button type="button" class="btn btn-primary ld-update-modal-gotit">${gettext("Got it")}</button>
      </div>
    </div>
  `;

  document.body.style.overflow = "hidden";

  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeUpdateModal();
  });

  activeEscapeHandler = (e) => {
    if (e.key === "Escape") closeUpdateModal();
  };
  document.addEventListener("keydown", activeEscapeHandler);

  overlay.querySelector(".ld-update-modal-gotit").addEventListener("click", () => {
    closeUpdateModal();
    if (onDismiss) onDismiss();
  });

  document.body.appendChild(overlay);
}

function closeUpdateModal() {
  document.querySelector(".ld-update-modal-overlay")?.remove();
  document.body.style.overflow = "";
  if (activeEscapeHandler) {
    document.removeEventListener("keydown", activeEscapeHandler);
    activeEscapeHandler = null;
  }
}

// ── Behavior ──

class UpdateCheckerBehavior extends Behavior {
  constructor(element) {
    super(element);
    this.element = element;
    this._init();
  }

  async _init() {
    this.dots = document.querySelectorAll("[ld-update-dot]");
    this.menuItems = document.querySelectorAll("[ld-update-menu-item]");
    this.state = loadState();

    this._dropStaleRelease();
    this._syncVisibility();

    // "New version" menu item click → open modal
    this.menuItems.forEach((item) => {
      const trigger = item.querySelector(".ld-update-trigger");
      if (trigger) {
        trigger.addEventListener("click", (e) => {
          e.preventDefault();
          const s = loadState();
          if (s.release) showUpdateModal(s.release, () => this._dismiss());
        });
      }
    });

    // Auto-check
    if (shouldCheck(this.state)) {
      try {
        await this._checkForUpdates();
      } catch (e) {
        console.error("[UpdateChecker]", e);
        this._scheduleRetry();
      }
    }
  }

  // 缓存的版本不高于当前版本就是过期记录（比如升过级），直接丢掉，
  // 否则「新版本」会一直挂着，直到下一次检查成功为止。
  _dropStaleRelease() {
    const { release } = this.state;
    if (release && !isNewer(release.version, getCurrentVersion())) {
      delete this.state.release;
      saveState(this.state);
    }
  }

  async _checkForUpdates() {
    const current = getCurrentVersion();
    if (!current) return;

    const release = await fetchLatestRelease();
    if (!release) {
      this._scheduleRetry();
      return;
    }

    // 只有成功查到才重置 24 小时窗口，失败走 1 小时重试
    this.state.lastCheck = Date.now();
    delete this.state.retryAt;

    if (isNewer(release.version, current)) {
      this.state.release = release;
    } else {
      delete this.state.release;
    }
    saveState(this.state);

    this._syncVisibility();
  }

  _scheduleRetry() {
    this.state.retryAt = Date.now() + RETRY_INTERVAL;
    saveState(this.state);
  }

  _syncVisibility() {
    const { release, dismissedVersion } = this.state;
    const current = getCurrentVersion();
    const hasUpdate = isNewer(release && release.version, current);
    const dotDismissed = hasUpdate && isSameVersion(release.version, dismissedVersion);

    // Dots: show when there's an update and user hasn't dismissed
    this.dots.forEach((el) => {
      el.style.display = hasUpdate && !dotDismissed ? "" : "none";
    });
    // Menu items: show whenever there's an update (until user actually updates)
    this.menuItems.forEach((el) => {
      el.style.display = hasUpdate ? "" : "none";
    });
  }

  _dismiss() {
    // Only dismiss the dots, keep menu items visible
    const { release } = this.state;
    if (release) {
      this.state.dismissedVersion = release.version;
      saveState(this.state);
    }
    this.dots.forEach((el) => {
      el.style.display = "none";
    });
  }
}

document.addEventListener("turbo:before-cache", closeUpdateModal);

registerBehavior("ld-update-checker", UpdateCheckerBehavior);
