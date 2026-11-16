import re

from django.test import TestCase
from django.urls import reverse

from bookmarks.models import BookmarkAsset
from bookmarks.tests.helpers import BookmarkFactoryMixin


class AutoMarkReadTestCase(TestCase, BookmarkFactoryMixin):
    """打开书签（阅读视图 / 内部快照）时的自动已读。

    判定只看当前状态：此刻是未读就置为已读，不区分以前读过没有。
    """

    def setUp(self) -> None:
        self.setup_temp_assets_dir()
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)

    def enable_auto_mark_read(self):
        profile = self.user.profile
        profile.auto_mark_read = True
        profile.save()

    def setup_article_bookmark(self, **kwargs):
        bookmark = self.setup_bookmark(unread=True, **kwargs)
        asset = self.setup_asset(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_ARTICLE,
            status=BookmarkAsset.STATUS_COMPLETE,
        )
        bookmark.latest_article = asset
        bookmark.save()
        return bookmark

    def setup_snapshot(self, bookmark, asset_type=BookmarkAsset.TYPE_SNAPSHOT, latest=True):
        asset = self.setup_asset(bookmark=bookmark, asset_type=asset_type)
        self.setup_asset_file(asset)
        if latest:
            bookmark.latest_snapshot = asset
            bookmark.save()
        return asset

    def assertUnread(self, bookmark, expected):
        bookmark.refresh_from_db()
        self.assertEqual(bookmark.unread, expected)

    # ---- 阅读视图 ----

    def test_reader_view_marks_unread_bookmark_as_read(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_article_bookmark()

        self.client.get(reverse("linkding:bookmarks.read", args=[bookmark.id]))

        self.assertUnread(bookmark, False)

    def test_reader_view_keeps_unread_when_disabled(self):
        bookmark = self.setup_article_bookmark()

        self.client.get(reverse("linkding:bookmarks.read", args=[bookmark.id]))

        self.assertUnread(bookmark, True)

    def test_reader_view_leaves_read_bookmark_alone(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_article_bookmark()
        bookmark.unread = False
        bookmark.save()

        self.client.get(reverse("linkding:bookmarks.read", args=[bookmark.id]))

        self.assertUnread(bookmark, False)

    def test_reader_view_keeps_unread_on_prefetch(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_article_bookmark()

        self.client.get(
            reverse("linkding:bookmarks.read", args=[bookmark.id]),
            headers={"X-Sec-Purpose": "prefetch"},
        )

        self.assertUnread(bookmark, True)

    def test_reader_view_of_shared_bookmark_does_not_touch_owner_state(self):
        self.enable_auto_mark_read()
        other_user = self.setup_user()
        other_user.profile.enable_sharing = True
        other_user.profile.save()
        bookmark = self.setup_article_bookmark(user=other_user, shared=True)

        self.client.get(reverse("linkding:bookmarks.read", args=[bookmark.id]))

        self.assertUnread(bookmark, True)

    # ---- 内部快照 ----

    def test_snapshot_view_marks_unread_bookmark_as_read(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_bookmark(unread=True)
        asset = self.setup_snapshot(bookmark)

        self.client.get(reverse("linkding:assets.view", args=[asset.id]))

        self.assertUnread(bookmark, False)

    def test_snapshot_view_keeps_unread_when_disabled(self):
        bookmark = self.setup_bookmark(unread=True)
        asset = self.setup_snapshot(bookmark)

        self.client.get(reverse("linkding:assets.view", args=[asset.id]))

        self.assertUnread(bookmark, True)

    def test_viewing_older_snapshot_does_not_mark_read(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_bookmark(unread=True)
        older = self.setup_snapshot(bookmark, latest=False)
        self.setup_snapshot(bookmark)

        self.client.get(reverse("linkding:assets.view", args=[older.id]))

        self.assertUnread(bookmark, True)

    def test_snapshot_view_keeps_unread_on_prerender(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_bookmark(unread=True)
        asset = self.setup_snapshot(bookmark)

        self.client.get(
            reverse("linkding:assets.view", args=[asset.id]),
            headers={"Sec-Purpose": "prefetch;prerender"},
        )

        self.assertUnread(bookmark, True)

    def test_uploaded_asset_view_does_not_mark_read(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_bookmark(unread=True)
        asset = self.setup_snapshot(bookmark, asset_type=BookmarkAsset.TYPE_UPLOAD)

        self.client.get(reverse("linkding:assets.view", args=[asset.id]))

        self.assertUnread(bookmark, True)

    def test_snapshot_view_of_shared_bookmark_does_not_touch_owner_state(self):
        self.enable_auto_mark_read()
        other_user = self.setup_user()
        other_user.profile.enable_sharing = True
        other_user.profile.save()
        bookmark = self.setup_bookmark(user=other_user, shared=True, unread=True)
        asset = self.setup_snapshot(bookmark)

        self.client.get(reverse("linkding:assets.view", args=[asset.id]))

        self.assertUnread(bookmark, True)

    # ---- 详情弹窗 ----

    def test_details_modal_marks_only_latest_snapshot_link(self):
        self.enable_auto_mark_read()
        bookmark = self.setup_bookmark(unread=True)
        older = self.setup_snapshot(bookmark, latest=False)
        latest = self.setup_snapshot(bookmark)

        response = self.client.get(
            reverse("linkding:bookmarks.index") + f"?details={bookmark.id}"
        )
        html = response.content.decode()

        # 顶部「Latest snapshot」必须指向真正的最新快照，而不是集合里的第一条
        self.assertIn(
            f'<a class="weblink" href="{reverse("linkding:assets.view", args=[latest.id])}"',
            html,
        )
        # 文件列表里只有最新快照那条参与自动已读；旧快照点开只是翻历史
        auto_read_assets = re.findall(
            r'<a class="info-file-link" href="/assets/(\d+)"[^>]*?data-auto-read',
            html,
        )
        self.assertEqual(auto_read_assets, [str(latest.id)])
        self.assertNotIn(str(older.id), auto_read_assets)

    # ---- 默认值 ----

    def test_disabled_by_default(self):
        self.assertFalse(self.user.profile.auto_mark_read)
