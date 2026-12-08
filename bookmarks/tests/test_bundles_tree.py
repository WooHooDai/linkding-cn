from bs4 import BeautifulSoup
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from bookmarks.forms import BookmarkBundleForm
from bookmarks.models import BookmarkBundle, BookmarkSearch
from bookmarks.queries import query_bookmarks
from bookmarks.services import bundles as bundle_services
from bookmarks.tests.helpers import BookmarkFactoryMixin
from bookmarks.views.contexts import BundlesContext


class BundleTreeServiceTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()

    def test_resolve_path_creates_intermediate_groups(self):
        parent, created = bundle_services.resolve_path(self.user, "Life/Music")

        self.assertEqual(parent.name, "Music")
        self.assertEqual(len(created), 2)
        self.assertEqual(parent.parent.name, "Life")
        self.assertIsNone(parent.parent.parent)

    def test_resolve_path_reuses_existing_levels(self):
        life, _ = bundle_services.resolve_path(self.user, "Life")
        music, created = bundle_services.resolve_path(self.user, "Life/Music")

        self.assertEqual([bundle.name for bundle in created], ["Music"])
        self.assertEqual(music.parent_id, life.pk)

    def test_sibling_names_must_be_unique(self):
        life, _ = bundle_services.resolve_path(self.user, "Life")
        music, _ = bundle_services.resolve_path(self.user, "Life/Music")

        with self.assertRaises(IntegrityError), transaction.atomic():
            BookmarkBundle(owner=self.user, name="Music", parent=life, order=1).save()

        # 不同层级可以重名
        other_music, _ = bundle_services.resolve_path(self.user, "Music")
        self.assertEqual(music.name, other_music.name)

    def test_demote_to_group_moves_children_up(self):
        filtered = self.setup_bundle(name="Fun", order=0)
        filtered.search = "tag:fun"
        filtered.save()
        sing = self.setup_bundle(name="Sing", order=0, parent=filtered)

        group = bundle_services.demote_to_group(filtered)

        self.assertEqual(group.name, "文件夹-Fun")
        self.assertEqual(group.parent_id, None)
        filtered.refresh_from_db()
        sing.refresh_from_db()
        self.assertEqual(filtered.parent_id, group.pk)
        self.assertEqual(filtered.order, 0)
        self.assertEqual(sing.parent_id, group.pk)
        self.assertEqual(sing.order, 1)
        self.assertTrue(filtered.has_filter())

    def test_move_bundle_keeps_positions_contiguous(self):
        a = self.setup_bundle(name="A", order=0)
        b = self.setup_bundle(name="B", order=1)
        c = self.setup_bundle(name="C", order=2)

        bundle_services.move_bundle(c, None, 0)

        siblings = BookmarkBundle.objects.filter(
            owner=self.user, parent_id=None
        ).order_by("order")
        self.assertEqual([sibling.id for sibling in siblings], [c.id, a.id, b.id])
        self.assertEqual([sibling.order for sibling in siblings], [0, 1, 2])

    def test_delete_bundle_renumbers_siblings(self):
        a = self.setup_bundle(name="A", order=0)
        b = self.setup_bundle(name="B", order=1)
        c = self.setup_bundle(name="C", order=2)

        bundle_services.delete_bundle(b)

        siblings = BookmarkBundle.objects.filter(
            owner=self.user, parent_id=None
        ).order_by("order")
        self.assertEqual([sibling.id for sibling in siblings], [a.id, c.id])
        self.assertEqual([sibling.order for sibling in siblings], [0, 1])


class BundleTreeFormTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()

    def form_data(self, **overrides):
        data = {
            "name": "Music",
            "search": "",
            "any_tags": "",
            "all_tags": "",
            "excluded_tags": "",
            "show_count": "on",
        }
        data.update(overrides)
        return data

    def test_duplicate_name_at_top_level_is_rejected(self):
        self.setup_bundle(name="Music", parent=None)

        form = BookmarkBundleForm(self.form_data(), user=self.user)

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_duplicate_name_is_case_insensitive(self):
        self.setup_bundle(name="Music", parent=None)

        form = BookmarkBundleForm(self.form_data(name="music"), user=self.user)

        self.assertFalse(form.is_valid())

    def test_same_name_under_different_parent_is_allowed(self):
        life, _ = bundle_services.resolve_path(self.user, "Life")
        self.setup_bundle(name="Music", parent=None)

        form = BookmarkBundleForm(self.form_data(parent_path="Life"), user=self.user)

        self.assertTrue(form.is_valid(), form.errors)

    def test_parent_with_filter_is_rejected(self):
        filtered = self.setup_bundle(name="Fun", parent=None)
        filtered.search = "tag:fun"
        filtered.save()

        form = BookmarkBundleForm(self.form_data(parent_path="Fun"), user=self.user)

        self.assertFalse(form.is_valid())
        self.assertIn("parent_path", form.errors)

    def test_name_with_separator_is_rejected(self):
        form = BookmarkBundleForm(self.form_data(name="Life/Music"), user=self.user)

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)


class BundleTreeQueryTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()

    def search_for(self, bundle):
        return BookmarkSearch(bundle=bundle)

    def test_group_returns_union_of_child_filters(self):
        group, _ = bundle_services.resolve_path(self.user, "Life")
        music = self.setup_bundle(name="Music", parent=group)
        music.any_tags = "music"
        music.save()
        reading = self.setup_bundle(name="Reading", parent=group, order=1)
        reading.any_tags = "reading"
        reading.save()

        music_tag = self.setup_tag(name="music")
        reading_tag = self.setup_tag(name="reading")
        other_tag = self.setup_tag(name="other")

        music_bookmark = self.setup_bookmark(tags=[music_tag])
        reading_bookmark = self.setup_bookmark(tags=[reading_tag])
        self.setup_bookmark(tags=[other_tag])

        query_set = query_bookmarks(
            self.user, self.user.profile, self.search_for(group)
        )

        ids = set(query_set.values_list("id", flat=True))
        self.assertEqual(ids, {music_bookmark.id, reading_bookmark.id})

    def test_leaf_returns_own_bookmarks(self):
        music = self.setup_bundle(name="Music", parent=None)
        music.any_tags = "music"
        music.save()
        music_tag = self.setup_tag(name="music")
        bookmark = self.setup_bookmark(tags=[music_tag])
        self.setup_bookmark()

        query_set = query_bookmarks(
            self.user, self.user.profile, self.search_for(music)
        )

        self.assertEqual(set(query_set.values_list("id", flat=True)), {bookmark.id})

    def test_group_without_filtered_leaves_returns_nothing(self):
        group, _ = bundle_services.resolve_path(self.user, "Life")
        bundle_services.resolve_path(self.user, "Life/Empty")
        self.setup_bookmark()

        query_set = query_bookmarks(
            self.user, self.user.profile, self.search_for(group)
        )

        self.assertEqual(query_set.count(), 0)

    def test_user_params_override_leaf_params(self):
        group, _ = bundle_services.resolve_path(self.user, "Life")
        music = self.setup_bundle(name="Music", parent=group)
        music.any_tags = "music"
        music.search_params = {"unread": BookmarkSearch.FILTER_UNREAD_NO}
        music.save()

        music_tag = self.setup_tag(name="music")
        unread_bookmark = self.setup_bookmark(tags=[music_tag], unread=True)
        read_bookmark = self.setup_bookmark(tags=[music_tag], unread=False)

        # 用户显式指定 unread=yes，覆盖叶子上的 unread=no
        search = BookmarkSearch(bundle=group, unread=BookmarkSearch.FILTER_UNREAD_YES)
        query_set = query_bookmarks(self.user, self.user.profile, search)

        self.assertEqual(
            set(query_set.values_list("id", flat=True)), {unread_bookmark.id}
        )

        # 不指定时按叶子：只返回已读
        search = BookmarkSearch(bundle=group)
        query_set = query_bookmarks(self.user, self.user.profile, search)
        self.assertEqual(
            set(query_set.values_list("id", flat=True)), {read_bookmark.id}
        )


class SidebarBundleCountsViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)

    def test_sidebar_content_returns_filtered_bundle_counts(self):
        music = self.setup_bundle(name="Music", any_tags="music")
        videos = self.setup_bundle(name="Videos", any_tags="video", order=1)
        music_tag = self.setup_tag(name="music")
        video_tag = self.setup_tag(name="video")
        self.setup_bookmark(title="Alpha song", tags=[music_tag])
        self.setup_bookmark(title="Beta song", tags=[music_tag])
        self.setup_bookmark(title="Alpha clip", tags=[video_tag])

        response = self.client.get(
            reverse("linkding:sidebar.content"),
            {"ctx": "active", "modules": "bundles", "q": "song"},
        )

        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.content.decode(), "html.parser")
        self.assertEqual(
            soup.select_one(f"#bundle-total-{music.pk}").get_text(strip=True), "2"
        )
        # 别的过滤器只带自己的条件，不继承选中节点的标签
        self.assertEqual(
            soup.select_one(f"#bundle-total-{videos.pk}").get_text(strip=True), "0"
        )


class BundleTreeSidebarContextTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()

    def build_request(self, path="/bookmarks", params=None):
        from django.test import RequestFactory

        request = RequestFactory().get(path, params or {})
        request.user = self.user
        request.user_profile = self.user.profile
        return request

    def test_group_shows_no_count_and_leaf_shows_bookmarks(self):
        group, _ = bundle_services.resolve_path(self.user, "Life")
        music = self.setup_bundle(name="Music", parent=group)
        music.any_tags = "music"
        music.save()
        music_tag = self.setup_tag(name="music")
        self.setup_bookmark(tags=[music_tag])

        context = BundlesContext(self.build_request())

        # 分组是纯子并集，自己不筛选书签，因此不展示任何计数
        self.assertIsNone(context.bundles[0].bookmarks_total)
        self.assertFalse(hasattr(context.bundles[0], "items_total"))
        leaf = context.bundles[0].child_nodes[0]
        self.assertEqual(leaf.bookmarks_total, 1)

    def test_counts_follow_current_search_filters(self):
        music = self.setup_bundle(name="Music", any_tags="music")
        videos = self.setup_bundle(name="Videos", any_tags="video", order=1)
        music_tag = self.setup_tag(name="music")
        video_tag = self.setup_tag(name="video")
        self.setup_bookmark(title="Alpha song", tags=[music_tag])
        self.setup_bookmark(title="Beta song", tags=[music_tag])
        self.setup_bookmark(title="Alpha clip", tags=[video_tag])

        context = BundlesContext(self.build_request(params={"q": "Alpha"}))

        # 计数口径是「当前筛选条件下点进去会看到多少条」，不是全量总数
        self.assertEqual(context.bundles[0].bookmarks_total, 1)
        self.assertEqual(context.bundles[1].bookmarks_total, 1)

    def test_counts_use_each_bundle_conditions_without_the_selected_bundle(self):
        music = self.setup_bundle(name="Music", any_tags="music")
        videos = self.setup_bundle(name="Videos", any_tags="video", order=1)
        music_tag = self.setup_tag(name="music")
        video_tag = self.setup_tag(name="video")
        self.setup_bookmark(title="Alpha song", tags=[music_tag])
        self.setup_bookmark(title="Alpha clip", tags=[video_tag])

        # 选中 Music 时，Videos 的计数不应该继承 Music 的标签条件
        context = BundlesContext(
            self.build_request(params={"q": "Alpha", "bundle": music.pk})
        )

        self.assertEqual(context.bundles[0].bookmarks_total, 1)
        self.assertEqual(context.bundles[1].bookmarks_total, 1)

    def test_selected_deep_bundle_marks_ancestors_for_expansion(self):
        group, _ = bundle_services.resolve_path(self.user, "Life")
        child, _ = bundle_services.resolve_path(self.user, "Life/Music")

        context = BundlesContext(self.build_request(params={"bundle": child.pk}))

        self.assertEqual(context.bundles[0].depth, 0)
        self.assertTrue(context.bundles[0].is_foreopen)
        self.assertTrue(context.bundles[0].child_nodes[0].is_selected)
