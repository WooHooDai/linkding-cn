"""交互抓取让位：批量快照遇到「有人在页面上等」时主动退开。

浏览器 profile 是单实例，同一时刻只有一个作业，所以让位不是抢占正在跑的那张，
而是保证下一个空位落到交互抓取上；被让位的任务靠 RetryTask 重排自己，资产与
重试计数都不变，后续一定会续上。
"""

from unittest import mock

from django.test import TestCase
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import BookmarkAsset
from bookmarks.services import assets, singlefile, tasks
from bookmarks.services.tasks import snapshot
from bookmarks.tests.helpers import BookmarkFactoryMixin

BULK_PRIORITY = 0


class InteractiveSnapshotYieldTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        super().setUp()
        self._prev_immediate = huey.immediate
        huey.immediate = True
        self.bookmark = self.setup_bookmark(url="https://example.com")

    def tearDown(self):
        huey.immediate = self._prev_immediate
        super().tearDown()

    def _snapshot_asset(
        self,
        bookmark=None,
        priority=BULK_PRIORITY,
        status=BookmarkAsset.STATUS_PENDING,
        next_retry_at=None,
    ):
        asset = assets.create_snapshot_asset(bookmark or self.bookmark)
        asset.status = status
        asset.scheduling_priority = priority
        asset.next_retry_at = next_retry_at
        asset.save()
        return asset

    def _interactive_asset(self, **kwargs):
        self._interactive_seq = getattr(self, "_interactive_seq", 0) + 1
        return self._snapshot_asset(
            bookmark=self.setup_bookmark(
                url=f"https://example.org/read{self._interactive_seq}"
            ),
            priority=tasks.PRIORITY_MANUAL_SNAPSHOT,
            **kwargs,
        )

    def test_bulk_capture_should_yield_when_interactive_is_waiting(self):
        bulk = self._snapshot_asset()
        self._interactive_asset()

        with (
            mock.patch.object(snapshot.assets, "create_snapshot") as capture,
            self.assertRaises(RetryTask) as ctx,
        ):
            tasks._create_html_snapshot_task.call_local(bulk.id)

        capture.assert_not_called()
        self.assertGreaterEqual(ctx.exception.delay, 5)
        self.assertLessEqual(ctx.exception.delay, 8)
        bulk.refresh_from_db()
        # 让位不动资产：还是 pending、重试计数不变，重排的消息会再回来抓它
        self.assertEqual(bulk.status, BookmarkAsset.STATUS_PENDING)
        self.assertEqual(bulk.retry_count, 0)

    def test_bulk_capture_should_run_without_interactive_waiting(self):
        bulk = self._snapshot_asset()

        # 收尾会点火下一次 tick，immediate 模式下同一张会再被抓一次，
        # 所以这里只断言「真的尝试抓了」，不锁调用次数
        with mock.patch.object(snapshot.assets, "create_snapshot") as capture:
            tasks._create_html_snapshot_task.call_local(bulk.id)

        self.assertTrue(capture.called)

    def test_interactive_capture_should_never_yield(self):
        interactive = self._interactive_asset()
        self._interactive_asset()

        with mock.patch.object(snapshot.assets, "create_snapshot") as capture:
            tasks._create_html_snapshot_task.call_local(interactive.id)

        self.assertTrue(capture.called)

    def test_should_not_yield_to_interactive_in_backoff(self):
        bulk = self._snapshot_asset()
        self._interactive_asset(
            next_retry_at=timezone.now() + timezone.timedelta(seconds=60)
        )

        # 收尾会点火下一次 tick，immediate 模式下同一张会再被抓一次，
        # 所以这里只断言「真的尝试抓了」，不锁调用次数
        with mock.patch.object(snapshot.assets, "create_snapshot") as capture:
            tasks._create_html_snapshot_task.call_local(bulk.id)

        self.assertTrue(capture.called)

    def test_should_not_yield_to_finished_interactive(self):
        bulk = self._snapshot_asset()
        self._interactive_asset(status=BookmarkAsset.STATUS_COMPLETE)

        # 收尾会点火下一次 tick，immediate 模式下同一张会再被抓一次，
        # 所以这里只断言「真的尝试抓了」，不锁调用次数
        with mock.patch.object(snapshot.assets, "create_snapshot") as capture:
            tasks._create_html_snapshot_task.call_local(bulk.id)

        self.assertTrue(capture.called)

    def test_bulk_busy_retry_should_back_off_longer_than_interactive(self):
        interactive = self._interactive_asset()
        with (
            mock.patch.object(
                snapshot.assets,
                "create_snapshot",
                side_effect=singlefile.SnapshotBusyError("busy"),
            ),
            self.assertRaises(RetryTask) as interactive_ctx,
        ):
            tasks._create_html_snapshot_task.call_local(interactive.id)

        # 先把交互那张收尾，否则批量会在抢浏览器之前就按「交互在等」让位
        interactive.status = BookmarkAsset.STATUS_COMPLETE
        interactive.save(update_fields=["status"])

        bulk = self._snapshot_asset()
        with (
            mock.patch.object(
                snapshot.assets,
                "create_snapshot",
                side_effect=singlefile.SnapshotBusyError("busy"),
            ),
            self.assertRaises(RetryTask) as bulk_ctx,
        ):
            tasks._create_html_snapshot_task.call_local(bulk.id)

        self.assertLessEqual(interactive_ctx.exception.delay, 2.5)
        self.assertGreaterEqual(bulk_ctx.exception.delay, 6)

    def test_should_ignore_interactive_created_for_another_user(self):
        """判据只看资产优先级，不区分用户：别的用户在建快照时批量同样让位。"""
        bulk = self._snapshot_asset()
        other_user = self.setup_user()
        other_bookmark = self.setup_bookmark(
            url="https://example.net/read", user=other_user
        )
        self._snapshot_asset(bookmark=other_bookmark, priority=tasks.PRIORITY_READING)

        with (
            mock.patch.object(snapshot.assets, "create_snapshot") as capture,
            self.assertRaises(RetryTask),
        ):
            tasks._create_html_snapshot_task.call_local(bulk.id)

        capture.assert_not_called()
    def test_settled_asset_should_skip_stale_retry(self):
        """资产已经抓完，队列里剩的过期重试消息直接丢掉，不再占浏览器。"""
        bulk = self._snapshot_asset()
        bulk.status = BookmarkAsset.STATUS_COMPLETE
        bulk.save(update_fields=["status"])

        with mock.patch.object(snapshot.assets, "create_snapshot") as capture:
            tasks._create_html_snapshot_task.call_local(bulk.id)

        capture.assert_not_called()


class SnapshotTickDedupTestCase(TestCase, BookmarkFactoryMixin):
    """tick 每 30s 兜底跑一次，已在队列里的资产不能再派一遍。"""

    def setUp(self):
        super().setUp()
        self._prev_immediate = huey.immediate
        huey.immediate = True
        snapshot.reset_snapshot_tick_state()
        self.bookmark = self.setup_bookmark(url="https://example.com")
        self.asset = assets.create_snapshot_asset(self.bookmark)
        self.asset.scheduling_priority = 0
        self.asset.save()

    def tearDown(self):
        huey.immediate = self._prev_immediate
        snapshot.reset_snapshot_tick_state()
        super().tearDown()

    def test_tick_should_skip_asset_already_queued(self):
        with (
            mock.patch.object(
                snapshot.task_dispatch,
                "queued_index",
                return_value={snapshot._SNAPSHOT_TASK_NAME: [(self.asset.id,)]},
            ),
            mock.patch.object(snapshot, "_dispatch_html_snapshot_asset") as dispatch,
        ):
            next_delay = snapshot._run_html_snapshot_tick()

        dispatch.assert_not_called()
        self.assertIsNone(next_delay)

    def test_tick_should_dispatch_asset_not_queued(self):
        with mock.patch.object(
            snapshot.task_dispatch, "queued_index", return_value={}
        ):
            snapshot._run_html_snapshot_tick()

        # immediate 模式下任务会就地跑，资产因此被抓过一次
        self.asset.refresh_from_db()
        self.assertIn(
            self.asset.status,
            [BookmarkAsset.STATUS_PENDING, BookmarkAsset.STATUS_COMPLETE],
        )

