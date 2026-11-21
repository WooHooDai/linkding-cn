"""后台任务执行记录（L4 观测层）。

所有写入都吞掉异常：观测层自身出问题不能把业务任务带下去——宁可丢一条记录，
也不能让 favicon 或快照因为「写日志表失败」而失败。
"""

import logging
from datetime import timedelta

from django.utils import timezone

from bookmarks.models import TaskRun

logger = logging.getLogger(__name__)

ERROR_MAX_LENGTH = 500


def record_started(
    task_name: str,
    key: str = "",
    bookmark_id=None,
    priority=None,
    enqueued_at=None,
    worker: str = "",
) -> int | None:
    """任务开始，返回记录 id（失败时返回 None，后续写入即空操作）。"""
    try:
        now = timezone.now()
        wait_ms = None
        if enqueued_at is not None:
            wait_ms = max(int((now - enqueued_at).total_seconds() * 1000), 0)
        return TaskRun.objects.create(
            task_name=task_name,
            key=(key or "")[:255],
            bookmark_id=bookmark_id,
            status=TaskRun.STATUS_RUNNING,
            priority=priority,
            worker=(worker or "")[:64],
            enqueued_at=enqueued_at,
            started_at=now,
            wait_ms=wait_ms,
        ).id
    except Exception:
        logger.debug("Failed to record start of task %s", task_name, exc_info=True)
        return None


def record_finished(
    run_id: int | None,
    status: str,
    started_at=None,
    error: str = "",
) -> None:
    if run_id is None:
        return
    try:
        now = timezone.now()
        duration_ms = None
        if started_at is not None:
            duration_ms = max(int((now - started_at).total_seconds() * 1000), 0)
        TaskRun.objects.filter(id=run_id).update(
            status=status,
            finished_at=now,
            duration_ms=duration_ms,
            error=(error or "")[:ERROR_MAX_LENGTH],
        )
    except Exception:
        logger.debug("Failed to record finish of run %s", run_id, exc_info=True)


def record_skipped(
    task_name: str,
    key: str = "",
    reason: str = "",
    bookmark_id=None,
    priority=None,
) -> None:
    """没有真正执行就结束的任务：租约被别的进程持有、没抢到并发槽。"""
    try:
        now = timezone.now()
        TaskRun.objects.create(
            task_name=task_name,
            key=(key or "")[:255],
            bookmark_id=bookmark_id,
            status=TaskRun.STATUS_SKIPPED,
            priority=priority,
            started_at=now,
            finished_at=now,
            duration_ms=0,
            error=(reason or "")[:ERROR_MAX_LENGTH],
        )
    except Exception:
        logger.debug("Failed to record skip of task %s", task_name, exc_info=True)


def prune(retention_days: int) -> int:
    """删除早于 retention_days 的记录，返回删除条数。"""
    cutoff = timezone.now() - timedelta(days=max(retention_days, 1))
    try:
        deleted, _ = TaskRun.objects.filter(started_at__lt=cutoff).delete()
        return deleted
    except Exception:
        logger.debug("Failed to prune task runs", exc_info=True)
        return 0


def recent_runs(bookmark_id: int, limit: int = 20):
    """按书签取最近的执行记录，供「这条书签的后台历史」查询。"""
    return TaskRun.objects.filter(bookmark_id=bookmark_id)[:limit]
