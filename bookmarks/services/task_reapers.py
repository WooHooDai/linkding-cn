"""L1 自愈：把「卡在中间态」的记录拉回可见状态。

三条铁律（见方案第六节）：

1. 只做幂等重排，绝不把业务对象直接置成失败——终态只能由任务自身的退火决定；
2. 重排必须刷新 ``queued_at``，否则下一轮会立刻再判一次超时；
3. 重排目标必须幂等（favicon 有域名锁、预览图有条目锁）。

判断「任务真的丢了没有」不靠单一标记：先看 DB 标记是否过期，再查 Huey 队列里
还有没有这条任务、TaskRun 里有没有正在跑的记录——排队中不误杀。
"""

import logging
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from bookmarks.models import BookmarkAsset, FaviconCache, TaskRun
from bookmarks.services import task_dispatch

logger = logging.getLogger(__name__)

FAVICON_TASK_NAME = "_fetch_domain_favicon_task"


def _favicon_is_live(domain: str, now, running_grace_seconds: int) -> bool:
    """这个域名的 favicon 任务是否还活着（在队列里或在跑）。"""
    if task_dispatch.is_task_queued(FAVICON_TASK_NAME, 0, domain):
        return True
    return TaskRun.objects.filter(
        task_name=FAVICON_TASK_NAME,
        key=f"domain:{domain}",
        status=TaskRun.STATUS_RUNNING,
        started_at__gt=now - timedelta(seconds=running_grace_seconds),
    ).exists()


def reap_stale_favicon_pending(
    now=None,
    limit: int = 200,
    pending_timeout_seconds: int = 600,
    running_grace_seconds: int = 7200,
) -> int:
    """回收「pending 太久且不在队列里」的域名，重新入队并补写 queued_at。

    ``queued_at`` 为 null 的存量行按最老处理，回收时补写——不做数据回填，
    免得回填出来的假时间干扰后续判据。
    """
    from bookmarks.services import tasks

    now = now or timezone.now()
    cutoff = now - timedelta(seconds=pending_timeout_seconds)
    candidates = (
        FaviconCache.objects.filter(status=FaviconCache.STATUS_PENDING)
        .filter(Q(queued_at__isnull=True) | Q(queued_at__lt=cutoff))
        .order_by("queued_at")[:limit]
    )

    requeued = 0
    for cache in candidates:
        if _favicon_is_live(cache.domain, now, running_grace_seconds):
            # 排队中/正在跑：不是卡死，只是慢。刷新标记，别再判它
            FaviconCache.objects.filter(id=cache.id).update(queued_at=now)
            continue
        logger.info("Re-enqueue stale favicon pending. domain=%s", cache.domain)
        tasks._enqueue_favicon_task(0, cache.domain)
        FaviconCache.objects.filter(id=cache.id).update(queued_at=now)
        requeued += 1

    return requeued


def reap_stuck_task_runs(now=None, stuck_seconds: int = 7200, limit: int = 500) -> int:
    """把「跑了两小时还没收尾」的执行记录标成 abandoned。

    线程无法被中断，所以这里只做记账回收（不改业务状态、不重排任务）——
    让 admin 上的 running 行不会永远挂着，也让「占用」指标不被死记录污染。
    """
    now = now or timezone.now()
    cutoff = now - timedelta(seconds=stuck_seconds)
    stale = TaskRun.objects.filter(status=TaskRun.STATUS_RUNNING, started_at__lt=cutoff)

    stale_ids = list(stale.values_list("id", flat=True)[:limit])
    if not stale_ids:
        return 0

    updated = TaskRun.objects.filter(id__in=stale_ids).update(
        status=TaskRun.STATUS_ABANDONED,
        finished_at=now,
        error="abandoned: 任务未在超时窗口内收尾（worker 可能已崩溃）",
    )
    logger.info("Abandoned %d stuck task runs", updated)
    return updated


def reap_articles_waiting_for_snapshot(
    now=None, defer_timeout_seconds: int = 900, limit: int = 100
) -> int:
    """回收「等快照等到超时」的文章（回调丢了 / worker 重启）。

    判据是 ``waiting_since`` 超过 ``READER_SNAPSHOT_DEFER_TIMEOUT_SEC``：
    快照已经 complete 就把文章重排，否则把文章置 failure——这里不重排抓取，
    快照自己的状态机（tick + next_retry_at）负责收敛，避免 reaper 误杀在跑的抓取。
    """
    from bookmarks.services import tasks

    now = now or timezone.now()
    cutoff = now - timedelta(seconds=defer_timeout_seconds)
    waiting = BookmarkAsset.objects.filter(
        asset_type=BookmarkAsset.TYPE_ARTICLE,
        status=BookmarkAsset.STATUS_PENDING,
        waiting_snapshot_id__isnull=False,
    ).filter(Q(waiting_since__isnull=True) | Q(waiting_since__lt=cutoff))[:limit]

    recovered = 0
    for article in waiting:
        snapshot = BookmarkAsset.objects.filter(
            id=article.waiting_snapshot_id, asset_type=BookmarkAsset.TYPE_SNAPSHOT
        ).first()
        if snapshot is None:
            article.waiting_snapshot_id = None
            article.waiting_since = None
            article.status = BookmarkAsset.STATUS_FAILURE
            article.save(
                update_fields=["waiting_snapshot_id", "waiting_since", "status"]
            )
            continue
        logger.info(
            "Reap article waiting for snapshot. article=%s snapshot=%s status=%s",
            article.id,
            snapshot.id,
            snapshot.status,
        )
        tasks.resume_articles_waiting_for_snapshot(snapshot)
        recovered += 1

    return recovered
