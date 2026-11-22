"""任务运行时：优先级、闸门、并发槽、统一装饰器、执行记录维护。"""

import functools
import logging
import os
import random
import threading

from django.conf import settings
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask, TaskLockedException

from bookmarks.models import Bookmark, BookmarkAsset, TaskRun
from bookmarks.services import (
    task_dispatch,
    task_lease,
    task_reapers,
    task_runs,
)

logger = logging.getLogger(__name__)
PRIORITY_READING = 100
PRIORITY_MANUAL_SNAPSHOT = 90
PRIORITY_NEW_BOOKMARK = 80
PRIORITY_CORE = 60
PRIORITY_SUBSCRIPTION = 40
PRIORITY_FAVICON = 20
PRIORITY_PREVIEW = 10

# 闸门是显式声明，不再靠「优先级数值小于多少」这种隐式规则：
# 新增一个优先级不会悄悄掉进/跳出闸门，也不会把快照任务误关进批量闸门（P1-8）。
GATE_NONE = None
GATE_BULK = "bulk"


def _consumer_worker_count() -> int:
    try:
        return int(settings.HUEY["consumer"]["workers"])
    except Exception:
        return 4


# 批量任务最多同时跑 workers−1 个，留一个线程给用户可感知的任务
NON_URGENT_SLOTS = max(_consumer_worker_count() - 1, 1)
_non_urgent_slots = threading.BoundedSemaphore(NON_URGENT_SLOTS)


def acquire_non_urgent_slot(timeout: float | None = None) -> bool:
    """抢一个批量槽。

    默认原地等 ``LD_BULK_SLOT_WAIT_SEC``（3 秒）：等满一次再退避，比「立刻
    反弹 + 随机抖动」少掉一大半空转（实测反弹:执行曾达 1.8:1）。
    timeout=0 即只试一次。
    """
    if timeout is None:
        timeout = float(getattr(settings, "LD_BULK_SLOT_WAIT_SEC", 3))
    return _non_urgent_slots.acquire(timeout=timeout)


def release_non_urgent_slot():
    _non_urgent_slots.release()


# ---------------------------------------------------------------------------
# 通用任务工具
# ---------------------------------------------------------------------------

# 自定义 Huey 任务装饰器，实现指数退避重试策略
# 参考: https://huey.readthedocs.io/en/latest/guide.html#tips-and-tricks
# 退避序列: 60 → 240 → 960 → 3840 → 15360 秒


def _worker_id() -> str:
    return f"{os.getpid()}:{threading.current_thread().name}"


def _derive(value, args, kwargs):
    """推导执行记录的附加属性；推导失败只留 debug，不影响任务本身。"""
    if value is None:
        return None
    try:
        return value(*args, **kwargs)
    except Exception:
        logger.debug("Failed to derive task run attribute", exc_info=True)
        return None


def _asset_track_bookmark(asset_id, *args, **kwargs):
    """资产任务的执行记录挂在书签上；查不到资产（已删）就返回 None。"""
    return (
        BookmarkAsset.objects.filter(id=asset_id)
        .values_list("bookmark_id", flat=True)
        .first()
    )


def task(
    retries=5,
    retry_delay=15,
    retry_backoff=4,
    priority=0,
    gate=GATE_NONE,
    track_key=None,
    track_bookmark=None,
):
    """自定义 Huey 任务装饰器：指数退避 + 非紧急并发闸 + 执行记录。

    ``track_key`` / ``track_bookmark`` 接收与任务相同的参数，用来给执行记录
    标注「作用对象」（``bookmark:12`` / ``asset:34`` / 域名）。每个字段只推导
    一次；推导失败不影响任务——观测层不能把业务带下去。
    """

    def deco(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            huey_task = kwargs.pop("task", None)
            enqueued_at = task_dispatch.parse_enqueued_at(
                kwargs.pop("_ld_enqueued_at", None)
            )
            acquired_slot = False
            run_id = None
            started_at = None
            # P2-8：跟踪字段只推导一次（原来 key 与 bookmark 各算 2 次，白跑推导函数）
            track_key_value = _derive(track_key, args, kwargs)
            track_bookmark_value = _derive(track_bookmark, args, kwargs)
            try:
                if gate == GATE_BULK:
                    key_value = track_key_value
                    if not acquire_non_urgent_slot():
                        # 等满一次还没有槽：记一条 skipped（没真执行），退避重排，
                        # 别在同一秒里反复反弹。同一对象 60 秒内只记第一条，
                        # 否则大批导入会把 History 刷成噪声墙。
                        if task_runs.should_record_skip(fn.__name__, key_value or ""):
                            task_runs.record_skipped(
                                fn.__name__,
                                key=key_value or "",
                                reason="no bulk slot",
                                bookmark_id=track_bookmark_value,
                                priority=getattr(huey_task, "priority", None),
                            )
                        raise RetryTask(delay=random.uniform(2, 4)) from None
                    acquired_slot = True

                # 记录从抢到槽之后才开始：等槽时间不该算进任务耗时
                started_at = timezone.now()
                if huey_task is not None:
                    run_id = task_runs.record_started(
                        fn.__name__,
                        key=track_key_value or "",
                        bookmark_id=track_bookmark_value,
                        priority=getattr(huey_task, "priority", None),
                        enqueued_at=enqueued_at,
                        worker=_worker_id(),
                    )

                with task_lease.background_scope():
                    result = fn(*args, **kwargs)
                if isinstance(result, task_lease.TaskSkipped):
                    # 任务主动让位（租约被别人持有）：不是失败，也不该重试
                    task_runs.record_finished(
                        run_id,
                        TaskRun.STATUS_SKIPPED,
                        started_at,
                        result.reason or "skipped",
                    )
                else:
                    task_runs.record_finished(
                        run_id, TaskRun.STATUS_SUCCESS, started_at
                    )
                return result
            except TaskLockedException:
                # 任务锁只用于「同类任务串行」的兜底，被占用不算失败，
                # 也不扣 Huey 的重试次数。
                task_runs.record_finished(
                    run_id, TaskRun.STATUS_SKIPPED, started_at, "task locked"
                )
                if huey_task is not None:
                    huey_task.retries = retries
                raise
            except RetryTask:
                task_runs.record_finished(
                    run_id, TaskRun.STATUS_REQUEUED, started_at, "requeued"
                )
                raise
            except Exception as exc:
                task_runs.record_finished(
                    run_id,
                    TaskRun.STATUS_FAILURE,
                    started_at,
                    f"{type(exc).__name__}: {exc}",
                )
                if huey_task is not None:
                    huey_task.retry_delay *= retry_backoff
                raise

            finally:
                if acquired_slot:
                    release_non_urgent_slot()

        return huey.task(
            retries=retries,
            retry_delay=retry_delay,
            context=True,
            priority=priority,
        )(inner)

    return deco


def _bookmark_username(bookmark: Bookmark) -> str:
    return bookmark.owner.username if bookmark and bookmark.owner else ""


@huey.periodic_task(crontab(minute="7"))
def reap_stuck_task_runs_task():
    """每小时维护：回收被强杀的 running 记录（P2-4），清掉过期租约行。

    worker 被 kill -9 时没有任何人写终态，行会永远停在 running，把「峰值并发」
    「占用」这些指标带偏。这里只把它标成 abandoned，不动业务对象。
    """
    if settings.LD_DISABLE_BACKGROUND_TASKS:
        return
    abandoned = task_reapers.reap_stuck_task_runs()
    if abandoned:
        logger.info("Marked %d stuck task runs as abandoned", abandoned)
    # 顺手清掉死进程留下的过期租约行：功能上无害，但挂在 Leases 页上会误导排查
    task_reapers.prune_expired_leases()


@huey.periodic_task(crontab(hour="3", minute="17"))
def prune_task_runs():
    """每天凌晨清理过期的执行记录；保留窗口见 LD_TASK_RUN_RETENTION_DAYS。"""
    deleted = task_runs.prune(settings.LD_TASK_RUN_RETENTION_DAYS)
    if deleted:
        logger.info("Pruned %d task run records", deleted)
