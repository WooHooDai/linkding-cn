from unittest import mock

from django.test import TestCase

from bookmarks.tests.helpers import BookmarkFactoryMixin


class AdminBackgroundTasksViewTestCase(TestCase, BookmarkFactoryMixin):
    url = "/admin/tasks/"

    def test_should_redirect_anonymous_user_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"/admin/login/?next={self.url}", fetch_redirect_response=False
        )

    def test_should_redirect_non_staff_user_to_login(self):
        user = self.setup_user()
        self.client.force_login(user)

        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"/admin/login/?next={self.url}", fetch_redirect_response=False
        )

    def test_should_redirect_inactive_staff_user_to_login(self):
        user = self.setup_user()
        user.is_staff = True
        user.is_active = False
        user.save()
        self.client.force_login(user)

        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"/admin/login/?next={self.url}", fetch_redirect_response=False
        )

    def test_should_allow_staff_user(self):
        user = self.setup_user()
        user.is_staff = True
        user.save()
        self.client.force_login(user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Background tasks")

    def test_should_allow_superuser(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Background tasks")


class TaskPaginatorSamplingTestCase(TestCase):
    """Queue 页只反序列化优先级最高的前 MAX_TASKS 条，但显示真实队列长度。"""

    def _paginator(self, item_count, queue_size=None, max_tasks=3):
        from types import SimpleNamespace

        from bookmarks import admin as admin_module

        items = [
            SimpleNamespace(id=index, name="task", args=(), retries=0)
            for index in range(item_count)
        ]
        paginator = admin_module.TaskPaginator()
        for target, attribute, value in (
            (paginator, "MAX_TASKS", max_tasks),
            (admin_module.huey.storage, "enqueued_items", lambda: iter(items)),
            (admin_module, "_to_task", lambda item: item),
            (
                admin_module.huey.storage,
                "queue_size",
                lambda: queue_size if queue_size is not None else item_count,
            ),
        ):
            patcher = mock.patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return paginator

    def test_should_sample_only_top_tasks(self):
        paginator = self._paginator(10, queue_size=10, max_tasks=3)

        self.assertEqual(len(paginator.visible_tasks), 3)
        self.assertEqual(paginator.count, 3)
        self.assertTrue(paginator.sampled)
        self.assertEqual(paginator.total_queued, 10)

    def test_should_not_report_sampled_for_short_queue(self):
        paginator = self._paginator(2, queue_size=2, max_tasks=3)

        self.assertEqual(paginator.count, 2)
        self.assertFalse(paginator.sampled)
        self.assertEqual(paginator.total_queued, 2)
