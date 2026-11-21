from unittest import mock

from django.test import TestCase
from django.utils import timezone
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import BookmarkAsset
from bookmarks.services import task_reapers, tasks
from bookmarks.services.articles import create_article_asset_pending
from bookmarks.tests.helpers import BookmarkFactoryMixin


class ArticleContinuationTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self._prev_immediate = huey.immediate
        huey.immediate = True
        tasks.reset_snapshot_tick_state()
        self.setup_temp_assets_dir()
        self.get_or_create_test_user()
        self.snapshot_html = "<html><body><main>Snapshot article</main></body></html>"
        self.parsed_article = {
            "title": "Parsed page title",
            "content": "<article>Parsed article</article>",
            "description": "",
            "author": "",
            "site": "",
            "wordCount": 2,
        }

    def tearDown(self):
        huey.immediate = self._prev_immediate

    def _write_html_snapshot(self, _url, filepath, **kwargs):
        with open(filepath, "w", encoding="utf-8") as snapshot_file:
            snapshot_file.write(self.snapshot_html)

    def _common_patches(self):
        return (
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                return_value=self.parsed_article,
            ),
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.assets.detect_content_type",
                return_value="text/html",
            ),
            mock.patch(
                "bookmarks.services.snapshot_processor.create_snapshot",
                side_effect=self._write_html_snapshot,
            ),
        )

    def test_article_should_register_waiting_instead_of_polling(self):
        """没有现成快照时：建 pending 快照、写等待标记、立即返回，不占线程。"""
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)

        with (
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=False,
            ),
        ):
            tasks._create_article_task.call_local(article.id)

        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_PENDING)
        self.assertIsNotNone(article.waiting_snapshot_id)
        self.assertIsNotNone(article.waiting_since)

        snapshot = BookmarkAsset.objects.get(id=article.waiting_snapshot_id)
        self.assertEqual(snapshot.asset_type, BookmarkAsset.TYPE_SNAPSHOT)
        self.assertEqual(snapshot.status, BookmarkAsset.STATUS_PENDING)
        self.assertEqual(snapshot.bookmark_id, bookmark.id)

    def test_article_should_reuse_pending_snapshot(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        existing = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type="",
            display_name="Queued snapshot",
            status=BookmarkAsset.STATUS_PENDING,
        )
        article = create_article_asset_pending(bookmark)

        with (
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=False,
            ),
        ):
            tasks._create_article_task.call_local(article.id)

        article.refresh_from_db()
        self.assertEqual(article.waiting_snapshot_id, existing.id)
        self.assertEqual(
            BookmarkAsset.objects.filter(
                bookmark=bookmark, asset_type=BookmarkAsset.TYPE_SNAPSHOT
            ).count(),
            1,
        )

    def test_snapshot_complete_should_resume_article(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)

        with (
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=False,
            ),
        ):
            tasks._create_article_task.call_local(article.id)

        article.refresh_from_db()
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type=BookmarkAsset.CONTENT_TYPE_HTML,
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_COMPLETE,
            file="snapshot.html",
        )
        # 让文章等这张已完成快照，模拟快照先完成、回调后到
        article.waiting_snapshot_id = snapshot.id
        article.save(update_fields=["waiting_snapshot_id"])

        with (
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                return_value=self.parsed_article,
            ),
            mock.patch(
                "bookmarks.services.tasks.article._load_snapshot_content",
                return_value=(self.snapshot_html, BookmarkAsset.CONTENT_TYPE_HTML),
            ),
        ):
            resumed = tasks.resume_articles_waiting_for_snapshot(snapshot)

        self.assertEqual(resumed, 1)
        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_COMPLETE)
        self.assertIsNone(article.waiting_snapshot_id)
        self.assertIsNone(article.waiting_since)

    def test_snapshot_failure_should_fail_waiting_article(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type="",
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_FAILURE,
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now()
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        tasks.resume_articles_waiting_for_snapshot(snapshot)

        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_FAILURE)
        self.assertIsNone(article.waiting_snapshot_id)

    def test_resume_should_be_idempotent(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type=BookmarkAsset.CONTENT_TYPE_HTML,
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_COMPLETE,
            file="snapshot.html",
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now()
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        with (
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                return_value=self.parsed_article,
            ),
            mock.patch(
                "bookmarks.services.tasks.article._load_snapshot_content",
                return_value=(self.snapshot_html, BookmarkAsset.CONTENT_TYPE_HTML),
            ),
        ):
            self.assertEqual(tasks.resume_articles_waiting_for_snapshot(snapshot), 1)
            self.assertEqual(tasks.resume_articles_waiting_for_snapshot(snapshot), 0)

    def test_snapshot_task_should_resume_article_after_capture(self):
        """快照任务抓完（immediate 模式同步）后立刻唤醒等待中的文章。"""
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)

        with (
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=False,
            ),
        ):
            tasks._create_article_task.call_local(article.id)

        article.refresh_from_db()
        snapshot = BookmarkAsset.objects.get(id=article.waiting_snapshot_id)

        def _capture(asset, username=""):
            asset.status = BookmarkAsset.STATUS_COMPLETE
            asset.file = "snapshot.html"
            asset.content_type = BookmarkAsset.CONTENT_TYPE_HTML
            asset.save()

        with (
            mock.patch(
                "bookmarks.services.assets.create_snapshot", side_effect=_capture
            ),
            mock.patch(
                "bookmarks.services.tasks.article._load_snapshot_content",
                return_value=(self.snapshot_html, BookmarkAsset.CONTENT_TYPE_HTML),
            ),
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                return_value=self.parsed_article,
            ),
        ):
            tasks._create_html_snapshot_task(snapshot.id)

        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_COMPLETE)
        self.assertIsNone(article.waiting_snapshot_id)

    def test_snapshot_must_survive_article_failure(self):
        """P0-1 回归：文章续跑后解析失败，不能再顺带删掉那张快照资产。"""
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type=BookmarkAsset.CONTENT_TYPE_HTML,
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_COMPLETE,
            file="snapshot.html",
        )

        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now()
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        with (
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                side_effect=RuntimeError("parse failed"),
            ),
            mock.patch(
                "bookmarks.services.tasks.article._load_snapshot_content",
                return_value=(self.snapshot_html, BookmarkAsset.CONTENT_TYPE_HTML),
            ),
        ):
            tasks._create_article_task.call_local(article.id)

        self.assertTrue(BookmarkAsset.objects.filter(id=snapshot.id).exists())
        self.assertFalse(BookmarkAsset.objects.filter(id=article.id).exists())

    def test_temporary_snapshot_should_not_crash_when_tempfile_fails(self):
        """P0-1：临时文件都没建起来时，finally 不能抛 UnboundLocalError 盖住真错误。"""
        bookmark = self.setup_bookmark(url="https://example.com/temp")

        with (
            mock.patch(
                "bookmarks.services.tasks.snapshot._is_snapshot_disabled_by_adapter",
                return_value=True,
            ),
            mock.patch(
                "bookmarks.services.tasks.article._requires_snapshot_before_article",
                return_value=False,
            ),
            mock.patch(
                "tempfile.NamedTemporaryFile",
                side_effect=OSError("no temp"),
            ),
        ):
            article = create_article_asset_pending(bookmark)
            tasks._create_article_task.call_local(article.id)

        self.assertFalse(BookmarkAsset.objects.filter(id=article.id).exists())

    def test_reaper_should_requeue_when_snapshot_complete(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type=BookmarkAsset.CONTENT_TYPE_HTML,
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_COMPLETE,
            file="snapshot.html",
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now() - timezone.timedelta(seconds=1000)
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        with (
            mock.patch(
                "bookmarks.services.reader_processor.parse_html",
                return_value=self.parsed_article,
            ),
            mock.patch(
                "bookmarks.services.tasks.article._load_snapshot_content",
                return_value=(self.snapshot_html, BookmarkAsset.CONTENT_TYPE_HTML),
            ),
        ):
            recovered = task_reapers.reap_articles_waiting_for_snapshot(
                defer_timeout_seconds=900
            )

        self.assertEqual(recovered, 1)
        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_COMPLETE)

    def test_reaper_should_fail_article_when_snapshot_unfinished(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type="",
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_PENDING,
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now() - timezone.timedelta(seconds=1000)
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        task_reapers.reap_articles_waiting_for_snapshot(defer_timeout_seconds=900)

        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_FAILURE)
        # reaper 不去动快照的状态（快照自己由 tick + next_retry_at 收敛）
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.status, BookmarkAsset.STATUS_PENDING)

    def test_reaper_should_ignore_recent_waiting(self):
        bookmark = self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        snapshot = BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type="",
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_PENDING,
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now()
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        self.assertEqual(
            task_reapers.reap_articles_waiting_for_snapshot(defer_timeout_seconds=900),
            0,
        )
        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_PENDING)


class OrphanedArticleAssetReaperTestCase(TestCase, BookmarkFactoryMixin):
    """孤儿文章资产：pending、没在等快照、也没任务在队列里。"""

    def setUp(self):
        self._prev_immediate = huey.immediate
        huey.immediate = True
        self.setup_temp_assets_dir()
        self.get_or_create_test_user()

    def tearDown(self):
        huey.immediate = self._prev_immediate

    def _make_orphan(self, seconds_ago=1000, bookmark=None):
        bookmark = bookmark or self.setup_bookmark(url="https://example.com/article")
        article = create_article_asset_pending(bookmark)
        BookmarkAsset.objects.filter(id=article.id).update(
            date_created=timezone.now() - timezone.timedelta(seconds=seconds_ago)
        )
        article.refresh_from_db()
        return article

    def test_should_requeue_orphan_with_throttle_stamp(self):
        article = self._make_orphan()

        with mock.patch(
            "bookmarks.services.task_reapers.task_dispatch.enqueue"
        ) as enqueue:
            requeued = task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900, index={}
            )

        self.assertEqual(requeued, 1)
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[1], article.id)
        article.refresh_from_db()
        self.assertEqual(article.retry_count, 1)
        self.assertIsNotNone(article.next_retry_at)
        self.assertEqual(article.status, BookmarkAsset.STATUS_PENDING)

    def test_should_ignore_recent_asset(self):
        self._make_orphan(seconds_ago=60)

        with mock.patch(
            "bookmarks.services.task_reapers.task_dispatch.enqueue"
        ) as enqueue:
            requeued = task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900, index={}
            )

        self.assertEqual(requeued, 0)
        enqueue.assert_not_called()

    def test_should_ignore_asset_still_in_queue(self):
        article = self._make_orphan()

        with mock.patch(
            "bookmarks.services.task_reapers.task_dispatch.enqueue"
        ) as enqueue:
            requeued = task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900,
                index={"_create_article_task": [(article.id,)]},
            )

        self.assertEqual(requeued, 0)
        enqueue.assert_not_called()
        article.refresh_from_db()
        self.assertEqual(article.retry_count, 0)
        self.assertIsNone(article.next_retry_at)

    def test_should_ignore_asset_waiting_for_snapshot(self):
        article = self._make_orphan()
        snapshot = BookmarkAsset.objects.create(
            bookmark=article.bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            content_type="",
            display_name="Snapshot",
            status=BookmarkAsset.STATUS_PENDING,
        )
        article.waiting_snapshot_id = snapshot.id
        article.waiting_since = timezone.now()
        article.save(update_fields=["waiting_snapshot_id", "waiting_since"])

        with mock.patch(
            "bookmarks.services.task_reapers.task_dispatch.enqueue"
        ) as enqueue:
            requeued = task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900, index={}
            )

        self.assertEqual(requeued, 0)
        enqueue.assert_not_called()

    def test_should_back_off_after_requeue(self):
        article = self._make_orphan()
        with mock.patch("bookmarks.services.task_reapers.task_dispatch.enqueue"):
            task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900, index={}
            )

        # 节流戳未到期：下一轮不重复入队
        with mock.patch(
            "bookmarks.services.task_reapers.task_dispatch.enqueue"
        ) as enqueue:
            requeued = task_reapers.reap_orphaned_article_assets(
                pending_timeout_seconds=900, index={}
            )
        self.assertEqual(requeued, 0)
        enqueue.assert_not_called()

        # 节流戳过期：再排一次，退避更久（900s → 1800s）
        article.refresh_from_db()
        first_stamp = article.next_retry_at
        with mock.patch("bookmarks.services.task_reapers.task_dispatch.enqueue"):
            task_reapers.reap_orphaned_article_assets(
                now=first_stamp + timezone.timedelta(seconds=1),
                pending_timeout_seconds=900,
                index={},
            )
        article.refresh_from_db()
        self.assertEqual(article.retry_count, 2)
        self.assertEqual(
            int(
                (
                    article.next_retry_at
                    - (first_stamp + timezone.timedelta(seconds=1))
                ).total_seconds()
            ),
            1800,
        )

    def test_should_never_mark_failure(self):
        article = self._make_orphan()
        # 反复回收也不置 failure（终态只由任务自身的退火决定）
        with mock.patch("bookmarks.services.task_reapers.task_dispatch.enqueue"):
            for _ in range(5):
                article.refresh_from_db()
                task_reapers.reap_orphaned_article_assets(
                    now=(article.next_retry_at or timezone.now())
                    + timezone.timedelta(seconds=1),
                    pending_timeout_seconds=900,
                    index={},
                )
        article.refresh_from_db()
        self.assertEqual(article.status, BookmarkAsset.STATUS_PENDING)
