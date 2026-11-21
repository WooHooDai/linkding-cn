"""预览图抓取、批量预取与临时文件清理。"""

import logging
import os
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone
from huey.exceptions import RetryTask

from bookmarks.models import Bookmark
from bookmarks.services import (
    preview_image_loader,
    task_dispatch,
    task_lease,
)

from .runtime import (
    GATE_BULK,
    PRIORITY_PREVIEW,
    logger,
    task,
)

PREVIEW_IMAGE_MAX_RETRIES = 3
PREVIEW_IMAGE_RETRY_DELAYS = [60, 240, 960]


def is_preview_feature_active(user: User) -> bool:
    return (
        user.profile.enable_preview_images and not settings.LD_DISABLE_BACKGROUND_TASKS
    )


def _preview_image_should_skip(bookmark: Bookmark) -> bool:
    """判断预览图是否处于无需自动重试的状态。"""
    if bookmark.preview_image_file:
        return True
    if bookmark.preview_image_retry_count >= PREVIEW_IMAGE_MAX_RETRIES:
        return True
    return bool(
        bookmark.preview_image_next_retry_at
        and bookmark.preview_image_next_retry_at > timezone.now()
    )


def load_preview_image(
    user: User,
    bookmark: Bookmark,
    priority: int | None = None,
    force: bool = False,
):
    if not is_preview_feature_active(user):
        return
    if not force and _preview_image_should_skip(bookmark):
        return
    if force:
        bookmark.preview_image_retry_count = 0
        bookmark.preview_image_next_retry_at = None
        bookmark.save(
            update_fields=["preview_image_retry_count", "preview_image_next_retry_at"]
        )
    task_dispatch.enqueue(
        _load_preview_image_task, bookmark.id, force=force, priority=priority
    )


@task(
    priority=PRIORITY_PREVIEW,
    gate=GATE_BULK,
    track_key=lambda filepath: os.path.basename(filepath),
)
def delete_preview_image_temp_file(filepath: str):
    logger.debug(
        f"Followed temporary preview image file will be deleted after a while: {filepath}"
    )
    if os.path.exists(filepath):
        os.remove(filepath)
        logger.info("Deleted temporary preview image file: %s", filepath)


@task(
    priority=PRIORITY_PREVIEW,
    gate=GATE_BULK,
    track_key=lambda bookmark_id, force=False: f"bookmark:{bookmark_id}",
    track_bookmark=lambda bookmark_id, force=False: bookmark_id,
)
@task_lease.single_flight(
    lambda bookmark_id, force=False: f"preview-bookmark:{bookmark_id}", ttl=120
)
def _load_preview_image_task(bookmark_id: int, force: bool = False):
    """同一条书签同时只跑一个预览图任务；抢不到就让位（TaskSkipped）。"""
    return _load_preview_image_task_unlocked(bookmark_id, force)


def _load_preview_image_task_unlocked(bookmark_id: int, force: bool = False):
    try:
        bookmark = Bookmark.objects.get(id=bookmark_id)
    except Bookmark.DoesNotExist:
        return

    logger.info("Load preview image for bookmark. url=%s", bookmark.url)

    try:
        new_preview_image_file = preview_image_loader.load_preview_image(
            bookmark.url, bookmark, force=force
        )
    except Exception:
        logger.exception("Failed to load preview image. bookmark_id=%s", bookmark_id)
        new_preview_image_file = None

    if new_preview_image_file:
        bookmark.preview_image_file = new_preview_image_file
        bookmark.preview_image_retry_count = 0
        bookmark.preview_image_next_retry_at = None
        bookmark.save(
            update_fields=[
                "preview_image_file",
                "preview_image_retry_count",
                "preview_image_next_retry_at",
            ]
        )
        logger.info(
            f"Successfully updated preview image for bookmark. url={bookmark.url} preview_image_file={new_preview_image_file}"
        )
        return

    next_count = bookmark.preview_image_retry_count + 1
    if next_count < PREVIEW_IMAGE_MAX_RETRIES:
        delay = PREVIEW_IMAGE_RETRY_DELAYS[next_count - 1]
        bookmark.preview_image_retry_count = next_count
        bookmark.preview_image_next_retry_at = timezone.now() + timedelta(seconds=delay)
        bookmark.save(
            update_fields=[
                "preview_image_retry_count",
                "preview_image_next_retry_at",
            ]
        )
        raise RetryTask(delay=delay) from None

    bookmark.preview_image_retry_count = PREVIEW_IMAGE_MAX_RETRIES
    bookmark.preview_image_next_retry_at = None
    bookmark.save(
        update_fields=["preview_image_retry_count", "preview_image_next_retry_at"]
    )
    logger.info("Preview image failed permanently for bookmark. url=%s", bookmark.url)


def schedule_bookmarks_without_previews(user: User):
    if is_preview_feature_active(user):
        task_dispatch.enqueue(_batch_load_preview_images_task, user.id)


@task(
    priority=PRIORITY_PREVIEW,
    gate=GATE_BULK,
    track_key=lambda user_id: f"user:{user_id}",
)
def _batch_load_preview_images_task(user_id: int):
    user = User.objects.get(id=user_id)
    bookmarks = Bookmark.objects.filter(
        Q(preview_image_file__exact=""),
        owner=user,
    )

    # TODO: Implement bulk task creation
    for bookmark in bookmarks:
        if _preview_image_should_skip(bookmark):
            continue
        try:
            task_dispatch.enqueue(_load_preview_image_task, bookmark.id)
        except Exception as exc:
            logging.exception(exc)


# ---------------------------------------------------------------------------
# 元数据补齐与刷新
#
# 两个动作语义不同，不可互相替代：
#   - 补齐（enrich）：只填为空的字段，不覆盖已有内容
#   - 刷新（refresh）：重新抓取并覆盖，抓不到（None）时保留原值
# 两者都不生成 HTML 快照。
# ---------------------------------------------------------------------------
