from types import SimpleNamespace

from django.test import TestCase, override_settings
from huey.contrib.djhuey import HUEY as huey
from huey.exceptions import RetryTask

from bookmarks.models import TaskRun
from bookmarks.services import tasks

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
