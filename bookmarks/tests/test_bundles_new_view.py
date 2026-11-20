from urllib.parse import urlencode

from django.test import TestCase
from django.urls import reverse

from bookmarks.models import BookmarkBundle, BookmarkSearch
from bookmarks.tests.helpers import BookmarkFactoryMixin, HtmlTestMixin


class BundleNewViewTestCase(TestCase, BookmarkFactoryMixin, HtmlTestMixin):
    def setUp(self) -> None:
        user = self.get_or_create_test_user()
        self.client.force_login(user)

    def create_form_data(self, overrides=None):
        if overrides is None:
            overrides = {}
        form_data = {
            "name": "Test Bundle",
            "search": "test search",
            "any_tags": "tag1 tag2",
            "all_tags": "required-tag",
            "excluded_tags": "excluded-tag",
        }
        return {**form_data, **overrides}

    def test_parent_picker_lists_existing_levels(self):
        parent = self.setup_bundle(name="生活")
        self.setup_bundle(name="唱歌", parent=parent)
        filtered = self.setup_bundle(name="已筛选", search="music")

        response = self.client.get(reverse("linkding:bundles.new"))
        soup = self.make_soup(response.content.decode())

        menu = soup.select_one(".bundle-parent-menu")
        values = [
            item.get("data-parent-path") for item in menu.select("[data-parent-path]")
        ]
        self.assertIn("生活", values)
        self.assertIn("生活/唱歌", values)
        # 已有筛选条件的过滤器不能当父级，不出现在下拉里
        self.assertNotIn("已筛选", values)
        self.assertNotIn(filtered.name, values)
        # 顶层（清空）始终可选
        self.assertIn("", values)

    def test_should_store_icon_name_instead_of_char_icon(self):
        form_data = self.create_form_data({"icon": "🎵", "icon_name": "tabler:music"})

        self.client.post(reverse("linkding:bundles.new"), form_data)

        bundle = BookmarkBundle.objects.first()
        self.assertEqual(bundle.icon_name, "tabler:music")
        self.assertEqual(bundle.icon, "")

    def test_should_store_char_icon_when_no_icon_name(self):
        form_data = self.create_form_data({"icon": "🎵", "icon_name": ""})

        self.client.post(reverse("linkding:bundles.new"), form_data)

        bundle = BookmarkBundle.objects.first()
        self.assertEqual(bundle.icon, "🎵")
        self.assertEqual(bundle.icon_name, "")

    def test_should_create_new_bundle(self):
        form_data = self.create_form_data()

        response = self.client.post(reverse("linkding:bundles.new"), form_data)

        self.assertEqual(BookmarkBundle.objects.count(), 1)

        bundle = BookmarkBundle.objects.first()
        self.assertEqual(bundle.owner, self.user)
        self.assertEqual(bundle.name, form_data["name"])
        self.assertEqual(bundle.search, form_data["search"])
        self.assertEqual(bundle.any_tags, form_data["any_tags"])
        self.assertEqual(bundle.all_tags, form_data["all_tags"])
        self.assertEqual(bundle.excluded_tags, form_data["excluded_tags"])

        self.assertRedirects(response, reverse("linkding:bundles.index"))

    def test_should_increment_order_for_subsequent_bundles(self):
        # Create first bundle
        form_data_1 = self.create_form_data({"name": "Bundle 1"})
        self.client.post(reverse("linkding:bundles.new"), form_data_1)
        bundle1 = BookmarkBundle.objects.get(name="Bundle 1")
        self.assertEqual(bundle1.order, 0)

        # Create second bundle
        form_data_2 = self.create_form_data({"name": "Bundle 2"})
        self.client.post(reverse("linkding:bundles.new"), form_data_2)
        bundle2 = BookmarkBundle.objects.get(name="Bundle 2")
        self.assertEqual(bundle2.order, 1)

        # Create another bundle with a higher order
        self.setup_bundle(order=5)

        # Create third bundle
        form_data_3 = self.create_form_data({"name": "Bundle 3"})
        self.client.post(reverse("linkding:bundles.new"), form_data_3)
        bundle3 = BookmarkBundle.objects.get(name="Bundle 3")
        self.assertEqual(bundle3.order, 6)

    def test_incrementing_order_ignores_other_user_bookmark(self):
        other_user = self.setup_user()
        self.setup_bundle(user=other_user, order=10)

        form_data = self.create_form_data({"name": "Bundle 1"})
        self.client.post(reverse("linkding:bundles.new"), form_data)
        bundle1 = BookmarkBundle.objects.get(name="Bundle 1")
        self.assertEqual(bundle1.order, 0)

    def test_should_return_422_with_invalid_form(self):
        form_data = self.create_form_data({"name": ""})
        response = self.client.post(reverse("linkding:bundles.new"), form_data)
        self.assertEqual(response.status_code, 422)

    def test_should_show_field_error_instead_of_crashing_on_filtered_parent(self):
        parent = self.setup_bundle(name="Parent")
        leaf = self.setup_bundle(name="Leaf", parent=parent)
        leaf.search = "foo"
        leaf.save()

        form_data = self.create_form_data(
            {"name": "Child", "parent_path": f"{parent.name}/{leaf.name}"}
        )
        response = self.client.post(reverse("linkding:bundles.new"), form_data)

        self.assertEqual(response.status_code, 422)
        html = response.content.decode()
        self.assertIn("filter conditions and cannot hold child", html)
        self.assertNotIn("could not be", html)

    def test_should_prefill_form_from_search_query_parameters(self):
        query = "machine learning #python #ai"
        url = reverse("linkding:bundles.new") + "?" + urlencode({"q": query})
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('input[name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertEqual(search_field.get("value"), "machine learning")
        self.assertEqual(all_tags_field.get("input-value"), "python ai")

    def test_should_keep_untagged_in_search_and_map_unread_to_filter(self):
        query = "python tutorial !untagged !unread"
        url = reverse("linkding:bundles.new") + "?" + urlencode({"q": query})
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('input[name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')
        unread_field = soup.select_one('input[name="unread"][value="yes"]')

        # 过滤器搜索与新引擎同语法，!untagged 这类条件不再被丢掉
        self.assertEqual(search_field.get("value"), "python tutorial !untagged")
        self.assertEqual(all_tags_field.get("input-value"), "")
        self.assertTrue(unread_field.has_attr("checked"))

    def test_should_not_prefill_when_no_query_parameter(self):
        response = self.client.get(reverse("linkding:bundles.new"))

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('input[name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertIsNone(search_field.get("value"))
        self.assertEqual(all_tags_field.get("input-value"), "")

    def test_should_not_prefill_when_editing_existing_bundle(self):
        bundle = self.setup_bundle(
            name="Existing Bundle", search="Tutorial", all_tags="java spring"
        )

        query = "machine learning #python #ai"
        url = (
            reverse("linkding:bundles.edit", args=[bundle.id])
            + "?"
            + urlencode({"q": query})
        )
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('input[name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertEqual(search_field.get("value"), "Tutorial")
        self.assertEqual(all_tags_field.get("input-value"), "java spring")

    def test_should_show_correct_preview_with_prefilled_values(self):
        bundle_tag = self.setup_tag()
        bookmark1 = self.setup_bookmark(tags=[bundle_tag])
        bookmark2 = self.setup_bookmark()
        bookmark3 = self.setup_bookmark()

        query = "#" + bundle_tag.name
        url = reverse("linkding:bundles.new") + "?" + urlencode({"q": query})
        response = self.client.get(url)

        self.assertContains(response, "Containing 1 matching bookmark")
        self.assertContains(response, bookmark1.title)
        self.assertNotContains(response, bookmark2.title)
        self.assertNotContains(response, bookmark3.title)

    def test_should_default_bundle_asset_filters_to_off_in_expected_order(self):
        response = self.client.get(reverse("linkding:bundles.new"))
        soup = self.make_soup(response.content.decode())

        # 标签文案随 i18n 变化，改用 label id 检查渲染顺序
        html = response.content.decode()
        self.assertLess(
            html.index("id_html_snapshot-label"),
            html.index("id_preview_image-label"),
        )
        self.assertLess(
            html.index("id_preview_image-label"),
            html.index("id_favicon-label"),
        )

        self.assertTrue(
            soup.select_one('input[name="html_snapshot"][value="off"]').has_attr(
                "checked"
            )
        )
        self.assertTrue(
            soup.select_one('input[name="preview_image"][value="off"]').has_attr(
                "checked"
            )
        )
        self.assertTrue(
            soup.select_one('input[name="favicon"][value="off"]').has_attr("checked")
        )

    def test_should_persist_asset_filters_in_search_params(self):
        form_data = self.create_form_data(
            {
                "html_snapshot": BookmarkSearch.FILTER_ASSET_NO,
                "preview_image": BookmarkSearch.FILTER_ASSET_YES,
                "favicon": BookmarkSearch.FILTER_ASSET_NO,
            }
        )

        response = self.client.post(reverse("linkding:bundles.new"), form_data)

        self.assertRedirects(response, reverse("linkding:bundles.index"))

        bundle = BookmarkBundle.objects.get(name=form_data["name"])
        self.assertEqual(
            bundle.search_params["html_snapshot"], BookmarkSearch.FILTER_ASSET_NO
        )
        self.assertEqual(
            bundle.search_params["preview_image"], BookmarkSearch.FILTER_ASSET_YES
        )
        self.assertEqual(
            bundle.search_params["favicon"], BookmarkSearch.FILTER_ASSET_NO
        )
