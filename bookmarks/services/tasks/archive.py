"""Web Archive（Wayback Machine）快照任务。"""

import waybackpy
from django.conf import settings
from django.contrib.auth.models import User
from waybackpy.exceptions import TooManyRequestsError, WaybackError

from bookmarks.models import Bookmark, UserProfile
from bookmarks.services import (
    task_dispatch,
)

from .runtime import PRIORITY_CORE, logger, task


def is_web_archive_integration_active(user: User) -> bool:
    background_tasks_enabled = not settings.LD_DISABLE_BACKGROUND_TASKS
    web_archive_integration_enabled = (
        user.profile.web_archive_integration
        == UserProfile.WEB_ARCHIVE_INTEGRATION_ENABLED
    )

    return background_tasks_enabled and web_archive_integration_enabled


def create_web_archive_snapshot(
    user: User,
    bookmark: Bookmark,
    force_update: bool,
    priority: int | None = None,
):
    if is_web_archive_integration_active(user):
        task_dispatch.enqueue(
            _create_web_archive_snapshot_task,
            bookmark.id,
            force_update,
            priority=priority,
        )


def _create_wayback_snapshot(bookmark: Bookmark):
    logger.info("Create new snapshot for bookmark. url=%s...", bookmark.url)
    archive = waybackpy.WaybackMachineSaveAPI(
        bookmark.url, settings.LD_DEFAULT_USER_AGENT, max_tries=1
    )
    archive.save()
    bookmark.web_archive_snapshot_url = archive.archive_url
    bookmark.save(update_fields=["web_archive_snapshot_url"])
    logger.info("Successfully created new snapshot for bookmark:. url=%s", bookmark.url)


@task(
    priority=PRIORITY_CORE,
    track_key=lambda bookmark_id, force_update: f"bookmark:{bookmark_id}",
    track_bookmark=lambda bookmark_id, force_update: bookmark_id,
)
def _create_web_archive_snapshot_task(bookmark_id: int, force_update: bool):
    try:
        bookmark = Bookmark.objects.get(id=bookmark_id)
    except Bookmark.DoesNotExist:
        return

    # Skip if snapshot exists and update is not explicitly requested
    if bookmark.web_archive_snapshot_url and not force_update:
        return

    # Create new snapshot
    try:
        _create_wayback_snapshot(bookmark)
        return
    except TooManyRequestsError:
        logger.error(
            f"Failed to create snapshot due to rate limiting. url={bookmark.url}"
        )
    except WaybackError as error:
        logger.error(
            f"Failed to create snapshot. url={bookmark.url}",
            exc_info=error,
        )


# ---------------------------------------------------------------------------
# Favicon 加载与刷新（域名级）
# ---------------------------------------------------------------------------
