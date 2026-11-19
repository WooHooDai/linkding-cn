from django.test import TestCase
from django.urls import reverse
from rest_framework import status

from bookmarks import table_columns
from bookmarks.models import BookmarkBundle
from bookmarks.tests.helpers import BookmarkFactoryMixin, LinkdingApiTestCase


class BundleTableColumnsTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self) -> None:
        self.user = self.get_or_create_test_user()
        self.client.force_login(self.user)
        self.setup_numbered_bookmarks(2)

    def _bundle(self, **kwargs):
        return BookmarkBundle.objects.create(
            owner=self.user, name=kwargs.pop("name", "Table"), view_mode="table", **kwargs
        )

    def _page(self, **params):
        return self.client.get(reverse("linkding:bookmarks.index"), params)

    def test_bundle_columns_override_global(self):
        bundle = self._bundle(
            table_columns=[{"key": "title"}, {"key": "author", "on": False}]
        )

        response = self._page(bundle=bundle.pk)

        self.assertContains(response, f'data-bundle-columns-id="{bundle.pk}"')
        header_keys = self._header_keys(response)
        self.assertIn("title", header_keys)
        self.assertNotIn("author", header_keys)

    def test_bundle_without_columns_follows_global(self):
        bundle = self._bundle()
        self.user.profile.bookmark_table_columns = [
            {"key": "title"},
            {"key": "desc"},
        ]
        self.user.profile.save()

        response = self._page(bundle=bundle.pk)

        self.assertNotContains(response, "data-bundle-columns-id")
        self.assertIn("desc", self._header_keys(response))

    def test_editing_in_bundle_scope_leaves_global_profile_alone(self):
        self.user.profile.bookmark_table_columns = [{"key": "title"}, {"key": "desc"}]
        self.user.profile.save()
        bundle = self._bundle(table_columns=[{"key": "title"}, {"key": "author"}])

        self._page(bundle=bundle.pk)

        self.user.profile.refresh_from_db()
        self.assertEqual(
            [c["key"] for c in self.user.profile.bookmark_table_columns],
            ["title", "desc"],
        )

    def test_form_saves_columns_on_the_bundle(self):
        bundle = self.setup_bundle(name="Saved")
        payload = [{"key": "title"}, {"key": "notes"}]

        response = self.client.post(
            reverse("linkding:bundles.edit", args=[bundle.id]),
            {"name": "Saved", "table_columns": self._json(payload)},
        )

        self.assertRedirects(response, reverse("linkding:bundles.index"))
        bundle.refresh_from_db()
        self.assertEqual([c["key"] for c in bundle.table_columns], ["title", "notes"])

    def test_form_empty_columns_means_follow_global(self):
        bundle = self.setup_bundle(name="Follow")
        bundle.table_columns = [{"key": "title"}, {"key": "notes"}]
        bundle.save()

        self.client.post(
            reverse("linkding:bundles.edit", args=[bundle.id]),
            {"name": "Follow", "table_columns": ""},
        )

        bundle.refresh_from_db()
        self.assertEqual(bundle.table_columns, [])

    def test_preview_toolbar_edits_a_draft_field(self):
        bundle = self._bundle(filters_enabled=True, all_tags="")
        response = self.client.get(reverse("linkding:bundles.edit", args=[bundle.id]))

        self.assertContains(response, "data-columns-draft")
        self.assertContains(response, 'id="bundle-table-columns-input"')

    def _header_keys(self, response):
        html = response.content.decode()
        marker = "table-header-list"
        tail = html[html.index(marker) :]
        return [
            key
            for key in table_columns.COLUMN_KEYS
            if f'data-key="{key}"' in tail[: tail.index("table-body-scroll")]
        ]

    def _json(self, payload):
        import json

        return json.dumps(payload)


class BundleTableColumnsApiTestCase(LinkdingApiTestCase, BookmarkFactoryMixin):
    def test_patch_bundle_table_columns(self):
        self.authenticate()
        bundle = self.setup_bundle(name="Music")

        url = reverse("linkding:bundle-detail", kwargs={"pk": bundle.id})
        response = self.patch(
            url,
            {"table_columns": [{"key": "title"}, {"key": "status", "on": False}]},
            expected_status_code=status.HTTP_200_OK,
        )

        self.assertEqual(
            [c["key"] for c in response.data["table_columns"]], ["title", "status"]
        )
        bundle.refresh_from_db()
        self.assertEqual([c["key"] for c in bundle.table_columns], ["title", "status"])
        self.assertIs(bundle.table_columns[1]["on"], False)
