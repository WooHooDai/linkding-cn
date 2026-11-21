"""后台任务压测：造负载 + 打点（全部数据来自 TaskRun 与入队时间）。

模式：
  bulk-preview <count> [--user NAME]   批量预览图（BULK 闸门），伪造 force 刷新
  probe [--user NAME]                  紧急探针：一条元数据刷新（NONE 闸门）
  favicon <count> [--user NAME]        批量 favicon 抓取（BULK 闸门）

脚本只负责入队与记录时间戳；之后用 task_report.py 按 TaskRun 出表。
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "bookmarks.settings.dev")


def _setup():
    import django

    django.setup()


def _user(username: str):
    from django.contrib.auth.models import User

    return User.objects.get(username=username)


def _newest_bookmarks(user, count: int, only_with_preview: bool = False):
    from bookmarks.models import Bookmark

    query = Bookmark.objects.filter(owner=user, is_deleted=False)
    if only_with_preview:
        # 优先挑「历史上抓到过预览图」的书签，把网络差异从调度指标里摘出去
        query = query.exclude(preview_image_file="")
    return list(query.order_by("-date_added")[:count])


def _bulk_preview(count: int, username: str, only_with_preview: bool = False) -> None:
    from bookmarks.models import Bookmark
    from bookmarks.services.tasks import load_preview_image

    user = _user(username)
    bookmarks = _newest_bookmarks(user, count, only_with_preview=only_with_preview)
    # 清掉重试状态，保证每个都被真正拉一次（不是走「已达上限」跳过）
    Bookmark.objects.filter(id__in=[b.id for b in bookmarks]).update(
        preview_image_retry_count=0, preview_image_next_retry_at=None
    )
    started = time.time()
    for bookmark in bookmarks:
        load_preview_image(user, bookmark, force=True)
    print(
        json.dumps(
            {
                "mode": "bulk-preview",
                "at": started,
                "enqueued": len(bookmarks),
                "seconds": round(time.time() - started, 3),
                "bookmark_ids": [b.id for b in bookmarks],
            },
            ensure_ascii=False,
        )
    )


def _bulk_favicon(count: int, username: str) -> None:
    from bookmarks.services.tasks import load_favicon

    user = _user(username)
    bookmarks = _newest_bookmarks(user, count)
    domains = []
    for bookmark in bookmarks:
        load_favicon(user, bookmark)
        domains.append(bookmark.url)
    print(
        json.dumps(
            {"mode": "favicon", "enqueued": len(bookmarks), "urls": domains},
            ensure_ascii=False,
        )
    )


def _probe(username: str) -> None:
    from bookmarks.services import task_dispatch
    from bookmarks.services.tasks import PRIORITY_CORE, _refresh_metadata_task

    user = _user(username)
    bookmark = _newest_bookmarks(user, 1)[0]
    started = time.time()
    task_dispatch.enqueue(_refresh_metadata_task, bookmark.id, priority=PRIORITY_CORE)
    print(
        json.dumps(
            {
                "mode": "probe",
                "at": started,
                "bookmark_id": bookmark.id,
                "url": bookmark.url,
            },
            ensure_ascii=False,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", default="testuser")
    sub = parser.add_subparsers(dest="mode", required=True)
    p_preview = sub.add_parser("bulk-preview")
    p_preview.add_argument("count", type=int)
    p_preview.add_argument(
        "--only-with-preview",
        action="store_true",
        help="只挑历史上抓到过预览图的书签，隔离网络差异",
    )
    p_favicon = sub.add_parser("favicon")
    p_favicon.add_argument("count", type=int)
    sub.add_parser("probe")
    args = parser.parse_args()

    _setup()
    if args.mode == "bulk-preview":
        _bulk_preview(args.count, args.user, args.only_with_preview)
    elif args.mode == "favicon":
        _bulk_favicon(args.count, args.user)
    else:
        _probe(args.user)


if __name__ == "__main__":
    main()
