"""
书签抓取诊断页（Bookmark diagnostics）

面向书签属主：一条 URL 的抓取状态（最后一次正式抓取）、认证凭据、适配器信息，
以及单步/全流程的同步测试（测试不写抓取状态，只产出临时文件与本次结果）。
"""

import json
import logging
import os

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from bookmarks.models import Bookmark
from site_adapters.services import pipeline_test
from site_adapters.services.status import (
    build_diagnostics,
    build_fetch_status,
    format_duration,
    from_test_steps,
)

logger = logging.getLogger(__name__)


@login_required
def bookmark_diagnostics(request, bookmark_id):
    bookmark = get_object_or_404(Bookmark, pk=bookmark_id, owner=request.user)
    username = request.user.username

    test_result = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "clean_test_files":
            pipeline_test.delete_bookmark_files(bookmark.id)
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"ok": True})
            return redirect(request.path)
        if action == "run_pipeline":
            target = request.POST.get("target") or "full"
            try:
                test_result = pipeline_test.run(
                    bookmark, username=username, target=target
                )
            except Exception as exc:  # noqa: BLE001 - 测试异常要回显，不能白屏
                logger.exception("Diagnostics test failed")
                test_result = {
                    "target": target,
                    "steps": [],
                    "started_at": "",
                    "duration_ms": 0,
                    "error": str(exc),
                    "failed": True,
                }
    else:
        pipeline_test.cleanup_stale()

    diagnostics = build_diagnostics(
        bookmark, username=username, show_local_adapter=request.user.is_superuser
    )
    test_phases = from_test_steps(
        (test_result or {}).get("steps") or [], bookmark.id
    )

    context = {
        "diagnostics": diagnostics,
        "test_result": test_result,
        "back_url": f"{reverse('linkding:bookmarks.index')}?details={bookmark.id}",
        "credentials_url": reverse("linkding:settings.adapters"),
        "test_result_json": (
            json.dumps(test_result, ensure_ascii=False, indent=2, default=str)
            if test_result
            else ""
        ),
        "test_phases": test_phases,
        "test_duration": format_duration((test_result or {}).get("duration_ms")),
    }

    # 前端 fetch：只回结果片段，避免整页刷新
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        from django.template.loader import render_to_string

        return JsonResponse(
            {
                "html": render_to_string(
                    "site_adapters/_test_result.html", context, request=request
                ),
                "status_html": render_to_string(
                    "site_adapters/_test_status.html", context, request=request
                ),
            }
        )

    return render(request, "site_adapters/bookmark_diagnostics.html", context)


@login_required
def diagnostics_temp_file(request, bookmark_id, filename):
    """读取本页测试产生的临时文件（只允许属主、只允许该目录内的单层文件名）。"""
    bookmark = get_object_or_404(Bookmark, pk=bookmark_id, owner=request.user)
    safe_name = os.path.basename(filename)
    path = os.path.join(pipeline_test.bookmark_test_dir(bookmark.id), safe_name)
    if not os.path.isfile(path):
        raise Http404("Temporary file not found")
    ext = os.path.splitext(safe_name)[1].lower()
    if ext == ".json":
        content_type = "application/json; charset=utf-8"
    elif ext == ".xml":
        content_type = "application/xml; charset=utf-8"
    else:
        content_type = "text/html; charset=utf-8"
    response = FileResponse(open(path, "rb"), content_type=content_type)
    # 与 admin 的快照查看一致：离线 HTML 里可能有无源交互
    response["Content-Security-Policy"] = (
        "sandbox allow-scripts" if ext == ".html" else "sandbox"
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def diagnostics_temp_reader(request, bookmark_id, filename):
    """用测试产物渲染阅读视图（与 admin 的 view-reader 同一模板）。"""
    bookmark = get_object_or_404(Bookmark, pk=bookmark_id, owner=request.user)
    safe_name = os.path.basename(filename)
    workdir = pipeline_test.bookmark_test_dir(bookmark.id)
    path = os.path.join(workdir, safe_name)
    if not os.path.isfile(path):
        raise Http404("Temporary file not found")

    with open(path, encoding="utf-8") as fh:
        content = fh.read()

    meta_path = os.path.splitext(path)[0] + ".json"
    meta = {}
    if os.path.exists(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError, TypeError):
            meta = {}

    return render(
        request,
        "bookmarks/reader/read.html",
        {
            "reader_preview_data": {
                "title": meta.get("title", ""),
                "word_count": meta.get("word_count", 0),
                "content": content,
                "original_url": meta.get("original_url", bookmark.url),
                "snapshot_url": meta.get("snapshot_url", ""),
            },
            "bookmark_data": {},
            "bookmark_id": bookmark.id,
            "asset_id": 0,
            "from_param": "",
            "api_base_url": reverse("linkding:api-root").rstrip("/"),
            "assets_base_url": reverse("linkding:assets.view", args=[0]).rsplit(
                "/0", 1
            )[0],
            "bookmarks_index_url": reverse("linkding:bookmarks.index"),
        },
    )


@login_required
def bookmark_fetch_status(request, bookmark_id):
    """弹窗抓取状态的局部刷新接口：状态 + 是否有任务在跑。"""
    from bookmarks.models import BookmarkAsset

    bookmark = get_object_or_404(Bookmark, pk=bookmark_id, owner=request.user)
    status = build_fetch_status(bookmark)
    pending = bookmark.bookmarkasset_set.filter(
        asset_type=BookmarkAsset.TYPE_SNAPSHOT,
        status=BookmarkAsset.STATUS_PENDING,
    ).exists()
    return JsonResponse(
        {
            "state": status["state"],
            "pending": pending,
            "phases": [
                {
                    "label": item["label"],
                    "state": item["state"],
                    "when": item.get("when", ""),
                }
                for item in status["phases"]
            ],
        }
    )
