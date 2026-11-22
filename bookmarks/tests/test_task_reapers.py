from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import FaviconCache, TaskLease, TaskRun
from bookmarks.services import task_dispatch, task_reapers, task_runs, tasks


class QueueModeHueyMixin:
    """reaper 要看「队列里还有没有」，所以必须让入队真的进队列（非 immediate）。"""

    def setUp(self):
        super().setUp()
        huey.immediate = False
        huey.storage.flush_queue()

    def tearDown(self):
        huey.storage.flush_queue()
        huey.immediate = True
        super().tearDown()

    def queued_favicon_domains(self):
        domains = []
        for raw in huey.storage.enqueued_items():
            task = huey.deserialize_task(raw) if isinstance(raw, (bytes, str)) else raw
            if task.name == task_reapers.FAVICON_TASK_NAME:
                domains.append(task.args[1])
        return domains


class ReapFaviconPendingTestCase(QueueModeHueyMixin, TestCase):
    def _pending(self, domain, queued_at):
        return FaviconCache.objects.create(
            domain=domain,
            status=FaviconCache.STATUS_PENDING,
            queued_at=queued_at,
        )

    def test_fresh_pending_should_not_be_reaped(self):
        self._pending("fresh.example.com", timezone.now())

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 0)
        self.assertEqual(self.queued_favicon_domains(), [])

    def test_stale_pending_should_be_requeued_and_timestamp_refreshed(self):
        cache = self._pending(
            "stale.example.com", timezone.now() - timedelta(seconds=700)
        )

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 1)
        self.assertEqual(self.queued_favicon_domains(), ["stale.example.com"])
        cache.refresh_from_db()
        self.assertGreater(cache.queued_at, timezone.now() - timedelta(seconds=5))

    def test_second_pass_should_not_duplicate(self):
        self._pending("stale.example.com", timezone.now() - timedelta(seconds=700))

        first = task_reapers.reap_stale_favicon_pending()
        second = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(self.queued_favicon_domains(), ["stale.example.com"])

    def test_queued_task_should_not_be_reaped_twice(self):
        # 还在排队（只是慢）不是卡死：不重排，但要把标记刷新掉
        cache = self._pending(
            "slow.example.com", timezone.now() - timedelta(seconds=700)
        )
        tasks._enqueue_favicon_task(0, "slow.example.com")
        self.assertEqual(self.queued_favicon_domains(), ["slow.example.com"])

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 0)
        self.assertEqual(len(self.queued_favicon_domains()), 1)
        cache.refresh_from_db()
        self.assertGreater(cache.queued_at, timezone.now() - timedelta(seconds=5))

    def test_null_queued_at_should_be_treated_as_stale(self):
        self._pending("legacy.example.com", None)

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 1)
        self.assertEqual(self.queued_favicon_domains(), ["legacy.example.com"])

    def test_non_pending_rows_should_be_ignored(self):
        FaviconCache.objects.create(
            domain="ok.example.com",
            status=FaviconCache.STATUS_SUCCESS,
            queued_at=timezone.now() - timedelta(days=30),
        )

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 0)

    def test_reaper_should_never_change_business_status(self):
        cache = self._pending(
            "stale.example.com", timezone.now() - timedelta(seconds=700)
        )

        task_reapers.reap_stale_favicon_pending()

        cache.refresh_from_db()
        self.assertEqual(cache.status, FaviconCache.STATUS_PENDING)


class ReapStuckTaskRunsTestCase(TestCase):
    def test_stuck_running_should_be_abandoned(self):
        run_id = task_runs.record_started("_probe_task")
        TaskRun.objects.filter(id=run_id).update(
            started_at=timezone.now() - timedelta(hours=3)
        )

        abandoned = task_reapers.reap_stuck_task_runs()

        self.assertEqual(abandoned, 1)
        run = TaskRun.objects.get(id=run_id)
        self.assertEqual(run.status, TaskRun.STATUS_ABANDONED)
        self.assertIsNotNone(run.finished_at)
        self.assertIn("abandoned", run.error)

    def test_recent_running_should_be_kept(self):
        run_id = task_runs.record_started("_probe_task")

        abandoned = task_reapers.reap_stuck_task_runs()

        self.assertEqual(abandoned, 0)
        self.assertEqual(TaskRun.objects.get(id=run_id).status, TaskRun.STATUS_RUNNING)

    def test_terminal_runs_should_be_kept(self):
        run_id = task_runs.record_started("_probe_task")
        task_runs.record_finished(run_id, TaskRun.STATUS_SUCCESS, timezone.now())
        TaskRun.objects.filter(id=run_id).update(
            started_at=timezone.now() - timedelta(hours=5)
        )

        abandoned = task_reapers.reap_stuck_task_runs()

        self.assertEqual(abandoned, 0)
        self.assertEqual(TaskRun.objects.get(id=run_id).status, TaskRun.STATUS_SUCCESS)


class PruneExpiredLeasesTestCase(TestCase):
    def test_should_delete_only_long_expired_leases(self):
        now = timezone.now()
        TaskLease.objects.create(
            name="stale", owner="873:dead", expires_at=now - timezone.timedelta(hours=8)
        )
        TaskLease.objects.create(
            name="just-expired",
            owner="1:2:abc",
            expires_at=now - timezone.timedelta(seconds=30),
        )
        TaskLease.objects.create(
            name="held",
            owner="1:2:def",
            expires_at=now + timezone.timedelta(minutes=5),
        )

        deleted = task_reapers.prune_expired_leases(now=now)

        self.assertEqual(deleted, 1)
        self.assertEqual(
            list(TaskLease.objects.order_by("name").values_list("name", flat=True)),
            ["held", "just-expired"],
        )

    def test_should_not_delete_anything_when_no_stale_rows(self):
        TaskLease.objects.create(
            name="held",
            owner="1:2:def",
            expires_at=timezone.now() + timezone.timedelta(minutes=5),
        )

        self.assertEqual(task_reapers.prune_expired_leases(), 0)


class FaviconQueueCheckTestCase(QueueModeHueyMixin, TestCase):
    """reaper 判断「域名任务是否还在队列」的两个细节：

    1. 域名位要通配 user_id：任务可能由用户操作触发（真实 user_id），
       也可能由定时刷新触发（0）。原来的 (0, domain) 精确比对会漏掉前者，
       于是把「还在排队」误判成卡死、重复入队。
    2. 队列索引只扫一次：200 个候选不能变成 200 次全量反序列化。
    """

    def _pending(self, domain, queued_at):
        return FaviconCache.objects.create(
            domain=domain,
            status=FaviconCache.STATUS_PENDING,
            queued_at=queued_at,
        )

    def test_task_enqueued_with_real_user_should_count_as_queued(self):
        cache = self._pending("user.example.com", timezone.now() - timedelta(hours=2))
        # PENDING 状态下 _enqueue_favicon_task 会被「已在队列」守卫挡掉，
        # 这里直接入队，模拟「用户操作触发、带真实 user_id」的任务
        task_dispatch.enqueue(tasks._fetch_domain_favicon_task, 7, cache.domain)

        requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 0)
        self.assertEqual(self.queued_favicon_domains(), ["user.example.com"])

    def test_queue_index_should_be_built_once_per_run(self):
        for index in range(3):
            self._pending(
                f"stale{index}.example.com", timezone.now() - timedelta(hours=2)
            )

        calls = []
        original = task_reapers.task_dispatch.queued_index

        def counting_index():
            calls.append(1)
            return original()

        with mock.patch.object(
            task_reapers.task_dispatch, "queued_index", side_effect=counting_index
        ):
            requeued = task_reapers.reap_stale_favicon_pending()

        self.assertEqual(requeued, 3)
        self.assertEqual(len(calls), 1)
