import gzip
import logging
import os
import shutil

import requests
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone
from django.utils.translation import gettext as _

from bookmarks.models import Bookmark, BookmarkAsset
from bookmarks.services import singlefile, snapshot_processor
from bookmarks.services.website_loader import (
    build_request_cookies,
    build_request_headers,
    detect_content_type,
    is_pdf_content_type,
    normalize_content_type,
)
from site_adapters.services.config.resolver import get_snapshot_config

MAX_ASSET_FILENAME_LENGTH = 192

logger = logging.getLogger(__name__)


class PdfTooLargeError(Exception):
    pass


def _save_bookmark_updates(bookmark: Bookmark, update_fields: list[str]):
    bookmark.save(update_fields=update_fields)


def _asset_row_exists(asset: BookmarkAsset) -> bool:
    """抓取期间资产可能被并发删除（如批量「删除所有快照」），此时应丢弃结果，
    避免 asset.save() 把已删除的记录重新插入。"""
    return asset.pk is not None and BookmarkAsset.objects.filter(pk=asset.pk).exists()


def _format_asset_timestamp(value) -> str:
    return timezone.localtime(value).strftime("%Y/%m/%d")


def create_snapshot_asset(bookmark: Bookmark) -> BookmarkAsset:
    asset = BookmarkAsset(
        bookmark=bookmark,
        asset_type=BookmarkAsset.TYPE_SNAPSHOT,
        date_created=timezone.now(),
        content_type="",
        display_name=_("New snapshot"),
        status=BookmarkAsset.STATUS_PENDING,
    )
    return asset


def create_snapshot(asset: BookmarkAsset, username: str = ""):
    # 快照前置守卫：auth 缺失 / 凭据失效 / 站点拦截时跳过，不启动浏览器。
    from bookmarks.services.preflight import PreflightError, snapshot_preflight
    from site_adapters.services import issues

    url = asset.bookmark.url
    bookmark = asset.bookmark
    username = username or (bookmark.owner.username if bookmark.owner else "")
    try:
        config = get_snapshot_config(url, username=username)
        snapshot_preflight(url, config, username=username)
    except PreflightError as exc:
        issues.report(
            phase="snapshot",
            code=exc.code,
            bookmark=bookmark,
            source="preflight",
            message=exc.reason,
            evidence=exc.evidence or _execution_evidence(url),
        )
        # 拦截：清掉旧 skipped 占位（保证最多一条），写入本次 skipped
        _mark_skipped(asset, exc.reason)
        issues.note_state(
            bookmark=bookmark,
            phase="snapshot",
            state="failed",
            code=exc.code,
            message=exc.reason,
        )
        return
    except Exception:
        asset.status = BookmarkAsset.STATUS_FAILURE
        asset.save()
        raise

    try:
        _create_snapshot_inner(asset, url, username, config)
    except snapshot_processor.SnapshotRejectedError as exc:
        # health 预检 / 适配器钩子主动拒绝：同样视为「跳过」，原因进 issue
        code, source = issues.code_from_exception(exc, "snapshot")
        reason = getattr(exc, "reason", "") or str(exc)
        issues.report(
            phase="snapshot",
            code=code,
            bookmark=bookmark,
            source=source,
            message=reason,
            evidence=_execution_evidence(url),
        )
        _mark_skipped(asset, reason)
        issues.note_state(
            bookmark=bookmark,
            phase="snapshot",
            state="failed",
            code=code,
            message=reason,
        )
        return
    except singlefile.SnapshotBusyError:
        # 共享浏览器 profile 被占用：任务压根没开始，不是这次抓取的失败。
        # 不报 issue、不改资产状态，交给任务层让位重排（P0-3）。
        logger.info("Snapshot deferred, shared browser profile is busy. url=%s", url)
        raise
    except Exception as exc:
        code, source = issues.code_from_exception(exc, "snapshot")
        issues.report(
            phase="snapshot",
            code=code,
            bookmark=bookmark,
            source=source,
            message=str(exc),
            evidence=_execution_evidence(url),
        )
        issues.note_state(
            bookmark=bookmark,
            phase="snapshot",
            state="failed",
            code=code,
            message=str(exc),
        )
        asset.status = BookmarkAsset.STATUS_FAILURE
        asset.save()
        raise

    # 成功收尾：清掉残留 skipped 占位，并关闭该阶段的未解决问题
    _clear_skipped_snapshots(bookmark)
    issues.note_state(bookmark=bookmark, phase="snapshot", state="ok")


def _create_snapshot_inner(
    asset: BookmarkAsset, url: str, username: str, config: dict | None
):
    declared = normalize_content_type((config or {}).get("content_type"))

    if declared == "json":
        _create_data_snapshot(asset, username=username, content_type="json")
        return
    elif declared == "xml":
        _create_data_snapshot(asset, username=username, content_type="xml")
        return
    elif declared == "html":
        _create_html_snapshot(asset, username=username)
        return

    detected = detect_content_type(url, config)
    if is_pdf_content_type(detected):
        _create_pdf_snapshot(asset)
    else:
        format_type = normalize_content_type(detected)
        if format_type in ("json", "xml"):
            _create_data_snapshot(asset, username=username, content_type=format_type)
        else:
            _create_html_snapshot(asset, username=username)


def _mark_skipped(asset: BookmarkAsset, reason: str = ""):
    """把资产置为 skipped 占位：清掉旧的 skipped，保证最多一条。"""
    _clear_skipped_snapshots(asset.bookmark)
    asset.status = BookmarkAsset.STATUS_SKIPPED
    asset.display_name = _("Snapshot skipped")
    asset.save()
    logger.info("Snapshot skipped for %s: %s", asset.bookmark.url, reason)


def _delete_asset_file(asset: BookmarkAsset):
    """删除资产物理文件（best-effort，不阻塞主流程）。"""
    if not asset.file:
        return
    try:
        path = os.path.join(settings.LD_ASSET_FOLDER, os.path.basename(str(asset.file)))
        if os.path.isfile(path):
            os.remove(path)
    except OSError as exc:
        logger.warning("Failed to remove asset file %s: %s", asset.file, exc)


def _clear_skipped_snapshots(bookmark: Bookmark):
    """删除该书签所有 skipped 占位快照资产。

    - 守卫拦截时调用：保证记录里最多一条 skipped（本次新建的）
    - 快照成功后调用：清除残留占位，避免对用户产生误导
    """
    skipped = list(
        BookmarkAsset.objects.filter(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_SKIPPED,
        )
    )
    if not skipped:
        return
    skipped_ids = {a.id for a in skipped}
    for asset in skipped:
        _delete_asset_file(asset)
        asset.delete()
    if bookmark.latest_snapshot_id in skipped_ids:
        Bookmark.objects.filter(pk=bookmark.pk).update(latest_snapshot=None)


def _execution_evidence(url: str) -> dict:
    """从执行日志取最近一次证据（returncode / stderr 摘要 / execution_id）。"""
    try:
        from site_adapters.services.execution_log import latest_execution

        entry = latest_execution(url)
        if not entry:
            return {}
        return {
            "execution_id": entry.get("execution_id", ""),
            "returncode": entry.get("returncode"),
            "step": entry.get("step", ""),
            "stderr": (entry.get("stderr") or "")[:500],
        }
    except Exception:
        return {}


def _create_html_snapshot(asset: BookmarkAsset, username: str = ""):
    # Create snapshot into temporary file
    temp_filename = _generate_asset_filename(asset, asset.bookmark.url, "tmp")
    temp_filepath = os.path.join(settings.LD_ASSET_FOLDER, temp_filename)
    try:
        snapshot_processor.create_snapshot(
            asset.bookmark.url, temp_filepath, username=username
        )

        # Store as gzip in asset folder
        filename = _generate_asset_filename(asset, asset.bookmark.url, "html.gz")
        filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)
        with (
            open(temp_filepath, "rb") as temp_file,
            gzip.open(filepath, "wb") as gz_file,
        ):
            shutil.copyfileobj(temp_file, gz_file)

        # Remove temporary file
        os.remove(temp_filepath)

        timestamp = _format_asset_timestamp(asset.date_created)

        if not _asset_row_exists(asset):
            logger.info(
                "Snapshot asset deleted during capture, discarding. id=%s", asset.pk
            )
            os.remove(filepath)
            return

        asset.status = BookmarkAsset.STATUS_COMPLETE
        asset.content_type = BookmarkAsset.CONTENT_TYPE_HTML
        asset.display_name = _("HTML snapshot from %(timestamp)s") % {
            "timestamp": timestamp
        }
        asset.file = filename
        asset.gzip = True
        asset.save()

        asset.bookmark.latest_snapshot = asset
        _save_bookmark_updates(asset.bookmark, ["latest_snapshot"])
    finally:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)


def _create_pdf_snapshot(asset: BookmarkAsset):
    url = asset.bookmark.url
    request_config = get_snapshot_config(url)
    max_size = settings.LD_SNAPSHOT_PDF_MAX_SIZE

    temp_filename = _generate_asset_filename(asset, url, "tmp")
    temp_filepath = os.path.join(settings.LD_ASSET_FOLDER, temp_filename)

    request_timeout = request_config.get("timeout", 60) if request_config else 60
    request_kwargs = {
        "cookies": build_request_cookies(request_config),
        "headers": build_request_headers(request_config),
        "stream": True,
        "timeout": request_timeout,
    }
    proxies = request_config.get("proxy") if request_config else None
    if proxies:
        request_kwargs["proxies"] = proxies

    try:
        with requests.get(url, **request_kwargs) as response:
            response.raise_for_status()

            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > max_size:
                raise PdfTooLargeError(
                    f"PDF size ({content_length} bytes) exceeds limit ({max_size} bytes)"
                )

            downloaded_size = 0
            with open(temp_filepath, "wb") as temp_file:
                for chunk in response.iter_content(chunk_size=8192):
                    if not chunk:
                        continue

                    downloaded_size += len(chunk)
                    if downloaded_size > max_size:
                        raise PdfTooLargeError(
                            f"PDF size exceeds limit ({max_size} bytes)"
                        )
                    temp_file.write(chunk)

        filename = _generate_asset_filename(asset, url, "pdf.gz")
        filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)
        with (
            open(temp_filepath, "rb") as temp_file,
            gzip.open(filepath, "wb") as gz_file,
        ):
            shutil.copyfileobj(temp_file, gz_file)

        timestamp = _format_asset_timestamp(asset.date_created)

        if not _asset_row_exists(asset):
            logger.info(
                "Snapshot asset deleted during capture, discarding. id=%s", asset.pk
            )
            os.remove(filepath)
            return

        asset.status = BookmarkAsset.STATUS_COMPLETE
        asset.content_type = BookmarkAsset.CONTENT_TYPE_PDF
        asset.display_name = _("PDF download from %(timestamp)s") % {
            "timestamp": timestamp
        }
        asset.file = filename
        asset.gzip = True
        asset.save()

        asset.bookmark.latest_snapshot = asset
        _save_bookmark_updates(asset.bookmark, ["latest_snapshot"])
    finally:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)


def _create_data_snapshot(
    asset: BookmarkAsset,
    username: str,
    content_type: str,
):
    url = asset.bookmark.url
    extension = "json" if content_type == "json" else "xml"
    mime_type = (
        BookmarkAsset.CONTENT_TYPE_JSON
        if content_type == "json"
        else BookmarkAsset.CONTENT_TYPE_XML
    )

    temp_filename = _generate_asset_filename(asset, url, "tmp")
    temp_filepath = os.path.join(settings.LD_ASSET_FOLDER, temp_filename)
    try:
        snapshot_processor.create_snapshot(
            url,
            temp_filepath,
            username=username,
            content_type=content_type,
        )

        filename = _generate_asset_filename(asset, url, f"{extension}.gz")
        filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)
        with (
            open(temp_filepath, "rb") as temp_file,
            gzip.open(filepath, "wb") as gz_file,
        ):
            shutil.copyfileobj(temp_file, gz_file)
        os.remove(temp_filepath)

        timestamp = _format_asset_timestamp(asset.date_created)
        label = "JSON" if content_type == "json" else "XML"

        if not _asset_row_exists(asset):
            logger.info(
                "Snapshot asset deleted during capture, discarding. id=%s", asset.pk
            )
            os.remove(filepath)
            return

        asset.status = BookmarkAsset.STATUS_COMPLETE
        asset.content_type = mime_type
        asset.display_name = _("%(label)s snapshot from %(timestamp)s") % {
            "label": label,
            "timestamp": timestamp,
        }
        asset.file = filename
        asset.gzip = True
        asset.save()

        asset.bookmark.latest_snapshot = asset
        _save_bookmark_updates(asset.bookmark, ["latest_snapshot"])
    finally:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)


def upload_snapshot(bookmark: Bookmark, html: bytes):
    asset = create_snapshot_asset(bookmark)
    filename = _generate_asset_filename(asset, asset.bookmark.url, "html.gz")
    filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)

    with gzip.open(filepath, "wb") as gz_file:
        gz_file.write(html)

    # Only save the asset if the file was written successfully
    timestamp = _format_asset_timestamp(asset.date_created)

    asset.status = BookmarkAsset.STATUS_COMPLETE
    asset.content_type = BookmarkAsset.CONTENT_TYPE_HTML
    asset.display_name = _("HTML snapshot from %(timestamp)s") % {
        "timestamp": timestamp
    }
    asset.file = filename
    asset.gzip = True
    asset.save()

    asset.bookmark.latest_snapshot = asset
    _save_bookmark_updates(asset.bookmark, ["latest_snapshot"])

    return asset


def upload_asset(bookmark: Bookmark, upload_file: UploadedFile):
    try:
        asset = BookmarkAsset(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_UPLOAD,
            date_created=timezone.now(),
            content_type=upload_file.content_type,
            display_name=upload_file.name,
            status=BookmarkAsset.STATUS_COMPLETE,
            gzip=False,
        )
        name, extension = os.path.splitext(upload_file.name)

        # automatically gzip the file if it is not already gzipped
        if upload_file.content_type != "application/gzip":
            filename = _generate_asset_filename(
                asset, name, extension.lstrip(".") + ".gz"
            )
            filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)
            with gzip.open(filepath, "wb", compresslevel=9) as f:
                for chunk in upload_file.chunks():
                    f.write(chunk)
            asset.gzip = True
            asset.file = filename
            asset.file_size = os.path.getsize(filepath)
        else:
            filename = _generate_asset_filename(asset, name, extension.lstrip("."))
            filepath = os.path.join(settings.LD_ASSET_FOLDER, filename)
            with open(filepath, "wb") as f:
                for chunk in upload_file.chunks():
                    f.write(chunk)
            asset.file = filename
            asset.file_size = upload_file.size

        asset.save()

        logger.info(
            "Successfully uploaded asset file. bookmark=%s file=%s",
            bookmark,
            upload_file.name,
        )
        return asset
    except Exception as e:
        logger.error(
            "Failed to upload asset file. bookmark=%s file=%s",
            bookmark,
            upload_file.name,
            exc_info=e,
        )
        raise


def remove_asset(asset: BookmarkAsset):
    # If this asset is the latest_snapshot for a bookmark, try to find the next most recent snapshot
    bookmark = asset.bookmark
    update_fields = []
    if bookmark and bookmark.latest_snapshot == asset:
        latest = (
            BookmarkAsset.objects.filter(
                bookmark=bookmark,
                asset_type=BookmarkAsset.TYPE_SNAPSHOT,
                status=BookmarkAsset.STATUS_COMPLETE,
            )
            .exclude(pk=asset.pk)
            .order_by("-date_created")
            .first()
        )

        bookmark.latest_snapshot = latest
        update_fields.append("latest_snapshot")

    asset.delete()
    if bookmark and update_fields:
        _save_bookmark_updates(bookmark, update_fields)


def rename_asset(asset: BookmarkAsset, new_display_name: str):
    if new_display_name.strip() == "":
        return
    asset.display_name = new_display_name.strip()
    asset.save()

    logger.info(
        "Successfully renamed asset. asset_id=%s new_name=%s",
        asset.id,
        new_display_name,
    )


def _generate_asset_filename(
    asset: BookmarkAsset, filename: str, extension: str
) -> str:
    def sanitize_char(char):
        if char.isalnum() or char in ("-", "_", "."):
            return char
        else:
            return "_"

    formatted_datetime = timezone.localtime(asset.date_created).strftime(
        "%Y-%m-%d_%H%M%S"
    )
    sanitized_filename = "".join(sanitize_char(char) for char in filename)

    # Calculate the length of fixed parts of the final filename
    non_filename_length = len(f"{asset.asset_type}_{formatted_datetime}_.{extension}")
    # Calculate the maximum length for the dynamic part of the filename
    max_filename_length = MAX_ASSET_FILENAME_LENGTH - non_filename_length
    # Truncate the filename if necessary
    sanitized_filename = sanitized_filename[:max_filename_length]

    return f"{asset.asset_type}_{formatted_datetime}_{sanitized_filename}.{extension}"
