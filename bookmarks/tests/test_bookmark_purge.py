import datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import Bookmark
from bookmarks.services import bookmarks as bookmark_services
from bookmarks.services import tasks
from bookmarks.tests.helpers import BookmarkFactoryMixin


class ImmediateHueyMixin:
    """其他任务测试会全局把 huey 切回非 immediate 模式，这里自己保证同步执行。"""

    def setUp(self):
        super().setUp()
        huey.immediate = True

    def tearDown(self):
        huey.immediate = False
        super().tearDown()


class RemoveBookmarkTestCase(ImmediateHueyMixin, TestCase, BookmarkFactoryMixin):
    @override_settings(LD_DISABLE_BACKGROUND_TASKS=True)
    def test_remove_deletes_immediately_without_background_tasks(self):
        bookmark = self.setup_bookmark()

        bookmark_services.remove_bookmark(bookmark)

        self.assertFalse(Bookmark.objects.filter(id=bookmark.id).exists())


class PurgeExpiredTestCase(ImmediateHueyMixin, TestCase, BookmarkFactoryMixin):
    def mark_for_purge(self, bookmark: Bookmark, seconds_from_now: int):
        Bookmark.objects.filter(id=bookmark.id).update(
            is_deleted=True,
            purge_after=timezone.now()
            + datetime.timedelta(seconds=seconds_from_now),
        )
        bookmark.refresh_from_db()
        return bookmark

    def test_purges_only_expired_bookmarks(self):
        due = self.mark_for_purge(self.setup_bookmark(), -1)
        future = self.mark_for_purge(self.setup_bookmark(), 60)
        untouched = self.setup_bookmark()

        deleted = tasks.purge_expired(Bookmark.objects.all())

        self.assertEqual(deleted, 1)
        self.assertFalse(Bookmark.objects.filter(id=due.id).exists())
        self.assertTrue(Bookmark.objects.filter(id=future.id).exists())
        self.assertTrue(Bookmark.objects.filter(id=untouched.id).exists())

    def test_purge_ignores_bookmarks_outside_given_queryset(self):
        due = self.mark_for_purge(self.setup_bookmark(), -1)
        other = self.mark_for_purge(self.setup_bookmark(), -1)

        deleted = tasks.purge_expired(Bookmark.objects.filter(id=due.id))

        self.assertEqual(deleted, 1)
        self.assertFalse(Bookmark.objects.filter(id=due.id).exists())
        self.assertTrue(Bookmark.objects.filter(id=other.id).exists())

    def test_hard_delete_task_is_no_op_after_cancel(self):
        # 撤销就是清掉 purge_after：任务到点必须空转
        bookmark = self.mark_for_purge(self.setup_bookmark(), -1)
        Bookmark.objects.filter(id=bookmark.id).update(purge_after=None)

        tasks._hard_delete_task.call_local(bookmark.id)

        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())

    def test_hard_delete_task_is_no_op_before_deadline(self):
        bookmark = self.mark_for_purge(self.setup_bookmark(), 60)

        tasks._hard_delete_task.call_local(bookmark.id)

        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())

    @override_settings(LD_DISABLE_BACKGROUND_TASKS=True)
    def test_hard_delete_task_respects_disable_switch(self):
        bookmark = self.mark_for_purge(self.setup_bookmark(), -1)

        tasks._hard_delete_task.call_local(bookmark.id)

        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())

    def test_periodic_sweep_purges_expired_bookmarks(self):
        due = self.mark_for_purge(self.setup_bookmark(), -1)
        future = self.mark_for_purge(self.setup_bookmark(), 60)

        tasks.purge_expired_bookmarks_task()

        self.assertFalse(Bookmark.objects.filter(id=due.id).exists())
        self.assertTrue(Bookmark.objects.filter(id=future.id).exists())

    @override_settings(LD_HARD_DELETE_DELAY_SEC=30)
    def test_schedule_hard_delete_uses_configured_delay(self):
        with patch(
            "bookmarks.services.tasks.purge.task_dispatch.enqueue_with_delay"
        ) as enqueue:
            tasks.schedule_hard_delete(42)

        self.assertEqual(enqueue.call_args.kwargs["delay"], 30)
        self.assertEqual(enqueue.call_args.args[1], 42)
