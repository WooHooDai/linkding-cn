import json
import random
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from requests import RequestException

from bookmarks.models import GlobalSettings, UserProfile
from bookmarks.services import tasks
from bookmarks.tests.helpers import BookmarkFactoryMixin
from bookmarks.views.settings import app_version, get_version_info


class SettingsGeneralViewTestCase(TestCase, BookmarkFactoryMixin):
    quick_boolean_fields = (
        "display_url",
        "permanent_notes",
        "default_mark_unread",
        "auto_mark_read",
        "default_mark_shared",
        "enable_favicons",
        "enable_preview_images",
        "enable_automatic_html_snapshots",
        "enable_web_archive",
        "sticky_header_controls",
        "sticky_pagination",
        "show_sidebar",
        "sticky_side_panel",
        "legacy_search",
    )

    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)

    def make_soup(self, html):
        return BeautifulSoup(html, "html.parser")

    def create_sidebar_modules(self, modules=None):
        if modules is None:
            modules = [
                {"key": "summary", "enabled": True},
                {"key": "bundles", "enabled": True},
                {"key": "domains", "enabled": True},
                {"key": "tags", "enabled": True},
                {"key": "colors", "enabled": True},
            ]
        return json.dumps(modules)

    def create_quick_profile_form_data(self, overrides=None):
        overrides = overrides or {}
        values = {
            "form_id": "profile_quick",
            "theme": UserProfile.THEME_AUTO,
            "bookmark_date_display": UserProfile.BOOKMARK_DATE_DISPLAY_RELATIVE,
            "bookmark_description_display": UserProfile.BOOKMARK_DESCRIPTION_DISPLAY_INLINE,
            "bookmark_description_max_lines": "1",
            "bookmark_view_mode": UserProfile.BOOKMARK_VIEW_MODE_LIST,
            "bookmark_link_target": UserProfile.BOOKMARK_LINK_TARGET_BLANK,
            "enable_web_archive": False,
            "tag_search": UserProfile.TAG_SEARCH_STRICT,
            "tag_grouping": UserProfile.TAG_GROUPING_ALPHABETICAL,
            "legacy_search": False,
            "items_per_page": "30",
            "sharing_mode": "disabled",
            "sidebar_modules": self.create_sidebar_modules(),
            "display_url": False,
            "permanent_notes": False,
            "bookmark_actions": json.dumps([
                {"key": "read", "enabled": True},
                {"key": "view", "enabled": True},
                {"key": "edit", "enabled": True},
                {"key": "archive", "enabled": True},
                {"key": "remove", "enabled": True},
            ]),
            "bookmark_action_display_mode": "text",
            "default_mark_unread": False,
            "default_mark_shared": False,
            "enable_favicons": False,
            "enable_preview_images": False,
            "enable_automatic_html_snapshots": True,
            "sticky_header_controls": False,
            "sticky_pagination": False,
            "show_sidebar": True,
            "sticky_side_panel": False,
        }
        values.update(overrides)
        post_data = {
            k: v
            for k, v in values.items()
            if k not in self.quick_boolean_fields and k != "form_fields"
        }
        post_data["form_fields"] = ",".join(
            key for key in values if key not in {"form_id", "form_fields"}
        )
        for field in self.quick_boolean_fields:
            if values.get(field):
                post_data[field] = "on"
        return post_data

    def create_global_quick_form_data(self, overrides=None):
        overrides = overrides or {}
        values = {
            "form_id": "global_quick",
            "landing_page": GlobalSettings.LANDING_PAGE_LOGIN,
            "guest_profile_user": "",
            "enable_link_prefetch": False,
        }
        values.update(overrides)
        post_data = {
            "form_id": values["form_id"],
            "landing_page": values["landing_page"],
            "guest_profile_user": values["guest_profile_user"],
        }
        if values["enable_link_prefetch"]:
            post_data["enable_link_prefetch"] = "on"
        return post_data

    def create_long_text_form_data(self, form_id, field_name, value):
        return {
            "form_id": form_id,
            field_name: value,
        }

    def assertSuccessMessage(self, html, message: str, count=1):
        # Django messages render as hidden [data-toast-message] placeholders that the
        # frontend bootstrap converts into floating toasts after page load.
        self.assertInHTML(
            f'<div data-toast-message data-toast-tone="success">{message}</div>',
            html,
            count=count,
        )

    def test_should_render_grouped_sections_and_toc(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)
        response = self.client.get(reverse("linkding:settings.general"))
        self.assertEqual(response.status_code, 200)

        soup = self.make_soup(response.content.decode())
        section_ids = [
            "settings-interface",
            "settings-bookmarks",
            "settings-shortcuts",
            "settings-user",
            "settings-import-export",
            "settings-about",
        ]
        for section_id in section_ids:
            self.assertIsNotNone(soup.select_one(f"section#{section_id}"))

        # 「快捷键」是与「书签」同级的独立分区，位于「书签」和「用户」之间
        shortcuts_section = soup.select_one("section#settings-shortcuts")
        self.assertIsNotNone(shortcuts_section)
        self.assertIsNotNone(shortcuts_section.select_one("h2"))

        # 「书签」一节的二级分组，既是页面结构也是右侧目录的二级项
        bookmark_group_ids = [
            "settings-bookmark-layout",
            "settings-bookmark-automation",
            "settings-bookmark-sharing",
            "settings-bookmark-health",
            "settings-bookmark-misc",
        ]
        for group_id in bookmark_group_ids:
            group = soup.select_one(f"#settings-bookmarks #{group_id}")
            self.assertIsNotNone(group)
            self.assertIsNotNone(group.select_one("h3"))

        nav_targets = [
            link.get("data-settings-section-target")
            for link in soup.select(
                ".settings-directory [data-settings-section-target]"
            )
        ]
        self.assertEqual(
            nav_targets,
            ["settings-interface", "settings-bookmarks"]
            + bookmark_group_ids
            + ["settings-shortcuts", "settings-user", "settings-import-export", "settings-about"],
        )
        # 二级项目录挂在「书签」一级项下面
        self.assertEqual(
            len(soup.select(".settings-directory-sublist [data-settings-section-target]")),
            len(bookmark_group_ids),
        )

        # 快捷标签与高亮已分别迁到列表页、高亮页的布局侧边栏
        self.assertIsNone(soup.select_one("section#settings-quick-tags"))
        self.assertIsNone(soup.select_one("section#settings-highlights"))
        self.assertIsNone(soup.select_one("section#settings-search"))
        self.assertIsNone(soup.select_one("section#settings-sidebar"))
        self.assertIsNone(soup.select_one("section#settings-bookmark-toolbar"))

        username_value = soup.select_one("[data-setting-username]")
        self.assertIsNotNone(username_value)
        self.assertEqual(username_value.get_text(strip=True), superuser.username)
        self.assertIsNotNone(soup.find("a", href=reverse("change_password")))

    def test_should_render_requested_segment_option_order_and_labels(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        language_labels = [
            option.get_text(strip=True)
            for option in soup.select(
                '[aria-labelledby="settings-language-label"] .settings-segmented-option span'
            )
        ]
        self.assertEqual(language_labels, ["简体中文", "English", "..."])

        other_language_select = soup.select_one(
            "[data-settings-language-other] [data-settings-language-select]"
        )
        self.assertIsNotNone(other_language_select)
        other_language_options = [
            option.get_text(strip=True)
            for option in other_language_select.select("option")
        ]
        self.assertEqual(other_language_options, ["No other languages"])
        self.assertTrue(other_language_select.has_attr("disabled"))

        landing_page_labels = [
            option.get_text(strip=True)
            for option in soup.select(
                '[aria-labelledby="settings-landing-page-label"] .settings-segmented-option span'
            )
        ]
        self.assertEqual(landing_page_labels, ["Login page", "Shared page"])

    def test_list_appearance_points_to_layout_drawer(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        # 视图模式等改在列表页的抽屉里调，设置页不再有第二份控件
        self.assertIsNone(soup.select_one('select[name="bookmark_view_mode"]'))
        self.assertIsNone(soup.select_one('input[name="items_per_page"]'))
        self.assertIsNone(soup.select_one('input[name="sticky_header_controls"]'))

        group = soup.select_one("#settings-bookmark-layout")
        self.assertIsNotNone(group)
        link = group.select_one("a.btn")
        self.assertIsNotNone(link)
        self.assertEqual(
            link.get("href"),
            reverse("linkding:bookmarks.index") + "?layout=page",
        )

    def test_language_and_theme_rows_have_no_hint(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        for label_id in ("settings-language-label", "settings-theme-label"):
            row = soup.select_one(f'[aria-labelledby="{label_id}"]').find_parent(
                "div", class_="settings-row"
            )
            self.assertIsNone(row.select_one(".form-input-hint"))

    def test_compatibility_mode_setting_should_be_hidden(self):
        # 兼容模式已停用：设置页既不给开关，也不留空分节和悬空的导航项
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        self.assertIsNone(soup.select_one("section#settings-search"))
        self.assertIsNone(
            soup.select_one('[data-settings-section-target="settings-search"]')
        )
        self.assertIsNone(soup.select_one('input[name="legacy_search"]'))

    def test_quick_tags_editor_moved_out_of_general_settings(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        # 快捷标签编辑器只在列表页「布局」抽屉的弹窗里出现
        self.assertIsNone(soup.select_one("[data-bookmark-quick-tags-list]"))
        self.assertIsNone(
            soup.select_one("input[name='form_fields'][value='bookmark_quick_tags']")
        )

        bookmarks_section = soup.select_one("section#settings-bookmarks")
        self.assertIsNotNone(bookmarks_section)
        self.assertIsNotNone(
            bookmarks_section.select_one(
                "input[name='form_id'][value='profile_auto_tagging_rules']"
            )
        )
        self.assertIsNotNone(
            bookmarks_section.select_one(
                "input[name='form_id'][value='profile_custom_domain_root']"
            )
        )

    def test_prefetch_internal_links_moved_to_layout_drawer(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)

        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())
        # 预取内部链接已进列表页抽屉，设置页不再有同名开关
        self.assertIsNone(
            soup.select_one("input[type='checkbox'][name='enable_link_prefetch']")
        )

        # 「用户与访客」里保存落地页时仍要带上它，不能被清空
        user_section = soup.select_one("section#settings-user")
        self.assertIsNotNone(
            user_section.select_one("input[type='hidden'][name='enable_link_prefetch']")
        )

    def test_sidebar_options_only_live_in_the_sidebar_module(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        # 侧边栏的常驻/跟随/模块顺序在侧边栏自带的「设置」模块里调
        self.assertIsNone(soup.select_one("input[name='show_sidebar']"))
        self.assertIsNone(soup.select_one("input[name='sticky_side_panel']"))
        self.assertIsNone(soup.select_one("input[name='sidebar_modules']"))

    @patch(
        "bookmarks.views.settings._get_other_language_choices",
        return_value=[("fr", "francais")],
    )
    def test_update_language_persists_other_language_preference(
        self, _mock_other_languages
    ):
        response = self.client.post(
            reverse("language-update"),
            {"language": "fr", "next": reverse("linkding:settings.general")},
            follow=True,
        )

        self.user.profile.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.user.profile.language, "fr")
        self.user.profile.clean_fields(
            exclude=["search_preferences", "trash_search_preferences", "highlights_search_preferences", "reader_settings"]
        )

    def test_should_show_default_sharing_when_sharing_is_disabled(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        default_sharing_row = soup.select_one(
            "[data-setting-row='default_mark_shared']"
        )
        self.assertIsNotNone(default_sharing_row)
        self.assertNotIn("is-hidden", default_sharing_row.get("class", []))
        self.assertFalse(default_sharing_row.has_attr("hidden"))
        input_el = default_sharing_row.select_one("input[name='default_mark_shared']")
        self.assertIsNotNone(input_el)
        self.assertFalse(input_el.has_attr("disabled"))
        self.assertIn("Default sharing", default_sharing_row.get_text())

    def test_should_render_default_sharing_above_sharing_scope(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        card = soup.select_one("#settings-bookmark-sharing [data-sharing-settings-form]")
        self.assertIsNotNone(card)
        rows = card.select(".settings-row")
        self.assertEqual(rows[0].get("data-setting-row"), "default_mark_shared")
        self.assertIn("Sharing scope", rows[1].get_text())
        self.assertIn(
            "New bookmarks are shared by default. Visibility is still controlled by the sharing scope setting.",
            card.get_text(),
        )

    def test_global_settings_only_visible_for_superuser(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())
        user_section = soup.select_one("section#settings-user")
        self.assertIsNotNone(user_section)
        self.assertNotIn("Default page for visitors", user_section.get_text())
        self.assertNotIn("Anonymous visitor profile", user_section.get_text())

        superuser = self.setup_superuser()
        self.client.force_login(superuser)
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        section = soup.select_one("section#settings-user")
        self.assertIsNotNone(section)
        self.assertIn("Default page for visitors", section.get_text())
        self.assertIn("Anonymous visitor profile", section.get_text())

    def test_update_language_persists_language_preference(self):
        response = self.client.post(
            reverse("language-update"),
            {"language": "zh-hans", "next": reverse("linkding:settings.general")},
            follow=True,
        )

        self.user.profile.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.user.profile.language, "zh-hans")

    def test_async_profile_quick_save_updates_profile_fields(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data(
                {
                    "theme": UserProfile.THEME_DARK,
                    "bookmark_date_display": UserProfile.BOOKMARK_DATE_DISPLAY_HIDDEN,
                    "bookmark_description_display": UserProfile.BOOKMARK_DESCRIPTION_DISPLAY_SEPARATE,
                    "bookmark_description_max_lines": "3",
                    "bookmark_view_mode": UserProfile.BOOKMARK_VIEW_MODE_COMPACT,
                    "bookmark_link_target": UserProfile.BOOKMARK_LINK_TARGET_SELF,
                    "enable_web_archive": True,
                    "tag_search": UserProfile.TAG_SEARCH_LAX,
                    "tag_grouping": UserProfile.TAG_GROUPING_DISABLED,
                    "legacy_search": True,
                    "items_per_page": "40",
                    "display_url": True,
                    "permanent_notes": True,
                    "bookmark_actions": json.dumps([
                        {"key": "read", "enabled": True},
                        {"key": "view", "enabled": False},
                        {"key": "edit", "enabled": True},
                        {"key": "archive", "enabled": False},
                        {"key": "remove", "enabled": True},
                    ]),
                    "default_mark_unread": True,
                    "auto_mark_read": True,
                    "enable_favicons": True,
                    "enable_preview_images": True,
                    "enable_automatic_html_snapshots": False,
                    "sticky_header_controls": True,
                    "sticky_pagination": True,
                    "show_sidebar": False,
                    "sticky_side_panel": False,
                    "sharing_mode": "public",
                    "default_mark_shared": True,
                    "sidebar_modules": self.create_sidebar_modules(
                        [
                            {"key": "domains", "enabled": True},
                            {"key": "summary", "enabled": True},
                            {"key": "bundles", "enabled": False},
                            {"key": "tags", "enabled": True},
                        ]
                    ),
                }
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.theme, UserProfile.THEME_DARK)
        self.assertEqual(
            self.user.profile.bookmark_date_display,
            UserProfile.BOOKMARK_DATE_DISPLAY_HIDDEN,
        )
        self.assertEqual(
            self.user.profile.bookmark_description_display,
            UserProfile.BOOKMARK_DESCRIPTION_DISPLAY_SEPARATE,
        )
        self.assertEqual(self.user.profile.bookmark_description_max_lines, 3)
        self.assertEqual(
            self.user.profile.bookmark_view_mode,
            UserProfile.BOOKMARK_VIEW_MODE_COMPACT,
        )
        self.assertEqual(
            self.user.profile.bookmark_link_target,
            UserProfile.BOOKMARK_LINK_TARGET_SELF,
        )
        self.assertEqual(
            self.user.profile.web_archive_integration,
            UserProfile.WEB_ARCHIVE_INTEGRATION_ENABLED,
        )
        self.assertEqual(self.user.profile.tag_search, UserProfile.TAG_SEARCH_LAX)
        self.assertEqual(
            self.user.profile.tag_grouping, UserProfile.TAG_GROUPING_DISABLED
        )
        self.assertTrue(self.user.profile.legacy_search)
        self.assertEqual(self.user.profile.items_per_page, 40)
        self.assertTrue(self.user.profile.display_url)
        self.assertTrue(self.user.profile.permanent_notes)
        self.assertFalse(self.user.profile.display_view_bookmark_action)
        self.assertTrue(self.user.profile.display_edit_bookmark_action)
        self.assertFalse(self.user.profile.display_archive_bookmark_action)
        self.assertTrue(self.user.profile.display_remove_bookmark_action)
        self.assertTrue(self.user.profile.default_mark_unread)
        self.assertTrue(self.user.profile.auto_mark_read)
        self.assertTrue(self.user.profile.enable_favicons)
        self.assertTrue(self.user.profile.enable_preview_images)
        self.assertFalse(self.user.profile.enable_automatic_html_snapshots)
        self.assertTrue(self.user.profile.sticky_header_controls)
        self.assertTrue(self.user.profile.sticky_pagination)
        self.assertFalse(self.user.profile.show_sidebar)
        self.assertTrue(self.user.profile.enable_sharing)
        self.assertTrue(self.user.profile.enable_public_sharing)
        self.assertTrue(self.user.profile.default_mark_shared)
        self.assertEqual(
            self.user.profile.sidebar_modules,
            [
                {"key": "domains", "enabled": True},
                {"key": "summary", "enabled": True},
                {"key": "bundles", "enabled": False},
                {"key": "tags", "enabled": True},
                {"key": "authors", "enabled": True},
                {"key": "colors", "enabled": True},
            ],
        )

    def test_disabling_sidebar_should_preserve_sticky_sidebar_preference(self):
        profile = self.user.profile
        profile.sticky_side_panel = True
        profile.save(update_fields=["sticky_side_panel"])

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data(
                {
                    "show_sidebar": False,
                    "sticky_side_panel": True,
                }
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)

        profile.refresh_from_db()
        self.assertFalse(profile.show_sidebar)
        self.assertTrue(profile.sticky_side_panel)

    def test_html_profile_quick_save_redirects_on_success(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data({"theme": UserProfile.THEME_DARK}),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.request["PATH_INFO"], reverse("linkding:settings.general")
        )

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.theme, UserProfile.THEME_DARK)
        self.assertSuccessMessage(response.content.decode(), "Profile updated")

    def test_async_profile_quick_save_rejects_invalid_items_per_page(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data({"items_per_page": "-1"}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn("items_per_page", response.json()["errors"])

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.items_per_page, 30)

    def test_html_profile_quick_save_renders_form_errors(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data({"items_per_page": "-1"}),
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("items_per_page", response.context["profile_quick_form"].errors)
        self.assertContains(
            response,
            "Ensure this value is greater than or equal to 10.",
            status_code=422,
        )

    def test_html_custom_css_save_redirects_on_success(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_long_text_form_data(
                "profile_custom_css", "custom_css", "body { color: green; }"
            ),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.request["PATH_INFO"], reverse("linkding:settings.general")
        )

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.custom_css, "body { color: green; }")
        self.assertSuccessMessage(response.content.decode(), "Profile updated")

    def test_html_global_quick_save_redirects_on_success(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_global_quick_form_data(
                {"landing_page": GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS}
            ),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.request["PATH_INFO"], reverse("linkding:settings.general")
        )
        self.assertSuccessMessage(response.content.decode(), "Global settings updated")
        self.assertEqual(
            GlobalSettings.get().landing_page,
            GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS,
        )

    def test_html_global_quick_save_renders_form_errors(self):
        superuser = self.setup_superuser()
        self.client.force_login(superuser)

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_global_quick_form_data({"landing_page": "invalid"}),
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("landing_page", response.context["global_settings_form"].errors)
        self.assertContains(response, "Select a valid choice.", status_code=422)

    def test_async_profile_quick_save_only_updates_submitted_section_fields(self):
        profile = self.user.profile
        profile.theme = UserProfile.THEME_DARK
        profile.items_per_page = 30
        profile.sticky_header_controls = True
        profile.sticky_pagination = True
        profile.save()

        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "items_per_page,sticky_header_controls,sticky_pagination",
                "items_per_page": "55",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)

        profile.refresh_from_db()
        self.assertEqual(profile.theme, UserProfile.THEME_DARK)
        self.assertEqual(profile.items_per_page, 55)
        self.assertFalse(profile.sticky_header_controls)
        self.assertFalse(profile.sticky_pagination)

    def test_private_sharing_mode_enables_private_sharing_without_public_access(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data(
                {
                    "sharing_mode": "private",
                    "default_mark_shared": True,
                }
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)

        self.user.profile.refresh_from_db()
        self.assertTrue(self.user.profile.enable_sharing)
        self.assertFalse(self.user.profile.enable_public_sharing)
        self.assertTrue(self.user.profile.default_mark_shared)

    def test_disabling_sharing_keeps_default_sharing(self):
        profile = self.user.profile
        profile.enable_sharing = True
        profile.enable_public_sharing = True
        profile.default_mark_shared = True
        profile.save()

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_quick_profile_form_data(
                {
                    "sharing_mode": "disabled",
                    "default_mark_shared": True,
                }
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)

        profile.refresh_from_db()
        self.assertFalse(profile.enable_sharing)
        self.assertFalse(profile.enable_public_sharing)
        self.assertTrue(profile.default_mark_shared)

    def test_long_text_save_updates_only_the_target_field(self):
        profile = self.user.profile
        profile.custom_css = "body { color: red; }"
        profile.auto_tagging_rules = "example.com news"
        profile.custom_domain_root = "example.com"
        profile.save()

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_long_text_form_data(
                "profile_custom_css", "custom_css", "body { color: blue; }"
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        profile.refresh_from_db()
        self.assertEqual(profile.custom_css, "body { color: blue; }")
        self.assertEqual(profile.auto_tagging_rules, "example.com news")
        self.assertEqual(profile.custom_domain_root, "example.com")

    def test_long_text_panels_should_render_collapsed_by_default(self):
        profile = self.user.profile
        profile.custom_css = "body { color: red; }"
        profile.auto_tagging_rules = "example.com news"
        profile.custom_domain_root = "example.com"
        profile.save()

        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        for panel_id in (
            "settings-custom-css-panel",
            "settings-auto-tagging-panel",
            "settings-custom-domain-panel",
        ):
            panel = soup.select_one(f"#{panel_id}")
            self.assertIsNotNone(panel)
            self.assertTrue(panel.has_attr("hidden"))

        for control_id in (
            "settings-custom-css-panel",
            "settings-auto-tagging-panel",
            "settings-custom-domain-panel",
        ):
            toggle = soup.select_one(
                f"[data-settings-panel-toggle][aria-controls='{control_id}']"
            )
            self.assertIsNotNone(toggle)
            self.assertEqual(toggle.get("aria-expanded"), "false")

    def test_import_file_controls_should_use_input_group_markup(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        input_group = soup.select_one(
            ".settings-file-controls .input-group.settings-file-input-group"
        )
        self.assertIsNotNone(input_group)

        file_shell = input_group.select_one("[data-settings-file-shell]")
        self.assertIsNotNone(file_shell)
        self.assertIn("form-input", file_shell.get("class", []))
        self.assertIn("settings-file-input-shell", file_shell.get("class", []))

        file_input = input_group.select_one("input[type='file'][name='import_file']")
        self.assertIsNotNone(file_input)
        self.assertIn("settings-native-file-input", file_input.get("class", []))

        upload_button = input_group.select_one("input[type='submit']")
        self.assertIsNotNone(upload_button)
        self.assertIn("input-group-btn", upload_button.get("class", []))

    def test_async_global_save_updates_global_settings(self):
        superuser = self.setup_superuser()
        selectable_user = self.setup_user()
        self.client.force_login(superuser)

        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_global_quick_form_data(
                {
                    "landing_page": GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS,
                    "guest_profile_user": selectable_user.id,
                    "enable_link_prefetch": True,
                }
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        global_settings = GlobalSettings.get()
        self.assertEqual(
            global_settings.landing_page, GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS
        )
        self.assertEqual(global_settings.guest_profile_user, selectable_user)
        self.assertTrue(global_settings.enable_link_prefetch)

    def test_async_global_save_checks_for_superuser(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            self.create_global_quick_form_data(),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 403)

    def test_refresh_favicons_action(self):
        with patch.object(tasks, "schedule_refresh_favicons") as mock_schedule:
            response = self.client.post(
                reverse("linkding:settings.update"),
                {"refresh_favicons": ""},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        mock_schedule.assert_called_once_with(self.user)
        self.assertSuccessMessage(
            response.content.decode(),
            "Scheduled favicon update. This may take a while...",
        )

    @override_settings(LD_ENABLE_SNAPSHOTS=True)
    def test_create_missing_html_snapshots_action(self):
        with patch.object(
            tasks, "create_missing_html_snapshots", return_value=5
        ) as mock_create:
            response = self.client.post(
                reverse("linkding:settings.update"),
                {"create_missing_html_snapshots": ""},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        mock_create.assert_called_once_with(self.user)
        self.assertSuccessMessage(
            response.content.decode(),
            "Queued 5 missing snapshots. This may take a while...",
        )

    def test_about_shows_version_info(self):
        with patch(
            "bookmarks.views.settings.get_version_info", return_value=app_version
        ):
            response = self.client.get(reverse("linkding:settings.general"))

        self.assertInHTML(
            f"""
            <tr>
                <td>Version</td>
                <td>{app_version}</td>
            </tr>
            """,
            response.content.decode(),
        )

    def test_about_shows_based_on_linkding_reference(self):
        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        rows = soup.select("section#settings-about .settings-about-table tr")
        based_on_row = rows[-1]
        cells = based_on_row.select("td")

        self.assertEqual(cells[0].get_text(strip=True), "Based on")
        self.assertEqual(cells[1].get_text(" ", strip=True), "sissbruecker's linkding")

        link = cells[1].select_one("a")
        self.assertIsNotNone(link)
        self.assertEqual(link.get("href"), "https://github.com/sissbruecker/linkding")
        self.assertEqual(link.get_text(strip=True), "linkding")

    def test_get_version_info_just_displays_latest_when_versions_are_equal(self):
        latest_version_response_mock = Mock(
            status_code=200, json=lambda: {"tag_name": f"v{app_version}"}
        )
        with patch.object(requests, "get", return_value=latest_version_response_mock):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, f"{app_version} (latest)")

    def test_get_version_info_shows_latest_version_when_versions_are_not_equal(self):
        latest_version_response_mock = Mock(
            status_code=200, json=lambda: {"tag_name": "v123.0.1"}
        )
        with patch.object(requests, "get", return_value=latest_version_response_mock):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, f"{app_version} (latest: 123.0.1)")

    def test_get_version_info_hides_older_latest_version(self):
        latest_version_response_mock = Mock(
            status_code=200, json=lambda: {"tag_name": "v0.9.0"}
        )
        with patch.object(requests, "get", return_value=latest_version_response_mock):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, app_version)

    def test_get_version_info_silently_ignores_request_errors(self):
        with patch.object(requests, "get", side_effect=RequestException()):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, app_version)

    def test_get_version_info_handles_invalid_response(self):
        latest_version_response_mock = Mock(status_code=403, json=lambda: {})
        with patch.object(requests, "get", return_value=latest_version_response_mock):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, app_version)

        latest_version_response_mock = Mock(status_code=200, json=lambda: {})
        with patch.object(requests, "get", return_value=latest_version_response_mock):
            version_info = get_version_info(random.random())
            self.assertEqual(version_info, app_version)

    def test_profile_home_save_stores_bundle_target(self):
        bundle = self.setup_bundle(user=self.user, name="Reading")

        response = self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_home",
                "home_target": "bundle",
                "home_bundle_id": str(bundle.pk),
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.home_target, f"bundle:{bundle.pk}")

    def test_profile_home_save_stores_static_target(self):
        response = self.client.post(
            reverse("linkding:settings.save"),
            {"form_id": "profile_home", "home_target": "highlights"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(
            self.user.profile.home_target, UserProfile.HOME_TARGET_HIGHLIGHTS
        )

    def test_profile_home_bundle_without_id_uses_first_bundle(self):
        first = self.setup_bundle(user=self.user, name="Inbox", order=0)
        self.setup_bundle(user=self.user, name="Reading", order=1)

        self.client.post(
            reverse("linkding:settings.save"),
            {"form_id": "profile_home", "home_target": "bundle"},
        )

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.home_target, f"bundle:{first.pk}")

    def test_profile_home_bundle_with_stale_id_uses_first_bundle(self):
        first = self.setup_bundle(user=self.user, name="Inbox", order=0)

        self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_home",
                "home_target": "bundle",
                "home_bundle_id": "999999",
            },
        )

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.home_target, f"bundle:{first.pk}")

    def test_profile_home_bundle_without_any_bundle_falls_back_to_bookmarks(self):
        self.user.profile.home_target = UserProfile.HOME_TARGET_HIGHLIGHTS
        self.user.profile.save(update_fields=["home_target"])

        response = self.client.post(
            reverse("linkding:settings.save"),
            {"form_id": "profile_home", "home_target": "bundle"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(
            self.user.profile.home_target, UserProfile.HOME_TARGET_BOOKMARKS
        )

    def test_profile_home_form_reflects_stored_bundle_target(self):
        bundle = self.setup_bundle(user=self.user, name="Reading")
        self.user.profile.home_target = f"bundle:{bundle.pk}"
        self.user.profile.save(update_fields=["home_target"])

        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        target_select = soup.find("select", {"name": "home_target"})
        selected = target_select.find("option", {"selected": True})
        self.assertEqual(selected.get("value"), "bundle")

        hidden = soup.find("input", {"name": "home_bundle_id", "type": "hidden"})
        self.assertEqual(hidden.get("value"), str(bundle.pk))

        label = soup.find(attrs={"data-home-bundle-label": True})
        self.assertEqual(label.text.strip(), "Reading")

    def test_profile_home_form_falls_back_to_bookmarks_when_bundle_is_gone(self):
        self.user.profile.home_target = f"{UserProfile.HOME_TARGET_BUNDLE_PREFIX}999999"
        self.user.profile.save(update_fields=["home_target"])

        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        selected = soup.find("select", {"name": "home_target"}).find(
            "option", {"selected": True}
        )
        self.assertEqual(selected.get("value"), UserProfile.HOME_TARGET_BOOKMARKS)

    def test_profile_home_picker_lists_bundles_with_new_filter_entry(self):
        self.setup_bundle(user=self.user, name="Reading")

        response = self.client.get(reverse("linkding:settings.general"))
        soup = self.make_soup(response.content.decode())

        menu = soup.find(attrs={"data-home-bundle-menu": True})
        create_link = menu.find("a", href=reverse("linkding:bundles.new"))
        self.assertIsNotNone(create_link)
        self.assertIn("New filter", create_link.text)

        entries = menu.find_all(attrs={"data-home-bundle-id": True})
        self.assertEqual([e.get("data-home-bundle-name") for e in entries], ["Reading"])


class BookmarkTableColumnsCleanTest(TestCase):
    """列配置清洗：已下架的键静默丢弃，而不是整包 422。"""

    def setUp(self):
        self.user = User.objects.create_user(username="cols_clean", password="x")
        self.client.force_login(self.user)

    def _save(self, config):
        return self.client.post(
            reverse("linkding:settings.save"),
            {
                "form_id": "profile_quick",
                "form_fields": "bookmark_table_columns",
                "bookmark_table_columns": json.dumps(config),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_stale_keys_are_dropped(self):
        """旧版本存下的配置含已移除的 entry 键，保存应清洗而非拒绝。"""
        stale = [
            {"key": "title", "w": 3.68, "on": True},
            {"key": "entry", "w": 2.36, "on": True},
            {"key": "domain", "w": 1.8, "on": False},
        ]
        response = self._save(stale)
        self.assertEqual(response.status_code, 200)
        profile = self.user.profile
        profile.refresh_from_db()
        self.assertEqual(
            [c["key"] for c in profile.bookmark_table_columns],
            ["title", "domain"],
        )

    def test_oversized_payload_rejected(self):
        response = self._save([{"key": "title"}] * 100)
        self.assertEqual(response.status_code, 422)

    def test_explicit_column_width_round_trips(self):
        """手动拖拽产生的显式列宽（px）要保留下来，并夹到合法区间。"""
        response = self._save(
            [
                {"key": "title", "w": 2.4, "px": 512, "on": True},
                {"key": "date", "w": 0.9, "px": 5, "on": True},
            ]
        )
        self.assertEqual(response.status_code, 200)
        profile = self.user.profile
        profile.refresh_from_db()
        by_key = {c["key"]: c for c in profile.bookmark_table_columns}
        self.assertEqual(by_key["title"]["px"], 512)
        # 下限 60px：过小的值被夹住而不是原样存下
        self.assertEqual(by_key["date"]["px"], UserProfile.BOOKMARK_TABLE_COLUMN_MIN_PX)

        # 渲染时以 px 为准，基准宽与权重一并带出（前端还需要它们分配余量）
        columns = {c["key"]: c for c in profile.get_bookmark_table_columns()}
        self.assertEqual(columns["title"]["px"], 512)
        self.assertEqual(
            columns["title"]["base"],
            UserProfile.BOOKMARK_TABLE_COLUMN_BASE_PX["title"],
        )
        # 没拖过的列没有 px
        self.assertIsNone(columns["domain"]["px"] if "domain" in columns else None)

    def test_non_list_rejected(self):
        response = self._save("not-a-list")
        self.assertEqual(response.status_code, 422)
