from django.test import TestCase
from django.urls import reverse

from bookmarks.models import ApiToken, FeedToken
from bookmarks.tests.helpers import BookmarkFactoryMixin, HtmlTestMixin


class SettingsIntegrationsViewTestCase(TestCase, BookmarkFactoryMixin, HtmlTestMixin):
    def setUp(self) -> None:
        user = self.get_or_create_test_user()
        self.client.force_login(user)

    def test_should_render_successfully(self):
        response = self.client.get(reverse("linkding:settings.integrations"))

        self.assertEqual(response.status_code, 200)

    def test_should_check_authentication(self):
        self.client.logout()
        response = self.client.get(
            reverse("linkding:settings.integrations"), follow=True
        )

        self.assertRedirects(
            response,
            reverse("login") + "?next=" + reverse("linkding:settings.integrations"),
        )

    def test_create_api_token(self):
        response = self.client.post(
            reverse("linkding:settings.integrations.create_api_token"),
            {"name": "My Test Token"},
        )

        self.assertRedirects(response, reverse("linkding:settings.integrations"))
        self.assertEqual(ApiToken.objects.count(), 1)
        token = ApiToken.objects.first()
        self.assertEqual(token.user, self.user)
        self.assertEqual(token.name, "My Test Token")

    def test_create_api_token_turbo_post_updates_section_and_closes_modal(self):
        response = self.client.post(
            reverse("linkding:settings.integrations.create_api_token"),
            {"name": "My Turbo Token"},
            HTTP_ACCEPT="text/vnd.turbo-stream.html",
            HTTP_TURBO_FRAME="api-modal",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/vnd.turbo-stream.html")
        content = response.content.decode()
        self.assertIn('target="api-section"', content)
        self.assertIn('target="api-modal"', content)
        self.assertIn('id="new-token-key"', content)

    def test_create_api_token_modal_posts_into_modal_frame(self):
        response = self.client.get(
            reverse("linkding:settings.integrations.create_api_token"),
            HTTP_TURBO_FRAME="api-modal",
        )
        soup = self.make_soup(response.content.decode())

        form = soup.find("form")
        self.assertEqual(form.get("data-turbo-frame"), "api-modal")

    def test_create_api_token_turbo_post_does_not_keep_key_for_later_page_loads(self):
        response = self.client.post(
            reverse("linkding:settings.integrations.create_api_token"),
            {"name": "My Turbo Token"},
            HTTP_ACCEPT="text/vnd.turbo-stream.html",
            HTTP_TURBO_FRAME="api-modal",
        )
        token = ApiToken.objects.first()
        self.assertContains(response, token.key)

        # 令牌只在流式响应里出现一次，后续整页加载不能再从 session 里翻出来
        response = self.client.get(reverse("linkding:settings.integrations"))
        self.assertNotContains(response, token.key)

    def test_create_api_token_with_empty_name(self):
        self.client.post(
            reverse("linkding:settings.integrations.create_api_token"),
            {"name": ""},
        )

        self.assertEqual(ApiToken.objects.count(), 1)
        token = ApiToken.objects.first()
        self.assertEqual(token.name, "API Token")

    def test_create_api_token_shows_key_once(self):
        self.client.post(
            reverse("linkding:settings.integrations.create_api_token"),
            {"name": "My Token"},
        )

        response = self.client.get(reverse("linkding:settings.integrations"))
        token = ApiToken.objects.first()
        self.assertContains(response, token.key)

        response = self.client.get(reverse("linkding:settings.integrations"))
        self.assertNotContains(response, token.key)

    def test_delete_api_token(self):
        token = self.setup_api_token(name="To Delete")

        response = self.client.post(
            reverse("linkding:settings.integrations.delete_api_token"),
            {"token_id": token.id},
        )

        self.assertRedirects(response, reverse("linkding:settings.integrations"))
        self.assertEqual(ApiToken.objects.count(), 0)

    def test_delete_api_token_wrong_user(self):
        other_user = self.setup_user(name="other")
        token = self.setup_api_token(user=other_user, name="Other Token")

        response = self.client.post(
            reverse("linkding:settings.integrations.delete_api_token"),
            {"token_id": token.id},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(ApiToken.objects.count(), 1)

    def test_list_api_tokens(self):
        self.setup_api_token(name="Token 1")
        self.setup_api_token(name="Token 2")

        other_user = self.setup_user(name="other")
        self.setup_api_token(user=other_user, name="Other Token")

        response = self.client.get(reverse("linkding:settings.integrations"))
        soup = self.make_soup(response.content.decode())

        section = soup.find("turbo-frame", id="api-section")
        table = section.find("table")
        rows = table.find_all("tr")

        self.assertEqual(len(rows), 3)

        first_row_cells = rows[1].find_all("td")
        self.assertEqual(first_row_cells[0].get_text(strip=True), "Token 2")
        self.assertTrue(first_row_cells[1].get_text(strip=True))

        second_row_cells = rows[2].find_all("td")
        self.assertEqual(second_row_cells[0].get_text(strip=True), "Token 1")
        self.assertTrue(second_row_cells[1].get_text(strip=True))

    def test_should_generate_feed_token_if_not_exists(self):
        self.assertEqual(FeedToken.objects.count(), 0)

        self.client.get(reverse("linkding:settings.integrations"))

        self.assertEqual(FeedToken.objects.count(), 1)
        token = FeedToken.objects.first()
        self.assertEqual(token.user, self.user)

    def test_should_not_generate_feed_token_if_exists(self):
        FeedToken.objects.get_or_create(user=self.user)
        self.assertEqual(FeedToken.objects.count(), 1)

        self.client.get(reverse("linkding:settings.integrations"))

        self.assertEqual(FeedToken.objects.count(), 1)

    def test_should_display_feed_urls(self):
        response = self.client.get(reverse("linkding:settings.integrations"))
        html = response.content.decode()

        token = FeedToken.objects.first()
        soup = self.make_soup(html)
        links = {
            link.get("href"): link.get_text(strip=True)
            for link in soup.select("#settings-rss a")
        }

        self.assertEqual(links[f"/feeds/{token.key}/all"], "All bookmarks")
        self.assertEqual(links[f"/feeds/{token.key}/unread"], "Unread bookmarks")
        self.assertEqual(links[f"/feeds/{token.key}/shared"], "Shared bookmarks")
        self.assertEqual(links["/feeds/shared"], "Public shared bookmarks")

    def test_should_render_both_bookmarklet_variants(self):
        response = self.client.get(reverse("linkding:settings.integrations"))
        html = response.content.decode()

        self.assertContains(response, 'name="bookmarklet-type"')
        self.assertContains(response, 'id="bookmarklet-server"')
        self.assertContains(response, 'id="bookmarklet-client"')
        self.assertIn("&title=", html)
        self.assertIn("&description=", html)
