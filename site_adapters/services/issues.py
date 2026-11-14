"""
适配器问题登记（Adapter Issues）

把散落在 preflight / health / 引擎 / 钩子 / 解析各处的失败，收敛成**一套 code**，
并保证同一 (bookmark, phase, code) 只有一条未解决记录：

- ``report(...)``：上报一次失败。已存在未解决记录则累加 occurrences、刷新 last_seen 与证据。
- ``resolve(...)``：某阶段成功（或用户更新了凭据）后关闭该阶段的未解决记录。

对外只暴露 code 与展示元数据（label / severity / retryable / advice），UI 不再
自己判断错误含义；code 之外的技术细节放 evidence，指向 execution log。
"""

import logging
from dataclasses import dataclass

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

# ── code 枚举 ──────────────────────────────────────────────────────────

CODE_CREDENTIAL_MISSING = "credential.missing"
CODE_CREDENTIAL_INVALID = "credential.invalid"
CODE_ACCESS_BLOCKED = "access.blocked"
CODE_CONTENT_NOT_FOUND = "content.not_found"
CODE_ACCESS_RATE_LIMITED = "access.rate_limited"
CODE_NETWORK_ERROR = "network.error"
CODE_NETWORK_TIMEOUT = "network.timeout"
CODE_ENGINE_FAILED = "engine.failed"
CODE_ENGINE_TIMEOUT = "engine.timeout"
CODE_ENGINE_EMPTY = "engine.empty"
CODE_ADAPTER_REJECTED = "adapter.rejected"
CODE_PARSE_EMPTY = "parse.empty"
CODE_CONTENT_TOO_LARGE = "content.too_large"
CODE_CONFIG_INVALID = "config.invalid"

ACTION_CREDENTIALS = "credentials"
ACTION_RETRY = "retry"
ACTION_CONFIG = "config"
ACTION_NONE = "none"

SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"


@dataclass(frozen=True)
class IssueSpec:
    code: str
    label: str
    severity: str
    retryable: bool
    advice: str
    action: str


SPECS: dict[str, IssueSpec] = {
    CODE_CREDENTIAL_MISSING: IssueSpec(
        CODE_CREDENTIAL_MISSING, _("Credentials required"), SEVERITY_WARNING, False,
        _("This site needs credentials before it can be fetched."), ACTION_CREDENTIALS,
    ),
    CODE_CREDENTIAL_INVALID: IssueSpec(
        CODE_CREDENTIAL_INVALID, _("Credentials invalid or expired"), SEVERITY_ERROR, False,
        _("Update the credentials for this site, then fetch again."), ACTION_CREDENTIALS,
    ),
    CODE_ACCESS_BLOCKED: IssueSpec(
        CODE_ACCESS_BLOCKED, _("Site blocked or requires login"), SEVERITY_ERROR, True,
        _("The site refused the request. Check credentials, or try again later."),
        ACTION_CREDENTIALS,
    ),
    CODE_CONTENT_NOT_FOUND: IssueSpec(
        CODE_CONTENT_NOT_FOUND, _("Page not found or removed"), SEVERITY_WARNING, False,
        _("Check whether the link still exists. If it was removed, delete the bookmark."),
        ACTION_NONE,
    ),
    CODE_ACCESS_RATE_LIMITED: IssueSpec(
        CODE_ACCESS_RATE_LIMITED, _("Rate limited by the site"), SEVERITY_WARNING, True,
        _("The site is rate limiting requests. Try again later."), ACTION_RETRY,
    ),
    CODE_NETWORK_ERROR: IssueSpec(
        CODE_NETWORK_ERROR, _("Network error"), SEVERITY_ERROR, True,
        _("The request failed before the page was fetched. Try again later."), ACTION_RETRY,
    ),
    CODE_NETWORK_TIMEOUT: IssueSpec(
        CODE_NETWORK_TIMEOUT, _("Request timed out"), SEVERITY_WARNING, True,
        _("The request timed out. Try again later."), ACTION_RETRY,
    ),
    CODE_ENGINE_FAILED: IssueSpec(
        CODE_ENGINE_FAILED, _("Snapshot engine failed"), SEVERITY_ERROR, True,
        _("The snapshot engine failed. Check the log below, then retry."), ACTION_RETRY,
    ),
    CODE_ENGINE_TIMEOUT: IssueSpec(
        CODE_ENGINE_TIMEOUT, _("Snapshot engine timed out"), SEVERITY_WARNING, True,
        _("The snapshot engine timed out. Try again, or raise its timeout."), ACTION_RETRY,
    ),
    CODE_ENGINE_EMPTY: IssueSpec(
        CODE_ENGINE_EMPTY, _("Snapshot came back empty"), SEVERITY_WARNING, True,
        _("The engine produced an empty snapshot. Try again."), ACTION_RETRY,
    ),
    CODE_ADAPTER_REJECTED: IssueSpec(
        CODE_ADAPTER_REJECTED, _("Rejected by site adapter"), SEVERITY_WARNING, False,
        _("The adapter rejected this URL on purpose. Adjust the adapter rules if this is unexpected."),
        ACTION_CONFIG,
    ),
    CODE_PARSE_EMPTY: IssueSpec(
        CODE_PARSE_EMPTY, _("No metadata or article content found"), SEVERITY_WARNING, True,
        _("Nothing could be parsed from the page. Check the adapter selectors."),
        ACTION_CONFIG,
    ),
    CODE_CONTENT_TOO_LARGE: IssueSpec(
        CODE_CONTENT_TOO_LARGE, _("Content too large"), SEVERITY_WARNING, False,
        _("The page exceeds the configured size limit. Raise the limit if needed."),
        ACTION_CONFIG,
    ),
    CODE_CONFIG_INVALID: IssueSpec(
        CODE_CONFIG_INVALID, _("Adapter configuration error"), SEVERITY_ERROR, False,
        _("The adapter configuration for this site is invalid. Fix it in the settings."),
        ACTION_CONFIG,
    ),
}

PHASES = ("metadata", "snapshot", "reader", "health", "credential")

def spec_for(code: str) -> IssueSpec:
    """未知 code（历史数据）退化为 warning，避免老数据让页面报错。"""
    return SPECS.get(code) or IssueSpec(
        code, code, SEVERITY_WARNING, True, "", ACTION_RETRY
    )


# ── 映射：现有错误来源 → code ───────────────────────────────────────────


def code_from_health(status: str | None, http_status=None) -> str | None:
    """health 五态 → code；ok/skipped 返回 None（表示应闭合）。"""
    from bookmarks import models as bookmark_models

    if status in (None, bookmark_models.HEALTH_STATUS_OK):
        return None
    if status == bookmark_models.HEALTH_STATUS_BLOCKED:
        return CODE_ACCESS_BLOCKED
    if status == bookmark_models.HEALTH_STATUS_MISSING:
        # 软 404：内容信号命中「页面不存在」类文案
        return CODE_CONTENT_NOT_FOUND
    if http_status == 429:
        return CODE_ACCESS_RATE_LIMITED
    if status in (
        bookmark_models.HEALTH_STATUS_DEAD,
        bookmark_models.HEALTH_STATUS_FAILED,
    ):
        if http_status in (404, 410):
            return CODE_CONTENT_NOT_FOUND
        return CODE_NETWORK_ERROR
    return None


def code_from_exception(exc: Exception, phase: str = "") -> tuple[str, str]:
    """异常 → (code, source)。用类名与文案判断，避免为映射引入循环依赖。"""
    name = type(exc).__name__
    text = str(exc) or ""

    if name == "PreflightError":
        return getattr(exc, "code", CODE_CREDENTIAL_MISSING), "preflight"
    if name == "SnapshotRejectedError":
        source = getattr(exc, "source", "")
        if "hook" in str(source):
            return CODE_ADAPTER_REJECTED, "adapter_hook"
        return CODE_ACCESS_BLOCKED, "health"
    if name == "ContentTypeResolutionError":
        return CODE_CONFIG_INVALID, "config"
    if name in ("PdfTooLargeError",):
        return CODE_CONTENT_TOO_LARGE, "engine"
    if "Raw snapshot content is empty" in text:
        return CODE_ENGINE_EMPTY, "engine"
    if "Timeout expired" in text:
        return CODE_ENGINE_TIMEOUT, "engine"
    if name in ("SingleFileError", "SingleFileCommandError"):
        return CODE_ENGINE_FAILED, "engine"
    if name == "RetryableMetadataError":
        return CODE_NETWORK_TIMEOUT, "http"
    if "timeout" in name.lower() or "timed out" in text.lower():
        return CODE_NETWORK_TIMEOUT, "http"
    if "429" in text:
        return CODE_ACCESS_RATE_LIMITED, "http"
    if "401" in text or "403" in text:
        return CODE_ACCESS_BLOCKED, "http"
    if name in ("ConnectionError", "HTTPError", "SSLError", "ProxyError"):
        return CODE_NETWORK_ERROR, "http"
    if phase == "metadata":
        return CODE_PARSE_EMPTY, "parse"
    return CODE_NETWORK_ERROR, "http"


# ── 上报 / 闭合 ────────────────────────────────────────────────────────


def report(
    *,
    phase: str,
    code: str,
    bookmark=None,
    owner=None,
    domain_key: str = "",
    source: str = "",
    message: str = "",
    evidence: dict | None = None,
) -> None:
    """登记一次失败。属于观测，任何异常都不应影响抓取主流程。"""
    try:
        from bookmarks.models import AdapterIssue

        owner = owner or getattr(bookmark, "owner", None)
        if owner is None:
            return
        if bookmark is not None and not domain_key:
            domain_key = _domain_key_for(bookmark)

        spec = spec_for(code)
        now = timezone.now()
        payload = {
            "severity": spec.severity,
            "source": source,
            "message": message[:2000],
            "last_seen": now,
        }
        if evidence:
            payload["evidence"] = evidence

        lookup = {
            "owner": owner,
            "bookmark": bookmark,
            "phase": phase,
            "code": code,
            "resolved_at__isnull": True,
        }
        if bookmark is None:
            lookup["domain_key"] = domain_key

        issue = AdapterIssue.objects.filter(**lookup).first()
        if issue is None:
            AdapterIssue.objects.create(
                owner=owner,
                bookmark=bookmark,
                domain_key=domain_key,
                phase=phase,
                code=code,
                severity=spec.severity,
                source=source,
                message=message[:2000],
                evidence=evidence or {},
                first_seen=now,
                last_seen=now,
            )
            return

        issue.occurrences += 1
        for field, value in payload.items():
            setattr(issue, field, value)
        issue.save(
            update_fields=["severity", "source", "message", "last_seen", "evidence", "occurrences"]
        )
    except Exception as exc:  # noqa: BLE001 - 观测失败不能影响抓取
        # 表缺失（未跑 migrate）会让上报静默失效，这类错误必须留痕，否则
        # UI 上表现为"功能消失"而日志里什么都没有。
        if _is_db_error(exc):
            logger.warning(
                "Adapter issue reporting disabled (database not migrated?): %s", exc
            )
        else:
            logger.debug("Failed to report adapter issue %s/%s: %s", phase, code, exc)


def resolve(*, phase: str, bookmark=None, owner=None, domain_key: str = "") -> None:
    """关闭某阶段的未解决记录（成功一次即视为恢复）。"""
    try:
        from bookmarks.models import AdapterIssue

        owner = owner or getattr(bookmark, "owner", None)
        if owner is None:
            return
        filters = {
            "owner": owner,
            "phase": phase,
            "resolved_at__isnull": True,
        }
        if bookmark is not None:
            filters["bookmark"] = bookmark
        elif domain_key:
            filters["domain_key"] = domain_key
        else:
            return
        AdapterIssue.objects.filter(**filters).update(resolved_at=timezone.now())
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to resolve adapter issues for %s: %s", phase, exc)


def resolve_all(*, bookmark=None, owner=None, domain_key: str = "") -> None:
    """关闭全部阶段的未解决记录（保存了新凭据之后）。"""
    for phase in PHASES:
        resolve(phase=phase, bookmark=bookmark, owner=owner, domain_key=domain_key)


# ── 阶段状态（最后一次正式抓取） ────────────────────────────────────────


def note_state(
    *,
    bookmark,
    phase: str,
    state: str,
    code: str = "",
    message: str = "",
    payload: dict | None = None,
) -> None:
    """记录某阶段最后一次正式抓取结果（每个阶段只保留一条）。

    写这条记录的只应是正式抓取：快照生成、元数据抓取、阅读生成、健康检查。
    诊断页的测试不写这里，避免把"测试"当成"抓取状态"。
    """
    try:
        from bookmarks.models import AdapterPhaseState

        AdapterPhaseState.objects.update_or_create(
            bookmark=bookmark,
            phase=phase,
            defaults={
                "state": state,
                "code": code or "",
                "message": (message or "")[:2000],
                "payload": payload or {},
                "at": timezone.now(),
            },
        )
        if state == AdapterPhaseState.STATE_OK:
            resolve(phase=phase, bookmark=bookmark)
    except Exception as exc:  # noqa: BLE001 - 观测失败不能影响抓取
        if _is_db_error(exc):
            logger.warning(
                "Adapter phase state recording disabled (database not migrated?): %s",
                exc,
            )
        else:
            logger.debug("Failed to record phase state %s/%s: %s", phase, state, exc)


# ── 查询 ───────────────────────────────────────────────────────────────


def open_issues(bookmark) -> list:
    from bookmarks.models import AdapterIssue

    return list(
        AdapterIssue.objects.filter(bookmark=bookmark, resolved_at__isnull=True).order_by(
            "-last_seen"
        )
    )


def open_issue_count(bookmark) -> int:
    from bookmarks.models import AdapterIssue

    return AdapterIssue.objects.filter(
        bookmark=bookmark, resolved_at__isnull=True
    ).count()


def issues_by_phase(bookmark) -> dict:
    result = {}
    for issue in open_issues(bookmark):
        result.setdefault(issue.phase, issue)
    return result


def primary_issue(bookmark):
    """最该先说的一条：error > warning > info，同级取最近。"""
    order = {SEVERITY_ERROR: 0, SEVERITY_WARNING: 1, SEVERITY_INFO: 2}
    issues = open_issues(bookmark)
    if not issues:
        return None
    return sorted(issues, key=lambda i: (order.get(i.severity, 9), -i.last_seen.timestamp()))[0]


# ── 元数据结果的统一登记 ────────────────────────────────────────────────


def code_from_message(text: str, phase: str = "") -> str:
    """字符串形式的失败原因（metadata.error 等）→ code。"""
    lowered = (text or "").lower()
    if not lowered:
        return CODE_PARSE_EMPTY if phase == "metadata" else CODE_NETWORK_ERROR
    if "429" in lowered or "too many requests" in lowered:
        return CODE_ACCESS_RATE_LIMITED
    if "404" in lowered or "410" in lowered or "not found" in lowered or "不存在" in lowered:
        return CODE_CONTENT_NOT_FOUND
    if "401" in lowered or "403" in lowered or "unauthorized" in lowered or "forbidden" in lowered:
        return CODE_ACCESS_BLOCKED
    if "timeout" in lowered or "timed out" in lowered:
        return CODE_NETWORK_TIMEOUT
    if phase == "metadata":
        return CODE_NETWORK_ERROR
    return CODE_NETWORK_ERROR


def note_metadata_result(bookmark, metadata, username: str = "") -> None:
    """把一次元数据抓取结果登记成 issue，或（成功时）关闭该阶段问题。

    元数据失败在 loader 内部被吞成"空元数据"，所以判定要在这里做：
    error 字段 → 有原因；全空 + 登录型缺凭据 → credential.missing；全空 → parse.empty。
    """
    try:
        values = (
            getattr(metadata, "title", None),
            getattr(metadata, "description", None),
            getattr(metadata, "author", None),
            getattr(metadata, "preview_image", None),
        )
        error = getattr(metadata, "error", None)

        if any(values):
            payload = metadata.to_dict() if hasattr(metadata, "to_dict") else {}
            note_state(
                bookmark=bookmark,
                phase="metadata",
                state="ok",
                payload={
                    "title": payload.get("title") or "",
                    "author": payload.get("author") or "",
                    "description": payload.get("description") or "",
                    "preview_image": payload.get("preview_image") or "",
                },
            )
            return

        if error:
            code = code_from_message(error, "metadata")
            report(
                phase="metadata",
                code=code,
                bookmark=bookmark,
                message=error,
            )
            note_state(
                bookmark=bookmark,
                phase="metadata",
                state="failed",
                code=code,
                message=error,
            )
            return

        if _needs_login_cookie(bookmark.url, username):
            report(
                phase="metadata",
                code=CODE_CREDENTIAL_MISSING,
                bookmark=bookmark,
                message="This site requires a login cookie to fetch metadata.",
            )
            note_state(
                bookmark=bookmark,
                phase="metadata",
                state="failed",
                code=CODE_CREDENTIAL_MISSING,
                message="This site requires a login cookie to fetch metadata.",
            )
            return

        report(
            phase="metadata",
            code=CODE_PARSE_EMPTY,
            bookmark=bookmark,
            message="No metadata could be parsed from the page.",
        )
        note_state(
            bookmark=bookmark,
            phase="metadata",
            state="failed",
            code=CODE_PARSE_EMPTY,
            message="No metadata could be parsed from the page.",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to note metadata result: %s", exc)


def _needs_login_cookie(url: str, username: str) -> bool:
    try:
        from site_adapters.services.config.resolver import get_metadata_config

        config = get_metadata_config(url, username=username) or {}
    except Exception:
        return False
    cookie = config.get("cookie") or {}
    return cookie.get("type") == "login" and not config.get("_user_cookie")


def _is_db_error(exc: Exception) -> bool:
    from django.db import DatabaseError

    return isinstance(exc, DatabaseError)


def _domain_key_for(bookmark) -> str:
    """域键优先取配置解析结果；无配置时退回 URL 主机名（保证按域闭合可用）。"""
    url = getattr(bookmark, "url", "")
    try:
        from site_adapters.services.config.resolver import get_snapshot_config

        username = bookmark.owner.username if bookmark.owner else ""
        config = get_snapshot_config(url, username=username) or {}
        domain_key = config.get("_domain_key") or ""
        if domain_key:
            return domain_key
    except Exception:
        pass
    try:
        from urllib.parse import urlparse

        return urlparse(url).hostname or ""
    except Exception:
        return ""
