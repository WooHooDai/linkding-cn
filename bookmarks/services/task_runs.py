"""后台任务执行记录（L4 观测层）。

所有写入都吞掉异常：观测层自身出问题不能把业务任务带下去——宁可丢一条记录，
也不能让 favicon 或快照因为「写日志表失败」而失败。
"""

import logging
import threading
import time
from datetime import timedelta

from django.utils import timezone

from bookmarks.models import TaskRun

logger = logging.getLogger(__name__)

ERROR_MAX_LENGTH = 500

# 「没抢到槽」记录降噪：大批导入时，排队中的批量任务每 5 秒左右重试一次，
# 逐次落库能把 History 刷成噪声墙（一次导入可达几万行），而这类记录只在
# 「第一次没拿到槽」时对人有用。同一任务+对象 60 秒内只落一条。
SKIP_RECORD_INTERVAL_SEC = 60
_MAX_SKIP_RECORD_ENTRIES = 2000
_skip_record_state: dict[str, float] = {}
_skip_record_lock = threading.Lock()


def should_record_skip(task_name: str, key: str) -> bool:
    """这一轮「没抢到槽」是否需要落库（同 key 60 秒内只放行一次）。"""
    now = time.monotonic()
    state_key = f"{task_name}:{key}"
    with _skip_record_lock:
        last = _skip_record_state.get(state_key)
        if last is not None and now - last < SKIP_RECORD_INTERVAL_SEC:
            return False
        _skip_record_state[state_key] = now
        if len(_skip_record_state) > _MAX_SKIP_RECORD_ENTRIES:
            # 长跑进程里状态无界增长就是内存泄漏：先清掉早已过窗的条目
            for item in [
                item
                for item, stamp in _skip_record_state.items()
                if now - stamp >= SKIP_RECORD_INTERVAL_SEC
            ]:
                _skip_record_state.pop(item, None)
        return True


def reset_skip_record_state():
    """测试用：清空降噪窗口。"""
    with _skip_record_lock:
        _skip_record_state.clear()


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
