"""元数据补全与刷新。"""

from django.conf import settings
from django.utils import timezone

from bookmarks.models import Bookmark
from bookmarks.services import (
    task_dispatch,
)
from bookmarks.services.website_loader import load_website_metadata
from bookmarks.utils import (
    normalize_url,
)

from . import preview
from .runtime import PRIORITY_CORE, _bookmark_username, logger, task


def schedule_metadata_enrichment(
    bookmark: Bookmark,
    overwrite: bool = False,
    ignore_cache: bool = True,
    priority: int | None = None,
):
    if not settings.LD_DISABLE_BACKGROUND_TASKS:
        task_dispatch.enqueue(
            _enrich_metadata_task,
            bookmark.id,
            overwrite=overwrite,
            ignore_cache=ignore_cache,
            priority=priority,
        )


def schedule_metadata_refresh(bookmark: Bookmark, priority: int | None = None):
    if not settings.LD_DISABLE_BACKGROUND_TASKS:
        task_dispatch.enqueue(_refresh_metadata_task, bookmark.id, priority=priority)


@task(
    retries=3,
    priority=PRIORITY_CORE,
    track_key=lambda bookmark_id, *args, **kwargs: f"bookmark:{bookmark_id}",
    track_bookmark=lambda bookmark_id, *args, **kwargs: bookmark_id,
)
def _enrich_metadata_task(
    bookmark_id: int,
    overwrite: bool = False,
    ignore_cache: bool = True,
):
    try:
        bookmark = Bookmark.objects.get(id=bookmark_id)
    except Bookmark.DoesNotExist:
        return

    logger.info("Enrich metadata for bookmark. url=%s", bookmark.url)

    username = _bookmark_username(bookmark)
    try:
        metadata = load_website_metadata(
            bookmark.url,
            ignore_cache=ignore_cache,
            username=username,
        )
    except Exception as exc:
        from site_adapters.services.issues import (
            code_from_exception,
            note_state,
            report,
        )

        code, source = code_from_exception(exc, "metadata")
        report(
            phase="metadata",
            code=code,
            bookmark=bookmark,
            source=source,
            message=str(exc),
        )
        note_state(
            bookmark=bookmark,
            phase="metadata",
            state="failed",
            code=code,
            message=str(exc),
        )
        raise
    from site_adapters.services.issues import note_metadata_result

    note_metadata_result(bookmark, metadata, username)
    update_fields = []

    if (
        (overwrite or bookmark.has_placeholder_title)
        and metadata.title is not None
        and metadata.title != bookmark.title
    ):
        bookmark.title = metadata.title
        update_fields.append("title")

    if (
        (overwrite or not bookmark.description)
        and metadata.description is not None
        and metadata.description != bookmark.description
    ):
        bookmark.description = metadata.description
        update_fields.append("description")

    if (
        (overwrite or not bookmark.author)
        and metadata.author
        and metadata.author != bookmark.author
    ):
        bookmark.author = metadata.author
        update_fields.append("author")

    if (
        (overwrite or not bookmark.preview_image_remote_url)
        and metadata.preview_image
        and metadata.preview_image != bookmark.preview_image_remote_url
    ):
        bookmark.preview_image_remote_url = metadata.preview_image
        update_fields.append("preview_image_remote_url")

    if update_fields:
        bookmark.date_modified = timezone.now()
        update_fields.append("date_modified")
        bookmark.save(update_fields=update_fields)
        logger.info("Successfully enriched metadata for bookmark. url=%s", bookmark.url)


@task(
    priority=PRIORITY_CORE,
    track_key=lambda bookmark_id, *args, **kwargs: f"bookmark:{bookmark_id}",
    track_bookmark=lambda bookmark_id, *args, **kwargs: bookmark_id,
)
def _refresh_metadata_task(bookmark_id: int):
    try:
        bookmark = Bookmark.objects.get(id=bookmark_id)
    except Bookmark.DoesNotExist:
        return

    logger.info("Refresh metadata for bookmark. url=%s", bookmark.url)

    username = _bookmark_username(bookmark)
    try:
        metadata = load_website_metadata(
            bookmark.url,
            ignore_cache=True,
            username=username,
        )
    except Exception as exc:
        from site_adapters.services.issues import (
            code_from_exception,
            note_state,
            report,
        )

        code, source = code_from_exception(exc, "metadata")
        report(
            phase="metadata",
            code=code,
            bookmark=bookmark,
            source=source,
            message=str(exc),
        )
        note_state(
            bookmark=bookmark,
            phase="metadata",
            state="failed",
            code=code,
            message=str(exc),
        )
        raise
    from site_adapters.services.issues import note_metadata_result

    note_metadata_result(bookmark, metadata, username)
    update_fields = []
    preview_image_changed = False

    if metadata.title is not None:
        bookmark.title = metadata.title
        update_fields.append("title")
    if metadata.description is not None:
        bookmark.description = metadata.description
        update_fields.append("description")
    if metadata.author:
        bookmark.author = metadata.author
        update_fields.append("author")
    if metadata.preview_image:
        preview_image_changed = (
            metadata.preview_image != bookmark.preview_image_remote_url
        )
        bookmark.preview_image_remote_url = metadata.preview_image
        update_fields.append("preview_image_remote_url")
        if preview_image_changed and bookmark.preview_image_file:
            # 让新远程图先展示，本地文件由下方下载任务完成后写回
            bookmark.preview_image_file = ""
            update_fields.append("preview_image_file")
    if metadata.url and metadata.url != bookmark.url:
        bookmark.url = metadata.url
        bookmark.url_normalized = normalize_url(bookmark.url)
        update_fields.extend(["url", "url_normalized"])

    if update_fields:
        bookmark.date_modified = timezone.now()
        update_fields.append("date_modified")
        bookmark.save(update_fields=update_fields)
        logger.info(
            "Successfully refreshed metadata for bookmark. url=%s", bookmark.url
        )

    if preview_image_changed and not settings.LD_DISABLE_BACKGROUND_TASKS:
        # 远程图已换，重新下载本地预览文件
        preview.load_preview_image(bookmark.owner, bookmark, force=True)


# ---------------------------------------------------------------------------
# HTML 快照生成（SingleFile 归档）
#
# 采用"调度器 + 冷却窗口"模式：
#   - 每次需要生成快照时，创建 STATUS_PENDING 资产并启动调度器
#   - 调度器按域名冷却间隔串行调度，避免对同一域名频繁抓取
#   - 每分钟定时兜底，确保中断后未完成的任务能被重新拾起
# ---------------------------------------------------------------------------
