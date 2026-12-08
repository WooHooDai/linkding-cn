import json

from bs4 import BeautifulSoup
from django.template import RequestContext, Template
from django.test import RequestFactory, TestCase

from bookmarks.models import BookmarkSearch
from bookmarks.tests.helpers import BookmarkFactoryMixin, HtmlTestMixin


class BookmarkSearchTagTest(TestCase, BookmarkFactoryMixin, HtmlTestMixin):
    def render_template(self, url: str, mode: str = "", bundles=None):
        rf = RequestFactory()
        request = rf.get(url)
        request.user = self.get_or_create_test_user()
        request.user_profile = self.get_or_create_test_user().profile
        search = BookmarkSearch.from_request(request, request.GET)
        context = RequestContext(
            request,
            {
                "request": request,
                "search": search,
                "mode": mode,
                "bundles": bundles,
            },
        )
        template_to_render = Template(
            "{% load bookmarks %} {% bookmark_search search mode %}"
        )
        return template_to_render.render(context)

    def assertHiddenInput(self, form: BeautifulSoup, name: str, value: str = None):
        element = form.select_one(f'input[name="{name}"][type="hidden"]')
        self.assertIsNotNone(element)

        if value is not None:
            self.assertEqual(element["value"], value)

    def assertNoHiddenInput(self, form: BeautifulSoup, name: str):
        element = form.select_one(f'input[name="{name}"][type="hidden"]')
        self.assertIsNone(element)

    def assertSearchInput(self, form: BeautifulSoup, name: str, value: str = None):
        element = form.select_one(f'ld-search-autocomplete[input-name="{name}"]')
        self.assertIsNotNone(element)

        if value is not None:
            self.assertEqual(element["input-value"], value)

    def assertSelect(self, form: BeautifulSoup, name: str, value: str = None):
        select = form.select_one(f'select[name="{name}"]')
        self.assertIsNotNone(select)

        if value is not None:
            options = select.select("option")
            for option in options:
                if option["value"] == value:
                    self.assertTrue(option.has_attr("selected"))
                else:
                    self.assertFalse(option.has_attr("selected"))

    def assertRadioGroup(self, form: BeautifulSoup, name: str, value: str = None):
        radios = form.select(f'input[name="{name}"][type="radio"]')
        self.assertTrue(len(radios) > 0)

        if value is not None:
            for radio in radios:
                if radio["value"] == value:
                    self.assertTrue(radio.has_attr("checked"))
                else:
                    self.assertFalse(radio.has_attr("checked"))

    def assertNoRadioGroup(self, form: BeautifulSoup, name: str):
        radios = form.select(f'input[name="{name}"][type="radio"]')
        self.assertTrue(len(radios) == 0)

    def assertUnmodifiedLabel(self, html: str, text: str):
        soup = self.make_soup(html)
        label = soup.find("label", string=lambda s: s and s.strip() == text)
        self.assertEqual(label["class"], ["form-label"])

    def assertModifiedLabel(self, html: str, text: str):
        soup = self.make_soup(html)
        label = soup.find("label", string=lambda s: s and s.strip() == text)
        self.assertEqual(label["class"], ["form-label", "text-bold"])

    def test_search_form_inputs(self):
        # Without params
        url = "/test"
        rendered_template = self.render_template(url)
        soup = self.make_soup(rendered_template)
        search_form = soup.select_one("form#search")

        self.assertSearchInput(search_form, "q")
        self.assertNoHiddenInput(search_form, "user")
        self.assertNoHiddenInput(search_form, "sort")
        self.assertNoHiddenInput(search_form, "shared")
        self.assertNoHiddenInput(search_form, "unread")

        # With params
        url = "/test?q=foo&user=john&sort=title_asc&shared=yes&unread=yes"
        rendered_template = self.render_template(url)
        soup = self.make_soup(rendered_template)
        search_form = soup.select_one("form#search")

        self.assertSearchInput(search_form, "q", "foo")
        self.assertHiddenInput(search_form, "user", "john")
        self.assertHiddenInput(search_form, "sort", BookmarkSearch.SORT_TITLE_ASC)
        self.assertHiddenInput(
            search_form, "shared", BookmarkSearch.FILTER_SHARED_SHARED
        )
        self.assertHiddenInput(search_form, "unread", BookmarkSearch.FILTER_UNREAD_YES)

    def test_search_input_carries_active_bundle(self):
        bundle = self.setup_bundle(name="精选", icon="⭐")

        class _PayloadStub:
            def suggestion_payload(self):
                return [
                    {
                        "id": bundle.id,
                        "name": bundle.name,
                        "path": bundle.name,
                        "depth": 0,
                        "count": 3,
                        "icon": bundle.icon or "",
                        "icon_name": "",
                    }
                ]

        rendered = self.render_template(
            f"/test?bundle={bundle.id}", bundles=_PayloadStub()
        )
        soup = self.make_soup(rendered)

        search_input = soup.select_one('ld-search-autocomplete[input-name="q"]')
        # 搜索框靠这个属性把 URL 里的过滤器还原成胶囊
        self.assertEqual(search_input["bundle-id"], str(bundle.id))

        payload = soup.select_one("#ld-search-bundles")
        self.assertIsNotNone(payload)
        options = json.loads(payload.text)
        self.assertEqual([option["name"] for option in options], ["精选"])

        # bundle 参数由组件在浏览器里创建并维护（胶囊删掉就要清空），
        # 模板的 hidden_fields 循环必须跳过它，否则会出现两份同名参数
        self.assertNoHiddenInput(soup.select_one("form#search"), "bundle")

    def test_search_panel_controls(self):
        rendered_template = self.render_template("/test")
        soup = self.make_soup(rendered_template)
        panel = soup.select_one("#search_preferences")

        # 面板即时生效：没有表单，也没有「应用 / 保存为默认」
        self.assertIsNone(soup.select_one("form#search_preferences"))
        self.assertIsNone(panel.select_one('button[type="submit"]'))
        create_bundle = panel.select_one("[data-create-bundle]")
        self.assertIsNotNone(create_bundle)
        self.assertIn("btn-primary", create_bundle.get("class", []))
        self.assertIsNotNone(panel.select_one("[data-clear-filters]"))

        # 面板控件顺序：排序、分组、未读、已分享、健康状态、日期
        order = [
            node.get("id")
            for node in panel.select(
                "#search-panel-sort, #search-panel-group, #search-unread-label, "
                "#search-shared-label, #search-health-status-label, "
                "#date-filter-by-label"
            )
        ]
        self.assertEqual(
            order,
            [
                "search-panel-sort",
                "search-panel-group",
                "search-unread-label",
                "search-shared-label",
                "search-health-status-label",
                "date-filter-by-label",
            ],
        )

        # 「有/无」控件已经交给 `+tag` / `-hl` 语法，两个界面都不再渲染
        for name in [
            "tagged",
            "highlight",
            "annotation",
            "snapshot",
            "preview_image",
            "favicon",
        ]:
            self.assertNoRadioGroup(panel, name)

        # 状态开关没有对应的语法，保留
        self.assertRadioGroup(panel, "shared", BookmarkSearch.FILTER_SHARED_OFF)
        self.assertRadioGroup(panel, "unread", BookmarkSearch.FILTER_UNREAD_OFF)

        # 排序与分组回到面板（即时生效，不随「应用」提交）
        self.assertIsNotNone(panel.select_one('select[id="search-panel-sort"]'))
        self.assertIsNotNone(panel.select_one('select[id="search-panel-group"]'))

        # With params
        url = "/test?q=foo&sort=title_asc&shared=yes&unread=yes"
        rendered_template = self.render_template(url)
        soup = self.make_soup(rendered_template)
        panel = soup.select_one("#search_preferences")

        self.assertRadioGroup(panel, "shared", BookmarkSearch.FILTER_SHARED_SHARED)
        self.assertRadioGroup(panel, "unread", BookmarkSearch.FILTER_UNREAD_YES)
        sort_select = panel.select_one('select[id="search-panel-sort"]')
        self.assertEqual(sort_select["data-sort-pref"], "")
        self.assertEqual(
            sort_select.select_one("option[selected]")["value"],
            BookmarkSearch.SORT_TITLE_ASC,
        )

    def test_search_panel_inputs_shared_mode(self):
        rendered_template = self.render_template("/test?q=foo", mode="shared")
        soup = self.make_soup(rendered_template)
        panel = soup.select_one("#search_preferences")

        # 共享页只筛健康状态与日期
        self.assertNoRadioGroup(panel, "shared")
        self.assertNoRadioGroup(panel, "unread")
        self.assertIsNotNone(panel.select_one('select[name="date_filter_by"]'))

    def test_search_panel_has_no_modification_marker(self):
        # 漏斗按钮不再有「与默认不同」的圆点：面板即时生效，没有默认可存
        for url in ["/test", "/test?shared=yes", "/test?sort=title_asc"]:
            rendered_template = self.render_template(url)
            soup = self.make_soup(rendered_template)
            button = soup.select_one(".search-options button.dropdown-toggle")
            self.assertNotIn("badge", button["class"])

