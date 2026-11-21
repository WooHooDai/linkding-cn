from unittest import mock

from django.test import TestCase, override_settings
from huey.contrib.djhuey import HUEY as huey

from site_adapters import tasks as subscription_tasks


class SubscriptionRefreshKickOffTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.enqueue = mock.patch("site_adapters.tasks.task_dispatch.enqueue").start()
        self.addCleanup(mock.patch.stopall)

    def test_should_enqueue_refresh_task_when_queue_is_empty(self):
        with mock.patch(
            "site_adapters.tasks.task_dispatch.is_task_queued", return_value=False
        ):
            subscription_tasks._scheduled_subscription_refresh.call_local()

        self.enqueue.assert_called_once_with(
            subscription_tasks._refresh_subscriptions_task
        )

    def test_should_not_enqueue_when_one_is_already_queued(self):
        with mock.patch(
            "site_adapters.tasks.task_dispatch.is_task_queued", return_value=True
        ):
            subscription_tasks._scheduled_subscription_refresh.call_local()

        self.enqueue.assert_not_called()

    def test_should_check_queue_by_task_name_tail(self):
        with mock.patch(
            "site_adapters.tasks.task_dispatch.is_task_queued", return_value=True
        ) as is_task_queued:
            subscription_tasks._scheduled_subscription_refresh.call_local()

        is_task_queued.assert_called_once_with("_refresh_subscriptions_task")

    @override_settings(LD_DISABLE_BACKGROUND_TASKS=True)
    def test_should_respect_disable_switch(self):
        subscription_tasks._scheduled_subscription_refresh.call_local()

        self.enqueue.assert_not_called()


class SubscriptionRefreshTaskTestCase(TestCase):
    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()

    def test_should_skip_when_refresh_already_running(self):
        """租约拿不到时不能走到真正的拉取（同线程会重入，所以用 patch 模拟被占）。"""
        with (
            mock.patch(
                "bookmarks.services.task_lease.acquire", return_value=None
            ) as acquire,
            mock.patch(
                "site_adapters.services.subscriptions.fetch_all_subscriptions"
            ) as fetch,
        ):
            subscription_tasks._refresh_subscriptions_task.call_local()

        acquire.assert_called_once()
        self.assertEqual(
            acquire.call_args.args[0], subscription_tasks.SUBSCRIPTION_REFRESH_LEASE
        )
        fetch.assert_not_called()

    def test_should_run_refresh_when_no_one_holds_the_lease(self):
        with (
            mock.patch(
                "site_adapters.views.helpers._get_adapters_list", return_value=[]
            ),
            mock.patch(
                "site_adapters.services.subscriptions.fetch_all_subscriptions",
                return_value=[],
            ) as fetch,
        ):
            subscription_tasks._refresh_subscriptions_task.call_local()

        fetch.assert_called_once()
