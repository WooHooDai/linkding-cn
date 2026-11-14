"""
适配器状态组装（Adapter Status）

数据源是 ``AdapterPhaseState``：每阶段只保留**最后一次正式抓取**的结果。
诊断页的测试不写入，因此这里不需要历史、去重或清理。
"""

import logging

from django.utils import timezone
from django.utils.translation import gettext as _runtime
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

FETCH_PHASES = ("metadata", "snapshot", "reader")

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


def _localize(text: str) -> str:
    text = (text or "").strip().replace("\n", " ")
    if text in _KNOWN_MESSAGES:
        return _runtime(text)
    return text


def _ts_display(value) -> str:
    if not value:
        return ""
    try:
        return timezone.localtime(value).strftime("%Y/%m/%d %H:%M:%S")
    except (ValueError, TypeError, AttributeError):
        return str(value)
