from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from bookmarks.tests.helpers import BookmarkFactoryMixin


class ReaderUnavailableViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.owner = self.get_or_create_test_user()
        self.owner.profile.enable_sharing = True
        self.owner.profile.save()

        self.other_user = User.objects.create_user(
            "otheruser", "otheruser@example.com", "password123"
        )
        self.client.force_login(self.other_user)

    def test_injects_context_aware_bookmarks_index_url(self):
        bookmark = self.setup_bookmark(shared=True, user=self.owner)

        response = self.client.get(
            reverse("linkding:bookmarks.read", args=[bookmark.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="reader-bookmarks-index-url"')
        self.assertContains(response, reverse("linkding:bookmarks.index"))
