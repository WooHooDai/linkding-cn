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

class FetchStatusTestCase(TestCase, BookmarkFactoryMixin):
    """弹窗「抓取状态」：只看元数据/快照/阅读页，按最后一次正式抓取聚合。"""

    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def _status(self):
        from site_adapters.services.status import build_fetch_status

        return build_fetch_status(self.bookmark)

    def _state(self, phase, state, message=""):
        issues.note_state(
            bookmark=self.bookmark, phase=phase, state=state, message=message
        )

    def test_none_when_no_records(self):
        status = self._status()
        self.assertEqual(status["state"], "none")
        self.assertEqual(len(status["phases"]), 3)
        self.assertTrue(all(item["state"] == "none" for item in status["phases"]))

    def test_ok_when_all_recorded_ok(self):
        for phase in ("metadata", "snapshot", "reader"):
            self._state(phase, "ok")
        self.assertEqual(self._status()["state"], "ok")

    def test_failed_when_any_failed(self):
        self._state("metadata", "ok")
        self._state("snapshot", "failed", "boom")
        self._state("reader", "ok")
        status = self._status()
        self.assertEqual(status["state"], "failed")
        snapshot = next(p for p in status["phases"] if p["key"] == "snapshot")
        self.assertEqual(snapshot["reason"], "boom")
        self.assertTrue(snapshot["when"])

    def test_partial_records_all_ok_is_success(self):
        self._state("metadata", "ok")
        self.assertEqual(self._status()["state"], "ok")

    def test_health_is_excluded(self):
        self._state("health", "failed")
        self.assertEqual(self._status()["state"], "none")

    def test_latest_state_overwrites(self):
        self._state("snapshot", "failed", "old")
        self._state("snapshot", "ok")
        status = self._status()
        snapshot = next(p for p in status["phases"] if p["key"] == "snapshot")
        self.assertEqual(snapshot["state"], "ok")


class PhaseStateTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_single_row_per_phase(self):
        from bookmarks.models import AdapterPhaseState

        for _ in range(3):
            issues.note_state(bookmark=self.bookmark, phase="metadata", state="ok")
        self.assertEqual(
            AdapterPhaseState.objects.filter(
                bookmark=self.bookmark, phase="metadata"
            ).count(),
            1,
        )

    def test_success_closes_issue(self):
        issues.report(
            phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark
        )
        issues.note_state(bookmark=self.bookmark, phase="snapshot", state="ok")
        self.assertEqual(issues.open_issue_count(self.bookmark), 0)

    def test_failure_keeps_issue(self):
        issues.report(
            phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark
        )
        issues.note_state(bookmark=self.bookmark, phase="snapshot", state="failed")
        self.assertEqual(issues.open_issue_count(self.bookmark), 1)


class PhaseFallbackTestCase(TestCase, BookmarkFactoryMixin):
    """没有状态行时，用产物/issue 兜底，避免「已跳过」显示成「未抓取」。"""

    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_skipped_asset_counts_as_failed(self):
        from site_adapters.services.status import build_fetch_status

        BookmarkAsset.objects.create(
            bookmark=self.bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_SKIPPED,
            display_name="Snapshot skipped",
            content_type="text/html",
        )
        phases = {p["key"]: p for p in build_fetch_status(self.bookmark)["phases"]}
        self.assertEqual(phases["snapshot"]["state"], "failed")
        self.assertTrue(phases["snapshot"]["when"])

    def test_open_issue_counts_as_failed(self):
        from site_adapters.services.status import build_fetch_status

        issues.report(
            phase="reader",
            code=CODE_ENGINE_EMPTY,
            bookmark=self.bookmark,
            message="no content",
        )
        phases = {p["key"]: p for p in build_fetch_status(self.bookmark)["phases"]}
        self.assertEqual(phases["reader"]["state"], "failed")


    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark(title="old")
        self.client.force_login(self.user)

    def test_check_updates_metadata_state(self):
        from bookmarks.services.website_loader import WebsiteMetadata
        from site_adapters.services.status import build_fetch_status

        metadata = WebsiteMetadata(
            url=self.bookmark.url,
            title="新标题",
            description="新描述",
            author="作者",
        )
        with mock.patch(
            "bookmarks.api.routes.website_loader.load_website_metadata",
            return_value=metadata,
        ):
            response = self.client.get(
                "/api/bookmarks/check/",
                {"url": self.bookmark.url, "ignore_cache": "true"},
            )

        self.assertEqual(response.status_code, 200)
        status = build_fetch_status(self.bookmark)
        metadata_phase = next(p for p in status["phases"] if p["key"] == "metadata")
        self.assertEqual(metadata_phase["state"], "ok")
        self.assertTrue(metadata_phase["when"])
