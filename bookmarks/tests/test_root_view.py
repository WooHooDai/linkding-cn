from urllib.parse import urlencode

from django.test import TestCase
from django.urls import reverse

from bookmarks.models import GlobalSettings, UserProfile
from bookmarks.tests.helpers import BookmarkFactoryMixin


class RootViewTestCase(TestCase, BookmarkFactoryMixin):
    def assertRedirectsToLogin(self, response, next_url):
        # The root view redirects to the bookmarks page, which in turn
        # redirects unauthenticated users to the login page
        self.assertEqual(response.redirect_chain[0], (next_url, 302))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request["PATH_INFO"], "/login/")
        self.assertEqual(response.context["next"], next_url)

    def test_unauthenticated_user_redirect_to_login_by_default(self):
        response = self.client.get(reverse("linkding:root"), follow=True)
        self.assertRedirectsToLogin(response, reverse("linkding:bookmarks.index"))

    def test_unauthenticated_redirect_to_shared_bookmarks_if_configured_in_global_settings(
        self,
    ):
        settings = GlobalSettings.get()
        settings.landing_page = GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS
        settings.save()

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.shared"))

    def test_authenticated_user_always_redirected_to_bookmarks(self):
        self.client.force_login(self.get_or_create_test_user())

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.index"))

        settings = GlobalSettings.get()
        settings.landing_page = GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS
        settings.save()

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.index"))

        settings.landing_page = GlobalSettings.LANDING_PAGE_LOGIN
        settings.save()

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.index"))

    def test_authenticated_user_redirect_retains_query_string(self):
        self.client.force_login(self.get_or_create_test_user())

        query = urlencode({"q": "#china"})
        response = self.client.get(reverse("linkding:root") + "?" + query)
        self.assertRedirects(
            response, reverse("linkding:bookmarks.index") + "?" + query
        )

    def test_unauthenticated_shared_landing_redirect_retains_query_string(self):
        settings = GlobalSettings.get()
        settings.landing_page = GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS
        settings.save()

        query = urlencode({"q": "#china"})
        response = self.client.get(reverse("linkding:root") + "?" + query)
        self.assertRedirects(
            response, reverse("linkding:bookmarks.shared") + "?" + query
        )

    def test_unauthenticated_login_redirect_retains_query_string(self):
        query = urlencode({"q": "#china"})
        response = self.client.get(reverse("linkding:root") + "?" + query, follow=True)
        self.assertRedirectsToLogin(
            response, reverse("linkding:bookmarks.index") + "?" + query
        )

    def set_home_target(self, user, target):
        user.profile.home_target = target
        user.profile.save(update_fields=["home_target"])

    def test_authenticated_user_redirected_to_shared_home_page(self):
        user = self.setup_user(enable_sharing=True)
        self.set_home_target(user, UserProfile.HOME_TARGET_SHARED)
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.shared"))

    def test_shared_home_page_does_not_depend_on_sharing_setting(self):
        # 分享范围只决定自己的书签是否对外可见；他人的分享仍可浏览，
        # 所以关掉分享后自定义主页照旧落在分享书签页
        user = self.setup_user()
        self.set_home_target(user, UserProfile.HOME_TARGET_SHARED)
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.shared"))

    def test_shared_home_page_shows_other_users_bookmarks_when_own_sharing_is_disabled(
        self,
    ):
        user = self.setup_user()
        other_user = self.setup_user(enable_sharing=True)
        self.setup_bookmark(shared=True, user=other_user, title="Shared by other")
        self.set_home_target(user, UserProfile.HOME_TARGET_SHARED)
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Shared by other")

    def test_authenticated_user_redirected_to_highlights_home_page(self):
        user = self.setup_user()
        self.set_home_target(user, UserProfile.HOME_TARGET_HIGHLIGHTS)
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.highlights"))

    def test_authenticated_user_redirected_to_bundle_home_page(self):
        user = self.setup_user()
        bundle = self.setup_bundle(user=user, name="Reading")
        self.set_home_target(
            user, f"{UserProfile.HOME_TARGET_BUNDLE_PREFIX}{bundle.pk}"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(
            response, f"{reverse('linkding:bookmarks.index')}?bundle={bundle.pk}"
        )

    def test_bundle_home_page_falls_back_when_bundle_is_deleted(self):
        user = self.setup_user()
        self.set_home_target(user, f"{UserProfile.HOME_TARGET_BUNDLE_PREFIX}999999")
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.index"))

    def test_bundle_home_page_falls_back_for_other_users_bundle(self):
        user = self.setup_user()
        other_user = self.setup_user()
        bundle = self.setup_bundle(user=other_user, name="Reading")
        self.set_home_target(
            user, f"{UserProfile.HOME_TARGET_BUNDLE_PREFIX}{bundle.pk}"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("linkding:root"))
        self.assertRedirects(response, reverse("linkding:bookmarks.index"))

    def test_query_string_takes_precedence_over_home_page(self):
        user = self.setup_user()
        bundle = self.setup_bundle(user=user, name="Reading")
        self.set_home_target(
            user, f"{UserProfile.HOME_TARGET_BUNDLE_PREFIX}{bundle.pk}"
        )
        self.client.force_login(user)

        query = urlencode({"q": "#china"})
        response = self.client.get(reverse("linkding:root") + "?" + query)
        self.assertRedirects(
            response, reverse("linkding:bookmarks.index") + "?" + query
        )
