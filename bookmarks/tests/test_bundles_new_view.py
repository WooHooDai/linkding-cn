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
        search_field = soup.select_one('ld-search-autocomplete[input-name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertEqual(search_field.get("input-value"), "machine learning")
        self.assertEqual(all_tags_field.get("input-value"), "python ai")

    def test_should_keep_untagged_in_search_and_map_unread_to_filter(self):
        query = "python tutorial !untagged !unread"
        url = reverse("linkding:bundles.new") + "?" + urlencode({"q": query})
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('ld-search-autocomplete[input-name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')
        unread_field = soup.select_one('input[name="unread"][value="yes"]')

        # 过滤器搜索与新引擎同语法，!untagged 这类条件不再被丢掉
        self.assertEqual(search_field.get("input-value"), "python tutorial !untagged")
        self.assertEqual(all_tags_field.get("input-value"), "")
        self.assertTrue(unread_field.has_attr("checked"))

    def test_should_not_prefill_when_no_query_parameter(self):
        response = self.client.get(reverse("linkding:bundles.new"))

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('ld-search-autocomplete[input-name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertEqual(search_field.get("input-value"), "")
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
        search_field = soup.select_one('ld-search-autocomplete[input-name="search"]')
        all_tags_field = soup.select_one('ld-tag-autocomplete[input-name="all_tags"]')

        self.assertEqual(search_field.get("input-value"), "Tutorial")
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

    def test_should_not_render_presence_controls_anymore(self):
        response = self.client.get(reverse("linkding:bundles.new"))
        soup = self.make_soup(response.content.decode())

        # 这些「有/无」条件改由搜索语法表达（`+tag` / `-hl` / `+snapshot` …）
        for name in [
            "tagged",
            "highlight",
            "annotation",
            "snapshot",
            "preview_image",
            "favicon",
        ]:
            self.assertIsNone(
                soup.select_one(f'input[name="{name}"]'),
                f"{name} 控件应当已经从过滤器表单移除",
            )
        # 共享与未读没有对应的存在性写法，控件保留
        self.assertIsNotNone(soup.select_one('input[name="shared"]'))
        self.assertIsNotNone(soup.select_one('input[name="unread"]'))

    def test_should_fold_presence_params_into_search_query(self):
        form_data = self.create_form_data(
            {
                "search": "python",
                "tagged": BookmarkSearch.FILTER_TAGGED_TAGGED,
                "highlight": "no",
                "snapshot": "no",
            }
        )

        response = self.client.post(reverse("linkding:bundles.new"), form_data)

        self.assertRedirects(response, reverse("linkding:bundles.index"))

        bundle = BookmarkBundle.objects.get(name=form_data["name"])
        # 表单已经不认这些键，保存时不会写回 search_params
        self.assertNotIn("tagged", bundle.search_params)
        self.assertNotIn("highlight", bundle.search_params)
        self.assertNotIn("snapshot", bundle.search_params)
        # 条件本身没有丢：折成存在性语法进了搜索串
        self.assertEqual(bundle.search, "python +tag -hl -snapshot")

    def test_should_fold_presence_params_from_create_bundle_link(self):
        url = reverse("linkding:bundles.new") + "?" + urlencode(
            {"q": "python", "tagged": "yes", "highlight": "no", "unread": "yes"}
        )
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        search_field = soup.select_one('ld-search-autocomplete[input-name="search"]')
        unread_field = soup.select_one('input[name="unread"][value="yes"]')

        self.assertEqual(search_field.get("input-value"), "python +tag -hl")
        # shared / unread 还有控件，继续走控件而不是语法
        self.assertTrue(unread_field.has_attr("checked"))

    def test_should_prefill_health_status_from_create_bundle_link(self):
        url = reverse("linkding:bundles.new") + "?" + urlencode(
            {"q": "python", "health_status": "ok,dead"}
        )
        response = self.client.get(url)

        soup = self.make_soup(response.content.decode())
        health_values = [
            checkbox["value"]
            for checkbox in soup.select('input[name="health_status"]')
            if checkbox.has_attr("checked")
        ]
        self.assertEqual(health_values, ["ok", "dead"])
        # 带条件进来时筛选开关必须直接打开，否则预填的条件不会生效
        self.assertTrue(
            soup.select_one('input[name="filters_enabled"]').has_attr("checked")
        )

    def test_should_save_and_count_health_status_filter(self):
        form_data = self.create_form_data(
            {
                "filters_enabled": "on",
                "health_status": ["ok", "dead"],
            }
        )

        response = self.client.post(reverse("linkding:bundles.new"), form_data)

        self.assertRedirects(response, reverse("linkding:bundles.index"))
        bundle = BookmarkBundle.objects.get(name=form_data["name"])
        self.assertEqual(bundle.search_params["health_status"], ["ok", "dead"])
        self.assertTrue(bundle.has_filter())
