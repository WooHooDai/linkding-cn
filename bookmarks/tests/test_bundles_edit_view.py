from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse

from bookmarks.models import BookmarkSearch
from bookmarks.tests.helpers import BookmarkFactoryMixin


class BundleEditViewTestCase(TestCase, BookmarkFactoryMixin):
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

    def test_should_edit_bundle(self):
        bundle = self.setup_bundle()

        updated_data = self.create_form_data()

        response = self.client.post(
            reverse("linkding:bundles.edit", args=[bundle.id]), updated_data
        )

        self.assertRedirects(response, reverse("linkding:bundles.index"))

        bundle.refresh_from_db()
        self.assertEqual(bundle.name, updated_data["name"])
        self.assertEqual(bundle.search, updated_data["search"])
        self.assertEqual(bundle.any_tags, updated_data["any_tags"])
        self.assertEqual(bundle.all_tags, updated_data["all_tags"])
        self.assertEqual(bundle.excluded_tags, updated_data["excluded_tags"])

    def test_should_render_edit_form_with_prefilled_fields(self):
        bundle = self.setup_bundle(
            name="Test Bundle",
            search="test search terms",
            any_tags="tag1 tag2 tag3",
            all_tags="required-tag all-tag",
            excluded_tags="excluded-tag banned-tag",
        )

        response = self.client.get(reverse("linkding:bundles.edit", args=[bundle.id]))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertInHTML(
            f'<input type="text" name="name" value="{bundle.name}" '
            'autocomplete="off" placeholder=" " class="form-input" '
            'maxlength="256" required id="id_name" aria-invalid="false">',
            html,
        )

        # 搜索条件复用列表页的搜索框，值是组件属性而不是裸 input
        search_field = BeautifulSoup(html, "html.parser").select_one(
            'ld-search-autocomplete[input-name="search"]'
        )
        self.assertIsNotNone(search_field)
        self.assertEqual(search_field.get("input-value"), bundle.search)
        self.assertEqual(search_field.get("suggest-scope"), "form")
        self.assertTrue(search_field.has_attr("chips-enabled"))
        # 组件自己持有唯一的 search 提交项，模板不能再渲染一个同名可见 input
        search_inputs = BeautifulSoup(html, "html.parser").select(
            'input[name="search"]'
        )
        self.assertEqual(search_inputs, [])  # 隐藏 input 由组件运行时创建

        self.assertInHTML(
            f"""
            <ld-tag-autocomplete input-id="id_any_tags" input-name="any_tags" input-value="{bundle.any_tags}">
            </ld-tag-autocomplete>
            """,
            html,
        )

        self.assertInHTML(
            f"""
            <ld-tag-autocomplete input-id="id_all_tags" input-name="all_tags" input-value="{bundle.all_tags}">
            </ld-tag-autocomplete>
            """,
            html,
        )

        self.assertInHTML(
            f"""
            <ld-tag-autocomplete input-id="id_excluded_tags" input-name="excluded_tags" input-value="{bundle.excluded_tags}">
            </ld-tag-autocomplete>
            """,
            html,
        )

    def test_should_return_422_with_invalid_form(self):
        bundle = self.setup_bundle(
            name="Test Bundle",
            search="test search",
            any_tags="tag1 tag2",
            all_tags="required-tag",
            excluded_tags="excluded-tag",
        )

        invalid_data = self.create_form_data({"name": ""})

        response = self.client.post(
            reverse("linkding:bundles.edit", args=[bundle.id]), invalid_data
        )

        self.assertEqual(response.status_code, 422)

    def test_should_not_allow_editing_other_users_bundles(self):
        other_user = self.setup_user(name="otheruser")
        other_users_bundle = self.setup_bundle(user=other_user)

        response = self.client.get(
            reverse("linkding:bundles.edit", args=[other_users_bundle.id])
        )
        self.assertEqual(response.status_code, 404)

        updated_data = self.create_form_data()
        response = self.client.post(
            reverse("linkding:bundles.edit", args=[other_users_bundle.id]), updated_data
        )
        self.assertEqual(response.status_code, 404)

    def test_should_show_correct_preview(self):
        bundle_tag = self.setup_tag()
        bookmark1 = self.setup_bookmark(tags=[bundle_tag])
        bookmark2 = self.setup_bookmark()
        bookmark3 = self.setup_bookmark()
        bundle = self.setup_bundle(name="Test Bundle", all_tags=bundle_tag.name)

        response = self.client.get(reverse("linkding:bundles.edit", args=[bundle.id]))
        self.assertContains(response, "Containing 1 matching bookmark")
        self.assertContains(response, bookmark1.title)
        self.assertNotContains(response, bookmark2.title)
        self.assertNotContains(response, bookmark3.title)

    def test_should_show_correct_preview_after_posting_invalid_data(self):
        initial_tag = self.setup_tag(name="initial-tag")
        updated_tag = self.setup_tag(name="updated-tag")
        bookmark1 = self.setup_bookmark(tags=[initial_tag])
        bookmark2 = self.setup_bookmark(tags=[updated_tag])
        bookmark3 = self.setup_bookmark()
        bundle = self.setup_bundle(name="Test Bundle", all_tags=initial_tag.name)

        form_data = {
            "name": "",
            "search": "",
            "any_tags": "",
            "all_tags": updated_tag.name,
            "excluded_tags": "",
            "filters_enabled": "on",
        }
        response = self.client.post(
            reverse("linkding:bundles.edit", args=[bundle.id]), form_data
        )
        self.assertIn("Containing 1 matching bookmark", response.content.decode())
        self.assertNotIn(bookmark1.title, response.content.decode())
        self.assertIn(bookmark2.title, response.content.decode())
        self.assertNotIn(bookmark3.title, response.content.decode())

    def test_should_render_edit_form_with_folded_asset_filter_params(self):
        bundle = self.setup_bundle(name="Asset Bundle", search="python")
        bundle.search_params = {
            "snapshot": BookmarkSearch.FILTER_ASSET_NO,
            "preview_image": BookmarkSearch.FILTER_ASSET_YES,
            "favicon": BookmarkSearch.FILTER_ASSET_NO,
        }
        bundle.save()

        response = self.client.get(reverse("linkding:bundles.edit", args=[bundle.id]))
        html = response.content.decode()

        # 控件已经移除，存量参数在编辑页折成存在性语法，条件仍然可见可改
        search_field = BeautifulSoup(html, "html.parser").select_one(
            'ld-search-autocomplete[input-name="search"]'
        )
        self.assertIsNotNone(search_field)
        self.assertEqual(
            search_field.get("input-value"), "python -snapshot +preview_image -favicon"
        )
        self.assertNotIn('name="snapshot"', html)

    def test_should_render_saved_health_status_in_edit_form(self):
        bundle = self.setup_bundle(name="Health Bundle")
        bundle.search_params = {"health_status": ["ok", "dead"]}
        bundle.save()

        response = self.client.get(reverse("linkding:bundles.edit", args=[bundle.id]))
        soup = BeautifulSoup(response.content.decode(), "html.parser")
        checked = [
            checkbox["value"]
            for checkbox in soup.select('input[name="health_status"]')
            if checkbox.has_attr("checked")
        ]

        self.assertEqual(checked, ["ok", "dead"])
