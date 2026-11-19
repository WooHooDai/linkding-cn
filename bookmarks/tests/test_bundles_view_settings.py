from django.test import TestCase
from django.urls import reverse

from bookmarks.models import BookmarkBundle
from bookmarks.tests.helpers import BookmarkFactoryMixin


class BundleViewSettingsTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)

    def _get_bookmarks_page(self, **params):
        return self.client.get(reverse("linkding:bookmarks.index"), params)

    def test_clear_filter_button_only_shown_for_selected_bundle(self):
        bundle = BookmarkBundle.objects.create(owner=self.user, name="Sports")

        selected = self._get_bookmarks_page(bundle=bundle.pk)
        unselected = self._get_bookmarks_page()

        self.assertContains(selected, "section-clear-bundle")
        self.assertNotContains(unselected, "section-clear-bundle")

    def test_custom_icon_marks_emoji_and_text_glyphs_differently(self):
        text = BookmarkBundle.objects.create(owner=self.user, name="Text", icon="A")
        text_page = self._get_bookmarks_page(bundle=text.pk)
        self.assertContains(text_page, "bundle-icon-glyph")
        self.assertNotContains(text_page, "bundle-icon-slot is-emoji")

        emoji = BookmarkBundle.objects.create(owner=self.user, name="Emoji", icon="🎵")
        emoji_page = self._get_bookmarks_page(bundle=emoji.pk)
        self.assertContains(emoji_page, "bundle-icon-slot is-emoji")
