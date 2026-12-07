"""`purge_unusable_favicons` 命令：清掉存量占位图/损坏文件。"""

import io
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase, override_settings

from bookmarks.models import FaviconCache

MONOGRAM_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    b'<circle cx="50" cy="50" r="40" fill="#808080" />'
    b'<text x="50" y="65" font-size="50" fill="white">Q</text></svg>'
)
PNG_BYTES = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40


class PurgeUnusableFaviconsCommandTest(TestCase):
    def test_purges_placeholder_and_keeps_real_icon(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(LD_FAVICON_FOLDER=tmp):
            folder = Path(tmp)
            (folder / "mono.example.com.svg").write_bytes(MONOGRAM_SVG)
            (folder / "ok.example.com.png").write_bytes(PNG_BYTES)
            FaviconCache.objects.create(
                domain="mono.example.com",
                favicon_file="mono.example.com.svg",
                status=FaviconCache.STATUS_SUCCESS,
            )
            FaviconCache.objects.create(
                domain="ok.example.com",
                favicon_file="ok.example.com.png",
                status=FaviconCache.STATUS_SUCCESS,
            )

            call_command("purge_unusable_favicons", stdout=io.StringIO())

            mono = FaviconCache.objects.get(domain="mono.example.com")
            self.assertEqual(mono.status, FaviconCache.STATUS_MISSING)
            self.assertEqual(mono.favicon_file, "")
            self.assertFalse((folder / "mono.example.com.svg").exists())

            ok = FaviconCache.objects.get(domain="ok.example.com")
            self.assertEqual(ok.status, FaviconCache.STATUS_SUCCESS)
            self.assertEqual(ok.favicon_file, "ok.example.com.png")
            self.assertTrue((folder / "ok.example.com.png").exists())

    def test_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(LD_FAVICON_FOLDER=tmp):
            path = Path(tmp) / "mono.example.com.svg"
            path.write_bytes(MONOGRAM_SVG)
            FaviconCache.objects.create(
                domain="mono.example.com",
                favicon_file=path.name,
                status=FaviconCache.STATUS_SUCCESS,
            )

            call_command(
                "purge_unusable_favicons", "--dry-run", stdout=io.StringIO()
            )

            self.assertTrue(path.exists())
            cache = FaviconCache.objects.get(domain="mono.example.com")
            self.assertEqual(cache.status, FaviconCache.STATUS_SUCCESS)
            self.assertEqual(cache.favicon_file, path.name)
