from types import SimpleNamespace
from unittest import mock

from django.test import TestCase, override_settings
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import TaskRun
from bookmarks.services import task_runs, tasks
from bookmarks.tests.helpers import BookmarkFactoryMixin

EXECUTED = []


@tasks.task(priority=tasks.PRIORITY_PREVIEW, gate=tasks.GATE_BULK)
def _probe_bulk_task(value: str):
    EXECUTED.append(value)


@tasks.task(priority=tasks.PRIORITY_CORE, gate=tasks.GATE_NONE)
def _probe_urgent_task(value: str):
    EXECUTED.append(value)


def _fake_huey_task(priority=10):
    return SimpleNamespace(priority=priority, retries=5, retry_delay=15)


class TaskGateTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self._prev_immediate = huey.immediate
        huey.immediate = True
        EXECUTED.clear()
        task_runs.reset_skip_record_state()

    def tearDown(self):
        huey.immediate = self._prev_immediate
        super().tearDown()

    def _occupy_all_slots(self):
        for _ in range(tasks.NON_URGENT_SLOTS):
            tasks._non_urgent_slots.acquire(blocking=False)

    def _release_all_slots(self):
        for _ in range(tasks.NON_URGENT_SLOTS):
            try:
                tasks._non_urgent_slots.release()
            except ValueError:
                break

    @override_settings(LD_BULK_SLOT_WAIT_SEC=0)
    def test_bulk_task_should_requeue_when_no_slot(self):
        self._occupy_all_slots()
        try:
            with self.assertRaises(RetryTask):
                _probe_bulk_task.call_local("a", task=_fake_huey_task())
        finally:
            self._release_all_slots()

        self.assertEqual(EXECUTED, [])
        run = TaskRun.objects.get(task_name="_probe_bulk_task")
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)
        self.assertEqual(run.error, "no bulk slot")

    @override_settings(LD_BULK_SLOT_WAIT_SEC=0)
    def test_repeated_no_slot_should_record_only_once(self):
        """排队中的批量任务每几秒重试一次：60 秒内只落一条，别把 History 刷成噪声墙。"""
        self._occupy_all_slots()
        try:
            for _ in range(3):
                with self.assertRaises(RetryTask):
                    _probe_bulk_task.call_local("a", task=_fake_huey_task())
        finally:
            self._release_all_slots()

        self.assertEqual(
            TaskRun.objects.filter(
                task_name="_probe_bulk_task", status=TaskRun.STATUS_SKIPPED
            ).count(),
            1,
        )

    def test_bulk_task_should_run_and_release_slot(self):
        _probe_bulk_task.call_local("a", task=_fake_huey_task())

        self.assertEqual(EXECUTED, ["a"])
        # 槽必须还回来：连续跑满 NON_URGENT_SLOTS 次仍然拿得到
        for _ in range(tasks.NON_URGENT_SLOTS):
            _probe_bulk_task.call_local("b", task=_fake_huey_task())
        self.assertEqual(len(EXECUTED), 1 + tasks.NON_URGENT_SLOTS)

    @override_settings(LD_BULK_SLOT_WAIT_SEC=0)
    def test_urgent_task_should_ignore_bulk_gate(self):
        self._occupy_all_slots()
        try:
            _probe_urgent_task.call_local("a", task=_fake_huey_task(priority=60))
        finally:
            self._release_all_slots()

        self.assertEqual(EXECUTED, ["a"])
        run = TaskRun.objects.get(task_name="_probe_urgent_task")
        self.assertEqual(run.status, TaskRun.STATUS_SUCCESS)

    def test_slot_capacity_should_leave_one_worker_for_urgent(self):
        self.assertEqual(
            tasks.NON_URGENT_SLOTS, max(tasks._consumer_worker_count() - 1, 1)
        )

    @override_settings(LD_BULK_SLOT_WAIT_SEC=0)
    def test_acquire_slot_should_respect_wait_budget(self):
        self._occupy_all_slots()
        try:
            self.assertFalse(tasks.acquire_non_urgent_slot())
        finally:
            self._release_all_slots()

        self.assertTrue(tasks.acquire_non_urgent_slot())
        tasks._non_urgent_slots.release()


class SnapshotCaptureGateTestCase(TestCase, BookmarkFactoryMixin):
    """抓取任务自己占批量槽；派发 tick 只做「选中+派发」，不再占线程。

    原来是 tick 里同步抓一张：一张 120s 的长页会把整条派发链卡 120s，期间所有
    待抓快照（包括用户正在读的那篇）一起堵着。拆开后慢页只占自己一个槽。
    """

    def setUp(self):
        super().setUp()
        self._prev_immediate = huey.immediate
        huey.immediate = True
        task_runs.reset_skip_record_state()

    def tearDown(self):
        huey.immediate = self._prev_immediate
        super().tearDown()

    def _asset(self):
        from bookmarks.models import BookmarkAsset

        bookmark = self.setup_bookmark(url="https://snapshot.example.com/1")
        return self.setup_asset(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_PENDING,
        )

    def _occupy_all_slots(self):
        for _ in range(tasks.NON_URGENT_SLOTS):
            tasks._non_urgent_slots.acquire(blocking=False)

    def _release_all_slots(self):
        for _ in range(tasks.NON_URGENT_SLOTS):
            try:
                tasks._non_urgent_slots.release()
            except ValueError:
                break

    @override_settings(LD_BULK_SLOT_WAIT_SEC=0)
    def test_capture_should_requeue_when_no_bulk_slot(self):
        from bookmarks.services.tasks import snapshot

        asset = self._asset()
        self._occupy_all_slots()
        try:
            with (
                mock.patch.object(snapshot.assets, "create_snapshot") as capture,
                self.assertRaises(RetryTask),
            ):
                tasks._create_html_snapshot_task.call_local(
                    asset.id, task=_fake_huey_task()
                )
        finally:
            self._release_all_slots()

        capture.assert_not_called()
        run = TaskRun.objects.get(task_name="_create_html_snapshot_task")
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)

    def test_tick_should_dispatch_instead_of_capturing(self):
        from bookmarks.services.tasks import snapshot

        asset = self._asset()
        snapshot._snapshot_domain_eligible_at.clear()

        with (
            mock.patch.object(snapshot.assets, "create_snapshot") as capture,
            mock.patch.object(snapshot, "_dispatch_html_snapshot_asset") as dispatch,
        ):
            delay = snapshot._run_html_snapshot_tick()

        capture.assert_not_called()
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[0].id, asset.id)
        # 派出去就不再自我续跳：续链交给抓取任务
        self.assertIsNone(delay)
