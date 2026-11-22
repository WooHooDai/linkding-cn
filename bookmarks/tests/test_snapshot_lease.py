from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import BookmarkAsset, TaskLease
from bookmarks.services import assets, singlefile, task_lease, tasks
from bookmarks.tests.helpers import BookmarkFactoryMixin


class BackgroundWaitBudgetTestCase(TestCase):
    def test_wait_budget_should_be_zero_everywhere(self):
        """快照抓取只发生在任务线程里，等待预算一律 0（立刻让位回队列）。"""
        self.assertFalse(task_lease.in_background())
        self.assertEqual(task_lease.profile_wait_seconds(), 0)
        with task_lease.background_scope():
            self.assertTrue(task_lease.in_background())
            self.assertEqual(task_lease.profile_wait_seconds(), 0)

    @override_settings(LD_BACKGROUND_LEASE_WAIT_SEC=2)
    def test_budget_should_follow_settings(self):
        self.assertEqual(task_lease.profile_wait_seconds(), 2)
        with task_lease.background_scope():
            self.assertEqual(task_lease.profile_wait_seconds(), 2)


class SnapshotLeaseTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.name = task_lease.profile_lease_name()

    def _hold_profile(self):
        TaskLease.objects.create(
            name=self.name,
            owner="other-process",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )

    def test_create_snapshot_should_raise_busy_without_launching_browser(self):
        self._hold_profile()

        with (
            mock.patch("subprocess.Popen") as popen,
            self.assertRaises(singlefile.SnapshotBusyError),
        ):
            singlefile.create_snapshot("https://example.com", "/tmp/x.html")

        popen.assert_not_called()

    def test_create_snapshot_should_release_lease_after_run(self):
        with mock.patch.object(singlefile, "_create_snapshot_unlocked") as inner:
            singlefile.create_snapshot("https://example.com", "/tmp/x.html")

        inner.assert_called_once()
        self.assertFalse(task_lease.is_leased(self.name))

    def test_background_should_not_block_on_busy_profile(self):
        self._hold_profile()

        with task_lease.background_scope():
            started = timezone.now()
            with self.assertRaises(singlefile.SnapshotBusyError):
                singlefile.create_snapshot("https://example.com", "/tmp/x.html")
            elapsed = (timezone.now() - started).total_seconds()

        self.assertLess(elapsed, 1)

    def test_background_and_foreground_should_share_browser_budget(self):
        self.assertEqual(singlefile._snapshot_timeout_seconds(), 120)
        with task_lease.background_scope():
            self.assertEqual(singlefile._snapshot_timeout_seconds(), 120)


class SnapshotBusyIsNotFailureTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        super().setUp()
        self.bookmark = self.setup_bookmark(url="https://example.com")
        self.asset = assets.create_snapshot_asset(self.bookmark)
        self.asset.status = BookmarkAsset.STATUS_PENDING
        self.asset.save()

    def test_assets_should_not_report_issue_or_change_status_on_busy(self):
        with (
            mock.patch("bookmarks.services.preflight.snapshot_preflight"),
            mock.patch(
                "bookmarks.services.assets._create_snapshot_inner",
                side_effect=singlefile.SnapshotBusyError("busy"),
            ),
            mock.patch("site_adapters.services.issues.report") as report,
            mock.patch("site_adapters.services.issues.note_state") as note_state,
            self.assertRaises(singlefile.SnapshotBusyError),
        ):
            assets.create_snapshot(self.asset)

        report.assert_not_called()
        note_state.assert_not_called()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, BookmarkAsset.STATUS_PENDING)
        self.assertEqual(self.asset.retry_count, 0)


class SnapshotTaskDeferTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        super().setUp()
        huey.immediate = True
        self.bookmark = self.setup_bookmark(url="https://example.com")
        self.asset = assets.create_snapshot_asset(self.bookmark)
        self.asset.status = BookmarkAsset.STATUS_PENDING
        self.asset.save()

    def tearDown(self):
        huey.immediate = False
        super().tearDown()

    def test_snapshot_task_should_defer_on_busy_profile(self):
        with mock.patch(
            "bookmarks.services.tasks.snapshot.assets.create_snapshot",
            side_effect=singlefile.SnapshotBusyError("busy"),
        ), self.assertRaises(RetryTask):
            tasks._create_html_snapshot_task.call_local(self.asset.id)

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, BookmarkAsset.STATUS_PENDING)
        self.assertEqual(self.asset.retry_count, 0)
        self.assertIsNone(self.asset.next_retry_at)


class CookieRefreshBusyTestCase(TestCase):
    def test_cookie_refresh_should_degrade_when_profile_is_busy(self):
        from site_adapters.services.auth import cookies

        name = task_lease.profile_lease_name()
        TaskLease.objects.create(
            name=name,
            owner="other-process",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )

        with mock.patch("site_adapters.services.auth.cookies.subprocess.run") as run:
            result = cookies.refresh_cookie_declarative(
                {"url": "https://example.com"}, "https://example.com", "example.com"
            )

        self.assertIsNone(result)
        run.assert_not_called()
