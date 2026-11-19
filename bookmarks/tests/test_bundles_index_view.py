from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse

from bookmarks.models import BookmarkBundle
from bookmarks.tests.helpers import BookmarkFactoryMixin


class BundleIndexViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        user = self.get_or_create_test_user()
        self.client.force_login(user)

    def soup(self, response) -> BeautifulSoup:
        return BeautifulSoup(response.content.decode(), "html.parser")

    def test_render_bundle_list(self):
        bundles = [
            self.setup_bundle(name="Bundle 1", order=0),
            self.setup_bundle(name="Bundle 2", order=1),
            self.setup_bundle(name="Bundle 3", order=2),
        ]

        response = self.client.get(reverse("linkding:bundles.index"))

        self.assertEqual(response.status_code, 200)
        soup = self.soup(response)
        items = soup.select(".bundle-tree-item")
        self.assertEqual(len(items), 3)
        for bundle, item in zip(bundles, items, strict=True):
            self.assertEqual(item["data-bundle-id"], str(bundle.id))
            self.assertEqual(
                item.select_one(".bundle-tree-name").get_text(strip=True), bundle.name
            )

    def test_render_nested_tree(self):
        parent = self.setup_bundle(name="Life", order=0)
        child = self.setup_bundle(name="Music", order=0, parent=parent)
        grandchild = self.setup_bundle(name="Piano", order=0, parent=child)

        response = self.client.get(reverse("linkding:bundles.index"))

        soup = self.soup(response)
        parent_item = soup.select_one(
            f'.bundle-tree-item[data-bundle-id="{parent.id}"]'
        )
        self.assertEqual(parent_item["data-depth"], "0")

        children_list = parent_item.select_one(".bundle-tree-children")
        self.assertIsNotNone(children_list)
        child_item = children_list.select_one(
            f'.bundle-tree-item[data-bundle-id="{child.id}"]'
        )
        self.assertIsNotNone(child_item)
        self.assertEqual(child_item["data-depth"], "1")

        grandchildren_list = child_item.select_one(".bundle-tree-children")
        self.assertIsNotNone(
            grandchildren_list.select_one(
                f'.bundle-tree-item[data-bundle-id="{grandchild.id}"]'
            )
        )

    def test_group_renders_no_count_and_owns_children_container(self):
        parent = self.setup_bundle(name="Life", order=0)
        self.setup_bundle(name="Music", order=0, parent=parent)
        self.setup_bundle(name="Reading", order=1, parent=parent)

        response = self.client.get(reverse("linkding:bundles.index"))

        soup = self.soup(response)
        parent_item = soup.select_one(
            f'.bundle-tree-item[data-bundle-id="{parent.id}"]'
        )
        # 父层级不再显示 N 个子项
        self.assertIsNone(parent_item.select_one(".bundle-tree-meta"))
        # 但父层级自带子树容器，可以接收拖拽
        self.assertEqual(
            parent_item.select_one(".bundle-tree-children")["data-parent-id"],
            str(parent.id),
        )

    def test_delete_button_disabled_for_bundles_with_children(self):
        parent = self.setup_bundle(name="Life", order=0)
        self.setup_bundle(name="Music", order=0, parent=parent)
        leaf = self.setup_bundle(name="Jazz", order=0, icon="🎷")

        response = self.client.get(reverse("linkding:bundles.index"))
        soup = self.soup(response)

        # 必须用子选择器：父节点的行里嵌套着子节点的行，后代选择器会误命中子节点按钮
        parent_row = soup.select_one(
            f'.bundle-tree-item[data-bundle-id="{parent.id}"] > .bundle-tree-row'
        )
        # 按钮仍在（位置不塌），但禁用且不带 remove_bundle 语义，hover 由外层 title 解释
        parent_delete = parent_row.select_one(".bundle-disabled-action button")
        self.assertIsNotNone(parent_delete)
        self.assertTrue(parent_delete.has_attr("disabled"))
        self.assertIsNone(parent_row.select_one('button[name="remove_bundle"]'))
        self.assertIsNotNone(
            parent_row.select_one(".bundle-disabled-action")["title"]
        )

        leaf_form = soup.select_one(
            f'.bundle-tree-item[data-bundle-id="{leaf.id}"] '
            '> .bundle-tree-row button[name="remove_bundle"]'
        )
        self.assertIsNotNone(leaf_form)

    def test_remove_action_refuses_bundles_with_children(self):
        parent = self.setup_bundle(name="Life", order=0)
        self.setup_bundle(name="Music", order=0, parent=parent)

        self.client.post(
            reverse("linkding:bundles.action"), {"remove_bundle": parent.id}
        )

        self.assertTrue(BookmarkBundle.objects.filter(pk=parent.pk).exists())

    def test_renders_custom_icon(self):
        self.setup_bundle(name="Music", icon="🎷")
        without_icon = self.setup_bundle(name="Reading", order=1)

        response = self.client.get(reverse("linkding:bundles.index"))
        soup = self.soup(response)

        icons = soup.select(".bundle-icon-glyph")
        self.assertIn("🎷", [icon.get_text(strip=True) for icon in icons])
        # 没有图标的节点用占位图标补位，保证名称列对齐
        iconless = soup.select_one(
            f'.bundle-tree-item[data-bundle-id="{without_icon.id}"]'
        )
        slot = iconless.select_one(".bundle-icon-slot")
        self.assertIsNotNone(slot)
        self.assertIn("is-placeholder", slot["class"])

    def test_leaf_has_no_children_container(self):
        parent = self.setup_bundle(name="Life", order=0)
        leaf = self.setup_bundle(name="Music", order=0, parent=parent, any_tags="music")

        response = self.client.get(reverse("linkding:bundles.index"))

        soup = self.soup(response)
        leaf_item = soup.select_one(f'.bundle-tree-item[data-bundle-id="{leaf.id}"]')
        # 带筛选条件的叶子不能成为父级，因此不渲染子树容器
        self.assertIsNone(leaf_item.select_one(".bundle-tree-children"))

    def test_renders_user_owned_bundles_only(self):
        user_bundle = self.setup_bundle(name="User Bundle")

        other_user = self.setup_user(name="otheruser")
        other_user_bundle = self.setup_bundle(name="Other User Bundle", user=other_user)

        response = self.client.get(reverse("linkding:bundles.index"))

        html = response.content.decode()
        self.assertIn(user_bundle.name, html)
        self.assertNotIn(other_user_bundle.name, html)

    def test_empty_state(self):
        response = self.client.get(reverse("linkding:bundles.index"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("You do not have any filters yet", html)

    def test_remove_bundle(self):
        bundle1 = self.setup_bundle(name="Bundle 1", order=0)
        bundle2 = self.setup_bundle(name="Bundle 2", order=1)
        bundle3 = self.setup_bundle(name="Bundle 3", order=2)

        response = self.client.post(
            reverse("linkding:bundles.action"),
            {"remove_bundle": str(bundle2.id)},
        )

        self.assertRedirects(response, reverse("linkding:bundles.index"))
        self.assertBundleOrder([bundle1, bundle3])

    def test_remove_bundle_with_children_is_refused(self):
        parent = self.setup_bundle(name="Life", order=0)
        child = self.setup_bundle(name="Music", order=0, parent=parent)
        sibling = self.setup_bundle(name="Work", order=1)

        self.client.post(
            reverse("linkding:bundles.action"),
            {"remove_bundle": str(parent.id)},
        )

        # 有子项的过滤器不允许直接删除，避免误删整棵子树
        self.assertTrue(BookmarkBundle.objects.filter(id=parent.id).exists())
        self.assertTrue(BookmarkBundle.objects.filter(id=child.id).exists())
        self.assertBundleOrder([parent, sibling])

    def test_remove_other_user_bundle(self):
        other_user = self.setup_user(name="otheruser")
        other_user_bundle = self.setup_bundle(name="Other User Bundle", user=other_user)

        response = self.client.post(
            reverse("linkding:bundles.action"),
            {"remove_bundle": str(other_user_bundle.id)},
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(BookmarkBundle.objects.filter(id=other_user_bundle.id).exists())

    def assertBundleOrder(self, expected_bundles, user=None, parent=None):
        if user is None:
            user = self.user
        actual_bundles = BookmarkBundle.objects.filter(
            owner=user, parent=parent
        ).order_by("order")
        self.assertEqual(len(actual_bundles), len(expected_bundles))
        for i, bundle in enumerate(expected_bundles):
            self.assertEqual(actual_bundles[i].id, bundle.id)
            self.assertEqual(actual_bundles[i].order, i)

    def move_bundle(self, bundle: BookmarkBundle, position: int, parent=None):
        return self.client.post(
            reverse("linkding:bundles.action"),
            {
                "move_bundle": str(bundle.id),
                "position": position,
                "parent_id": str(parent.id) if parent else "",
            },
        )

    def test_move_bundle(self):
        bundle1 = self.setup_bundle(name="Bundle 1", order=0)
        bundle2 = self.setup_bundle(name="Bundle 2", order=1)
        bundle3 = self.setup_bundle(name="Bundle 3", order=2)

        self.move_bundle(bundle1, 1)
        self.assertBundleOrder([bundle2, bundle1, bundle3])

        self.move_bundle(bundle1, 0)
        self.assertBundleOrder([bundle1, bundle2, bundle3])

        self.move_bundle(bundle1, 2)
        self.assertBundleOrder([bundle2, bundle3, bundle1])

        self.move_bundle(bundle1, 2)
        self.assertBundleOrder([bundle2, bundle3, bundle1])

    def test_move_bundle_into_group(self):
        group = self.setup_bundle(name="Life", order=0)
        bundle = self.setup_bundle(name="Music", order=1)
        other = self.setup_bundle(name="Reading", order=0, parent=group)

        self.move_bundle(bundle, 0, parent=group)

        self.assertBundleOrder([group], parent=None)
        self.assertBundleOrder([bundle, other], parent=group)

    def test_move_bundle_rejects_filtered_parent(self):
        filtered = self.setup_bundle(name="Life", order=0, search="tag:life")
        bundle = self.setup_bundle(name="Music", order=1)

        response = self.move_bundle(bundle, 0, parent=filtered)

        self.assertEqual(response.status_code, 302)
        bundle.refresh_from_db()
        self.assertIsNone(bundle.parent_id)

    def test_move_bundle_rejects_own_subtree(self):
        parent = self.setup_bundle(name="Life", order=0)
        child = self.setup_bundle(name="Music", order=0, parent=parent)

        self.move_bundle(parent, 0, parent=child)

        parent.refresh_from_db()
        self.assertIsNone(parent.parent_id)

    def test_move_bundle_response(self):
        bundle1 = self.setup_bundle(name="Bundle 1", order=0)
        self.setup_bundle(name="Bundle 2", order=1)

        response = self.move_bundle(bundle1, 1)

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("linkding:bundles.index"))

    def test_can_only_move_user_owned_bundles(self):
        other_user = self.setup_user()
        other_user_bundle1 = self.setup_bundle(user=other_user)
        self.setup_bundle(user=other_user)

        response = self.move_bundle(other_user_bundle1, 1)
        self.assertEqual(response.status_code, 404)

    def test_move_bundle_only_affects_own_bundles(self):
        user_bundle1 = self.setup_bundle(name="User Bundle 1", order=0)
        user_bundle2 = self.setup_bundle(name="User Bundle 2", order=1)

        other_user = self.setup_user(name="otheruser")
        other_user_bundle = self.setup_bundle(
            name="Other User Bundle", user=other_user, order=0
        )

        self.move_bundle(user_bundle1, 1)
        self.assertBundleOrder([user_bundle2, user_bundle1], user=self.user)
        self.assertBundleOrder([other_user_bundle], user=other_user)

    def test_remove_non_existing_bundle(self):
        non_existent_id = 99999

        response = self.client.post(
            reverse("linkding:bundles.action"),
            {"remove_bundle": str(non_existent_id)},
        )

        self.assertEqual(response.status_code, 404)

    def test_post_without_action(self):
        bundle = self.setup_bundle(name="Test Bundle")

        response = self.client.post(reverse("linkding:bundles.action"), {})

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("linkding:bundles.index"))

        self.assertTrue(BookmarkBundle.objects.filter(id=bundle.id).exists())

    def test_demote_bundle_action(self):
        filtered = self.setup_bundle(name="Fun", order=0, search="tag:fun")
        self.setup_bundle(name="Sing", order=0, parent=None)

        response = self.client.post(
            reverse("linkding:bundles.action"),
            {"demote_bundle": str(filtered.id)},
        )

        self.assertRedirects(response, reverse("linkding:bundles.index"))
        filtered.refresh_from_db()
        self.assertIsNotNone(filtered.parent_id)
        self.assertEqual(filtered.parent.name, "文件夹-Fun")
        self.assertEqual(filtered.order, 0)
