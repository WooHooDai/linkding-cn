/**
 * 新建 API 令牌卡片：自动复制 + 复制按钮反馈。
 *
 * 令牌只在创建后的那一次渲染里出现，所以卡片带着 data-api-token-autocopy 出现时，
 * 直接把 key 写进剪贴板并 toast 提示，省掉用户再点一次「复制」。
 *
 * 用属性监听而不是 Behavior 初始化来触发，是因为区块是 turbo-stream morph 替换的：
 * 第二次创建时卡片节点会被原地复用，新节点插入事件不会发生，只有属性会变。
 */
import { Behavior, registerBehavior } from "./runtime.js";
import { showToast } from "./toast.js";
import { gettext } from "../utils/i18n.js";

const AUTOCOPY_ATTR = "data-api-token-autocopy";
const FEEDBACK_DURATION_MS = 2000;

// 非安全上下文（http 局域网访问）没有 navigator.clipboard，退回 execCommand
function copyWithSelection(text) {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.top = "-1000px";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch (error) {
    copied = false;
  }
  textarea.remove();
  return copied;
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
      // 权限被拒 / 标签页失焦时再试一次兜底方案
    }
  }
  return copyWithSelection(text);
}

function flashCopied(button) {
  if (!button) return;
  if (button.dataset.defaultLabel === undefined) {
    button.dataset.defaultLabel = button.textContent.trim();
  }
  button.textContent = gettext("Copied!");
  window.clearTimeout(button.__labelTimer);
  button.__labelTimer = window.setTimeout(() => {
    button.textContent = button.dataset.defaultLabel;
  }, FEEDBACK_DURATION_MS);
}

async function copyTokenFromCard(card) {
  const input = card.querySelector("[data-token-value]");
  const button = card.querySelector("[data-copy-token]");
  const token = input?.value || "";
  if (!token) {
    return;
  }

  const copied = await copyText(token);
  if (!copied) {
    // 复制失败时把 token 选中，用户可以直接 Ctrl+C
    input.focus();
    input.select();
    showToast(gettext("Copy failed"), { tone: "error" });
    return;
  }

  flashCopied(button);
  showToast(gettext("Copied!"), { tone: "success" });
}

function consumeAutoCopy() {
  const card = document.querySelector(`[${AUTOCOPY_ATTR}]`);
  if (!card) return;
  // 先摘标记再复制，避免复制失败后又被重试成死循环
  card.removeAttribute(AUTOCOPY_ATTR);
  copyTokenFromCard(card);
}

class ApiTokenCard extends Behavior {
  init() {
    this.button = this.element.querySelector("[data-copy-token]");
    this.onCopyClick = () => copyTokenFromCard(this.element);
    this.button?.addEventListener("click", this.onCopyClick);
  }

  destroy() {
    this.button?.removeEventListener("click", this.onCopyClick);
  }
}

registerBehavior("ld-api-token-card", ApiTokenCard);

// 卡片可能是插入的新节点，也可能是 morph 复用后只更新了属性，两种情况都要接住
const observer = new MutationObserver(() => consumeAutoCopy());
observer.observe(document.documentElement, {
  subtree: true,
  childList: true,
  attributes: true,
  attributeFilter: [AUTOCOPY_ATTR],
});

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", consumeAutoCopy, {
    once: true,
  });
} else {
  queueMicrotask(consumeAutoCopy);
}

// 整页刷新（非 turbo 创建流程）时同样自动复制
document.addEventListener("turbo:load", consumeAutoCopy);
