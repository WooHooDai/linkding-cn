from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from bookmarks.tests_e2e.helpers import LinkdingE2ETestCase


class ConfirmAltActionE2ETestCase(LinkdingE2ETestCase):
    """「删除 → 彻底删除」这类备用动作：必须带动作提交，且只作用于当前行。"""

    def test_row_alt_delete_removes_its_own_row(self):
        first = self.setup_bookmark(title="First")
        second = self.setup_bookmark(title="Second")
        self.setup_bookmark(title="Third")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)

            item = self.locate_bookmark("Second")
            item.hover()
            item.locator('[data-action="trash"]').click()

            popup = page.locator("ld-confirm-popup")
            expect(popup).to_be_visible()
            popup.locator("[data-confirm-toggle]").click()
            popup.locator("[data-confirm-alt]").click()

            toast = page.locator(".toast").filter(has_text="Deleted permanently")
            expect(toast).to_be_visible()
            expect(self.locate_bookmark("Second")).to_have_count(0)
            expect(self.locate_bookmark("First")).to_have_count(1)

        second.refresh_from_db()
        first.refresh_from_db()
        self.assertTrue(second.is_deleted)
        self.assertFalse(first.is_deleted)

    def test_details_modal_alt_delete_removes_bookmark(self):
        bookmark = self.setup_bookmark(title="Target")

        with sync_playwright() as p:
            self.open(reverse("linkding:bookmarks.index"), p)
            modal = self.open_details_modal(bookmark)

            modal.locator('button[data-action="trash"]').click()

            popup = self.page.locator("ld-confirm-popup")
            expect(popup).to_be_visible()
            popup.locator("[data-confirm-toggle]").click()
            popup.locator("[data-confirm-alt]").click()

            expect(self.locate_bookmark("Target")).to_have_count(0)

        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)
