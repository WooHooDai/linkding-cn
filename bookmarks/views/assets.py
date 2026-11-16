import gzip
import re
from pathlib import Path

from django.conf import settings
from django.http import (
    Http404,
    HttpResponse,
)

from bookmarks.models import BookmarkAsset
from bookmarks.services.bookmarks import mark_bookmark_read_on_open
from bookmarks.utils import is_prefetch_request
from bookmarks.views import access


def _safe_content_disposition_filename(name: str) -> str:
    """Sanitize filename for Content-Disposition header to prevent injection."""
    name = name.replace('"', '_').replace('\n', '_').replace('\r', '_')
    return re.sub(r'[^\w\s.\-()\u4e00-\u9fff]', '_', name)



def _resolve_asset_file_path(asset):
    base_dir = Path(settings.LD_ASSET_FOLDER).resolve()
    candidate_path = Path(asset.file)

    # Prevent absolute-path reads and path traversal outside LD_ASSET_FOLDER.
    if candidate_path.is_absolute():
        raise Http404("Asset file does not exist")

    resolved_path = (base_dir / candidate_path).resolve()
    if not resolved_path.is_file() or base_dir not in resolved_path.parents:
        raise Http404("Asset file does not exist")

    return resolved_path


def _get_asset_content(asset):
    filepath = _resolve_asset_file_path(asset)

    if asset.gzip:
        with gzip.open(filepath, "rb") as f:
            content = f.read()
    else:
        with open(filepath, "rb") as f:
            content = f.read()

    return content


def _mark_read_if_opened_snapshot(request, asset):
    """打开内部快照即视为读过。

    assets.view 也供阅读正文、上传附件使用，只有快照算「打开书签原本的页面」；
    且只认当前的最新快照——翻旧快照只是想看当时存下的那一版，不算把书签读过了。
    共享给别人的书签、未登录访客都不改原主的已读状态。
    """
    if asset.asset_type != BookmarkAsset.TYPE_SNAPSHOT:
        return
    if asset.id != asset.bookmark.latest_snapshot_id:
        return

    user = request.user
    if not user.is_authenticated or asset.bookmark.owner_id != user.id:
        return
    if is_prefetch_request(request):
        return

    mark_bookmark_read_on_open(asset.bookmark, request.user_profile)


def view(request, asset_id: int):
    asset = access.asset_read(request, asset_id)
    _mark_read_if_opened_snapshot(request, asset)
    content = _get_asset_content(asset)

    content_type = asset.content_type
    if "charset" not in content_type.lower() and (
        content_type.startswith("text/")
        or content_type in ("application/json", "application/xml")
    ):
        content_type = f"{content_type}; charset=utf-8"

    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'inline; filename="{asset.download_name}"'
    response["X-Content-Type-Options"] = "nosniff"
    if asset.content_type and asset.content_type.startswith("video/"):
        response["Content-Security-Policy"] = "default-src 'none'; media-src 'self';"
    elif asset.content_type == "application/pdf":
        response["Content-Security-Policy"] = "default-src 'none'; object-src 'self';"
    elif asset.content_type in ("application/json", "application/xml"):
        # Chrome's built-in XML/JSON viewers need the sandbox directive;
        # default-src 'none' disables their built-in formatting.
        response["Content-Security-Policy"] = "sandbox"
    else:
        response["Content-Security-Policy"] = "sandbox allow-scripts"
    return response
