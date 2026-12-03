from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from bookmarks.tests_e2e.helpers import LinkdingE2ETestCase


class SettingsIntegrationsE2ETestCase(LinkdingE2ETestCase):
    def test_create_api_token_modal_is_interactive(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:settings.integrations"), p)

            page.get_by_role("link", name="Create").click()

            modal = page.locator("turbo-frame#api-modal ld-modal")
            expect(modal).to_be_visible()

            token_name = modal.locator("input[name='name']")
            token_name.fill("Playwright Token")
            expect(token_name).to_have_value("Playwright Token")

            modal.get_by_role("link", name="Cancel").click()
            expect(modal).to_be_hidden()
            # 关闭弹窗只是把 frame 清空，地址栏应停留在设置页
            self.assertEqual(
                page.url,
                self.live_server_url + reverse("linkding:settings.integrations"),
            )

    def test_create_api_token_closes_modal_and_shows_new_token(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:settings.integrations"), p)
            page.context.grant_permissions(["clipboard-read", "clipboard-write"])

            page.get_by_role("link", name="Create").click()

            modal = page.locator("turbo-frame#api-modal ld-modal")
            expect(modal).to_be_visible()

            modal.locator("input[name='name']").fill("Playwright Token")
            modal.get_by_role("button", name="Create token").click()

            expect(modal).to_be_hidden()
            token_input = page.locator("#new-token-key")
            expect(token_input).to_be_visible()

            token = token_input.input_value()
            self.assertTrue(token)
            self.assertEqual(page.evaluate("navigator.clipboard.readText()"), token)
            expect(page.locator(".toast-text").first).to_have_text("Copied!")

    def test_should_toggle_bookmarklet_variants(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:settings.integrations"), p)

            server_bookmarklet = page.locator("#bookmarklet-server")
            client_bookmarklet = page.locator("#bookmarklet-client")

            expect(server_bookmarklet).to_be_visible()
            expect(client_bookmarklet).to_be_hidden()

            page.get_by_label("Detect title and description in the browser").check()

            expect(server_bookmarklet).to_be_hidden()
            expect(client_bookmarklet).to_be_visible()
