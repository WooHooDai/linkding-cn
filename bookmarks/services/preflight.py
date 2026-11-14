"""
快照前置守卫（Snapshot Preflight）

在启动浏览器 / SingleFile 之前，检查站点适配器的 auth 要求与凭据有效性，
避免对需要登录的站点在缺少凭据时仍生成"假成功"的 block 页快照（浪费资源）。

策略（按域名配置分层）：
1. 既无 auth 要求、也没开 precheck_health → 不做任何检查，直接放行（零开销）。
2. 需要检查时按优先级：
   a. login 型 cookie 且用户未提供任何凭据 → fail-fast（credential.missing），
      不发起任何网络请求。
   b. 快照段显式开启 precheck_health → 直接复用 health_checker 的结果
      （HEAD + GET 内容信号，即 L1 + L2），命中 blocked（登录墙 / 拦截 /
      软 404 失效页）时 fail-fast（access.blocked）。该判定与是否有凭据无关：
      失效链接、拦截页本来就与登录无关，不该因为匿名访问就跳过预检。
   c. 否则按需执行 L1（HTTP HEAD 探针）与 L2（GET 内容级验证）。
3. 校验失败 → 抛带 issue code 的 PreflightError；由调用方登记 issue 并把 Asset
   置为 STATUS_SKIPPED（区别于执行失败的 STATUS_FAILURE），不进入重试队列。

不改变现有行为：auto 型 cookie 缺失时仍走原有浏览器匿名刷新流程；
reader 模式临时快照不经过本守卫（阅读不受影响）。
"""

import logging
import re

from django.utils.translation import gettext as _

from site_adapters.services.issues import (
    CODE_ACCESS_BLOCKED,
    CODE_CREDENTIAL_INVALID,
    CODE_CREDENTIAL_MISSING,
)

logger = logging.getLogger(__name__)

_L2_MAX_BYTES = 200 * 1024
_L2_TIMEOUT = 8


class PreflightError(Exception):
    """前置守卫拦截：携带 issue code 与人类可读 reason（由调用方登记 issue）。"""

    def __init__(self, code: str, reason: str, evidence: dict | None = None):
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.evidence = evidence or {}


def snapshot_preflight(url: str, config: dict | None = None, username: str = "") -> None:
    """快照前置检查。通过返回 None；拦截时记录事件并抛 PreflightError。

    config 为 get_snapshot_config(url, username) 的解析结果。
    """
    if not config:
        return

    cookie_config = config.get("cookie") or {}
    has_auth = bool(cookie_config) or bool(config.get("auth"))
    precheck_health = bool(config.get("precheck_health"))
    if not has_auth and not precheck_health:
        # 策略 1：既无 auth 要求也没开 health 预检 → 不检测
        return

    domain_key = config.get("_domain_key") or ""
    cookie_str = config.get("_user_cookie") or ""
    cookie_type = cookie_config.get("type", "auto") if cookie_config else ""

    # 策略 2a：login 型且无凭据 → fail-fast，零网络开销
    if cookie_config and cookie_type == "login" and not cookie_str:
        raise PreflightError(
            CODE_CREDENTIAL_MISSING,
            _("This site requires a login cookie to create snapshots."),
        )

    # 策略 2b：快照段显式开启 precheck_health 时复用 health 引擎
    # （L1 HEAD + L2 内容，含 reason 文案）。与是否有凭据无关：软 404 / 拦截页
    # 跟登录无关，匿名访问时同样必须先判掉，否则会白跑浏览器并进入重试队列。
    if precheck_health:
        health = _run_health_check(url, username=username)
        if health is not None and not health.get("skipped"):
            if health.get("status") == "blocked":
                raise PreflightError(
                    CODE_ACCESS_BLOCKED,
                    health.get("reason") or _("Site blocked or requires login."),
                    evidence={"http_status": health.get("http_status")},
                )
            return

    # 策略 2c：无凭据（auto 型）→ 不做 cookie 校验，交给原有匿名浏览器流程
    if not cookie_str:
        return

    # 策略 2d：未开启 precheck_health → 自有 L1（HEAD 探针）+ 按需 L2 校验
    ok, reason = _verify_cookie(url, config, cookie_str, domain_key)
    if not ok:
        raise PreflightError(
            CODE_CREDENTIAL_INVALID,
            reason or _("Login cookie is invalid or expired."),
        )


def _run_health_check(url: str, username: str = "") -> dict | None:
    """调用 health_checker；域名未配置 health（skipped）时返回 None。"""
    try:
        from bookmarks.services.health_checker import check_url

        return check_url(url, username=username)
    except Exception as exc:
        logger.debug("Health preflight failed for %s: %s", url, exc)
        return None


def _verify_cookie(url: str, config: dict, cookie_str: str, domain_key: str):
    """自有 L1（HEAD 探针）+ 按需 L2（GET 内容校验）。返回 (ok, reason)。"""
    cookie_config = config.get("cookie") or {}
    verify = cookie_config.get("verify") or {}

    # L1：HTTP HEAD 探针（状态码 / 重定向到登录页 / Set-Cookie 清除）
    try:
        from site_adapters.services.auth.cookies import _verify_cookie_l1_probe

        l1 = _verify_cookie_l1_probe(verify, url, cookie_str, domain_key)
        if not l1.get("valid"):
            return False, _("Login cookie check failed: %s") % _brief(l1.get("reason", ""))
    except Exception as exc:
        logger.debug("L1 preflight error for %s: %s", url, exc)

    # L2：内容级验证（配置了有效/无效规则时前置执行，避免快照后才发现失效）
    cc = verify.get("content_check") or {}
    if not _has_content_rules(cc):
        return True, ""
    body = _fetch_body_preview(url, config)
    if body is None:
        return True, ""
    try:
        from site_adapters.services.auth.cookies import verify_cookie_declarative

        ctx = {
            "url": url,
            "title": _extract_title(body),
            "body_preview": _to_preview(body),
        }
        l2 = verify_cookie_declarative({"content_check": cc}, ctx)
        if not l2.get("valid"):
            return False, _("Login cookie is invalid: %s") % _brief(l2.get("reason", ""))
    except Exception as exc:
        logger.debug("L2 preflight error for %s: %s", url, exc)
    return True, ""


def _has_content_rules(cc: dict) -> bool:
    return bool(
        cc.get("valid_patterns")
        or cc.get("valid_selectors")
        or cc.get("invalid_patterns")
        or cc.get("invalid_selectors")
    )


def _fetch_body_preview(url: str, config: dict) -> str | None:
    """有界 GET（带凭据），返回页面文本前 _L2_MAX_BYTES；失败返回 None。"""
    try:
        import requests

        from bookmarks.services.website_loader import (
            build_request_cookies,
            build_request_headers,
        )

        target = config.get("_request_url") or url
        with requests.get(
            target,
            headers=build_request_headers(config),
            cookies=build_request_cookies(config),
            timeout=_L2_TIMEOUT,
            stream=True,
        ) as resp:
            if resp.status_code != 200:
                return None
            chunks = []
            size = 0
            for chunk in resp.iter_content(chunk_size=32 * 1024):
                size += len(chunk)
                chunks.append(chunk)
                if size >= _L2_MAX_BYTES:
                    break
            raw = b"".join(chunks)
            if not raw:
                return None
            encoding = resp.encoding or "utf-8"
            return raw.decode(encoding, errors="ignore")
    except Exception as exc:
        logger.debug("L2 body fetch failed for %s: %s", url, exc)
        return None


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _extract_title(html: str) -> str:
    m = _TITLE_RE.search(html)
    if not m:
        return ""
    return m.group(1).strip()[:200]


def _to_preview(html: str) -> str:
    """去除标签，返回前 2000 字符正文预览（对齐 cookie.verify 的 body_preview 语义）。"""
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    return text.strip()[:2000]


def _brief(reason: str) -> str:
    """截短内部 reason（如 'L1: invalid status 403'）。"""
    return reason[:200]
