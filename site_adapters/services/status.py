"""
适配器状态组装（Adapter Status）

数据源是 ``AdapterPhaseState``：每阶段只保留**最后一次正式抓取**的结果。
诊断页的测试不写入，因此这里不需要历史、去重或清理。

- ``build_fetch_status(bookmark)``：弹窗「抓取状态」chip 与浮层。
  只看元数据 / 快照 / 阅读页；健康检查已有独立 chip。
- ``build_diagnostics(bookmark)``：诊断页。抓取状态表、认证凭据、适配器信息。
"""

import logging
from urllib.parse import urlparse

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _runtime
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

FETCH_PHASES = ("metadata", "snapshot", "reader")
CREDENTIAL_SECTIONS = ("health", "metadata", "snapshot", "reader")

PHASE_LABELS = {
    "health": _("Health check"),
    "metadata": _("Metadata"),
    "snapshot": _("Snapshot"),
    "reader": _("Reader mode"),
}

# 我们自己生成的原因文案：写入时是英文，展示时按当前语言翻译
_KNOWN_MESSAGES = (
    "No metadata could be parsed.",
    "No metadata could be parsed from the page.",
    "No article content could be parsed.",
    "Snapshot came back empty.",
    "Snapshots are disabled by the adapter.",
    "No snapshot available for reader mode.",
    "This site requires a login cookie to fetch metadata.",
)


# ── 弹窗：抓取状态 ──────────────────────────────────────────────────────


def build_fetch_status(bookmark) -> dict:
    """三个阶段的状态聚合：none（都没有）/ ok（有记录且都成功）/ failed。"""
    states = _phase_states(bookmark)
    phases = []
    for phase in FETCH_PHASES:
        resolved = _resolve_phase(bookmark, phase, states.get(phase))
        if resolved is None:
            phases.append(
                {"key": phase, "label": str(PHASE_LABELS[phase]), "state": "none"}
            )
        else:
            state, at, message = resolved
            phases.append(
                {
                    "key": phase,
                    "label": str(PHASE_LABELS[phase]),
                    "state": state,
                    "when": _ts_display(at),
                    "reason": _localize(message),
                }
            )

    recorded = [item for item in phases if item["state"] != "none"]
    if not recorded:
        overall = "none"
    elif any(item["state"] != "ok" for item in recorded):
        overall = "failed"
    else:
        overall = "ok"
    return {"state": overall, "phases": phases}


def _resolve_phase(bookmark, phase: str, state_row):
    """阶段结果：优先状态表；缺失时退回产物状态与未解决问题。

    worker 还没跑到新代码（状态表不会写）时，产物（skipped/failure 资产）与
    issue 才是事实来源，不能让「已跳过」显示成「未抓取」。
    """
    if state_row is not None:
        return (
            "ok" if state_row.state == "ok" else "failed",
            state_row.at,
            state_row.message,
        )

    from bookmarks.models import AdapterIssue, BookmarkAsset

    asset_type = {
        "snapshot": BookmarkAsset.TYPE_SNAPSHOT,
        "reader": BookmarkAsset.TYPE_ARTICLE,
    }.get(phase)
    if asset_type:
        asset = (
            bookmark.bookmarkasset_set.filter(asset_type=asset_type)
            .order_by("-date_created")
            .first()
        )
        if asset is not None:
            if asset.status == BookmarkAsset.STATUS_COMPLETE:
                return "ok", asset.date_created, ""
            if asset.status in (
                BookmarkAsset.STATUS_FAILURE,
                BookmarkAsset.STATUS_SKIPPED,
            ):
                issue = (
                    AdapterIssue.objects.filter(
                        bookmark=bookmark, phase=phase, resolved_at__isnull=True
                    )
                    .order_by("-last_seen")
                    .first()
                )
                return (
                    "failed",
                    asset.date_created,
                    issue.message if issue else "",
                )

    issue = (
        AdapterIssue.objects.filter(
            bookmark=bookmark, phase=phase, resolved_at__isnull=True
        )
        .order_by("-last_seen")
        .first()
    )
    if issue is not None:
        return "failed", issue.last_seen, issue.message
    return None


def _phase_states(bookmark) -> dict:
    from bookmarks.models import AdapterPhaseState

    if bookmark is None:
        return {}
    return {
        item.phase: item
        for item in AdapterPhaseState.objects.filter(
            bookmark=bookmark, phase__in=FETCH_PHASES
        )
    }


def format_duration(ms) -> str:
    """满 1 秒改用 s，保留一位小数并去掉多余的 .0。"""
    try:
        value = int(ms or 0)
    except (TypeError, ValueError):
        return ""
    if value >= 1000:
        seconds = f"{value / 1000:.1f}".rstrip("0").rstrip(".")
        return f"{seconds}s"
    return f"{value}ms"


def from_test_steps(steps: list, bookmark_id: int) -> list:
    """把一次同步测试的 steps 整理成与「抓取状态」相同的区块结构。"""
    phases = []
    for step in steps:
        phase_key = step.get("phase", "")
        ok = step.get("state") == "ok"
        detail = step.get("detail") or {}
        state = "ok" if ok else "fail"
        phase = {
            "key": phase_key,
            "label": str(PHASE_LABELS.get(phase_key, phase_key)),
            "state": state,
            "state_class": state,
            "state_text": detail.get("status") or state,
            "when": "",
            "duration": format_duration(step.get("duration_ms")),
            "reason": "" if ok else (step.get("reason") or ""),
            "fields": [],
            "links": [],
        }
        if ok and phase_key == "health":
            if detail.get("http_status"):
                phase["fields"].append(
                    {"label": "http_status", "value": f"HTTP {detail['http_status']}"}
                )
        elif ok and phase_key == "metadata":
            phase["fields"] = [
                {"label": str(_("Title")), "value": detail.get("title") or ""},
                {"label": str(_("Author")), "value": detail.get("author") or ""},
                {"label": str(_("Description")), "value": detail.get("description") or ""},
                {
                    "label": str(_("Preview image")),
                    "value": detail.get("preview_image") or "",
                    "preview": True,
                },
            ]
        elif ok and phase_key == "snapshot" and detail.get("filename"):
            phase["links"] = [
                {
                    "label": str(_("HTML snapshot")),
                    "url": reverse(
                        "linkding:bookmarks.diagnostics_temp",
                        args=[bookmark_id, detail["filename"]],
                    ),
                }
            ]
        elif ok and phase_key == "reader" and detail.get("filename"):
            phase["links"] = [
                {
                    "label": str(_("HTML reader page")),
                    "url": reverse(
                        "linkding:bookmarks.diagnostics_temp",
                        args=[bookmark_id, detail["filename"]],
                    ),
                },
                {
                    "label": str(_("Reader view")),
                    "url": reverse(
                        "linkding:bookmarks.diagnostics_reader",
                        args=[bookmark_id, detail["filename"]],
                    ),
                },
            ]
        phases.append(phase)
    return phases


# ── 诊断页 ─────────────────────────────────────────────────────────────


def build_diagnostics(
    bookmark, username: str = "", show_local_adapter: bool = False
) -> dict:
    from bookmarks.models import AdapterPhaseState, BookmarkAsset

    url = bookmark.url
    config_view = _config_view(url)
    adapter = dict(config_view["adapter"])
    adapter["is_remote"] = adapter["source"].startswith(("http://", "https://"))
    adapter["address"] = adapter["source"]
    adapter["show_address"] = bool(adapter["source"]) and (
        adapter["is_remote"] or show_local_adapter
    )

    states = {
        item.phase: item for item in AdapterPhaseState.objects.filter(bookmark=bookmark)
    }
    metadata_state = states.get("metadata")
    metadata_payload = (metadata_state.payload or {}) if metadata_state else {}
    metadata_when = _ts_display(metadata_state.at) if metadata_state else ""
    metadata_resolved = _resolve_phase(bookmark, "metadata", metadata_state)

    snapshot = _last_asset(bookmark, BookmarkAsset.TYPE_SNAPSHOT)
    article = _last_asset(bookmark, BookmarkAsset.TYPE_ARTICLE)

    phases = [_health_phase(bookmark)]

    metadata_phase = _phase_shell(
        "metadata", _("Metadata"), metadata_resolved
    )
    metadata_phase["when"] = metadata_when or metadata_phase["when"]
    if metadata_phase["state"] != "ok":
        metadata_phase["reason"] = metadata_phase["reason"] or _localize(
            metadata_state.message if metadata_state else ""
        )
    else:
        metadata_phase["fields"] = [
            {"label": str(_("Title")), "value": metadata_payload.get("title") or ""},
            {"label": str(_("Author")), "value": metadata_payload.get("author") or ""},
            {
                "label": str(_("Description")),
                "value": metadata_payload.get("description") or "",
            },
            {
                "label": str(_("Preview image")),
                "value": metadata_payload.get("preview_image") or "",
                "preview": True,
            },
        ]
    phases.append(metadata_phase)

    snapshot_phase = _phase_shell(
        "snapshot", _("Snapshot"), _resolve_phase(bookmark, "snapshot", states.get("snapshot"))
    )
    if snapshot_phase["state"] == "ok" and snapshot is not None:
        snapshot_phase["links"] = [
            {
                "label": str(_("HTML snapshot")),
                "url": reverse("linkding:assets.view", args=[snapshot.id]),
            }
        ]
    phases.append(snapshot_phase)

    reader_phase = _phase_shell(
        "reader", _("Reader mode"), _resolve_phase(bookmark, "reader", states.get("reader"))
    )
    if reader_phase["state"] == "ok" and article is not None:
        reader_phase["links"] = [
            {
                "label": str(_("HTML reader page")),
                "url": reverse("linkding:assets.view", args=[article.id]),
            },
            {
                "label": str(_("Reader view")),
                "url": reverse("linkding:bookmarks.read", args=[bookmark.id]),
            },
        ]
    phases.append(reader_phase)

    return {
        "bookmark_id": bookmark.id,
        "url": url,
        "domain_key": config_view["domain_key"],
        "hostname": urlparse(url).hostname or "",
        "route_key": config_view["route_key"],
        "adapter": adapter,
        "matched": config_view["matched"],
        "merged_config": config_view["merged_config"],
        "phases": phases,
        "credentials": _credential_rows(url, username, config_view["domain_key"]),
    }


def _phase_shell(key: str, label, resolved) -> dict:
    if resolved is None:
        state, when, reason = "none", "", ""
    else:
        raw_state, at, message = resolved
        state = "ok" if raw_state == "ok" else "fail"
        when = _ts_display(at)
        reason = "" if state == "ok" else _localize(message)
    return {
        "key": key,
        "label": str(label),
        "state": state,
        "state_class": state,
        "state_text": (
            "ok" if state == "ok" else "fail" if state == "fail" else str(_("Not fetched"))
        ),
        "when": when,
        "reason": reason,
        "fields": [],
        "links": [],
    }


def _health_phase(bookmark) -> dict:
    details = getattr(bookmark, "health_details", None) or {}
    status = getattr(bookmark, "health_status", None) or ""
    reason = _localize(details.get("reason", "") or "")
    http_status = details.get("http_status")
    checked_at = details.get("checked_at", "")
    ok = status == "ok"
    if not status:
        state = "none"
    elif ok:
        state = "ok"
    else:
        state = "fail"
    if ok and http_status:
        reason = f"HTTP {http_status}"
    return {
        "key": "health",
        "label": str(PHASE_LABELS["health"]),
        "state": state,
        "state_class": state,
        "state_text": status or str(_("Not fetched")),
        "when": _ts_display(_parse_iso(checked_at)) if checked_at else "",
        "reason": reason,
        "fields": [],
        "links": [],
        "http_status": http_status,
        "raw_status": status,
    }


def _health_row(bookmark) -> dict:
    details = getattr(bookmark, "health_details", None) or {}
    status = getattr(bookmark, "health_status", None) or ""
    reason = details.get("reason", "") or ""
    http_status = details.get("http_status")
    checked_at = details.get("checked_at", "")
    ok = status == "ok"
    if ok:
        value = f"HTTP {http_status}" if http_status else str(_("Link healthy"))
    else:
        value = _localize(reason)
    return {
        "key": "health",
        "label": str(PHASE_LABELS["health"]),
        "state": status or "none",
        "when": _ts_display(_parse_iso(checked_at)) if checked_at else "",
        "value": value,
        "reason": "" if ok else value,
    }


def _last_asset(bookmark, asset_type):
    from bookmarks.models import BookmarkAsset

    return (
        bookmark.bookmarkasset_set.filter(
            asset_type=asset_type, status=BookmarkAsset.STATUS_COMPLETE
        )
        .order_by("-date_created")
        .first()
    )


# ── 认证凭据 ───────────────────────────────────────────────────────────


def _credential_rows(url: str, username: str, domain_key: str) -> list:
    """声明凭据来自适配器需求接口（按段），当前凭据读该账号的实际凭据。"""
    from site_adapters.services.auth.credentials import (
        get_auth_requirements_for_domain_key,
    )
    from site_adapters.services.config.resolver import (
        get_health_config,
        get_metadata_config,
        get_reader_config,
        get_snapshot_config,
    )

    getters = {
        "health": get_health_config,
        "metadata": get_metadata_config,
        "snapshot": get_snapshot_config,
        "reader": get_reader_config,
    }
    requirements = {}
    if domain_key:
        try:
            requirements = get_auth_requirements_for_domain_key(domain_key) or {}
        except Exception as exc:
            logger.debug("Auth requirements failed for %s: %s", domain_key, exc)
    sections = requirements.get("sections") or {}

    hostname = urlparse(url).hostname or ""
    rows = []
    for section in CREDENTIAL_SECTIONS:
        try:
            config = getters[section](url, username=username) or {}
        except Exception as exc:
            logger.debug("Credential config failed for %s: %s", section, exc)
            config = {}
        rows.append(
            {
                "section": str(PHASE_LABELS[section]),
                "declared": _declared_credentials(sections.get(section) or {}),
                "current": _current_credentials(config, username, hostname),
            }
        )
    return rows


def _declared_credentials(block: dict) -> str:
    parts = []
    if block.get("cookie"):
        cookie_type = block.get("cookie_type") or "auto"
        parts.append(f"{cookie_type} cookie")
    headers = block.get("headers") or []
    if headers:
        parts.append("header: " + ", ".join(headers))
    if block.get("oauth2"):
        parts.append("oauth2")
    if block.get("basic_auth"):
        parts.append("basic auth")
    return " · ".join(parts) if parts else str(_("Not declared"))


def _current_credentials(config: dict, username: str, hostname: str) -> str:
    if not username or not hostname:
        return str(_("None"))
    scope = config.get("_effective_cookie_scope") or ""
    parts = []
    try:
        from site_adapters.services.auth.credentials import (
            get_best_basic_auth,
            get_best_headers,
            get_best_token,
            get_shared_cookie,
            get_user_cookie,
        )

        user_cookie, _state = get_user_cookie(
            username=username, hostname=hostname, scope=scope
        )
        if user_cookie:
            parts.append("cookie·user")
        else:
            shared_cookie, _state = get_shared_cookie(hostname=hostname, scope=scope)
            if shared_cookie:
                parts.append("cookie·shared")

        headers, _state = get_best_headers(username=username, hostname=hostname)
        if headers:
            parts.append("header: " + ", ".join(sorted(headers.keys())))

        token, _state = get_best_token(username=username, hostname=hostname)
        if token:
            parts.append("oauth2 token")

        basic, _state = get_best_basic_auth(username=username, hostname=hostname)
        if basic:
            parts.append("basic auth")
    except Exception as exc:
        logger.debug("Credential state failed for %s: %s", hostname, exc)
    return " · ".join(parts) if parts else str(_("None"))


# ── 适配器配置 ─────────────────────────────────────────────────────────


def _config_view(url: str) -> dict:
    empty = {
        "domain_key": "",
        "route_key": "",
        "adapter": {"name": "", "source": "", "description": ""},
        "matched": False,
        "merged_config": {},
    }
    try:
        from site_adapters.services.base import _get_base_dir
        from site_adapters.services.config.loader import show_config

        base_dir = _get_base_dir()
        if not base_dir:
            return empty
        cfg = show_config(url, base_dir) or {}
    except Exception as exc:
        logger.debug("show_config failed for %s: %s", url, exc)
        return empty

    adapter = cfg.get("adapter")
    adapter_info = (
        {
            "name": adapter.get("name") or adapter.get("id") or "",
            "source": adapter.get("source") or "",
            "description": adapter.get("description") or "",
        }
        if isinstance(adapter, dict)
        else {"name": str(adapter or ""), "source": "", "description": ""}
    )

    return {
        "domain_key": cfg.get("domain_key") or "",
        "route_key": cfg.get("route_key") or "",
        "adapter": adapter_info,
        "matched": bool(cfg.get("matched")),
        "merged_config": _public_config(
            cfg.get("merged") or cfg.get("raw_config") or {}
        ),
    }


def _public_config(config: dict) -> dict:
    if not isinstance(config, dict):
        return {}
    return {
        key: value for key, value in config.items() if not str(key).startswith("_")
    }


def _localize(text: str) -> str:
    text = (text or "").strip().replace("\n", " ")
    if text in _KNOWN_MESSAGES:
        return _runtime(text)
    return text


def _parse_iso(value: str):
    try:
        from datetime import datetime

        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _ts_display(value) -> str:
    if not value:
        return ""
    try:
        return timezone.localtime(value).strftime("%Y/%m/%d %H:%M:%S")
    except (ValueError, TypeError, AttributeError):
        return str(value)
