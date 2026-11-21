"""阅读模式：文章解析、快照等待协议、续延与回收。"""

import gzip
import os
import random
import threading

from django.conf import settings
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import Bookmark, BookmarkAsset
from bookmarks.services import (
    assets,
    singlefile,
    task_dispatch,
    task_reapers,
)

from . import snapshot
from .runtime import (
    PRIORITY_CORE,
    PRIORITY_READING,
    _asset_track_bookmark,
    _bookmark_username,
    logger,
    task,
)

_TEMPORARY_SNAPSHOT_LOCK = threading.RLock()


def create_article(bookmark: Bookmark, priority: int | None = None) -> BookmarkAsset:
    """创建 pending 状态的文章资产，并提交 defuddle 解析任务。"""
    from bookmarks.services.articles import create_article_asset_pending

    asset = create_article_asset_pending(bookmark)
    task_dispatch.enqueue(
        _create_article_task, asset.id, reader_priority=priority, priority=priority
    )
    return asset


def create_html_articles(bookmark_list: list[Bookmark], priority: int | None = None):
    """批量创建 pending 状态的文章资产，并逐个提交 defuddle 解析任务。"""
    from bookmarks.services.articles import create_article_asset_pending

    for bookmark in bookmark_list:
        asset = create_article_asset_pending(bookmark)
        task_dispatch.enqueue(
            _create_article_task, asset.id, reader_priority=priority, priority=priority
        )


def _load_snapshot_asset_content(
    snapshot: BookmarkAsset | None,
) -> tuple[str | None, str | None]:
    """从快照资产文件中读取原始内容，无法读取时返回 (None, None)。"""
    if (
        not snapshot
        or snapshot.status != BookmarkAsset.STATUS_COMPLETE
        or not snapshot.file
    ):
        return None, None

    filepath = os.path.join(settings.LD_ASSET_FOLDER, snapshot.file)
    if not os.path.exists(filepath):
        return None, None

    try:
        if snapshot.gzip:
            with gzip.open(filepath, "rb") as f:
                return f.read().decode("utf-8"), snapshot.content_type
        else:
            with open(filepath, encoding="utf-8") as f:
                return f.read(), snapshot.content_type
    except Exception:
        logger.warning(
            f"Failed to read snapshot for bookmark. url={snapshot.bookmark.url}",
            exc_info=True,
        )
        return None, None


def _load_snapshot_content(
    bookmark: Bookmark,
) -> tuple[str | None, str | None]:
    """读取书签最新快照的原始内容，无可用快照时返回 (None, None)。"""
    return _load_snapshot_asset_content(bookmark.latest_snapshot)


def _requires_snapshot_before_article(url: str, username: str = "") -> bool:
    """检查站点是否需要先生成快照再提取文章。

    包括自定义脚本、声明式 snapshot 字段，以及使用 XPath/JSONPath
    的 reader contentSelector，因为 Reader 需要从 site-adapters
    处理后的快照中提取内容。
    """
    from site_adapters.services.config.resolver import get_snapshot_config

    # P2-2：用户级适配器覆盖必须生效，否则「某用户关掉快照」会被全局配置盖回
    config = get_snapshot_config(url, username=username)
    if config and (config.get("_raw") or {}).get("snapshot"):
        return True

    from bookmarks.services.reader_processor import (
        _is_json_path_selector,
        _is_xpath_selector,
    )
    from site_adapters.services.config.resolver import get_reader_config

    reader_config = get_reader_config(url, username=username) or {}
    selectors = (reader_config.get("defuddle_args") or {}).get("contentSelector")
    if isinstance(selectors, str):
        selectors = [selectors]
    return any(
        isinstance(selector, str)
        and (_is_xpath_selector(selector) or _is_json_path_selector(selector))
        for selector in (selectors or [])
    )


class _ArticleWaitingForSnapshot(Exception):
    """文章解析需要一张还没有的快照：登记等待后立即返回，不占线程。

    L3 的续延协议用异常表达「要么给我内容，要么告诉我等谁」，不打返回哨兵。
    """

    def __init__(self, snapshot_asset_id: int):
        super().__init__(f"waiting for snapshot asset {snapshot_asset_id}")
        self.snapshot_asset_id = snapshot_asset_id


def _is_reader_use_async(url: str, username: str = "") -> bool:
    """Check whether the reader config enables defuddle async extractors.

    Reads the ``useAsync`` field from the resolved reader section's
    ``defuddle_args``. Defaults to False (set in ``_builtin``),
    so this returns True only when an adapter explicitly sets
    ``reader.defuddle_args.useAsync: true`` for the matched domain/route.
    """
    try:
        from site_adapters.services.config.resolver import get_reader_config

        config = get_reader_config(url, username=username)
        if not config:
            return False
        defuddle_args = config.get("defuddle_args", {})
        return defuddle_args.get("useAsync", False) is True
    except Exception:
        logger.debug("Failed to read reader useAsync flag for %s", url, exc_info=True)
        return False


def _pending_snapshot_asset_for_article(bookmark: Bookmark) -> BookmarkAsset:
    """建/取一张 pending 快照：同一书签已有排队中的快照就复用，不重复抓。"""
    existing = (
        BookmarkAsset.objects.filter(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_PENDING,
        )
        .order_by("-date_created")
        .first()
    )
    if existing is not None:
        return existing
    return assets.create_snapshot_asset(bookmark)


def _create_snapshot_for_article(
    article_asset: BookmarkAsset,
    priority: int = PRIORITY_CORE,
) -> tuple[str, str]:
    """给文章解析准备快照内容。

    ``snapshot.enabled: true``（默认）→ 建/取一张 pending 快照，登记等待后抛
    ``_ArticleWaitingForSnapshot`` 立即返回；快照完成时由 ``resume_articles_
    waiting_for_snapshot`` 续延文章任务。
    ``snapshot.enabled: false`` → 临时快照，不创建 BookmarkAsset，直接返回内容。

    返回 ``(content, content_type)``；拿不到内容抛 ``_ArticleWaitingForSnapshot``
    或返回 ``(None, None)``（临时快照失败）。
    """
    bookmark = article_asset.bookmark
    url = bookmark.url
    username = _bookmark_username(bookmark)

    if snapshot._is_snapshot_disabled_by_adapter(url, username=username):
        # snapshot.enabled=false → 临时快照，不创建 BookmarkAsset
        _, raw_content, snapshot_content_type = _create_temporary_snapshot(
            bookmark, url, username
        )
        return raw_content, snapshot_content_type

    snapshot_asset = _pending_snapshot_asset_for_article(bookmark)
    snapshot_asset.scheduling_priority = priority
    snapshot_asset.save()

    write_article_waiting(article_asset, snapshot_asset.id)
    snapshot._trigger_html_snapshot_dispatcher(priority=priority)
    raise _ArticleWaitingForSnapshot(snapshot_asset.id)


def write_article_waiting(article_asset: BookmarkAsset, snapshot_asset_id: int) -> None:
    """把文章资产标成「等某张快照」；null 才是「不等」，所以写入必须显式。"""
    article_asset.waiting_snapshot_id = snapshot_asset_id
    article_asset.waiting_since = timezone.now()
    article_asset.status = BookmarkAsset.STATUS_PENDING
    article_asset.save(update_fields=["waiting_snapshot_id", "waiting_since", "status"])


def _clear_article_waiting(article_asset: BookmarkAsset) -> None:
    article_asset.waiting_snapshot_id = None
    article_asset.waiting_since = None


def resume_articles_waiting_for_snapshot(snapshot_asset: BookmarkAsset) -> int:
    """快照到达终态后的续延：complete 重排文章，failure/skipped 让文章失败。

    幂等：没有等待者时什么都不做；同一张快照重复回调不会重复入队
    （第二次查不到 waiting_snapshot_id 的行）。
    """
    waiting = BookmarkAsset.objects.filter(
        asset_type=BookmarkAsset.TYPE_ARTICLE,
        status=BookmarkAsset.STATUS_PENDING,
        waiting_snapshot_id=snapshot_asset.id,
    )
    if not waiting.exists():
        return 0

    if snapshot_asset.status == BookmarkAsset.STATUS_COMPLETE:
        count = 0
        for article in waiting:
            _clear_article_waiting(article)
            article.save(update_fields=["waiting_snapshot_id", "waiting_since"])
            task_dispatch.enqueue(
                _create_article_task,
                article.id,
                reader_priority=PRIORITY_READING,
                priority=PRIORITY_READING,
            )
            count += 1
        logger.info(
            "Resumed %d article(s) after snapshot complete. snapshot_asset=%s",
            count,
            snapshot_asset.id,
        )
        return count

    for article in waiting:
        _clear_article_waiting(article)
        article.status = BookmarkAsset.STATUS_FAILURE
        article.save(
            update_fields=[
                "waiting_snapshot_id",
                "waiting_since",
                "status",
            ]
        )
    logger.info(
        "Failed %d waiting article(s): snapshot status=%s",
        waiting.count(),
        snapshot_asset.status,
    )
    return 0


def _create_temporary_snapshot(
    bookmark: Bookmark,
    url: str,
    username: str,
) -> tuple[None, str | None, str | None]:
    """生成临时快照 HTML，不创建 BookmarkAsset，用完即删。"""
    import tempfile

    from bookmarks.services.snapshot_processor import create_snapshot
    from site_adapters.services.config.resolver import get_snapshot_config

    config = get_snapshot_config(url, username=username)
    snapshot_extension = "html"
    if config:
        ct = config.get("content_type", "")
        if ct in ("json", "xml"):
            snapshot_extension = ct

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=f".{snapshot_extension}", delete=False
        ) as tmp:
            tmp_path = tmp.name

        with _TEMPORARY_SNAPSHOT_LOCK:
            create_snapshot(url, tmp_path, username=username)
        with open(tmp_path, encoding="utf-8") as f:
            raw_content = f.read()
        content_type = (
            BookmarkAsset.CONTENT_TYPE_HTML
            if snapshot_extension == "html"
            else snapshot_extension
        )
        return None, raw_content, content_type
    except singlefile.SnapshotBusyError:
        raise
    except Exception:
        logger.warning(
            "Failed to create temporary snapshot for article. url=%s",
            url,
            exc_info=True,
        )
        return None, None, None
    finally:
        # tmp_path 为 None 说明临时文件都没建起来（例如 NamedTemporaryFile 自己失败），
        # 原来这里会抛 UnboundLocalError 把真正的错误盖掉（P0-1）
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass
            except Exception:
                logger.debug(
                    "Failed to remove temp snapshot %s", tmp_path, exc_info=True
                )


def _parse_snapshot_for_reader(
    content: str, content_type: str, bookmark: Bookmark
) -> dict:
    """Parse a snapshot with defuddle, dispatching XML/JSON through conversion."""
    from bookmarks.services import reader_processor

    username = _bookmark_username(bookmark)
    if content_type == BookmarkAsset.CONTENT_TYPE_HTML:
        return reader_processor.parse_html(content, url=bookmark.url, username=username)
    return reader_processor.parse_content(
        content,
        content_type,
        url=bookmark.url,
        username=username,
    )


@task(
    retries=2,
    priority=PRIORITY_CORE,
    track_key=lambda asset_id, reader_priority=None: f"asset:{asset_id}",
    track_bookmark=_asset_track_bookmark,
)
def _create_article_task(asset_id: int, reader_priority: int | None = None):
    """Huey 任务：抓取页面 → defuddle 解析 → 保存文章内容。"""
    from bookmarks.services.articles import remove_article, save_article_content

    try:
        asset = BookmarkAsset.objects.get(id=asset_id)
    except BookmarkAsset.DoesNotExist:
        return

    # LIFO dedup: if a newer pending article exists for the same bookmark, skip
    newer_pending = BookmarkAsset.objects.filter(
        bookmark=asset.bookmark,
        asset_type=BookmarkAsset.TYPE_ARTICLE,
        status=BookmarkAsset.STATUS_PENDING,
        date_created__gt=asset.date_created,
    ).exists()
    if newer_pending:
        logger.info(
            f"Skipping stale article task (newer pending exists). url={asset.bookmark.url}"
        )
        remove_article(asset)
        return

    bookmark = asset.bookmark
    logger.info("Create article for bookmark. url=%s", bookmark.url)

    try:
        from bookmarks.services import reader_processor

        url = bookmark.url
        username = _bookmark_username(bookmark)
        use_async = _is_reader_use_async(url, username=username)
        requires_snapshot = _requires_snapshot_before_article(url, username=username)
        logger.debug(
            "Reader routing. url=%s use_async=%s requires_snapshot=%s",
            url,
            use_async,
            requires_snapshot,
        )

        # 1. useAsync=true → defuddle 直接抓取/调 API，无需快照
        if use_async:
            logger.info(
                "Parsing URL directly with defuddle (useAsync=true). url=%s", url
            )
            result = reader_processor.parse_url(url, username=username)
        else:
            # 2. useAsync=false → 需要快照 HTML 作为 defuddle 输入
            raw_content, snapshot_content_type = _load_snapshot_content(bookmark)
            if raw_content:
                # 2a. 已有快照 → 直接用
                logger.info("Using existing snapshot. url=%s", url)
                result = _parse_snapshot_for_reader(
                    raw_content, snapshot_content_type, bookmark
                )
            else:
                # 2b. 无快照 → 需要一张新快照
                # snapshot.enabled=true：登记等待后立即返回（不在这里轮询 60s），
                # 快照完成由 resume_articles_waiting_for_snapshot 续延；
                # snapshot.enabled=false：临时快照，拿不到内容就直接失败。
                logger.info("Creating snapshot for article. url=%s", url)
                raw_content, snapshot_content_type = _create_snapshot_for_article(
                    asset, priority=reader_priority or PRIORITY_CORE
                )
                if not raw_content:
                    raise Exception("Failed to create snapshot for article")
                result = _parse_snapshot_for_reader(
                    raw_content, snapshot_content_type, bookmark
                )

        # 生成标准 HTML 文档：元数据放 head，正文放 body
        from django.utils.html import escape

        content = result["content"]
        head_parts = []
        if result.get("title"):
            head_parts.append(
                f'<meta name="title" content="{escape(result["title"])}">'
            )
        if result.get("wordCount"):
            head_parts.append(
                f'<meta name="word-count" content="{result["wordCount"]}">'
            )
        head = "".join(head_parts)
        title_tag = (
            f"<title>{escape(result['title'])}</title>" if result.get("title") else ""
        )
        content = f"<!DOCTYPE html><html><head>{title_tag}{head}</head><body>{content}</body></html>"

        # Save parsed content
        save_article_content(asset, content, title=result["title"])
        from site_adapters.services.issues import note_state

        note_state(bookmark=bookmark, phase="reader", state="ok")

        logger.info("Successfully created article for bookmark. url=%s", bookmark.url)
    except _ArticleWaitingForSnapshot as waiting:
        # 等待不占线程：登记完就走，快照完成时由续延回调重新入队
        logger.info(
            "Article waiting for snapshot %s. url=%s",
            waiting.snapshot_asset_id,
            bookmark.url,
        )
        return
    except singlefile.SnapshotBusyError:
        logger.info(
            "Article deferred, shared browser profile is busy. url=%s", bookmark.url
        )
        raise RetryTask(delay=random.uniform(1.5, 2.5)) from None
    except Exception as error:
        try:
            remove_article(asset)
        except Exception:
            logger.warning(
                f"Failed to clean up article asset after processing failure. url={bookmark.url}",
                exc_info=True,
            )
        from site_adapters.services.issues import (
            code_from_exception,
            note_state,
            report,
        )

        issue_code, issue_source = code_from_exception(error, "reader")
        report(
            phase="reader",
            code=issue_code,
            bookmark=bookmark,
            source=issue_source,
            message=str(error),
        )
        note_state(
            bookmark=bookmark,
            phase="reader",
            state="failed",
            code=issue_code,
            message=str(error),
        )
        logger.error(
            f"Failed to create article for bookmark. url={bookmark.url}",
            exc_info=error,
        )


@huey.periodic_task(crontab(minute="*"))
def reap_articles_waiting_for_snapshot():
    """每分钟回收两类卡住的文章：等快照超时的，以及丢了消息的孤儿。

    - 「等快照等到超时」：回调可能丢（worker 重启 / 队列被清）。
    - 「孤儿」：还没走到等快照那步就丢了消息（例如升级时任务名变了、整条队列
      作废），资产会永久停在 pending，阅读页只能等前端轮询超时；这里按
      ``READER_SNAPSHOT_DEFER_TIMEOUT_SEC`` 超时后重排一次。
    """
    defer_seconds = settings.READER_SNAPSHOT_DEFER_TIMEOUT_SEC
    recovered = task_reapers.reap_articles_waiting_for_snapshot(
        defer_timeout_seconds=defer_seconds
    )
    if recovered:
        logger.info("Reaped %d article(s) waiting for snapshot", recovered)

    requeued = task_reapers.reap_orphaned_article_assets(
        pending_timeout_seconds=defer_seconds
    )
    if requeued:
        logger.info("Requeued %d orphaned article asset(s)", requeued)
