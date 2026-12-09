import json

from django.test import TestCase
from django.urls import reverse

from bookmarks.models import UserProfile
from bookmarks.tests.helpers import BookmarkFactoryMixin, HtmlTestMixin


class BookmarkHeaderMenuViewTest(TestCase, BookmarkFactoryMixin, HtmlTestMixin):
    def setUp(self):
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)

    def render_index(self):
        response = self.client.get(reverse("linkding:bookmarks.index"))
        self.assertEqual(response.status_code, 200)
        return self.make_soup(response.content.decode())

    def test_random_control_renders_both_modes_for_instant_switch(self):
        soup = self.render_index()
        self.assertIsNotNone(soup.select_one("form[data-random-control]:not([hidden])"))
        self.assertTrue(soup.select_one("[ld-random-single]").has_attr("hidden"))

        self.user.profile.random_mode = UserProfile.RANDOM_MODE_SINGLE
        self.user.profile.save()
        soup = self.render_index()
        self.assertIsNotNone(soup.select_one("[ld-random-single]:not([hidden])"))
        self.assertTrue(
            soup.select_one("form[data-random-control]").has_attr("hidden")
        )

    def test_random_controls_hidden_when_button_disabled(self):
        self.user.profile.enable_random_button = False
        self.user.profile.save()

        soup = self.render_index()
        # 停用后两种形态都照旧渲染，只带 hidden：抽屉里改启用状态要能就地翻显隐
        for selector in ("form[data-random-control]", "[ld-random-single]"):
            with self.subTest(selector=selector):
                control = soup.select_one(selector)
                self.assertIsNotNone(control)
                self.assertTrue(control.has_attr("hidden"))

    def test_save_view_mode_through_quick_endpoint(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "bookmark_view_mode",
                "bookmark_view_mode": "compact",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(
            self.user.profile.bookmark_view_mode,
            UserProfile.BOOKMARK_VIEW_MODE_COMPACT,
        )

    def test_save_sticky_prefs_through_quick_endpoint(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "sticky_header_controls,sticky_pagination",
                "sticky_header_controls": "on",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertTrue(self.user.profile.sticky_header_controls)
        self.assertFalse(self.user.profile.sticky_pagination)

    def test_list_pages_share_the_same_toolbar(self):
        # 四个列表页同一个骨架：标题独立、工具栏两行、按钮全部直接陈列
        for url_name in (
            "bookmarks.index",
            "bookmarks.archived",
            "bookmarks.shared",
            "bookmarks.trashed",
        ):
            response = self.client.get(reverse(f"linkding:{url_name}"))
            self.assertEqual(response.status_code, 200, url_name)
            soup = self.make_soup(response.content.decode())
            self.assertIsNotNone(soup.select_one(".page-title"), url_name)
            self.assertIsNotNone(
                soup.select_one(".section-header.header-stack .header-actions"), url_name
            )
            self.assertIsNotNone(soup.select_one("[data-tools-toggle]"), url_name)
            self.assertIsNone(soup.select_one(".header-more"), url_name)

    def test_toolbar_action_order_moves_buttons_between_rows(self):
        self.user.profile.toolbar_action_order = [
            {"key": "sort", "zone": "more"},
            {"key": "group_toggle", "zone": "more"},
            {"key": "layout", "zone": "primary"},
            {"key": "bulk_edit", "zone": "primary"},
            {"key": "random", "zone": "primary"},
            {"key": "sidebar", "zone": "primary"},
            {"key": "group", "zone": "primary"},
        ]
        self.user.profile.save()

        soup = self.render_index()
        actions = soup.select_one(".header-actions")
        tools = soup.select_one(".header-row-tools")
        self.assertIsNotNone(tools)
        # 服务端一律按收起出，记着展开的由前端打开
        self.assertTrue(tools.has_attr("hidden"))
        self.assertIsNone(soup.select_one("[data-tools-toggle]").get("hidden"))
        self.assertIsNotNone(tools.select_one("[data-sort-pref]"))
        self.assertIsNotNone(tools.select_one("[data-group-expand-all]"))
        self.assertIsNone(actions.select_one("[data-sort-pref]"))
        self.assertIsNotNone(actions.select_one("[data-layout-drawer-toggle]"))

        # 顺序按配置原样落地：首行里 layout 在 bulk_edit 之后
        keys = [
            item.get("data-toolbar-action")
            for item in actions.select("[data-toolbar-action]")
            if item.get("data-toolbar-action")
        ]
        self.assertEqual(keys[:2], ["layout", "bulk_edit"])

    def test_toolbar_action_order_survives_save_and_reload(self):
        # 排序必须真的落到 profile：「改一次就恢复默认」曾经是这里的回归点
        order = [
            {"key": "bulk_edit", "zone": "more", "enabled": True},
            {"key": "random", "zone": "primary", "enabled": True},
            {"key": "layout", "zone": "primary", "enabled": True},
        ]
        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "toolbar_action_order",
                "toolbar_action_order": json.dumps(order),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)

        self.user.profile.refresh_from_db()
        stored = {
            item["key"]: item["zone"] for item in self.user.profile.get_toolbar_action_order()
        }
        self.assertEqual(stored["bulk_edit"], "more")
        self.assertEqual(stored["layout"], "primary")

        soup = self.render_index()
        self.assertIsNone(soup.select_one('.header-actions [data-toolbar-action="bulk_edit"]'))
        self.assertIsNotNone(
            soup.select_one('.header-row-tools [data-toolbar-action="bulk_edit"]')
        )

    def test_other_quick_search_save_keeps_toolbar_order(self):
        # 单独存别的偏好时，没有提交的排序不能被重置成默认
        self.user.profile.toolbar_action_order = [
            {"key": "random", "zone": "primary", "enabled": True},
            {"key": "bulk_edit", "zone": "more", "enabled": True},
            {"key": "layout", "zone": "primary", "enabled": True},
        ]
        self.user.profile.save()

        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "bookmark_view_mode",
                "bookmark_view_mode": "compact",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        stored = {
            item["key"]: item["zone"] for item in self.user.profile.get_toolbar_action_order()
        }
        self.assertEqual(stored["bulk_edit"], "more")

    def test_disabled_tool_button_is_rendered_but_hidden(self):
        # 禁用的按钮照旧渲染、只带 hidden：抽屉里改启用状态才能就地翻显隐，不必整页重载
        self.user.profile.toolbar_action_order = [
            {"key": "random", "zone": "primary", "enabled": False},
            {"key": "bulk_edit", "zone": "primary", "enabled": False},
            {"key": "layout", "zone": "primary", "enabled": False},
            {"key": "sidebar", "zone": "primary", "enabled": True},
            {"key": "sort", "zone": "more", "enabled": False},
            {"key": "group", "zone": "more", "enabled": False},
            {"key": "group_toggle", "zone": "more", "enabled": False},
        ]
        self.user.profile.save()

        soup = self.render_index()
        actions = soup.select_one(".header-actions")
        random_controls = actions.select("[data-toolbar-action='random']")
        self.assertEqual(len(random_controls), 2)
        for control in random_controls:
            self.assertTrue(control.has_attr("hidden"))
        bulk = actions.select_one(".bulk-edit-active-toggle")
        self.assertIsNotNone(bulk)
        self.assertTrue(bulk.has_attr("hidden"))
        # 布局不允许禁用，即便存进来是 false 也得照旧可见
        layout = actions.select_one("[data-layout-drawer-toggle]")
        self.assertIsNotNone(layout)
        self.assertIsNone(layout.get("hidden"))
        sidebar = actions.select_one("[data-sidebar-toggle]")
        self.assertIsNotNone(sidebar)
        self.assertIsNone(sidebar.get("hidden"))
        # 更多里一项都不可用：整行和开合一起收起来（面板里的排序不算工具栏的）
        sort_item = soup.select_one('.header-row-tools [data-toolbar-action="sort"]')
        self.assertIsNotNone(sort_item)
        self.assertTrue(sort_item.has_attr("hidden"))
        self.assertTrue(soup.select_one("[data-tools-toggle]").has_attr("hidden"))

    def test_shared_toolbar_has_no_bulk_or_group_controls(self):
        # 分享页可能被匿名访问，批量与分组（写 profile）都不摆上来
        soup = self.make_soup(
            self.client.get(reverse("linkding:bookmarks.shared")).content.decode()
        )
        actions = soup.select_one(".section-header.header-stack .header-actions")
        self.assertIsNotNone(actions)
        self.assertIsNone(actions.select_one(".bulk-edit-active-toggle"))
        self.assertIsNone(actions.select_one("[data-toolbar-pref='group_by_date']"))
        # 排序控件仍在工具栏里（登录时写偏好，匿名时走地址栏）
        self.assertIsNone(soup.select_one("[data-toolbar-action='group']"))
        self.assertIsNotNone(soup.select_one("[data-toolbar-action='sort']"))

    def test_index_toolbar_splits_search_and_list_controls(self):
        soup = self.render_index()
        main = soup.select_one(".section-header")
        actions = main.select_one(".header-actions")
        self.assertIsNotNone(actions)

        # 默认首行：随机、批量编辑、布局、侧边栏
        self.assertIsNotNone(main.select_one("#bookmark-search-container"))
        self.assertIsNotNone(actions.select_one("form[data-random-control]"))
        self.assertIsNotNone(actions.select_one(".bulk-edit-active-toggle"))
        self.assertIsNotNone(actions.select_one("[data-layout-drawer-toggle]"))
        self.assertIsNotNone(actions.select_one("[data-sidebar-toggle]"))
        self.assertIsNone(actions.select_one("[data-sort-pref]"))
        self.assertIsNone(actions.select_one("[data-toolbar-pref='group_by_date']"))

        # 默认更多：排序依据、分组依据、展开 / 折叠全部分组，整行收起但开合按钮在
        tools = soup.select_one(".header-row-tools")
        self.assertIsNotNone(tools)
        self.assertTrue(tools.has_attr("hidden"))
        self.assertIsNone(soup.select_one("[data-tools-toggle]").get("hidden"))
        self.assertIsNotNone(tools.select_one("[data-sort-pref]"))
        self.assertIsNotNone(tools.select_one("[data-toolbar-pref='group_by_date']"))
        self.assertIsNotNone(tools.select_one("[data-group-expand-all]"))
        self.assertIsNotNone(tools.select_one("[data-group-collapse-all]"))
        self.assertIsNone(tools.select_one(".group-toggle-all"))

        # 排序只在工具栏出现，筛选面板里不再有它，也没有 hidden 替它提交
        self.assertIsNone(
            main.select_one("select[name='sort']")
            or soup.select_one(".section-header select[name='sort']")
        )
        self.assertIsNone(soup.select_one("form#search_preferences input[name='sort']"))
