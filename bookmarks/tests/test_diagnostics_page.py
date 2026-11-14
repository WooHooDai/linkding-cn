"""测试：适配器 issue（登记/闭合、code 映射、前置守卫、快照、元数据、健康、状态组装）。"""

import os
import shutil
import tempfile
import time
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from bookmarks.models import AdapterIssue, BookmarkAsset
from bookmarks.services import assets, health_checker
from bookmarks.services.preflight import PreflightError, snapshot_preflight
from bookmarks.services.website_loader import WebsiteMetadata
from bookmarks.tests.helpers import BookmarkFactoryMixin, disable_logging
from site_adapters.services import issues
from site_adapters.services.issues import (
    CODE_ACCESS_BLOCKED,
    CODE_CREDENTIAL_MISSING,
    CODE_ENGINE_EMPTY,
    CODE_ENGINE_FAILED,
    CODE_NETWORK_ERROR,
    CODE_PARSE_EMPTY,
)


def _cfg(domain="example.com", ctype="login", user_cookie=""):
    return {
        "_domain_key": domain,
        "_adapter": "official-standard",
        "auth": {"cookie": {"type": ctype}},
        "cookie": {
            "type": ctype,
            "verify": {
                "http_head_probe": {"enabled": True, "invalid_status": [401, 403]},
                "content_check": {"enabled": True},
            },
        },
        "_user_cookie": user_cookie,
    }

class DiagnosticsDataTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_phases_cover_status_fields(self):
        from site_adapters.services.status import build_diagnostics

        issues.note_state(
            bookmark=self.bookmark,
            phase="metadata",
            state="ok",
            payload={"title": "t", "author": "a", "description": "d"},
        )
        data = build_diagnostics(self.bookmark)
        self.assertEqual(
            [phase["key"] for phase in data["phases"]],
            ["health", "metadata", "snapshot", "reader"],
        )
        metadata = data["phases"][1]
        self.assertEqual(
            [field["label"] for field in metadata["fields"]],
            ["Title", "Author", "Description", "Preview image"],
        )
        self.assertEqual(len(data["credentials"]), 4)

    def test_metadata_payload_is_used_not_bookmark_fields(self):
        from site_adapters.services.status import build_diagnostics

        self.bookmark.title = "用户改过的标题"
        self.bookmark.save()
        issues.note_state(
            bookmark=self.bookmark,
            phase="metadata",
            state="ok",
            payload={
                "title": "抓取到的标题",
                "author": "作者",
                "description": "描述",
                "preview_image": "https://img/x.png",
            },
        )
        phases = {p["key"]: p for p in build_diagnostics(self.bookmark)["phases"]}
        fields = {f["label"]: f["value"] for f in phases["metadata"]["fields"]}
        self.assertEqual(phases["metadata"]["state"], "ok")
        self.assertEqual(fields["Title"], "抓取到的标题")
        self.assertEqual(fields["Preview image"], "https://img/x.png")

    def test_snapshot_link_from_complete_asset(self):
        from site_adapters.services.status import build_diagnostics

        asset = BookmarkAsset.objects.create(
            bookmark=self.bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_COMPLETE,
            display_name="snap",
            content_type="text/html",
        )
        phases = {p["key"]: p for p in build_diagnostics(self.bookmark)["phases"]}
        links = phases["snapshot"]["links"]
        self.assertEqual(len(links), 1)
        self.assertIn(str(asset.id), links[0]["url"])

    def test_failed_snapshot_shows_reason(self):
        from site_adapters.services.status import build_diagnostics

        issues.note_state(
            bookmark=self.bookmark,
            phase="snapshot",
            state="failed",
            message="singlefile failed",
        )
        phases = {p["key"]: p for p in build_diagnostics(self.bookmark)["phases"]}
        self.assertEqual(phases["snapshot"]["state"], "fail")
        self.assertIn("singlefile", phases["snapshot"]["reason"])


class DiagnosticsViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark(title="Example page")

    def _url(self, bookmark=None):
        return reverse(
            "linkding:bookmarks.diagnostics", args=[(bookmark or self.bookmark).id]
        )

    def test_owner_sees_page(self):
        self.client.force_login(self.user)
        response = self.client.get(self._url())
        content = response.content.decode()
        self.assertEqual(response.status_code, 200)
        for text in (
            "Fetch status",
            "Authentication credentials",
            "Fetch test",
            "Declared credentials",
        ):
            self.assertIn(text, content)

    def test_defaults_to_health_target(self):
        self.client.force_login(self.user)
        content = self.client.get(self._url()).content.decode()
        self.assertIn(
            '<option value="health" selected>', content
        )

    def test_other_user_gets_404(self):
        other = self.setup_user()
        self.client.force_login(other)
        self.assertEqual(self.client.get(self._url()).status_code, 404)

    def test_anonymous_is_redirected(self):
        self.assertEqual(self.client.get(self._url()).status_code, 302)

    def test_run_test_renders_result(self):
        self.client.force_login(self.user)
        fake = {
            "target": "metadata",
            "steps": [
                {
                    "phase": "metadata",
                    "state": "ok",
                    "reason": "",
                    "detail": {"title": "标题", "author": "作者", "description": "描述", "preview_image": ""},
                    "duration_ms": 12,
                }
            ],
            "started_at": "2026/11/14 17:00:00",
            "duration_ms": 15,
            "failed": False,
        }
        with mock.patch(
            "site_adapters.views.diagnostics.pipeline_test.run", return_value=fake
        ) as runner:
            response = self.client.post(
                self._url(), {"action": "run_pipeline", "target": "metadata"}
            )
        runner.assert_called_once()
        content = response.content.decode()
        self.assertIn("标题", content)
        self.assertIn("15ms", content)
        self.assertIn("diag-test-row", content)
        self.assertIn("wa-result-heading", content)
        self.assertIn('id="test-status"', content)
        self.assertIn('id="btn-raw-json"', content)
        self.assertIn("data-label-running", content)
        self.assertLess(content.index('id="test-bar"'), content.index('id="test-status"'))
        self.assertLess(content.index('id="test-status"'), content.index('id="test-result"'))
        self.assertIn('id="test-raw"', content)


class DiagnosticsTempFileTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.override = override_settings(LD_SITE_ADAPTERS_DIR=self.tmpdir)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_serves_file_for_owner(self):
        from site_adapters.services import pipeline_test

        workdir = pipeline_test.prepare_dir(self.bookmark.id)
        with open(os.path.join(workdir, "snapshot.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>ok</html>")
        self.client.force_login(self.user)
        response = self.client.get(
            reverse(
                "linkding:bookmarks.diagnostics_temp",
                args=[self.bookmark.id, "snapshot.html"],
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"ok", b"".join(response.streaming_content))

    def test_missing_file_404(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse(
                "linkding:bookmarks.diagnostics_temp",
                args=[self.bookmark.id, "nope.html"],
            )
        )
        self.assertEqual(response.status_code, 404)


class DiagnosticsRenderTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_snapshot_link_rendered_as_row(self):
        asset = BookmarkAsset.objects.create(
            bookmark=self.bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_COMPLETE,
            display_name="snap",
            content_type="text/html",
        )
        issues.note_state(bookmark=self.bookmark, phase="snapshot", state="ok")
        self.client.force_login(self.user)
        content = self.client.get(
            reverse("linkding:bookmarks.diagnostics", args=[self.bookmark.id])
        ).content.decode()
        self.assertIn("HTML snapshot", content)
        self.assertIn("Link", content)
        self.assertIn(str(asset.id), content)


class TestStepsMappingTestCase(TestCase):
    def test_metadata_success_maps_to_fields(self):
        from site_adapters.services.status import from_test_steps

        phases = from_test_steps(
            [
                {
                    "phase": "metadata",
                    "state": "ok",
                    "reason": "",
                    "detail": {"title": "T", "author": "A", "description": "D", "preview_image": "I"},
                }
            ],
            1,
        )
        self.assertEqual(phases[0]["state"], "ok")
        self.assertEqual([f["label"] for f in phases[0]["fields"]], ["Title", "Author", "Description", "Preview image"])

    def test_failure_maps_to_reason(self):
        from site_adapters.services.status import from_test_steps

        phases = from_test_steps(
            [{"phase": "snapshot", "state": "failed", "reason": "boom", "detail": {}}], 1
        )
        self.assertEqual(phases[0]["state"], "fail")
        self.assertEqual(phases[0]["reason"], "boom")
        self.assertEqual(phases[0]["fields"], [])

    def test_snapshot_success_maps_to_temp_link(self):
        from site_adapters.services.status import from_test_steps

        phases = from_test_steps(
            [
                {
                    "phase": "snapshot",
                    "state": "ok",
                    "reason": "",
                    "detail": {"filename": "snapshot.html"},
                }
            ],
            7,
        )
        self.assertTrue(phases[0]["links"][0]["url"].endswith("/diagnostics/temp/snapshot.html"))


class AjaxTestTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_ajax_returns_fragment_only(self):
        self.client.force_login(self.user)
        fake = {
            "target": "health",
            "steps": [
                {
                    "phase": "health",
                    "state": "ok",
                    "reason": "",
                    "detail": {"status": "ok", "http_status": 200},
                    "duration_ms": 3,
                }
            ],
            "started_at": "2026/11/14 23:00:00",
            "duration_ms": 5,
            "failed": False,
        }
        with mock.patch(
            "site_adapters.views.diagnostics.pipeline_test.run", return_value=fake
        ):
            response = self.client.post(
                reverse("linkding:bookmarks.diagnostics", args=[self.bookmark.id]),
                {"action": "run_pipeline", "target": "health"},
                headers={"x-requested-with": "XMLHttpRequest"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("http_status", payload["html"])
        self.assertNotIn("<html", payload["html"])
        self.assertIn("wa-status-tag", payload["status_html"])
        self.assertIn("5ms", payload["status_html"])


class TestResultStatelessTestCase(TestCase, BookmarkFactoryMixin):
    """结果只存在浏览器 localStorage，服务端不记忆。"""

    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()
        self.client.force_login(self.user)
        self.url = reverse("linkding:bookmarks.diagnostics", args=[self.bookmark.id])

    def test_get_does_not_render_previous_result(self):
        fake = {
            "target": "health",
            "steps": [
                {
                    "phase": "health",
                    "state": "ok",
                    "reason": "",
                    "detail": {"status": "ok", "http_status": 200},
                    "duration_ms": 1200,
                }
            ],
            "started_at": "2026/11/14 23:00:00",
            "duration_ms": 1500,
            "failed": False,
        }
        with mock.patch(
            "site_adapters.views.diagnostics.pipeline_test.run", return_value=fake
        ):
            self.client.post(self.url, {"action": "run_pipeline", "target": "health"})
        content = self.client.get(self.url).content.decode()
        self.assertNotIn("1.5s", content)


class DiagnosticsCredentialRowTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_declared_credentials_mark_undeclared(self):
        from site_adapters.services.status import build_diagnostics

        rows = build_diagnostics(self.bookmark)["credentials"]
        self.assertTrue(all(row["declared"] == "Not declared" for row in rows))


class DiagnosticsHealthValueTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_health_row_shows_http_on_success(self):
        from site_adapters.services.status import build_diagnostics

        self.bookmark.health_status = "ok"
        self.bookmark.health_details = {
            "http_status": 200,
            "checked_at": "2026-11-14T10:00:00",
        }
        self.bookmark.save()
        phases = {p["key"]: p for p in build_diagnostics(self.bookmark)["phases"]}
        self.assertEqual(phases["health"]["reason"], "HTTP 200")
        self.assertEqual(phases["health"]["state"], "ok")



class ApiCheckStateTestCase(TestCase, BookmarkFactoryMixin):
    """详情弹窗「重新抓取元数据」走 API check，同步写抓取状态。"""
