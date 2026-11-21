"""HTML 快照：资产创建、单步 tick 派发、缺失快照补齐。"""

import random
from collections.abc import Callable
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import Bookmark, BookmarkAsset
from bookmarks.services import (
    assets,
    singlefile,
    task_dispatch,
    task_lease,
)
from bookmarks.utils import (
    get_registrable_domain,
)

from .runtime import PRIORITY_CORE, logger, task


def is_html_snapshot_feature_active() -> bool:
    return settings.LD_ENABLE_SNAPSHOTS and not settings.LD_DISABLE_BACKGROUND_TASKS


def _trigger_html_snapshot_dispatcher(priority: int | None = None):
    """点一次派发：tick 立刻跑（delay=0），后续由 tick 自己续（自续 + 兜底）。"""
    task_dispatch.enqueue_with_delay(
        _html_snapshot_tick_task, delay=0, priority=priority
    )


def _is_snapshot_disabled_by_adapter(url: str, username: str = "") -> bool:
    """Check whether the site-adapter config disables snapshots for this URL.

    Reads the 'enabled' field from the resolved snapshot section. The field
    defaults to True when absent, so this only returns True when an adapter
    explicitly sets ``snapshot.enabled: false`` for the matched domain/route.
    System-level and user-level toggles are checked separately by the callers.
    """
    try:
        from site_adapters.services.config.resolver import get_snapshot_config

        config = get_snapshot_config(url, username=username)
        if config is None:
            return False
        return config.get("enabled", True) is False
    except Exception:
        logger.debug("Failed to read snapshot enabled flag for %s", url, exc_info=True)
        return False


def _get_bookmark_username(bookmark: Bookmark) -> str:
    return bookmark.owner.username if bookmark and bookmark.owner else ""


def _get_html_snapshot_cooldown_seconds(
    randint_func: Callable[[int, int], int] | None = None,
) -> int:
    min_seconds = settings.LD_SNAPSHOT_DOMAIN_COOLDOWN_MIN_SEC
    max_seconds = settings.LD_SNAPSHOT_DOMAIN_COOLDOWN_MAX_SEC
    if max_seconds < min_seconds:
        min_seconds, max_seconds = max_seconds, min_seconds

    randint = randint_func or random.randint
    return randint(min_seconds, max_seconds)


def _select_next_html_snapshot_asset(now, next_eligible_at: dict[str, object]):
    """
    从待处理快照队列中选出下一个可执行的资产。

    优先选 date_created 最新的（LIFO），但跳过仍处于冷却期的域名。
    返回 (asset, next_wake_at)：
      - asset 不为 None  → 立即执行
      - asset 为 None     → 所有 pending 均在冷却中，next_wake_at 为最早可唤醒时间
    """
    # 所有 pending 资产（包括有重试时间的）
    all_pending = (
        BookmarkAsset.objects.filter(
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_PENDING,
        )
        .select_related("bookmark")
        .order_by("-scheduling_priority", "-date_created", "-id")
    )

    # 可立即执行的（无重试时间或重试时间已过）
    executable = all_pending.filter(
        Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)
    )

    next_wake_at = None

    # 先检查可执行的资产
    for asset in executable:
        domain = get_registrable_domain(asset.bookmark.url)
        eligible_at = next_eligible_at.get(domain)
        if eligible_at is None or eligible_at <= now:
            return asset, None
        if next_wake_at is None or eligible_at < next_wake_at:
            next_wake_at = eligible_at

    # 再检查有未来重试时间的资产，更新 next_wake_at
    waiting = all_pending.filter(next_retry_at__gt=now)
    for asset in waiting:
        if next_wake_at is None or asset.next_retry_at < next_wake_at:
            next_wake_at = asset.next_retry_at

    return None, next_wake_at


def _get_html_snapshot_dispatcher_tick_seconds() -> int:
    """最大空闲轮询间隔（秒）：冷却/重试最多等这么久再看一眼，不是循环步长。"""
    return max(int(settings.LD_SNAPSHOT_DISPATCHER_TICK_SEC), 1)


def _snapshot_tick_delay(now, next_wake_at) -> float | None:
    if next_wake_at is None:
        return None
    remaining = (next_wake_at - now).total_seconds()
    if remaining <= 0:
        return 0
    return min(remaining, float(_get_html_snapshot_dispatcher_tick_seconds()))


# 域名冷却在进程内记忆：tick 单飞 + 单 consumer，进程重启丢掉也无妨
# （只是重新冷却一次，不会重复抓）。
_snapshot_domain_eligible_at: dict[str, object] = {}


def reset_snapshot_tick_state() -> None:
    """清空进程内的单域冷却状态（测试与维护用）。"""
    _snapshot_domain_eligible_at.clear()


SNAPSHOT_TICK_LEASE = "snapshot-tick"


def _run_html_snapshot_tick(
    now_func: Callable[[], object] | None = None,
    cooldown_func: Callable[[], int] | None = None,
) -> float | None:
    """跑一步派发：抓一张，或者算出下次该在多久之后再看。

    返回 None 表示「彻底没活」——不排下一跳，等每分钟的兜底任务重新点火。
    """
    now_func = now_func or timezone.now
    cooldown_func = cooldown_func or _get_html_snapshot_cooldown_seconds
    now = now_func()
    asset, next_wake_at = _select_next_html_snapshot_asset(
        now, _snapshot_domain_eligible_at
    )
    if asset is None:
        return _snapshot_tick_delay(now, next_wake_at)

    domain = get_registrable_domain(asset.bookmark.url)
    _snapshot_domain_eligible_at[domain] = now_func() + timedelta(
        seconds=cooldown_func()
    )
    _create_html_snapshot_task(asset.id)

    still_pending = BookmarkAsset.objects.filter(
        asset_type=BookmarkAsset.TYPE_SNAPSHOT,
        status=BookmarkAsset.STATUS_PENDING,
    ).exists()
    return 0 if still_pending else None


@task(
    retries=0,
    retry_delay=0,
    priority=PRIORITY_CORE,
    track_key=lambda: "snapshot-tick",
)
def _html_snapshot_tick_task():
    """一步派发：拿 snapshot-tick 租约 → 抓一张 → 决定下一跳。

    不许断链：抓成功、抓失败、被跳过，都按结果决定下一跳；
    互斥交给租约，不再用 huey 锁 + 心跳强拆。
    """
    handle = task_lease.acquire(SNAPSHOT_TICK_LEASE, ttl=120, timeout=0)
    if handle is None:
        return task_lease.TaskSkipped("snapshot tick already running")
    next_delay: float | None = None
    try:
        # 抓一张是在 tick 里同步做的（最长可达 before-hook 60s + 浏览器 30s），
        # 必须续租，否则正常的长抓取会被 TTL 抢走，变成两个 tick 同时抓
        handle.start_heartbeat()
        next_delay = _run_html_snapshot_tick()
    except Exception:
        logger.exception("HTML snapshot tick failed, will check again later")
        next_delay = float(_get_html_snapshot_dispatcher_tick_seconds())
    finally:
        handle.release()
    if next_delay is not None:
        task_dispatch.enqueue_with_delay(_html_snapshot_tick_task, delay=next_delay)


def create_html_snapshot(bookmark: Bookmark, priority: int | None = None):
    if not is_html_snapshot_feature_active():
        return

    if _is_snapshot_disabled_by_adapter(
        bookmark.url, username=_get_bookmark_username(bookmark)
    ):
        logger.debug("Snapshot disabled by adapter config for url=%s", bookmark.url)
        return

    asset = assets.create_snapshot_asset(bookmark)
    asset.scheduling_priority = priority or 0
    asset.save()
    _trigger_html_snapshot_dispatcher(priority=priority)


def create_html_snapshots(bookmark_list: list[Bookmark], priority: int | None = None):
    if not is_html_snapshot_feature_active():
        return

    bookmarks = list(bookmark_list)
    if not bookmarks:
        return

    # 已有排队中的快照则跳过，避免连点造成同一页面重复抓取；
    # 已有完成快照的仍会新建（"创建快照"的语义就是重新归档当前页面）。
    pending_bookmark_ids = set(
        BookmarkAsset.objects.filter(
            bookmark__in=bookmarks,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_PENDING,
        ).values_list("bookmark_id", flat=True)
    )

    assets_to_create = []
    for bookmark in bookmarks:
        if bookmark.id in pending_bookmark_ids:
            logger.debug("Snapshot already pending for url=%s", bookmark.url)
            continue
        if _is_snapshot_disabled_by_adapter(
            bookmark.url, username=_get_bookmark_username(bookmark)
        ):
            logger.debug("Snapshot disabled by adapter config for url=%s", bookmark.url)
            continue
        asset = assets.create_snapshot_asset(bookmark)
        asset.scheduling_priority = priority or 0
        assets_to_create.append(asset)

    if not assets_to_create:
        return

    BookmarkAsset.objects.bulk_create(assets_to_create)
    _trigger_html_snapshot_dispatcher(priority=priority)


@huey.periodic_task(crontab(minute="*"))
def _schedule_html_snapshots_task():
    if BookmarkAsset.objects.filter(
        asset_type=BookmarkAsset.TYPE_SNAPSHOT,
        status=BookmarkAsset.STATUS_PENDING,
    ).exists():
        _trigger_html_snapshot_dispatcher()


def _resume_articles_after_snapshot(asset: BookmarkAsset) -> None:
    """快照到达终态后唤醒等待中的文章；观测/续延不能把抓取任务带崩。"""
    if asset.status == BookmarkAsset.STATUS_PENDING:
        return
    # 延迟导入：article 模块要拿本模块的派发器与快照读取，模块级互导会成环
    from .article import resume_articles_waiting_for_snapshot

    try:
        resume_articles_waiting_for_snapshot(asset)
    except Exception:
        logger.warning(
            "Failed to resume articles waiting for snapshot. asset=%s",
            asset.id,
            exc_info=True,
        )


def _create_html_snapshot_task(asset_id: int):
    try:
        asset = BookmarkAsset.objects.get(id=asset_id)
    except BookmarkAsset.DoesNotExist:
        return

    logger.info("Create HTML snapshot for bookmark. url=%s", asset.bookmark.url)

    try:
        assets.create_snapshot(asset)

        # 守卫拦截时 create_snapshot 直接返回并把资产置为 skipped，
        # 不能当成成功快照记日志
        if asset.status == BookmarkAsset.STATUS_SKIPPED:
            logger.info(
                "HTML snapshot skipped for bookmark. url=%s", asset.bookmark.url
            )
        else:
            logger.info(
                f"Successfully created HTML snapshot for bookmark. url={asset.bookmark.url}"
            )
        _resume_articles_after_snapshot(asset)
    except singlefile.SnapshotBusyError:
        # 共享 profile 被别的作业占着：本次没开始抓，资产状态与重试计数都不动，
        # 加一点抖动重排，把等待从线程搬到队列（实测 0s 让位 + 抖动优于任何等待）
        logger.info(
            "Snapshot deferred, shared browser profile is busy. url=%s",
            asset.bookmark.url,
        )
        raise RetryTask(delay=random.uniform(1.5, 2.5)) from None
    except Exception as error:
        # 刷新以获取 assets.create_snapshot 设置的最新状态
        asset.refresh_from_db()

        retry_delays = settings.LD_SNAPSHOT_RETRY_DELAYS
        max_retries = len(retry_delays)

        # 重试逻辑：使用配置的延迟数组
        if asset.retry_count < max_retries:
            delay_seconds = retry_delays[asset.retry_count]
            asset.retry_count += 1
            asset.next_retry_at = timezone.now() + timedelta(seconds=delay_seconds)
            asset.status = BookmarkAsset.STATUS_PENDING  # 覆盖 STATUS_FAILURE
            asset.save()
            logger.warning(
                f"Snapshot failed, will retry #{asset.retry_count} at {asset.next_retry_at}. "
                f"url={asset.bookmark.url} error={error}"
            )
        else:
            # 已达最大重试次数，保持 STATUS_FAILURE（由 assets.create_snapshot 设置）
            logger.error(
                f"Snapshot failed after {asset.retry_count} retries. "
                f"url={asset.bookmark.url}",
                exc_info=error,
            )
        _resume_articles_after_snapshot(asset)


def create_missing_html_snapshots(user: User, batch_size: int = 200) -> int:
    """给没有可用快照的书签补齐快照，返回入队条数。

    P2-1：原来的两次 exclude 取并集是冗余的——「完全没有快照」的书签本来就满足
    「没有 pending/complete/skipped 快照」，并集并没有多选出任何东西，却把全表
    读进内存。这里只保留一个 exclude，并用 iterator() 分批入队，避免一次性物化。
    """
    if not is_html_snapshot_feature_active():
        return 0

    missing = Bookmark.objects.filter(owner=user).exclude(
        bookmarkasset__asset_type=BookmarkAsset.TYPE_SNAPSHOT,
        bookmarkasset__status__in=[
            BookmarkAsset.STATUS_PENDING,
            BookmarkAsset.STATUS_COMPLETE,
            BookmarkAsset.STATUS_SKIPPED,
        ],
    )

    username = getattr(user, "username", "") or ""
    queued = 0
    batch: list[Bookmark] = []

    def flush(items: list[Bookmark]) -> int:
        if not items:
            return 0
        create_html_snapshots(items)
        return len(items)

    for bookmark in missing.iterator(chunk_size=batch_size):
        # 适配器明确关掉快照的书签不入队，返回数只统计真正排队的
        if _is_snapshot_disabled_by_adapter(bookmark.url, username=username):
            continue
        batch.append(bookmark)
        if len(batch) >= batch_size:
            queued += flush(batch)
            batch = []

    queued += flush(batch)
    return queued
