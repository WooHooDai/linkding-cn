import calendar
from datetime import timedelta

from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from bookmarks.tests.helpers import BookmarkFactoryMixin


class I18nTestCase(TestCase, BookmarkFactoryMixin):
    def login_user_with_english_profile(self):
        user = self.get_or_create_test_user()
        user.profile.language = "en"
        user.profile.enable_sharing = True
        user.profile.save()

        self.client.force_login(user)
        # Simulate stale language cookie and ensure profile language still wins
        self.client.cookies["ld_language"] = "zh-hans"
        return user

    def test_login_page_defaults_to_english(self):
        response = self.client.get(reverse("login"))
        html = response.content.decode()

        self.assertContains(response, 'lang="en"')
        self.assertIn('<h1 id="main-heading">Login</h1>', html)

    def test_login_page_renders_language_switcher(self):
        response = self.client.get(reverse("login"))
        html = response.content.decode()
        soup = BeautifulSoup(html, "html.parser")
        nav = soup.find("nav")
        trigger = soup.select_one("nav .language-switcher .dropdown-toggle")
        menu = soup.select_one("nav .language-switcher .menu")

        self.assertIsNotNone(nav)
        self.assertIsNotNone(nav.find(class_="language-switcher"))
        self.assertIsNotNone(trigger)
        self.assertIn("btn-link", trigger.get("class", []))
        self.assertIn("dropdown-toggle", trigger.get("class", []))
        self.assertIsNotNone(menu)
        self.assertIsNone(soup.select_one("#login-language-switcher"))
        self.assertNotIn(
            f'<a href="{reverse("login")}" class="btn btn-link">Login</a>',
            html,
        )
        self.assertNotIn("form-select", html)

    def test_login_page_can_render_chinese_from_language_cookie(self):
        self.client.cookies["ld_language"] = "zh-hans"

        response = self.client.get(reverse("login"))

        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "zh-hans")
        self.assertContains(response, 'lang="zh-hans"')
        self.assertContains(response, '<h1 id="main-heading">登录</h1>', html=True)

    def test_login_page_language_options_keep_native_names(self):
        self.client.cookies["ld_language"] = "zh-hans"

        response = self.client.get(reverse("login"))
        soup = BeautifulSoup(response.content.decode(), "html.parser")
        labels = soup.select("nav .language-switcher .menu .menu-link")

        self.assertEqual(
            [label.get_text(strip=True) for label in labels], ["English", "简体中文"]
        )

    def test_language_update_route_updates_language_cookie(self):
        response = self.client.post(
            reverse("language-update"),
            {"language": "zh-hans", "next": reverse("login")},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("login"))
        self.assertEqual(response.cookies["ld_language"].value, "zh-hans")

    def test_authenticated_language_update_route_persists_user_preference(self):
        user = self.get_or_create_test_user()
        self.client.force_login(user)

        response = self.client.post(
            reverse("language-update"),
            {"language": "zh-hans", "next": reverse("linkding:settings.general")},
        )

        user.profile.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("linkding:settings.general"))
        self.assertEqual(response.cookies["ld_language"].value, "zh-hans")
        self.assertEqual(user.profile.language, "zh-hans")

    def test_authenticated_language_update_route_rejects_unsupported_language(self):
        user = self.get_or_create_test_user()
        self.client.force_login(user)

        response = self.client.post(
            reverse("language-update"),
            {"language": "fr", "next": reverse("linkding:settings.general")},
        )

        user.profile.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(user.profile.language, "en")
        self.assertNotIn("ld_language", response.cookies)

    def test_authenticated_user_profile_language_overrides_cookie(self):
        user = self.get_or_create_test_user()
        user.profile.language = "zh-hans"
        user.profile.save()

        self.client.force_login(user)
        self.client.cookies["ld_language"] = "en"

        response = self.client.get(reverse("linkding:settings.general"))

        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "zh-hans")
        self.assertContains(response, 'lang="zh-hans"')

    def test_javascript_catalog_endpoint_is_available(self):
        response = self.client.get(reverse("javascript-catalog"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"].split(";")[0], "text/javascript")
        self.assertIn("django.catalog", response.content.decode())

    def test_layout_loads_javascript_catalog_script(self):
        user = self.get_or_create_test_user()
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:bookmarks.index"))

        self.assertContains(
            response,
            f'<script src="{reverse("javascript-catalog")}"></script>',
            html=True,
        )

    def test_bookmark_pages_use_english_labels_when_profile_language_is_en(self):
        user = self.login_user_with_english_profile()
        bookmark = self.setup_bookmark(user=user)

        pages = {
            reverse("linkding:bookmarks.index"): "Bookmarks",
            reverse("linkding:bookmarks.shared"): "Shared bookmarks",
            reverse("linkding:bookmarks.archived"): "Archived bookmarks",
            reverse("linkding:bookmarks.trashed"): "Trash",
            reverse("linkding:bookmarks.new"): "Add bookmark",
            reverse("linkding:bookmarks.edit", args=[bookmark.id]): "Edit bookmark",
        }

        for url, expected_heading in pages.items():
            response = self.client.get(url)
            self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "en")
            self.assertContains(
                response,
                f'<h1 id="main-heading">{expected_heading}',
                html=False,
            )

        index_response = self.client.get(reverse("linkding:bookmarks.index"))
        index_html = index_response.content.decode()
        self.assertIn("Add bookmark", index_html)
        self.assertIn("Bookmarks", index_html)
        self.assertIn("Settings", index_html)
        # 搜索框已换成 <ld-search-autocomplete>，占位文案走自定义属性
        self.assertIn(
            'input-placeholder="Search words, #tags, or type / for conditions"',
            index_html,
        )
        self.assertIn(">Bundles<", index_html)
        self.assertIn(">Tags<", index_html)

    def test_sidebar_summary_uses_english_labels_for_english_profile(self):
        user = self.login_user_with_english_profile()
        today = timezone.localdate()
        # Use 3 distinct days within the current month, with 2 consecutive for streak
        first_day = today.replace(day=1)
        activity_days = [first_day, first_day + timedelta(days=1), first_day + timedelta(days=3)]

        for index, bookmark_day in enumerate(activity_days):
            bookmark_added = timezone.make_aware(
                timezone.datetime(
                    bookmark_day.year,
                    bookmark_day.month,
                    bookmark_day.day,
                    12,
                    0,
                )
            )
            self.setup_bookmark(
                user=user,
                title=f"English summary bookmark {index}",
                added=bookmark_added,
                modified=bookmark_added,
            )

        # Set profile attributes to enable calendar mode, weekdays and details
        user.profile.sum_mode = "calendar"
        user.profile.sum_show_weekdays = True
        user.profile.sum_show_details = True
        user.profile.save()

        response = self.client.get(
            reverse("linkding:bookmarks.index"),
        )

        soup = BeautifulSoup(response.content.decode(), "html.parser")
        summary = soup.select_one("section[ld-sidebar-user-summary]")
        self.assertIsNotNone(summary)
        self.assertEqual(
            summary.select_one(
                "[data-summary-stat='collection-days'] .summary-metric-label"
            ).get_text(strip=True),
            "Days",
        )
        self.assertEqual(
            summary.select_one("[data-summary-collection-toggle]")[
                "data-summary-collection-prefix"
            ],
            "Since",
        )
        self.assertEqual(
            [item.get_text(strip=True) for item in summary.select(".summary-weekday")],
            ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
        )

        activity_summary = summary.select_one("[data-summary-activity-summary]")
        self.assertIsNotNone(activity_summary)
        lead_text = activity_summary.select_one(
            ".summary-activity-summary-lead"
        ).get_text(strip=True)
        # The lead text shows the current period (this week or this month)
        # with date range, verify it uses English and date format
        self.assertIn("(", lead_text)
        self.assertIn(" - ", lead_text)
        self.assertTrue(lead_text.endswith("):"))
        self.assertIn(
            "Bookmarked 3 items, active on 3 days, longest streak 2 days.",
            activity_summary.select_one(".summary-activity-summary-copy").get_text(
                " ", strip=True
            ),
        )

        first_bookmarked_day = summary.select_one(
            f"[data-summary-calendar-day='{activity_days[0].isoformat()}']"
        )
        self.assertIsNotNone(first_bookmarked_day)
        self.assertEqual(
            first_bookmarked_day["title"],
            f"1 bookmark - {activity_days[0].strftime('%Y/%m/%d')}",
        )

    def test_trash_page_filter_labels_are_english(self):
        self.login_user_with_english_profile()

        response = self.client.get(reverse("linkding:bookmarks.trashed"))
        html = response.content.decode()
        soup = BeautifulSoup(html, "html.parser")
        date_filter_options = [
            option.get_text(strip=True)
            for option in soup.select(
                "#date-filter-by-group select[name='date_filter_by'] option"
            )
        ]

        self.assertContains(response, "Date deleted ↑")
        self.assertContains(response, "Date deleted ↓")
        self.assertIn("Date deleted", date_filter_options)
        self.assertNotIn("删除时间 ↑", html)
        self.assertNotIn("删除时间 ↓", html)
        self.assertNotIn(">删除<", html)

    def test_pagination_uses_translated_navigation_labels(self):
        user = self.login_user_with_english_profile()
        self.setup_numbered_bookmarks(61, user=user)

        response = self.client.get(reverse("linkding:bookmarks.index") + "?page=2")

        self.assertContains(response, 'class="page-nav prev"')
        self.assertContains(response, 'class="page-nav next"')
        self.assertNotContains(response, ">上一页<")
        self.assertNotContains(response, ">下一页<")

    def test_bundle_pages_use_english_labels_when_profile_language_is_en(self):
        user = self.login_user_with_english_profile()
        bundle = self.setup_bundle(user=user, name="Test Bundle")

        new_response = self.client.get(reverse("linkding:bundles.new"))
        new_html = new_response.content.decode()
        self.assertContains(
            new_response, '<h1 id="main-heading">New filter</h1>', html=True
        )
        self.assertContains(
            new_response, '<h2 id="preview-heading">Preview</h2>', html=True
        )
        self.assertContains(new_response, "Filter name")
        self.assertContains(new_response, "Search terms")
        self.assertContains(new_response, "Required tags")
        self.assertContains(new_response, "Excluded tags")
        self.assertContains(new_response, 'value="Save"')
        self.assertContains(new_response, ">Cancel<", html=False)
        self.assertNotIn("新增过滤器", new_html)
        self.assertNotIn("过滤器名称", new_html)
        self.assertNotIn("保存", new_html)
        self.assertNotIn("取消", new_html)

        edit_response = self.client.get(
            reverse("linkding:bundles.edit", args=[bundle.id])
        )
        edit_html = edit_response.content.decode()
        self.assertContains(
            edit_response, '<h1 id="main-heading">Edit filter</h1>', html=True
        )
        self.assertNotIn("编辑过滤器", edit_html)

    def test_tag_pages_use_english_labels_when_profile_language_is_en(self):
        user = self.login_user_with_english_profile()
        tag = self.setup_tag(user=user, name="test-tag")

        new_response = self.client.get(reverse("linkding:tags.new"))
        new_html = new_response.content.decode()
        self.assertContains(
            new_response, '<h1 id="main-heading">Add tag</h1>', html=True
        )
        self.assertContains(new_response, "Name")
        self.assertContains(new_response, ">Save<", html=False)
        self.assertContains(new_response, ">Cancel<", html=False)
        self.assertNotIn("名称", new_html)
        self.assertNotIn("保存", new_html)
        self.assertNotIn("取消", new_html)

        edit_response = self.client.get(reverse("linkding:tags.edit", args=[tag.id]))
        edit_html = edit_response.content.decode()
        self.assertContains(
            edit_response, '<h1 id="main-heading">Edit tag</h1>', html=True
        )
        self.assertNotIn("编辑标签", edit_html)
