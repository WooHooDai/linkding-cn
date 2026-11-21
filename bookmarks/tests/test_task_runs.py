from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import TaskLease, TaskRun
from bookmarks.services import task_dispatch, task_runs, tasks
from bookmarks.tests.helpers import BookmarkFactoryMixin


@tasks.task(priority=tasks.PRIORITY_PREVIEW, track_key=lambda value: f"probe:{value}")
def _probe_task(value: str):
    return value


@tasks.task(
    priority=tasks.PRIORITY_PREVIEW,
    track_key=lambda value: f"probe:{value}",
    track_bookmark=lambda value: int(value),
)
def _probe_bookmark_task(value: str):
    return value


@tasks.task(priority=tasks.PRIORITY_PREVIEW)
def _probe_failing_task(value: str):
    raise RuntimeError("boom")


# P2-8：推导函数只该被调用一次，这里用计数器证明
DERIVE_CALLS = {"key": 0, "bookmark": 0}


def _count_key(value):
    DERIVE_CALLS["key"] += 1
    return f"probe:{value}"


def _count_bookmark(value):
    DERIVE_CALLS["bookmark"] += 1
    return int(value)


@tasks.task(
    priority=tasks.PRIORITY_PREVIEW,
    track_key=_count_key,
    track_bookmark=_count_bookmark,
)
def _probe_derive_count_task(value: str):
    return value


# immediate 模式不会把返回值带回来，副作用列表用来证明任务真的跑了
PROBE_SIDE_EFFECTS = []


@tasks.task(priority=tasks.PRIORITY_PREVIEW, track_key=lambda value: f"probe:{value}")
def _probe_side_effect_task(value: str):
    PROBE_SIDE_EFFECTS.append(value)


class ImmediateHueyMixin:
    """其他任务测试会全局把 huey 切回非 immediate 模式，这里自己保证同步执行。"""

    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()


class TaskDeriveOnceTestCase(ImmediateHueyMixin, TestCase):
    def test_should_derive_each_tracking_field_once_per_execution(self):
        DERIVE_CALLS["key"] = 0
        DERIVE_CALLS["bookmark"] = 0

        _probe_derive_count_task.call_local("7")

        self.assertEqual(DERIVE_CALLS, {"key": 1, "bookmark": 1})


class TaskRunServiceTestCase(TestCase):
    def test_record_started_and_finished_should_store_wait_and_duration(self):
        enqueued_at = timezone.now() - timezone.timedelta(seconds=2)

        run_id = task_runs.record_started(
            "_probe_task", key="probe:a", priority=10, enqueued_at=enqueued_at
        )
        task_runs.record_finished(run_id, TaskRun.STATUS_SUCCESS, timezone.now())

        run = TaskRun.objects.get(id=run_id)
        self.assertEqual(run.status, TaskRun.STATUS_SUCCESS)
        self.assertGreaterEqual(run.wait_ms, 2000)
        self.assertIsNotNone(run.duration_ms)
        self.assertIsNotNone(run.finished_at)

    def test_record_started_should_swallow_database_errors(self):
        with mock.patch(
            "bookmarks.models.TaskRun.objects.create",
            side_effect=RuntimeError("db down"),
        ):
            run_id = task_runs.record_started("_probe_task")

        self.assertIsNone(run_id)

    def test_record_skipped_should_store_reason_without_duration(self):
        task_runs.record_skipped("_probe_task", key="probe:a", reason="lease busy")

        run = TaskRun.objects.get()
        self.assertEqual(run.status, TaskRun.STATUS_SKIPPED)
        self.assertEqual(run.duration_ms, 0)
        self.assertEqual(run.error, "lease busy")

    def test_prune_should_delete_runs_older_than_retention(self):
        task_runs.record_started("_probe_task")
        old = TaskRun.objects.get()
        TaskRun.objects.filter(id=old.id).update(
            started_at=timezone.now() - timezone.timedelta(days=30)
        )

        deleted = task_runs.prune(7)

        self.assertEqual(deleted, 1)
        self.assertEqual(TaskRun.objects.count(), 0)

    def test_recent_runs_should_filter_by_bookmark(self):
        task_runs.record_started("_probe_task", bookmark_id=1)
        task_runs.record_started("_probe_task", bookmark_id=2)

        runs = list(task_runs.recent_runs(1))

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].bookmark_id, 1)


class TaskDispatchTestCase(ImmediateHueyMixin, TestCase):
    def test_enqueue_should_inject_enqueued_at(self):
        with mock.patch(f"{__name__}._probe_task", wraps=_probe_task) as spy:
            task_dispatch.enqueue(spy, "a")

        kwargs = spy.call_args.kwargs
        self.assertIsNotNone(task_dispatch.parse_enqueued_at(kwargs["_ld_enqueued_at"]))

    def test_enqueue_with_delay_should_pass_delay(self):
        with mock.patch(f"{__name__}._probe_task", wraps=_probe_task) as spy:
            task_dispatch.enqueue_with_delay(spy, "a", delay=5)

        self.assertEqual(spy.call_args.kwargs["delay"], 5)

    def test_parse_enqueued_at_should_handle_invalid_input(self):
        self.assertIsNone(task_dispatch.parse_enqueued_at("not-a-date"))
        self.assertIsNone(task_dispatch.parse_enqueued_at(None))


class TaskDecoratorTrackingTestCase(ImmediateHueyMixin, TestCase, BookmarkFactoryMixin):
    def test_success_should_record_run_with_key_and_bookmark(self):
        bookmark = self.setup_bookmark()

        _probe_bookmark_task(str(bookmark.id))

        run = TaskRun.objects.get(task_name="_probe_bookmark_task")
        self.assertEqual(run.status, TaskRun.STATUS_SUCCESS)
        self.assertEqual(run.key, f"probe:{bookmark.id}")
        self.assertEqual(run.bookmark_id, bookmark.id)
        self.assertIsNotNone(run.worker)
        self.assertIsNone(run.wait_ms)

    def test_success_should_compute_wait_from_enqueue_timestamp(self):
        enqueued_at = (
            timezone.now() - timezone.timedelta(milliseconds=500)
        ).isoformat()
        _probe_task("a", _ld_enqueued_at=enqueued_at)

        run = TaskRun.objects.get(task_name="_probe_task")
        self.assertEqual(run.status, TaskRun.STATUS_SUCCESS)
        self.assertGreaterEqual(run.wait_ms, 500)

    def test_failure_should_record_error_summary(self):
        # immediate 模式下 Huey 自己吞掉异常并打日志，所以只断言记录
        _probe_failing_task("a")

        run = TaskRun.objects.get(task_name="_probe_failing_task")
        self.assertEqual(run.status, TaskRun.STATUS_FAILURE)
        self.assertIn("RuntimeError: boom", run.error)

    def test_tracking_failure_should_not_break_task(self):
        # 观测层写库失败只丢记录，任务本身必须照常跑完
        PROBE_SIDE_EFFECTS.clear()
        with mock.patch(
            "bookmarks.models.TaskRun.objects.create",
            side_effect=RuntimeError("observability down"),
        ):
            _probe_side_effect_task("a")

        self.assertEqual(PROBE_SIDE_EFFECTS, ["a"])
        self.assertEqual(TaskRun.objects.count(), 0)


class AdminTaskRunsViewTestCase(TestCase, BookmarkFactoryMixin):
    url = "/admin/task-runs/"

    def test_should_redirect_anonymous_user_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"/admin/login/?next={self.url}", fetch_redirect_response=False
        )

    def test_should_render_runs_for_staff_user(self):
        user = self.setup_user()
        user.is_staff = True
        user.save()
        task_runs.record_started("_render_probe", key="probe:1")

        self.client.force_login(user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "History")
        self.assertContains(response, "_render_probe")

    def test_should_filter_by_status(self):
        user = self.setup_user()
        user.is_staff = True
        user.save()
        run_id = task_runs.record_started("_render_probe")
        task_runs.record_finished(
            run_id, TaskRun.STATUS_FAILURE, timezone.now(), "boom"
        )

        self.client.force_login(user)
        response = self.client.get(self.url, {"status": TaskRun.STATUS_FAILURE})

        self.assertContains(response, "boom")


class AdminTaskLeasesViewTestCase(TestCase, BookmarkFactoryMixin):
    url = "/admin/task-leases/"

    def test_should_redirect_anonymous_user_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"/admin/login/?next={self.url}", fetch_redirect_response=False
        )

    def test_should_show_held_and_expired_leases(self):
        user = self.setup_user()
        user.is_staff = True
        user.save()
        TaskLease.objects.create(
            name="snapshot-tick",
            owner="1:1",
            expires_at=timezone.now() + timezone.timedelta(seconds=60),
        )
        TaskLease.objects.create(
            name="favicon-domain:example.com",
            owner="1:2",
            expires_at=timezone.now() - timezone.timedelta(seconds=10),
        )

        self.client.force_login(user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "snapshot-tick")
        self.assertContains(response, "1 lease(s) held right now.")
        self.assertContains(response, "expired")


class ReapStuckTaskRunsPeriodicTestCase(ImmediateHueyMixin, TestCase):
    def test_periodic_task_should_mark_stuck_runs_abandoned(self):
        run_id = task_runs.record_started("_probe_task")
        TaskRun.objects.filter(id=run_id).update(
            started_at=timezone.now() - timezone.timedelta(hours=3)
        )

        tasks.reap_stuck_task_runs_task()

        run = TaskRun.objects.get(id=run_id)
        self.assertEqual(run.status, TaskRun.STATUS_ABANDONED)

    @override_settings(LD_DISABLE_BACKGROUND_TASKS=True)
    def test_periodic_task_should_respect_disable_switch(self):
        run_id = task_runs.record_started("_probe_task")
        TaskRun.objects.filter(id=run_id).update(
            started_at=timezone.now() - timezone.timedelta(hours=3)
        )

        tasks.reap_stuck_task_runs_task()

        self.assertEqual(TaskRun.objects.get(id=run_id).status, TaskRun.STATUS_RUNNING)


class PruneTaskRunsPeriodicTestCase(ImmediateHueyMixin, TestCase):
    @override_settings(LD_TASK_RUN_RETENTION_DAYS=1)
    def test_prune_task_should_delete_old_runs(self):
        task_runs.record_started("_probe_task")
        TaskRun.objects.update(started_at=timezone.now() - timezone.timedelta(days=3))

        tasks.prune_task_runs()

        self.assertEqual(TaskRun.objects.count(), 0)
