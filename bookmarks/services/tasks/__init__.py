"""后台任务门面：调用方仍用 `from bookmarks.services import tasks`。

按域拆成 runtime / archive / favicon / preview / metadata / snapshot / article 七个模块；
这里把公开符号和测试要用的私有符号原样 re-export，引用面与搬迁前完全一致。
这里不放任何逻辑（门面契约测试见 bookmarks/tests/test_tasks_package.py）。
"""

# 门面是一张清单：按域分组，方便一眼看出「谁定义谁」。
# fmt: off
from .runtime import (  # noqa: F401, I001
    logger, PRIORITY_READING, PRIORITY_MANUAL_SNAPSHOT, PRIORITY_NEW_BOOKMARK, PRIORITY_CORE,
    PRIORITY_SUBSCRIPTION, PRIORITY_FAVICON, PRIORITY_PREVIEW, GATE_NONE, GATE_BULK,
    _consumer_worker_count, NON_URGENT_SLOTS, _non_urgent_slots, acquire_non_urgent_slot,
    release_non_urgent_slot, _worker_id, _derive, _asset_track_bookmark, task,
    _bookmark_username, prune_task_runs, reap_stuck_task_runs_task
)
from .archive import (  # noqa: F401
    is_web_archive_integration_active, create_web_archive_snapshot, _create_wayback_snapshot,
    _create_web_archive_snapshot_task
)
from .favicon import (  # noqa: F401
    is_favicon_feature_active, _resolve_domain, _is_fetchable, ensure_favicon, refresh_favicon_for_url,
    refresh_favicons_for_bookmarks, load_favicon, refresh_favicon, _enqueue_favicon_task,
    _set_favicon_pending_for_enqueue, _fetch_domain_favicon_task,
    _fetch_domain_favicon_task_unlocked, schedule_bookmarks_without_favicons,
    _batch_load_favicons_task, schedule_refresh_favicons, _batch_refresh_favicons_task,
    rename_favicon_for_domain_config, _parse_cron_schedule, _cron_interval_seconds,
    _favicon_refresh_schedule, reap_favicon_pending
)
from .preview import (  # noqa: F401
    PREVIEW_IMAGE_MAX_RETRIES, PREVIEW_IMAGE_RETRY_DELAYS, is_preview_feature_active,
    _preview_image_should_skip, load_preview_image, delete_preview_image_temp_file,
    _load_preview_image_task, _load_preview_image_task_unlocked,
    schedule_bookmarks_without_previews, _batch_load_preview_images_task
)
from .metadata import (  # noqa: F401
    schedule_metadata_enrichment, schedule_metadata_refresh, _enrich_metadata_task,
    _refresh_metadata_task
)
from .snapshot import (  # noqa: F401
    INTERACTIVE_CAPTURE_PRIORITY, _SNAPSHOT_TASK_NAME, _interactive_snapshot_waiting,
    is_html_snapshot_feature_active, _trigger_html_snapshot_dispatcher,
    _is_snapshot_disabled_by_adapter, _get_bookmark_username,
    _get_html_snapshot_cooldown_seconds, _select_next_html_snapshot_asset,
    _get_html_snapshot_dispatcher_tick_seconds, _snapshot_tick_delay,
    _snapshot_domain_eligible_at, reset_snapshot_tick_state, SNAPSHOT_TICK_LEASE,
    _run_html_snapshot_tick, _dispatch_html_snapshot_asset, _html_snapshot_tick_task, create_html_snapshot,
    create_html_snapshots, _schedule_html_snapshots_task, _resume_articles_after_snapshot,
    _create_html_snapshot_task, create_missing_html_snapshots
)
from .article import (  # noqa: F401
    _TEMPORARY_SNAPSHOT_LOCK, create_article, create_html_articles,
    _load_snapshot_asset_content, _load_snapshot_content, _requires_snapshot_before_article,
    _ArticleWaitingForSnapshot, _is_reader_use_async, _pending_snapshot_asset_for_article,
    _create_snapshot_for_article, write_article_waiting, _clear_article_waiting,
    resume_articles_waiting_for_snapshot, _create_temporary_snapshot,
    _parse_snapshot_for_reader, _create_article_task, reap_articles_waiting_for_snapshot
)
from .purge import (  # noqa: F401
    schedule_hard_delete, purge_expired, purge_expired_bookmarks_task,
    _hard_delete_task, _purge_bookmark
)
# fmt: on

# fmt: off
__all__ = [
    "GATE_BULK", "GATE_NONE", "INTERACTIVE_CAPTURE_PRIORITY", "NON_URGENT_SLOTS", "PREVIEW_IMAGE_MAX_RETRIES", "PREVIEW_IMAGE_RETRY_DELAYS",
    "PRIORITY_CORE", "PRIORITY_FAVICON", "PRIORITY_MANUAL_SNAPSHOT", "PRIORITY_NEW_BOOKMARK", "PRIORITY_PREVIEW",
    "PRIORITY_READING", "PRIORITY_SUBSCRIPTION", "SNAPSHOT_TICK_LEASE", "acquire_non_urgent_slot", "create_article",
    "create_html_articles", "create_html_snapshot", "create_html_snapshots", "create_missing_html_snapshots", "create_web_archive_snapshot",
    "delete_preview_image_temp_file", "ensure_favicon", "is_favicon_feature_active", "is_html_snapshot_feature_active", "is_preview_feature_active",
    "is_web_archive_integration_active", "load_favicon", "load_preview_image", "prune_task_runs", "reap_stuck_task_runs_task",
    "reap_articles_waiting_for_snapshot", "reap_favicon_pending", "refresh_favicon", "refresh_favicon_for_url", "refresh_favicons_for_bookmarks",
    "release_non_urgent_slot", "rename_favicon_for_domain_config", "reset_snapshot_tick_state", "resume_articles_waiting_for_snapshot", "schedule_bookmarks_without_favicons",
    "schedule_bookmarks_without_previews", "schedule_metadata_enrichment", "schedule_metadata_refresh", "schedule_refresh_favicons", "task",
    "write_article_waiting",
    "schedule_hard_delete", "purge_expired", "purge_expired_bookmarks_task",
]
# fmt: on
