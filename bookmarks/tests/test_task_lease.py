import os
import threading
import time
from unittest import mock

from django.conf import settings
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import FaviconCache, TaskLease, TaskRun
from bookmarks.services import task_lease, tasks


def _hold_in_other_thread(name, ttl=60):
    """在另一个线程里拿租约（同线程会重入，测不到互斥），线程结束后不释放。"""

    holder = {}

    def run():
        holder["handle"] = task_lease.acquire(name, ttl=ttl)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return holder["handle"]


def _try_acquire_in_other_thread(name, ttl=60, timeout=0):
    result = {}

    def run():
        handle = task_lease.acquire(name, ttl=ttl, timeout=timeout)
        result["handle"] = handle

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return result["handle"]


class LeasePrimitiveTestCase(TransactionTestCase):
    def test_acquire_and_release(self):
        handle = task_lease.acquire("probe-lease")

        self.assertIsNotNone(handle)
        self.assertTrue(task_lease.is_leased("probe-lease"))

        handle.release()

        self.assertFalse(task_lease.is_leased("probe-lease"))
        self.assertEqual(TaskLease.objects.count(), 0)

    def test_same_thread_is_reentrant(self):
        first = task_lease.acquire("probe-lease")
        second = task_lease.acquire("probe-lease")

        self.assertIs(first, second)
        self.assertEqual(first._depth, 2)

        first.release()
        self.assertTrue(task_lease.is_leased("probe-lease"))
        second.release()
        self.assertFalse(task_lease.is_leased("probe-lease"))

    def test_other_thread_should_not_get_same_lease(self):
        held = _hold_in_other_thread("probe-lease")

        self.assertIsNotNone(held)
        self.assertIsNone(_try_acquire_in_other_thread("probe-lease"))

    def test_expired_lease_should_be_taken_over(self):
        _hold_in_other_thread("probe-lease", ttl=60)
        TaskLease.objects.filter(name="probe-lease").update(
            expires_at=timezone.now() - timezone.timedelta(seconds=1)
        )

        taken = _try_acquire_in_other_thread("probe-lease")

        self.assertIsNotNone(taken)
        self.assertEqual(TaskLease.objects.get(name="probe-lease").owner, taken.owner)

    def test_timeout_should_wait_until_release(self):
        held = _hold_in_other_thread("probe-lease")
        timer = threading.Timer(0.3, held.release)
        timer.start()

        handle = _try_acquire_in_other_thread("probe-lease", timeout=2)

        self.assertIsNotNone(handle)

    def test_heartbeat_should_keep_lease_alive(self):
        handle = task_lease.acquire("probe-lease", ttl=1)
        handle.start_heartbeat(interval=0.3)
        try:
            time.sleep(1.5)
            self.assertIsNone(_try_acquire_in_other_thread("probe-lease"))
        finally:
            handle.release()

    def test_single_flight_should_skip_when_busy(self):
        calls = []

        @task_lease.single_flight(lambda name: f"probe:{name}")
        def work(name):
            calls.append(name)
            return "done"

        _hold_in_other_thread("probe:a")

        result = work("a")

        self.assertIsInstance(result, task_lease.TaskSkipped)
        self.assertFalse(result)
        self.assertEqual(calls, [])

    def test_single_flight_should_run_and_release(self):
        calls = []

        @task_lease.single_flight(lambda name: f"probe:{name}", heartbeat=False)
        def work(name):
            calls.append(name)
            self.assertTrue(task_lease.is_leased(f"probe:{name}"))
            return "done"

        self.assertEqual(work("a"), "done")
        self.assertEqual(calls, ["a"])
        self.assertFalse(task_lease.is_leased("probe:a"))

    def test_profile_lease_name_should_be_absolute(self):
        name = task_lease.profile_lease_name()

        expected = (
            f"snapshot-capture:{os.path.abspath(settings.LD_CHROMIUM_PROFILE_DIR)}"
        )
        self.assertEqual(name, expected)


class TaskSkipRecordingTestCase(TestCase):
    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()

    def test_skipped_result_should_be_recorded_not_failed(self):
        @tasks.task(priority=tasks.PRIORITY_PREVIEW)
        def probe():
            return task_lease.TaskSkipped("lease busy: probe")

        probe()

        run = TaskRun.objects.get(task_name="probe")
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)
        self.assertEqual(run.error, "lease busy: probe")


class LeaseOwnerTestCase(TestCase):
    def test_owner_should_carry_pid_thread_and_token(self):
        owner = task_lease._new_owner()
        pid, thread_name, token = owner.split(":")

        self.assertEqual(pid, str(os.getpid()))
        self.assertEqual(thread_name, threading.current_thread().name)
        self.assertEqual(len(token), 8)
        # 两次 acquire 的 token 必须不同，否则 fencing 校验会失效
        self.assertNotEqual(task_lease._new_owner().split(":")[2], token)


class FaviconLeaseTestCase(TestCase):
    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()

    def test_favicon_task_should_skip_when_domain_is_leased(self):
        TaskLease.objects.create(
            name="favicon-domain:leased.example.com",
            owner="other-process",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )

        with mock.patch(
            "bookmarks.services.favicon_loader.fetch_and_save_favicon"
        ) as fetch:
            tasks._fetch_domain_favicon_task(0, "leased.example.com")

        fetch.assert_not_called()
        run = TaskRun.objects.get(task_name="_fetch_domain_favicon_task")
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)
        self.assertIn("lease busy", run.error)
        self.assertFalse(
            FaviconCache.objects.filter(domain="leased.example.com").exists()
        )

    def test_enqueue_should_skip_when_domain_is_leased(self):
        TaskLease.objects.create(
            name="favicon-domain:leased.example.com",
            owner="other-process",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )

        with mock.patch.object(tasks.favicon, "_fetch_domain_favicon_task") as fetch:
            tasks._enqueue_favicon_task(0, "leased.example.com")

        fetch.assert_not_called()


class PreviewLeaseTestCase(TestCase):
    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()

    def test_preview_task_should_skip_when_bookmark_is_leased(self):
        TaskLease.objects.create(
            name="preview-bookmark:1",
            owner="other-process",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )

        with mock.patch(
            "bookmarks.services.preview_image_loader.load_preview_image"
        ) as load:
            tasks._load_preview_image_task(1)

        load.assert_not_called()
        run = TaskRun.objects.get(task_name="_load_preview_image_task")
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)
