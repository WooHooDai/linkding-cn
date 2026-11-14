"""
同步抓取测试（抓取诊断页用）

按目标执行：健康检查 / 元数据 / 快照 / 阅读页 / 完整流程，全部在请求线程里同步跑，
便于用户点一下立刻看到结果。**不写 AdapterPhaseState**（测试不算正式抓取）。

临时产物写进 ``data/site_adapters/test/<bookmark_id>/``：

- 每次新测试先删掉该目录（上一次的临时文件）
- 其他书签目录超过 30 分钟未更新也顺带清理
"""

import json
import logging
import os
import shutil
import time

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

TEST_TTL_SECONDS = 30 * 60
# 页面访问触发的清理最多每 10 分钟跑一次，避免每次打开诊断页都扫目录
CLEANUP_INTERVAL_SECONDS = 10 * 60
# 兜底上限：即使 TTL 逻辑失效，也不让目录无限增长
MAX_DIRS = 500

_last_cleanup_at = 0.0

TARGETS = ("health", "metadata", "snapshot", "reader", "full")


def test_root() -> str:
    return os.path.join(settings.LD_SITE_ADAPTERS_DIR, "test")


def bookmark_test_dir(bookmark_id: int) -> str:
    return os.path.join(test_root(), str(bookmark_id))


def delete_bookmark_files(bookmark_id: int) -> bool:
    """删除某个书签的测试产物目录，返回是否真的删了东西。"""
    path = bookmark_test_dir(bookmark_id)
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True


def cleanup_stale(now: float | None = None, force: bool = False) -> int:
    """按 TTL 清理过期目录；默认限频（10 分钟一次）。"""
    global _last_cleanup_at
    current = now or time.time()
    if not force and current - _last_cleanup_at < CLEANUP_INTERVAL_SECONDS:
        return 0
    _last_cleanup_at = current

    root = test_root()
    if not os.path.isdir(root):
        return 0
    cutoff = current - TEST_TTL_SECONDS
    removed = 0
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue
        try:
            if os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def enforce_limits(max_dirs: int = MAX_DIRS) -> int:
    """目录数超过上限时，按修改时间从旧到新删除，返回删除数量。"""
    root = test_root()
    if not os.path.isdir(root):
        return 0
    entries = []
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if os.path.isdir(path):
            try:
                entries.append((os.path.getmtime(path), path))
            except OSError:
                continue
    overflow = len(entries) - max_dirs
    if overflow <= 0:
        return 0
    entries.sort()
    for _, path in entries[:overflow]:
        shutil.rmtree(path, ignore_errors=True)
    return overflow


def prepare_dir(bookmark_id: int) -> str:
    cleanup_stale(force=True)
    path = bookmark_test_dir(bookmark_id)
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def run(bookmark, username: str = "", target: str = "full") -> dict:
    """按 target 同步执行；单步失败不中断，返回实际执行过的步骤。"""
    from bookmarks.services import health_checker, reader_processor, website_loader
    from bookmarks.services.snapshot_processor import create_snapshot
    from site_adapters.services.config.resolver import (
        get_reader_config,
        get_snapshot_config,
    )

    if target not in TARGETS:
        target = "full"

    url = bookmark.url
    username = username or (bookmark.owner.username if bookmark.owner else "")
    workdir = prepare_dir(bookmark.id)
    started_all = time.monotonic()
    steps = []

    def wanted(phase: str) -> bool:
        return target == "full" or target == phase

    def add(phase, state, reason, detail, started):
        steps.append(
            {
                "phase": phase,
                "state": state,
                "reason": reason,
                "detail": detail,
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        )

    # 健康检查
    if wanted("health"):
        started = time.monotonic()
        try:
            health = health_checker.check_url(url, username=username) or {}
            state = "ok" if health.get("status") == "ok" else "failed"
            detail = {
                "status": health.get("status") or "",
                "http_status": health.get("http_status"),
            }
            add("health", state, health.get("reason") or "", detail, started)
        except Exception as exc:  # noqa: BLE001
            add("health", "failed", str(exc), {}, started)

    # 元数据
    if wanted("metadata"):
        started = time.monotonic()
        try:
            metadata = website_loader.load_website_metadata(
                url, ignore_cache=True, username=username
            )
            error = getattr(metadata, "error", None) or ""
            payload = metadata.to_dict() if metadata else {}
            filled = any(
                payload.get(key)
                for key in ("title", "description", "author", "preview_image")
            )
            state = "failed" if (error or not filled) else "ok"
            add(
                "metadata",
                state,
                error or ("" if filled else "No metadata could be parsed."),
                {
                    "title": payload.get("title") or "",
                    "author": payload.get("author") or "",
                    "description": payload.get("description") or "",
                    "preview_image": payload.get("preview_image") or "",
                },
                started,
            )
        except Exception as exc:  # noqa: BLE001
            add("metadata", "failed", str(exc), {}, started)

    # 快照（阅读页需要它，所以 target=reader 时也执行，但不作为结果返回）
    need_snapshot = wanted("snapshot") or target in ("reader", "full")
    snapshot_path = ""
    snapshot_ext = "html"
    snapshot_state = None
    if need_snapshot:
        started = time.monotonic()
        try:
            snap_config = get_snapshot_config(url, username=username) or {}
            if snap_config.get("enabled", True) is False:
                snapshot_state = (
                    "skipped",
                    "Snapshots are disabled by the adapter.",
                    {},
                    started,
                )
            else:
                from bookmarks.services.website_loader import normalize_content_type

                snapshot_ext = (
                    normalize_content_type(snap_config.get("content_type")) or "html"
                )
                snapshot_path = os.path.join(workdir, f"snapshot.{snapshot_ext}")
                create_snapshot(url, snapshot_path, username=username)
                size = (
                    os.path.getsize(snapshot_path)
                    if os.path.exists(snapshot_path)
                    else 0
                )
                if size:
                    snapshot_state = (
                        "ok",
                        "",
                        {
                            "file": os.path.basename(snapshot_path),
                            "size": size,
                            "filename": os.path.basename(snapshot_path),
                        },
                        started,
                    )
                else:
                    snapshot_state = (
                        "failed",
                        "Snapshot came back empty.",
                        {},
                        started,
                    )
        except Exception as exc:  # noqa: BLE001
            snapshot_state = ("failed", str(exc), {}, started)
        if wanted("snapshot") and snapshot_state:
            add("snapshot", *snapshot_state)

    # 阅读页
    if wanted("reader"):
        started = time.monotonic()
        try:
            reader_config = get_reader_config(url, username=username) or {}
            use_async = (
                reader_config.get("defuddle_args") or {}
            ).get("useAsync") is True
            if snapshot_path and os.path.exists(snapshot_path):
                with open(snapshot_path, encoding="utf-8") as fh:
                    raw = fh.read()
                if snapshot_ext in ("json", "xml"):
                    article = reader_processor.parse_content(
                        raw, snapshot_ext, url=url, username=username
                    )
                else:
                    article = reader_processor.parse_html(
                        raw, url=url, username=username
                    )
            elif use_async:
                article = reader_processor.parse_url(url, username=username)
            else:
                raise RuntimeError("No snapshot available for reader mode.")
            content = article.get("content") or ""
            if not content.strip():
                add(
                    "reader",
                    "failed",
                    "No article content could be parsed.",
                    {},
                    started,
                )
            else:
                reader_path = os.path.join(workdir, "reader.html")
                with open(reader_path, "w", encoding="utf-8") as fh:
                    fh.write(content)
                # 阅读视图预览需要标题/字数等元数据（与 admin 的 sidecar 一致）
                with open(
                    os.path.join(workdir, "reader.json"), "w", encoding="utf-8"
                ) as fh:
                    json.dump(
                        {
                            "title": article.get("title") or "",
                            "word_count": article.get("wordCount") or 0,
                            "original_url": url,
                            "snapshot_url": "",
                        },
                        fh,
                        ensure_ascii=False,
                    )
                add(
                    "reader",
                    "ok",
                    "",
                    {
                        "title": article.get("title") or "",
                        "word_count": article.get("wordCount") or 0,
                        "size": os.path.getsize(reader_path),
                        "filename": "reader.html",
                    },
                    started,
                )
        except Exception as exc:  # noqa: BLE001
            add("reader", "failed", str(exc), {}, started)

    return {
        "target": target,
        "steps": steps,
        "started_at": timezone.localtime().strftime("%Y/%m/%d %H:%M:%S"),
        "duration_ms": int((time.monotonic() - started_all) * 1000),
        "failed": any(step["state"] == "failed" for step in steps),
    }
