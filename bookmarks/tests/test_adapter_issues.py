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

class IssueRegistryTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_report_creates_single_open_issue(self):
        issues.report(
            phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark, message="boom"
        )
        issues.report(
            phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark, message="boom again"
        )
        records = AdapterIssue.objects.filter(bookmark=self.bookmark)
        self.assertEqual(records.count(), 1)
        issue = records.first()
        self.assertEqual(issue.occurrences, 2)
        self.assertEqual(issue.message, "boom again")
        self.assertEqual(issue.severity, issues.SEVERITY_ERROR)
        self.assertTrue(issue.is_open)

    def test_phases_are_independent(self):
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        issues.report(phase="metadata", code=CODE_PARSE_EMPTY, bookmark=self.bookmark)
        self.assertEqual(AdapterIssue.objects.filter(bookmark=self.bookmark).count(), 2)

    def test_resolve_closes_and_reopen_creates_new_record(self):
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        issues.resolve(phase="snapshot", bookmark=self.bookmark)
        self.assertEqual(issues.open_issue_count(self.bookmark), 0)

        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        self.assertEqual(AdapterIssue.objects.filter(bookmark=self.bookmark).count(), 2)
        self.assertEqual(issues.open_issue_count(self.bookmark), 1)

    def test_owner_defaults_to_bookmark_owner(self):
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.owner, self.user)

    def test_report_without_owner_is_noop(self):
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED)
        self.assertEqual(AdapterIssue.objects.count(), 0)

    def test_primary_issue_prefers_error(self):
        issues.report(phase="metadata", code=CODE_PARSE_EMPTY, bookmark=self.bookmark)
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        primary = issues.primary_issue(self.bookmark)
        self.assertEqual(primary.code, CODE_ENGINE_FAILED)
        self.assertEqual(primary.severity, issues.SEVERITY_ERROR)


class CodeMappingTestCase(TestCase):
    def test_health_status_mapping(self):
        self.assertIsNone(issues.code_from_health("ok"))
        self.assertEqual(issues.code_from_health("blocked"), CODE_ACCESS_BLOCKED)
        self.assertEqual(issues.code_from_health("missing"), issues.CODE_CONTENT_NOT_FOUND)
        self.assertEqual(issues.code_from_health("dead"), CODE_NETWORK_ERROR)
        self.assertEqual(
            issues.code_from_health("dead", 404), issues.CODE_CONTENT_NOT_FOUND
        )
        self.assertEqual(
            issues.code_from_health("dead", 410), issues.CODE_CONTENT_NOT_FOUND
        )
        self.assertEqual(issues.code_from_health("failed"), CODE_NETWORK_ERROR)
        self.assertEqual(
            issues.code_from_health("dead", 429), issues.CODE_ACCESS_RATE_LIMITED
        )

    def test_exception_mapping(self):
        from bookmarks.services import singlefile

        code, source = issues.code_from_exception(singlefile.SingleFileError("exit 1"))
        self.assertEqual(code, CODE_ENGINE_FAILED)
        self.assertEqual(source, "engine")

        code, _ = issues.code_from_exception(
            singlefile.SingleFileError("Raw snapshot content is empty")
        )
        self.assertEqual(code, CODE_ENGINE_EMPTY)

        code, _ = issues.code_from_exception(
            singlefile.SingleFileError("Timeout expired while creating snapshot")
        )
        self.assertEqual(code, issues.CODE_ENGINE_TIMEOUT)

        from bookmarks.services.snapshot_processor import SnapshotRejectedError

        code, source = issues.code_from_exception(
            SnapshotRejectedError("blocked", "login wall", source="adapter hook")
        )
        self.assertEqual(code, issues.CODE_ADAPTER_REJECTED)
        self.assertEqual(source, "adapter_hook")

        code, source = issues.code_from_exception(
            SnapshotRejectedError("blocked", "login wall")
        )
        self.assertEqual(code, CODE_ACCESS_BLOCKED)
        self.assertEqual(source, "health")

    def test_message_mapping(self):
        self.assertEqual(
            issues.code_from_message("HTTP 429 Too Many Requests"),
            issues.CODE_ACCESS_RATE_LIMITED,
        )
        self.assertEqual(issues.code_from_message("403 Forbidden"), CODE_ACCESS_BLOCKED)
        self.assertEqual(
            issues.code_from_message("Read timed out"), issues.CODE_NETWORK_TIMEOUT
        )
        self.assertEqual(
            issues.code_from_message("connection reset", "metadata"), CODE_NETWORK_ERROR
        )


class PreflightTestCase(TestCase):
    def test_no_config_passes(self):
        snapshot_preflight("https://example.com", None)
        snapshot_preflight("https://example.com", {})

    def test_login_without_cookie_fails_fast(self):
        with self.assertRaises(PreflightError) as ctx:
            snapshot_preflight("https://example.com", _cfg(ctype="login", user_cookie=""))
        self.assertEqual(ctx.exception.code, CODE_CREDENTIAL_MISSING)

    def test_auto_without_cookie_passes(self):
        snapshot_preflight("https://example.com", _cfg(ctype="auto", user_cookie=""))

    def test_health_blocked_intercepts_when_precheck_enabled(self):
        cfg = _cfg(ctype="login", user_cookie="abc")
        cfg["precheck_health"] = True
        with mock.patch(
            "bookmarks.services.health_checker.check_url",
            return_value={"status": "blocked", "reason": "redirected to /login"},
        ) as mocked:
            with self.assertRaises(PreflightError) as ctx:
                snapshot_preflight("https://example.com", cfg)
        self.assertEqual(ctx.exception.code, CODE_ACCESS_BLOCKED)
        mocked.assert_called_once()

    def test_precheck_disabled_skips_health_check(self):
        with mock.patch("bookmarks.services.health_checker.check_url") as mocked:
            with mock.patch(
                "site_adapters.services.auth.cookies._verify_cookie_l1_probe",
                return_value={"valid": True, "reason": ""},
            ):
                snapshot_preflight(
                    "https://example.com", _cfg(ctype="login", user_cookie="abc")
                )
        mocked.assert_not_called()

    def test_l1_failure_intercepts(self):
        with mock.patch(
            "site_adapters.services.auth.cookies._verify_cookie_l1_probe",
            return_value={"valid": False, "reason": "L1: invalid status 403"},
        ):
            with self.assertRaises(PreflightError) as ctx:
                snapshot_preflight(
                    "https://example.com", _cfg(ctype="login", user_cookie="abc")
                )
        self.assertEqual(ctx.exception.code, issues.CODE_CREDENTIAL_INVALID)


class SnapshotAssetTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.setup_temp_assets_dir()
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    @disable_logging
    def test_preflight_blocks_snapshot_and_marks_skipped(self):
        asset = assets.create_snapshot_asset(self.bookmark)
        asset.save()

        with override_settings(LD_SITE_ADAPTERS_DIR=tempfile.mkdtemp()):
            with mock.patch(
                "bookmarks.services.assets.get_snapshot_config",
                return_value=_cfg(ctype="login", user_cookie=""),
            ):
                with mock.patch(
                    "bookmarks.services.snapshot_processor.create_snapshot"
                ) as mocked_snapshot:
                    assets.create_snapshot(asset, username=self.user.username)

        asset.refresh_from_db()
        self.assertEqual(asset.status, BookmarkAsset.STATUS_SKIPPED)
        mocked_snapshot.assert_not_called()
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.code, CODE_CREDENTIAL_MISSING)
        self.assertEqual(issue.phase, "snapshot")
        self.assertEqual(issue.source, "preflight")

    @disable_logging
    def test_engine_failure_reports_issue(self):
        asset = assets.create_snapshot_asset(self.bookmark)
        asset.save()
        from bookmarks.services import singlefile

        with override_settings(LD_SITE_ADAPTERS_DIR=tempfile.mkdtemp()):
            with mock.patch(
                "bookmarks.services.assets.get_snapshot_config", return_value={}
            ):
                with mock.patch(
                    "bookmarks.services.assets.detect_content_type", return_value="html"
                ):
                    with mock.patch(
                        "bookmarks.services.snapshot_processor.create_snapshot",
                        side_effect=singlefile.SingleFileError("exit 1"),
                    ):
                        with self.assertRaises(singlefile.SingleFileError):
                            assets.create_snapshot(asset, username=self.user.username)

        asset.refresh_from_db()
        self.assertEqual(asset.status, BookmarkAsset.STATUS_FAILURE)
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.code, CODE_ENGINE_FAILED)

    @disable_logging
    def test_success_resolves_issue(self):
        issues.report(phase="snapshot", code=CODE_ENGINE_FAILED, bookmark=self.bookmark)
        asset = assets.create_snapshot_asset(self.bookmark)
        asset.save()

        with override_settings(LD_SITE_ADAPTERS_DIR=tempfile.mkdtemp()):
            with mock.patch(
                "bookmarks.services.assets.get_snapshot_config", return_value={}
            ):
                with mock.patch(
                    "bookmarks.services.assets.detect_content_type", return_value="html"
                ):
                    with mock.patch(
                        "bookmarks.services.snapshot_processor.create_snapshot",
                        side_effect=lambda url, path, **kw: open(
                            path, "w", encoding="utf-8"
                        ).write("<html></html>"),
                    ):
                        assets.create_snapshot(asset, username=self.user.username)

        self.assertEqual(issues.open_issue_count(self.bookmark), 0)


class MetadataIssueTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark(title="")

    def test_loader_error_is_reported(self):
        metadata = WebsiteMetadata(
            url=self.bookmark.url, title=None, description=None, error="403 Forbidden"
        )
        issues.note_metadata_result(self.bookmark, metadata, self.user.username)
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.phase, "metadata")
        self.assertEqual(issue.code, CODE_ACCESS_BLOCKED)

    def test_empty_metadata_without_login_is_parse_empty(self):
        metadata = WebsiteMetadata(url=self.bookmark.url, title=None, description=None)
        with mock.patch(
            "site_adapters.services.config.resolver.get_metadata_config",
            return_value={"cookie": {"type": "auto"}},
        ):
            issues.note_metadata_result(self.bookmark, metadata, self.user.username)
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.code, CODE_PARSE_EMPTY)

    def test_empty_metadata_with_login_requirement(self):
        metadata = WebsiteMetadata(url=self.bookmark.url, title=None, description=None)
        with mock.patch(
            "site_adapters.services.config.resolver.get_metadata_config",
            return_value={"cookie": {"type": "login"}, "_user_cookie": ""},
        ):
            issues.note_metadata_result(self.bookmark, metadata, self.user.username)
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.code, CODE_CREDENTIAL_MISSING)

    def test_success_resolves(self):
        issues.report(phase="metadata", code=CODE_PARSE_EMPTY, bookmark=self.bookmark)
        metadata = WebsiteMetadata(url=self.bookmark.url, title="Hello", description="Hi")
        issues.note_metadata_result(self.bookmark, metadata, self.user.username)
        self.assertEqual(issues.open_issue_count(self.bookmark), 0)


class HealthIssueTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_blocked_health_reports_issue(self):
        health_checker.persist_bookmark_result(
            self.bookmark,
            {"status": "blocked", "reason": "redirected to /login", "http_status": 403},
        )
        issue = AdapterIssue.objects.get(bookmark=self.bookmark)
        self.assertEqual(issue.phase, "health")
        self.assertEqual(issue.code, CODE_ACCESS_BLOCKED)
        self.assertEqual(issue.evidence.get("http_status"), 403)

    def test_ok_health_resolves_issue(self):
        issues.report(phase="health", code=CODE_ACCESS_BLOCKED, bookmark=self.bookmark)
        health_checker.persist_bookmark_result(self.bookmark, {"status": "ok"})
        self.assertEqual(issues.open_issue_count(self.bookmark), 0)
