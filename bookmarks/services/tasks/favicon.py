"""favicon 抓取、批量预取、定时刷新与退火。"""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import Bookmark
from bookmarks.services import (
    favicon_loader,
    task_dispatch,
    task_lease,
    task_reapers,
)
from bookmarks.utils import (
    parse_domain_roots,
)

from .runtime import (
    GATE_BULK,
    PRIORITY_FAVICON,
    logger,
    task,
)


def is_favicon_feature_active(user: User) -> bool:
    background_tasks_enabled = not settings.LD_DISABLE_BACKGROUND_TASKS
    return background_tasks_enabled and user.profile.enable_favicons


def _resolve_domain(url: str, domain_config=None) -> str:
    """从 URL 提取站点键（含非默认端口）并应用自定义域名归一化。"""
    from bookmarks.utils import extract_domain_key, resolve_favicon_domain

    site_key = extract_domain_key(url)
    if not site_key:
        return ""
    return resolve_favicon_domain(site_key, config=domain_config)


def _is_fetchable(domain: str) -> bool:
    """该域名值不值得抓。

    本机/内网地址直接排除：公网 provider 解析不了它，自建解析器只会打到本机
    或内网的端口上，重试多少次都不会有结果，还会每轮白跑一次并留下噪声记录。
    """
    from bookmarks.utils import is_local_host

    return bool(domain) and not is_local_host(domain)


def ensure_favicon(user: User, url: str, priority: int | None = None):
    """确保指定 URL 的域名有 favicon。

    策略：
    - 磁盘有文件 → 同步 DB 记录
    - 磁盘无文件但 DB 有缓存 → 按状态处理（pending 等待/failed 到期重试/missing 不重试）
    - 无任何缓存 → 入队获取任务

    """
    if not is_favicon_feature_active(user):
        return

    domain_config = parse_domain_roots(user.profile.custom_domain_root)
    domain = _resolve_domain(url, domain_config)
    if not domain:
        return

    from bookmarks.models import FaviconCache

    # 1. 先查 DB（轻量，避免不必要的 os.listdir）
    cache = FaviconCache.objects.filter(domain=domain).first()

    if (
        cache
        and cache.status == FaviconCache.STATUS_SUCCESS
        and cache.favicon_file
        and favicon_loader.get_favicon_path(cache.favicon_file).is_file()
    ):
        return
    # 磁盘文件丢失 → 继续到步骤 2 重新获取

    # 2. 磁盘扫描（仅在 DB 无有效记录时执行，支持旧命名迁移和损坏文件清理）
    cached_file = favicon_loader.find_cached_favicon_file(domain)
    if cached_file:
        if cache:
            cache.favicon_file = cached_file
            cache.status = FaviconCache.STATUS_SUCCESS
            if not cache.fetched_at:
                cache.fetched_at = timezone.now()
            cache.save(update_fields=["favicon_file", "status", "fetched_at"])
        else:
            FaviconCache.objects.create(
                domain=domain,
                favicon_file=cached_file,
                status=FaviconCache.STATUS_SUCCESS,
                fetched_at=timezone.now(),
            )
        return

    # 3. 无磁盘文件 → 按 DB 状态处理
    if not cache:
        # 本机/内网地址不入队，也不建 PENDING 行（否则会被 reaper 反复重排）
        if not _is_fetchable(domain):
            return
        FaviconCache.objects.create(domain=domain, status=FaviconCache.STATUS_PENDING)
        _enqueue_favicon_task(user.id, domain, priority=priority)
        return

    if cache.status == FaviconCache.STATUS_PENDING:
        return

    if cache.status == FaviconCache.STATUS_FAILED:
        if cache.next_retry_at and cache.next_retry_at <= timezone.now():
            _enqueue_favicon_task(user.id, domain, priority=priority)
        return

    if cache.status == FaviconCache.STATUS_MISSING:
        # MISSING 状态下，如果 next_retry_at 已过期，允许重试
        if cache.next_retry_at and cache.next_retry_at <= timezone.now():
            _enqueue_favicon_task(user.id, domain, priority=priority)
        return

    # STATUS_SUCCESS 但文件丢失（已在步骤 1 处理，此处兜底）
    _enqueue_favicon_task(user.id, domain, priority=priority)


def refresh_favicon_for_url(user: User, url: str, priority: int | None = None):
    """强制刷新指定 URL 的域名 favicon（替代原来的 refresh_favicon(bookmark)）。"""
    if not is_favicon_feature_active(user):
        return
    domain_config = parse_domain_roots(user.profile.custom_domain_root)
    domain = _resolve_domain(url, domain_config)
    if domain and _set_favicon_pending_for_enqueue(domain, force=True):
        _enqueue_favicon_task(user.id, domain, priority=priority)


def refresh_favicons_for_bookmarks(user: User, bookmarks) -> int:
    """批量强制刷新书签所属域名的 favicon，按域名去重。返回入队数量。"""
    if not is_favicon_feature_active(user):
        return 0

    domain_config = parse_domain_roots(user.profile.custom_domain_root)
    domains_seen = set()
    for bookmark in bookmarks:
        domain = _resolve_domain(bookmark.url, domain_config)
        if (
            domain
            and domain not in domains_seen
            and _set_favicon_pending_for_enqueue(domain, force=True)
        ):
            domains_seen.add(domain)
            _enqueue_favicon_task(user.id, domain)

    return len(domains_seen)


def load_favicon(
    user: User,
    bookmark: Bookmark,
    domain_config=None,
    priority: int | None = None,
):
    """兼容旧接口：书签创建/更新时调用。"""
    ensure_favicon(user, bookmark.url, priority=priority)


def refresh_favicon(user: User, bookmark: Bookmark, priority: int | None = None):
    """兼容旧接口：强制刷新书签的 favicon。"""
    refresh_favicon_for_url(user, bookmark.url, priority=priority)


def _enqueue_favicon_task(user_id: int, domain: str, priority: int | None = None):
    """入队 favicon 获取任务。

    入队前检查分布式锁，避免同一域名在短时间内被反复入队，
    防止因并发请求导致任务队列被 favicon 任务灌满。
    任务内部仍保留分布式锁，保证同一域名同时只有一个任务在执行。
    """
    # 本机/内网地址抓不到，也别占用队列和重试额度
    if not _is_fetchable(domain):
        logger.debug("Skipping favicon enqueue for local domain=%s", domain)
        return

    if task_lease.is_leased(f"favicon-domain:{domain}"):
        logger.debug(
            "Skipping favicon enqueue for domain=%s, task already running", domain
        )
        return

    task_dispatch.enqueue(
        _fetch_domain_favicon_task, user_id, domain, priority=priority
    )
    # queued_at 只记「确实进了队列」的时刻，被上面的锁挡掉时保持旧值，
    # 交给 L1 reaper 在超时后接管
    from bookmarks.models import FaviconCache

    FaviconCache.objects.filter(domain=domain).update(queued_at=timezone.now())


def _set_favicon_pending_for_enqueue(domain: str, force: bool = False) -> bool:
    """把域名标记为 PENDING，作为跨进程入队去重标记。

    批量任务用 DB 状态而不是进程内缓存判断，因为 web 和 huey 进程默认
    使用各自独立的 LocMemCache，缓存锁无法在进程间生效。
    """
    from bookmarks.models import FaviconCache

    # 本机/内网地址永远抓不到，别留下 PENDING 标记污染队列状态
    if not _is_fetchable(domain):
        return False

    now = timezone.now()
    cache = FaviconCache.objects.filter(domain=domain).first()

    if cache is None:
        try:
            FaviconCache.objects.create(
                domain=domain, status=FaviconCache.STATUS_PENDING
            )
        except IntegrityError:
            return False
        return True

    if cache.status == FaviconCache.STATUS_PENDING:
        return False

    if not force and cache.status == FaviconCache.STATUS_SUCCESS:
        return False

    if (
        not force
        and cache.status in (FaviconCache.STATUS_FAILED, FaviconCache.STATUS_MISSING)
        and cache.next_retry_at
        and cache.next_retry_at > now
    ):
        return False

    updated = (
        FaviconCache.objects.filter(id=cache.id)
        .exclude(status=FaviconCache.STATUS_PENDING)
        .update(status=FaviconCache.STATUS_PENDING, next_retry_at=None)
    )
    return bool(updated)


@task(
    retries=0,
    priority=PRIORITY_FAVICON,
    gate=GATE_BULK,
    track_key=lambda user_id, domain: f"domain:{domain}",
)
@task_lease.single_flight(lambda user_id, domain: f"favicon-domain:{domain}", ttl=180)
def _fetch_domain_favicon_task(user_id: int, domain: str):
    """per-domain 的 favicon 获取任务：同域名同时只跑一个。

    拿不到域名租约说明别人正在抓同一个域名，直接让位（TaskSkipped）——
    不占线程等待、也不消耗 Huey 重试次数，域名缓存由对方刷新。
    """
    return _fetch_domain_favicon_task_unlocked(user_id, domain)


def _fetch_domain_favicon_task_unlocked(user_id: int, domain: str):
    """执行 favicon 抓取并更新 FaviconCache。

    成功后更新 FaviconCache；失败时更新重试计数和下次重试时间。
    """
    from bookmarks.models import FaviconCache

    # 兜底拦截：本机/内网地址既抓不到，也不该让服务端去打（SSRF 入口）。
    # 这里把状态收敛成「无图标、不再重试」，队列里残留的旧任务到此为止。
    if not _is_fetchable(domain):
        FaviconCache.objects.filter(domain=domain).update(
            status=FaviconCache.STATUS_MISSING,
            retry_count=0,
            next_retry_at=None,
        )
        logger.info("Skipping favicon fetch for local domain=%s", domain)
        return

    cache, _ = FaviconCache.objects.get_or_create(
        domain=domain,
        defaults={"status": FaviconCache.STATUS_PENDING},
    )

    # MISSING 状态的重试间隔序列（天），之后以最后值（7天）为间隔无限重试
    MISSING_RETRY_DELAYS = [1, 1, 1, 2, 2, 3, 3, 4, 5, 6, 7]

    logger.info("Fetching favicon for domain=%s", domain)

    try:
        favicon_file = favicon_loader.fetch_and_save_favicon(domain)
    except Exception:
        # P2-6：抛异常时原来会停在 PENDING 且不记重试，reaper 只能无退避地重排。
        # 这里把异常降级成「抓取失败」，走同一套退火记录（retry_count / next_retry_at）。
        logger.warning("Favicon fetch errored for domain=%s", domain, exc_info=True)
        favicon_file = None

    RETRY_DELAYS = FaviconCache.RETRY_DELAYS
    MAX_RETRIES = len(RETRY_DELAYS)

    if favicon_file:
        cache.favicon_file = favicon_file
        cache.status = FaviconCache.STATUS_SUCCESS
        cache.fetched_at = timezone.now()
        cache.retry_count = 0
        cache.next_retry_at = None
        cache.save()
        # 旧变体清理已移至 find_cached_favicon_file（读取时触发），
        # 避免多 worker 并发写入时 _remove_existing_variants 竞态
    else:
        # MISSING 状态下的重试失败
        if cache.status == FaviconCache.STATUS_MISSING:
            cache.retry_count += 1
            idx = min(cache.retry_count, len(MISSING_RETRY_DELAYS) - 1)
            delay_days = MISSING_RETRY_DELAYS[idx]
            cache.next_retry_at = timezone.now() + timedelta(days=delay_days)
            logger.info(
                "Favicon still missing for domain=%s, will retry in %s day(s) (attempt %s)",
                domain,
                delay_days,
                cache.retry_count,
            )
            cache.save()
            return
        cache.retry_count += 1
        if cache.retry_count >= MAX_RETRIES:
            cache.status = FaviconCache.STATUS_MISSING
            # 保留旧的 favicon_file，不清空（过期图标仍可使用）
            cache.retry_count = 0
            cache.next_retry_at = timezone.now() + timedelta(
                days=MISSING_RETRY_DELAYS[0]
            )
            logger.info(
                "Favicon not found for domain=%s after %s retries, marking as missing (will retry in %s day(s))",
                domain,
                MAX_RETRIES,
                MISSING_RETRY_DELAYS[0],
            )
        else:
            cache.status = FaviconCache.STATUS_FAILED
            delay_seconds = RETRY_DELAYS[cache.retry_count - 1]
            cache.next_retry_at = timezone.now() + timedelta(seconds=delay_seconds)
            logger.info(
                "Favicon fetch failed for domain=%s, retry #%s in %ss",
                domain,
                cache.retry_count,
                delay_seconds,
            )
        cache.save()


def schedule_bookmarks_without_favicons(user: User):
    """为用户所有缺少 favicon 的书签入队获取任务（去重到域名级）。"""
    if not is_favicon_feature_active(user):
        return
    task_dispatch.enqueue(_batch_load_favicons_task, user.id)


@task(
    priority=PRIORITY_FAVICON,
    gate=GATE_BULK,
    track_key=lambda user_id: f"user:{user_id}",
)
def _batch_load_favicons_task(user_id: int):
    from bookmarks.models import FaviconCache

    user = User.objects.get(id=user_id)
    domain_config = parse_domain_roots(user.profile.custom_domain_root)

    # 预扫描磁盘目录（一次 I/O），避免重复 os.listdir
    disk_scan = favicon_loader._scan_favicon_folder()

    # 收集所有唯一域名，逐个检查是否已有成功缓存（exists 查询走索引，不加载全量到内存）
    raw_urls = (
        Bookmark.objects.filter(owner=user, is_deleted=False)
        .values_list("url", flat=True)
        .iterator()
    )
    domains_to_fetch = set()
    for url in raw_urls:
        domain = _resolve_domain(url, domain_config)
        if not domain or domain in domains_to_fetch:
            continue
        if FaviconCache.objects.filter(
            domain=domain, status=FaviconCache.STATUS_SUCCESS
        ).exists():
            continue

        # 从预扫描结果中查找（无额外磁盘 I/O）
        cached_file = favicon_loader._find_cached_favicon_file_from_scan(
            domain, disk_scan
        )
        if cached_file:
            FaviconCache.objects.update_or_create(
                domain=domain,
                defaults={
                    "favicon_file": cached_file,
                    "status": FaviconCache.STATUS_SUCCESS,
                    "fetched_at": timezone.now(),
                    "retry_count": 0,
                    "next_retry_at": None,
                },
            )
            logger.debug(f"Synced manually placed favicon for {domain}: {cached_file}")
        else:
            if _set_favicon_pending_for_enqueue(domain):
                domains_to_fetch.add(domain)

    # 为缺少 favicon 的域名入队
    for domain in domains_to_fetch:
        _enqueue_favicon_task(user.id, domain)

    logger.info("Queued favicon tasks for %s unique domains", len(domains_to_fetch))


def schedule_refresh_favicons(user: User):
    """手动触发：刷新该用户所有域名的 favicon。"""
    if not is_favicon_feature_active(user) or not settings.LD_ENABLE_REFRESH_FAVICONS:
        return
    task_dispatch.enqueue(_batch_refresh_favicons_task, user.id)


@task(
    priority=PRIORITY_FAVICON,
    gate=GATE_BULK,
    track_key=lambda user_id: f"user:{user_id}",
)
def _batch_refresh_favicons_task(user_id: int):
    """刷新该用户书签涉及的所有域名的 favicon。"""
    user = User.objects.get(id=user_id)
    domain_config = parse_domain_roots(user.profile.custom_domain_root)

    domains_seen = set()
    for bm in (
        Bookmark.objects.filter(owner=user, is_deleted=False).values("url").iterator()
    ):
        domain = _resolve_domain(bm["url"], domain_config)
        if (
            domain
            and domain not in domains_seen
            and _set_favicon_pending_for_enqueue(domain, force=True)
        ):
            domains_seen.add(domain)
            _enqueue_favicon_task(user.id, domain)

    logger.info("Refreshed favicons for %s unique domains", len(domains_seen))


def rename_favicon_for_domain_config(user, old_config_str: str, new_config_str: str):
    """自定义域名规则变更后，无需操作。

    FaviconCache 是全局的，Bookmark.favicon_file 已移除。
    规则变更只是改变了查询 key，渲染时自动使用新规则查表。
    """


# ---------------------------------------------------------------------------
# Favicon 定时刷新（periodic task）
# ---------------------------------------------------------------------------


def _parse_cron_schedule(cron_str: str) -> dict | None:
    """解析五字段 cron 表达式为 huey crontab 的 kwargs。

    标准 cron 格式：分钟 小时 日 月 星期
    空字符串或 "off" 表示禁用定时刷新。
    解析失败时回退到默认值 "0 0 */7 * *"。
    """
    if not cron_str or cron_str.strip().lower() == "off":
        return None
    fields = cron_str.strip().split()
    if len(fields) != 5:
        cron_str = "0 0 */7 * *"
        fields = cron_str.split()
    return {
        "minute": fields[0],
        "hour": fields[1],
        "day": fields[2],
        "month": fields[3],
        "day_of_week": fields[4],
    }


def _cron_interval_seconds(schedule: dict) -> int:
    """从 cron schedule 估算最小间隔（秒），用于 staleness 过滤。

    day_of_week 非 * → 周期间隔（7 天）
    day 为 */N → N 天
    day 为 * → 每天
    day 为逗号分隔日期 → 计算最小间隔天数
    其他 → 默认 7 天
    """
    day = schedule.get("day", "*")
    dow = schedule.get("day_of_week", "*")

    if dow != "*":
        return 7 * 86400

    if day.startswith("*/"):
        try:
            n = int(day[2:])
            if n > 0:
                return n * 86400
        except ValueError:
            pass

    if day == "*":
        return 86400

    if "," in day:
        try:
            days = sorted(int(d.strip()) for d in day.split(",") if d.strip())
            if len(days) >= 2:
                gaps = [days[i + 1] - days[i] for i in range(len(days) - 1)]
                wrap = days[0] + 31 - days[-1]
                return min(gaps + [wrap]) * 86400
        except (ValueError, IndexError):
            pass

    return 7 * 86400


_favicon_refresh_schedule = _parse_cron_schedule(settings.LD_FAVICON_REFRESH_SCHEDULE)
if _favicon_refresh_schedule:

    @huey.periodic_task(crontab(**_favicon_refresh_schedule))
    def _scheduled_favicon_refresh_task():
        """定时刷新超过间隔天数的 favicon（基于 cron 估算的间隔）。

        遍历 FaviconCache 中所有 SUCCESS 状态的域名，
        入队重新获取任务。已存在且最新的 favicon 不会被覆盖（stale-while-revalidate）。
        运行时检查 LD_ENABLE_REFRESH_FAVICONS 和 LD_DISABLE_BACKGROUND_TASKS。
        """
        if not settings.LD_ENABLE_REFRESH_FAVICONS:
            return
        if settings.LD_DISABLE_BACKGROUND_TASKS:
            return

        # 检查是否有任何用户启用了 favicon，如果没有则跳过刷新
        from bookmarks.models import FaviconCache, UserProfile

        if not UserProfile.objects.filter(enable_favicons=True).exists():
            logger.debug("No users with favicons enabled, skipping scheduled refresh")
            return

        interval = _cron_interval_seconds(_favicon_refresh_schedule)
        stale_threshold = timezone.now() - timedelta(seconds=interval)

        domains = list(
            FaviconCache.objects.filter(
                status=FaviconCache.STATUS_SUCCESS,
                fetched_at__lt=stale_threshold,
            )
            .exclude(favicon_file="")
            .values_list("domain", flat=True)
        )
        for domain in domains:
            task_dispatch.enqueue(_fetch_domain_favicon_task, 0, domain)

        logger.info(
            "Scheduled favicon refresh: enqueued %d domains (stale > %d days)",
            len(domains),
            interval // 86400,
        )


@huey.periodic_task(crontab(minute="*"))
def reap_favicon_pending():
    """每分钟回收「pending 太久且不在队列里」的域名（L1 自愈）。"""
    requeued = task_reapers.reap_stale_favicon_pending(
        pending_timeout_seconds=settings.LD_FAVICON_PENDING_TIMEOUT_SEC,
        running_grace_seconds=settings.LD_TASK_RUN_STUCK_SEC,
    )
    if requeued:
        logger.info("Re-enqueued %d stale favicon tasks", requeued)
