import datetime
import io
import urllib.parse
from unittest.mock import ANY, patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

import bookmarks.services.bookmarks
from bookmarks import queries
from bookmarks.api.serializers import BookmarkSerializer
from bookmarks.models import Bookmark, BookmarkAsset, BookmarkSearch, UserProfile
from bookmarks.services import website_loader
from bookmarks.services import tasks
from bookmarks.services.website_loader import WebsiteMetadata
from bookmarks.tests.helpers import BookmarkFactoryMixin, LinkdingApiTestCase
from bookmarks.utils import app_version


class BookmarksApiTestCase(LinkdingApiTestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.mock_assets_upload_snapshot_patcher = patch(
            "bookmarks.services.assets.upload_snapshot",
        )
        self.mock_assets_upload_snapshot = (
            self.mock_assets_upload_snapshot_patcher.start()
        )
        self.mock_load_favicon_patcher = patch(
            "bookmarks.services.bookmarks.tasks.load_favicon"
        )
        self.mock_load_favicon = self.mock_load_favicon_patcher.start()
        self.mock_create_html_snapshot_patcher = patch(
            "bookmarks.services.bookmarks.tasks.create_html_snapshot"
        )
        self.mock_create_html_snapshot = (
            self.mock_create_html_snapshot_patcher.start()
        )

    def tearDown(self):
        self.mock_assets_upload_snapshot_patcher.stop()
        self.mock_load_favicon_patcher.stop()
        self.mock_create_html_snapshot_patcher.stop()

    def authenticate(self):
        self.api_token = self.setup_api_token()
        self.client.credentials(HTTP_AUTHORIZATION="Token " + self.api_token.key)

    def assertBookmarkListEqual(self, data_list, bookmarks):
        expectations = []
        request_factory = APIRequestFactory()
        for bookmark in bookmarks:
            request = request_factory.get("/")
            request.user = bookmark.owner
            expectation = BookmarkSerializer(
                bookmark,
                context={"request": request, "user": bookmark.owner},
            ).data
            expectation["tag_names"].sort(key=str.lower)
            expectations.append(expectation)

        for data in data_list:
            data["tag_names"].sort(key=str.lower)

        self.assertCountEqual(data_list, expectations)

    def test_list_bookmarks(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(5)

        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_with_more_details(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(
            5,
            with_tags=True,
            with_web_archive_snapshot_url=True,
            with_preview_image_file=True,
        )

        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_returns_none_for_website_title_and_description(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        bookmark.website_title = "Website title"
        bookmark.website_description = "Website description"
        bookmark.save()

        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertIsNone(response.data["results"][0]["website_title"])
        self.assertIsNone(response.data["results"][0]["website_description"])

    def test_list_bookmarks_does_not_return_archived_bookmarks(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(5)
        self.setup_numbered_bookmarks(5, archived=True)

        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_should_filter_by_query(self):
        self.authenticate()
        search_value = self.get_random_string()
        bookmarks = self.setup_numbered_bookmarks(5, prefix=search_value)
        self.setup_numbered_bookmarks(5)

        response = self.get(
            reverse("linkding:bookmark-list") + "?q=" + search_value,
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_should_filter_by_bundle(self):
        self.authenticate()
        search_value = self.get_random_string()
        bookmarks = self.setup_numbered_bookmarks(5, prefix=search_value)
        self.setup_numbered_bookmarks(5)
        bundle = self.setup_bundle(search=search_value)

        response = self.get(
            reverse("linkding:bookmark-list") + f"?bundle={bundle.id}",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_filter_unread(self):
        self.authenticate()
        unread_bookmarks = self.setup_numbered_bookmarks(5, prefix="Unread Bookmark", unread=True)
        read_bookmarks = self.setup_numbered_bookmarks(5, prefix="Read Bookmark", unread=False)

        # Filter off
        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertBookmarkListEqual(
            response.data["results"], unread_bookmarks + read_bookmarks
        )

        # Filter shared
        response = self.get(
            reverse("linkding:bookmark-list") + "?unread=yes",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], unread_bookmarks)

        # Filter unshared
        response = self.get(
            reverse("linkding:bookmark-list") + "?unread=no",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], read_bookmarks)

    def test_list_bookmarks_filter_shared(self):
        self.authenticate()
        unshared_bookmarks = self.setup_numbered_bookmarks(5)
        shared_bookmarks = self.setup_numbered_bookmarks(5, shared=True)

        # Filter off
        response = self.get(
            reverse("linkding:bookmark-list"), expected_status_code=status.HTTP_200_OK
        )
        self.assertBookmarkListEqual(
            response.data["results"], unshared_bookmarks + shared_bookmarks
        )

        # Filter shared
        response = self.get(
            reverse("linkding:bookmark-list") + "?shared=yes",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], shared_bookmarks)

        # Filter unshared
        response = self.get(
            reverse("linkding:bookmark-list") + "?shared=no",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], unshared_bookmarks)

    def test_list_bookmarks_should_respect_sort(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(5)
        bookmarks.reverse()

        response = self.get(
            reverse("linkding:bookmark-list") + "?sort=title_desc",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_bookmarks_should_respect_random_sort(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(5)

        response = self.get(
            reverse("linkding:bookmark-list") + "?sort=random",
            expected_status_code=status.HTTP_200_OK,
        )
        result_bookmarks = response.data["results"]

        # 验证返回的书签数量正确
        self.assertEqual(len(result_bookmarks), len(bookmarks))

        # 验证所有书签都被返回（内容相同，顺序可能不同）
        self.assertBookmarkListEqual(result_bookmarks, bookmarks)

    def test_list_archived_bookmarks_does_not_return_unarchived_bookmarks(self):
        self.authenticate()
        self.setup_numbered_bookmarks(5)
        archived_bookmarks = self.setup_numbered_bookmarks(5, archived=True)

        response = self.get(
            reverse("linkding:bookmark-archived"),
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], archived_bookmarks)

    def test_list_archived_bookmarks_with_more_details(self):
        self.authenticate()
        archived_bookmarks = self.setup_numbered_bookmarks(
            5,
            archived=True,
            with_tags=True,
            with_web_archive_snapshot_url=True,
            with_preview_image_file=True,
        )

        response = self.get(
            reverse("linkding:bookmark-archived"),
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], archived_bookmarks)

    def test_list_archived_bookmarks_should_filter_by_query(self):
        self.authenticate()
        search_value = self.get_random_string()
        archived_bookmarks = self.setup_numbered_bookmarks(
            5, archived=True, prefix=search_value
        )
        self.setup_numbered_bookmarks(5, archived=True)

        response = self.get(
            reverse("linkding:bookmark-archived") + "?q=" + search_value,
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], archived_bookmarks)

    def test_list_archived_bookmarks_should_filter_by_bundle(self):
        self.authenticate()
        search_value = self.get_random_string()
        archived_bookmarks = self.setup_numbered_bookmarks(
            5, archived=True, prefix=search_value
        )
        self.setup_numbered_bookmarks(5, archived=True)
        bundle = self.setup_bundle(search=search_value)

        response = self.get(
            reverse("linkding:bookmark-archived") + f"?bundle={bundle.id}",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], archived_bookmarks)

    def test_list_archived_bookmarks_should_respect_sort(self):
        self.authenticate()
        bookmarks = self.setup_numbered_bookmarks(5, archived=True)
        bookmarks.reverse()

        response = self.get(
            reverse("linkding:bookmark-archived") + "?sort=title_desc",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_list_shared_bookmarks(self):
        self.authenticate()

        user1 = self.setup_user(enable_sharing=True)
        user2 = self.setup_user(enable_sharing=True)
        user3 = self.setup_user(enable_sharing=True)
        user4 = self.setup_user(enable_sharing=False)
        shared_bookmarks = [
            self.setup_bookmark(shared=True, user=user1),
            self.setup_bookmark(shared=True, user=user2),
            self.setup_bookmark(shared=True, user=user3),
        ]
        # Unshared bookmarks
        self.setup_bookmark(shared=False, user=user1)
        self.setup_bookmark(shared=False, user=user2)
        self.setup_bookmark(shared=False, user=user3)
        self.setup_bookmark(shared=True, user=user4)

        response = self.get(
            reverse("linkding:bookmark-shared"),
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], shared_bookmarks)

    def test_list_shared_bookmarks_with_more_details(self):
        self.authenticate()

        other_user = self.setup_user(enable_sharing=True)
        shared_bookmarks = self.setup_numbered_bookmarks(
            5,
            shared=True,
            user=other_user,
            with_tags=True,
            with_web_archive_snapshot_url=True,
            with_preview_image_file=True,
        )

        response = self.get(
            reverse("linkding:bookmark-shared"),
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], shared_bookmarks)

    def test_list_only_publicly_shared_bookmarks_when_not_logged_in(self):
        user1 = self.setup_user(enable_sharing=True, enable_public_sharing=True)
        user2 = self.setup_user(enable_sharing=True)

        shared_bookmarks = [
            self.setup_bookmark(shared=True, user=user1),
            self.setup_bookmark(shared=True, user=user1),
        ]
        self.setup_bookmark(shared=True, user=user2)
        self.setup_bookmark(shared=True, user=user2)

        response = self.get(
            reverse("linkding:bookmark-shared"),
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], shared_bookmarks)

    def test_list_shared_bookmarks_should_filter_by_query_and_user(self):
        self.authenticate()

        # Search by query
        user1 = self.setup_user(enable_sharing=True)
        user2 = self.setup_user(enable_sharing=True)
        user3 = self.setup_user(enable_sharing=True)
        expected_bookmarks = [
            self.setup_bookmark(title="searchvalue", shared=True, user=user1),
            self.setup_bookmark(title="searchvalue", shared=True, user=user2),
            self.setup_bookmark(title="searchvalue", shared=True, user=user3),
        ]
        (self.setup_bookmark(shared=True, user=user1),)
        (self.setup_bookmark(shared=True, user=user2),)
        (self.setup_bookmark(shared=True, user=user3),)

        response = self.get(
            reverse("linkding:bookmark-shared") + "?q=searchvalue",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], expected_bookmarks)

        # Search by user
        user_search_user = self.setup_user(enable_sharing=True)
        expected_bookmarks = [
            self.setup_bookmark(shared=True, user=user_search_user),
            self.setup_bookmark(shared=True, user=user_search_user),
            self.setup_bookmark(shared=True, user=user_search_user),
        ]
        response = self.get(
            reverse("linkding:bookmark-shared") + "?user=" + user_search_user.username,
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], expected_bookmarks)

        # Search by query and user
        combined_search_user = self.setup_user(enable_sharing=True)
        expected_bookmarks = [
            self.setup_bookmark(
                title="searchvalue", shared=True, user=combined_search_user
            ),
            self.setup_bookmark(
                title="searchvalue", shared=True, user=combined_search_user
            ),
            self.setup_bookmark(
                title="searchvalue", shared=True, user=combined_search_user
            ),
        ]
        response = self.get(
            reverse("linkding:bookmark-shared")
            + "?q=searchvalue&user="
            + combined_search_user.username,
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], expected_bookmarks)

    def test_list_shared_bookmarks_should_respect_sort(self):
        self.authenticate()
        user = self.setup_user(enable_sharing=True)
        bookmarks = self.setup_numbered_bookmarks(5, shared=True, user=user)
        bookmarks.reverse()

        response = self.get(
            reverse("linkding:bookmark-shared") + "?sort=title_desc",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertBookmarkListEqual(response.data["results"], bookmarks)

    def test_create_bookmark(self):
        self.authenticate()

        data = {
            "url": "https://example.com/",
            "title": "Test title",
            "description": "Test description",
            "notes": "Test notes",
            "is_archived": False,
            "unread": False,
            "shared": False,
            "tag_names": ["tag1", "tag2"],
        }
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.url, data["url"])
        self.assertEqual(bookmark.title, data["title"])
        self.assertEqual(bookmark.description, data["description"])
        self.assertEqual(bookmark.notes, data["notes"])
        self.assertFalse(bookmark.is_archived, data["is_archived"])
        self.assertFalse(bookmark.unread, data["unread"])
        self.assertFalse(bookmark.shared, data["shared"])
        self.assertEqual(bookmark.tags.count(), 2)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][0]).count(), 1)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][1]).count(), 1)

    def test_create_bookmark_accepts_empty_preview_image_url(self):
        """客户端可能用空串表示「没有预览图」，不应因此 400。"""
        self.authenticate()

        data = {
            "url": "https://example.com/empty-preview",
            "preview_image_remote_url": "",
        }
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.preview_image_remote_url, "")

    def test_create_bookmark_enhances_with_metadata_by_default(self):
        self.authenticate()

        data = {"url": "https://example.com/"}
        with patch.object(website_loader, "load_website_metadata") as mock_load:
            mock_load.return_value = WebsiteMetadata(
                url="https://example.com/",
                title="Website title",
                description="Website description",
                preview_image=None,
            )
            self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.title, "Website title")
        self.assertEqual(bookmark.description, "Website description")

    def test_create_bookmark_does_not_enhance_with_metadata_if_scraping_is_disabled(
        self,
    ):
        self.authenticate()

        data = {"url": "https://example.com/"}
        with patch.object(website_loader, "load_website_metadata") as mock_load:
            mock_load.return_value = WebsiteMetadata(
                url="https://example.com/",
                title="Website title",
                description="Website description",
                preview_image=None,
            )
            self.post(
                reverse("linkding:bookmark-list") + "?disable_scraping",
                data,
                status.HTTP_201_CREATED,
            )
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.title, "")
        self.assertEqual(bookmark.description, "")

    def test_create_bookmark_can_schedule_preferred_async_metadata_enrichment(self):
        self.authenticate()

        data = {"url": "https://example.com/"}
        with (
            patch.object(
                website_loader, "load_website_metadata"
            ) as mock_load_website_metadata,
            patch(
                "bookmarks.services.bookmarks.tasks.schedule_metadata_enrichment"
            ) as mock_schedule_metadata_enrichment,
        ):
            self.post(
                reverse("linkding:bookmark-list") + "?prefer_async_metadata=true",
                data,
                status.HTTP_201_CREATED,
            )

        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.title, "")
        self.assertEqual(bookmark.description, "")
        mock_load_website_metadata.assert_not_called()
        mock_schedule_metadata_enrichment.assert_called_once_with(bookmark, priority=tasks.PRIORITY_NEW_BOOKMARK)

    def test_create_bookmark_schedules_background_enrichment_on_retryable_failure(self):
        self.authenticate()

        data = {"url": "https://example.com/"}
        with (
            patch.object(
                website_loader,
                "load_website_metadata",
                side_effect=website_loader.RetryableMetadataError("boom"),
            ) as mock_load_website_metadata,
            patch(
                "bookmarks.api.serializers.tasks.schedule_metadata_enrichment"
            ) as mock_schedule_metadata_enrichment,
        ):
            self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)

        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.title, "")
        self.assertEqual(bookmark.description, "")
        mock_load_website_metadata.assert_called_once()
        mock_schedule_metadata_enrichment.assert_called_once_with(bookmark)

    def test_create_bookmark_creates_html_snapshot_by_default(self):
        self.authenticate()

        with patch.object(
            bookmarks.services.bookmarks,
            "create_bookmark",
            wraps=bookmarks.services.bookmarks.create_bookmark,
        ) as mock_create_bookmark:
            data = {"url": "https://example.com/"}
            self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)

            mock_create_bookmark.assert_called_with(
                ANY,
                "",
                self.get_or_create_test_user(),
                disable_html_snapshot=False,
                schedule_metadata_enrichment=False,
                disable_auto_tags=False,
            )

    def test_create_bookmark_does_not_create_html_snapshot_if_disabled(self):
        self.authenticate()

        with patch.object(
            bookmarks.services.bookmarks,
            "create_bookmark",
            wraps=bookmarks.services.bookmarks.create_bookmark,
        ) as mock_create_bookmark:
            data = {"url": "https://example.com/"}
            self.post(
                reverse("linkding:bookmark-list") + "?disable_html_snapshot",
                data,
                status.HTTP_201_CREATED,
            )

            mock_create_bookmark.assert_called_with(
                ANY,
                "",
                self.get_or_create_test_user(),
                disable_html_snapshot=True,
                schedule_metadata_enrichment=False,
                disable_auto_tags=False,
            )

    def test_create_bookmark_with_disable_auto_tags_keeps_submitted_tags(self):
        """客户端已含规则标签时，服务端不再补一遍。"""
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = "example tag1"
        profile.save()

        data = {"url": "https://example.com/", "tag_names": ["mine"]}
        self.post(
            reverse("linkding:bookmark-list") + "?disable_auto_tags",
            data,
            status.HTTP_201_CREATED,
        )

        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(sorted(bookmark.tag_names), ["mine"])

    def test_create_snapshot_returns_conflict_when_automatic_snapshots_disabled(self):
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.enable_automatic_html_snapshots = False
        profile.save()

        bookmark = self.setup_bookmark(url="https://example.com/")
        url = reverse("linkding:bookmark-create-snapshot", args=[bookmark.id])
        response = self.client.post(url)
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_create_snapshot_is_idempotent_when_snapshot_exists(self):
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.enable_automatic_html_snapshots = True
        profile.save()

        bookmark = self.setup_bookmark(url="https://example.com/")
        BookmarkAsset.objects.create(
            bookmark=bookmark,
            asset_type=BookmarkAsset.TYPE_SNAPSHOT,
            status=BookmarkAsset.STATUS_COMPLETE,
            display_name="existing",
            content_type="text/html",
        )

        url = reverse("linkding:bookmark-create-snapshot", args=[bookmark.id])
        response = self.client.post(url)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

    def test_patch_bookmark_with_disable_auto_tags_does_not_merge_rule_tags(self):
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = "example tag1"
        profile.save()

        tag = self.setup_tag(name="mine")
        bookmark = self.setup_bookmark(url="https://example.com/", tags=[tag])
        self.patch(
            reverse("linkding:bookmark-detail", args=[bookmark.id]) + "?disable_auto_tags",
            {"title": "new title"},
        )

        bookmark.refresh_from_db()
        self.assertEqual(bookmark.title, "new title")
        self.assertEqual(sorted(bookmark.tag_names), ["mine"])

    def test_create_bookmark_with_same_url_updates_existing_bookmark(self):
        self.authenticate()

        original_bookmark = self.setup_bookmark()
        data = {
            "url": original_bookmark.url,
            "title": "Updated title",
            "description": "Updated description",
            "notes": "Updated notes",
            "unread": True,
            "shared": True,
            "is_archived": True,
            "tag_names": ["tag1", "tag2"],
        }
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.id, original_bookmark.id)
        self.assertEqual(bookmark.url, data["url"])
        self.assertEqual(bookmark.title, data["title"])
        self.assertEqual(bookmark.description, data["description"])
        self.assertEqual(bookmark.notes, data["notes"])
        # Saving a duplicate bookmark should not modify archive flag - right?
        self.assertFalse(bookmark.is_archived)
        self.assertEqual(bookmark.unread, data["unread"])
        self.assertEqual(bookmark.shared, data["shared"])
        self.assertEqual(bookmark.tags.count(), 2)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][0]).count(), 1)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][1]).count(), 1)

    def test_create_bookmark_replaces_whitespace_in_tag_names(self):
        self.authenticate()

        data = {
            "url": "https://example.com/",
            "title": "Test title",
            "description": "Test description",
            "tag_names": ["tag 1", "tag 2"],
        }
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        tag_names = [tag.name for tag in bookmark.tags.all()]
        self.assertListEqual(tag_names, ["tag-1", "tag-2"])

    def test_create_bookmark_minimal_payload(self):
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.default_mark_unread = False
        profile.save()

        data = {"url": "https://example.com/"}
        self.post(
            reverse("linkding:bookmark-list") + "?disable_scraping",
            data,
            status.HTTP_201_CREATED,
        )

        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(data["url"], bookmark.url)
        self.assertEqual("", bookmark.title)
        self.assertEqual("", bookmark.description)
        self.assertEqual("", bookmark.notes)
        self.assertFalse(bookmark.is_archived)
        self.assertFalse(bookmark.unread)
        self.assertFalse(bookmark.shared)
        self.assertBookmarkListEqual([], bookmark.tag_names)

    def test_create_archived_bookmark(self):
        self.authenticate()

        data = {
            "url": "https://example.com/",
            "title": "Test title",
            "description": "Test description",
            "is_archived": True,
            "tag_names": ["tag1", "tag2"],
        }
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.url, data["url"])
        self.assertEqual(bookmark.title, data["title"])
        self.assertEqual(bookmark.description, data["description"])
        self.assertTrue(bookmark.is_archived)
        self.assertEqual(bookmark.tags.count(), 2)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][0]).count(), 1)
        self.assertEqual(bookmark.tags.filter(name=data["tag_names"][1]).count(), 1)

    def test_create_bookmark_is_not_archived_by_default(self):
        self.authenticate()

        data = {"url": "https://example.com/"}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertFalse(bookmark.is_archived)

    def test_create_unread_bookmark(self):
        self.authenticate()

        data = {"url": "https://example.com/", "unread": True}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertTrue(bookmark.unread)

    def test_create_bookmark_is_not_unread_by_default(self):
        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.default_mark_unread = False
        profile.save()

        data = {"url": "https://example.com/"}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertFalse(bookmark.unread)

    def test_create_shared_bookmark(self):
        self.authenticate()

        data = {"url": "https://example.com/", "shared": True}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertTrue(bookmark.shared)

    def test_create_bookmark_is_not_shared_by_default(self):
        self.authenticate()

        data = {"url": "https://example.com/"}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertFalse(bookmark.shared)

    def test_create_bookmark_should_add_tags_from_auto_tagging(self):
        tag1 = self.setup_tag()
        tag2 = self.setup_tag()

        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = f"example.com {tag2.name}"
        profile.save()

        data = {"url": "https://example.com/", "tag_names": [tag1.name]}
        self.post(reverse("linkding:bookmark-list"), data, status.HTTP_201_CREATED)
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertCountEqual(bookmark.tags.all(), [tag1, tag2])

    def test_create_bookmark_should_set_default_dates(self):
        self.authenticate()

        with patch("bookmarks.services.bookmarks.timezone.now") as mock_now:
            fixed_time = timezone.make_aware(datetime.datetime(2024, 1, 15, 12, 0, 0))
            mock_now.return_value = fixed_time

            data = {"url": "https://example.com/"}
            self.post(
                reverse("linkding:bookmark-list") + "?disable_scraping",
                data,
                status.HTTP_201_CREATED,
            )
            bookmark = Bookmark.objects.get(url=data["url"])
            self.assertEqual(bookmark.date_added, fixed_time)
            self.assertEqual(bookmark.date_modified, fixed_time)

    def test_create_bookmark_with_date_added(self):
        self.authenticate()

        date1 = timezone.now() - datetime.timedelta(days=30)
        data = {"url": "https://example.com/", "date_added": date1.isoformat()}
        self.post(
            reverse("linkding:bookmark-list") + "?disable_scraping",
            data,
            status.HTTP_201_CREATED,
        )
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.date_added.isoformat(), date1.isoformat())

    def test_create_bookmark_with_date_modified(self):
        self.authenticate()

        date1 = timezone.now() - datetime.timedelta(days=15)
        data = {"url": "https://example.com/", "date_modified": date1.isoformat()}
        self.post(
            reverse("linkding:bookmark-list") + "?disable_scraping",
            data,
            status.HTTP_201_CREATED,
        )
        bookmark = Bookmark.objects.get(url=data["url"])
        self.assertEqual(bookmark.date_modified.isoformat(), date1.isoformat())

    def test_get_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        response = self.get(url, expected_status_code=status.HTTP_200_OK)
        self.assertBookmarkListEqual([response.data], [bookmark])

    def test_get_bookmark_with_more_details(self):
        self.authenticate()
        tag1 = self.setup_tag()
        bookmark = self.setup_bookmark(
            web_archive_snapshot_url="https://web.archive.org/web/1/",
            tags=[tag1],
        )

        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        response = self.get(url, expected_status_code=status.HTTP_200_OK)
        self.assertBookmarkListEqual([response.data], [bookmark])

    def test_get_bookmark_returns_fallback_webarchive_url(self):
        self.authenticate()
        bookmark = self.setup_bookmark(
            web_archive_snapshot_url="",
            url="https://example.com/",
            added=timezone.datetime(2023, 8, 11, 21, 45, 11, tzinfo=datetime.UTC),
        )

        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        response = self.get(url, expected_status_code=status.HTTP_200_OK)
        self.assertEqual(
            response.data["web_archive_snapshot_url"],
            "https://web.archive.org/web/20230811214511/https://example.com/",
        )

    def test_update_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {"url": "https://example.com/updated"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(updated_bookmark.url, data["url"])

    def test_update_bookmark_ignores_readonly_fields(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {
            "url": "https://example.com/updated",
            "web_archive_snapshot_url": "test",
            "website_title": "test",
            "website_description": "test",
        }
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(data["url"], updated_bookmark.url)
        self.assertNotEqual(
            data["web_archive_snapshot_url"], updated_bookmark.web_archive_snapshot_url
        )
        self.assertNotEqual(data["website_title"], updated_bookmark.website_title)
        self.assertNotEqual(
            data["website_description"], updated_bookmark.website_description
        )

    def test_update_bookmark_fails_without_required_fields(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {"title": "https://example.com/"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_400_BAD_REQUEST)

    def test_update_bookmark_with_minimal_payload_does_not_modify_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark(
            is_archived=True, unread=True, shared=True, tags=[self.setup_tag()]
        )

        data = {"url": "https://example.com/"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(updated_bookmark.url, data["url"])
        self.assertEqual(updated_bookmark.title, bookmark.title)
        self.assertEqual(updated_bookmark.description, bookmark.description)
        self.assertEqual(updated_bookmark.notes, bookmark.notes)
        self.assertEqual(updated_bookmark.is_archived, bookmark.is_archived)
        self.assertEqual(updated_bookmark.unread, bookmark.unread)
        self.assertEqual(updated_bookmark.shared, bookmark.shared)
        self.assertListEqual(updated_bookmark.tag_names, bookmark.tag_names)

    def test_update_bookmark_unread_flag(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {"url": "https://example.com/", "unread": True}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(updated_bookmark.unread, True)

    def test_update_bookmark_shared_flag(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {"url": "https://example.com/", "shared": True}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(updated_bookmark.shared, True)

    def test_update_bookmark_adds_tags_from_auto_tagging(self):
        bookmark = self.setup_bookmark()
        tag1 = self.setup_tag()
        tag2 = self.setup_tag()

        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = f"example.com {tag2.name}"
        profile.save()

        data = {"url": "https://example.com/", "tag_names": [tag1.name]}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertCountEqual(updated_bookmark.tags.all(), [tag1, tag2])

    def test_update_bookmark_should_prevent_duplicate_urls(self):
        self.authenticate()
        edited_bookmark = self.setup_bookmark(url="https://example.com/edited")
        existing_bookmark = self.setup_bookmark(url="https://example.com/existing")
        other_user_bookmark = self.setup_bookmark(
            url="https://example.com/other", user=self.setup_user()
        )

        # if the URL isn't modified it's not a duplicate
        data = {"url": edited_bookmark.url}
        url = reverse("linkding:bookmark-detail", args=[edited_bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)

        # if the URL is already bookmarked by another user, it's not a duplicate
        data = {"url": other_user_bookmark.url}
        url = reverse("linkding:bookmark-detail", args=[edited_bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_200_OK)

        # if the URL is already bookmarked by the same user, it's a duplicate
        data = {"url": existing_bookmark.url}
        url = reverse("linkding:bookmark-detail", args=[edited_bookmark.id])
        self.put(url, data, expected_status_code=status.HTTP_400_BAD_REQUEST)

    def test_patch_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {"url": "https://example.com"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertEqual(bookmark.url, data["url"])

        data = {"title": "Updated title"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertEqual(bookmark.title, data["title"])

        data = {"description": "Updated description"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertEqual(bookmark.description, data["description"])

        data = {"notes": "Updated notes"}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertEqual(bookmark.notes, data["notes"])

        data = {"unread": True}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.unread)

        data = {"unread": False}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertFalse(bookmark.unread)

        data = {"shared": True}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.shared)

        data = {"shared": False}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        self.assertFalse(bookmark.shared)

        data = {"tag_names": ["updated-tag-1", "updated-tag-2"]}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        bookmark.refresh_from_db()
        tag_names = [tag.name for tag in bookmark.tags.all()]
        self.assertListEqual(tag_names, ["updated-tag-1", "updated-tag-2"])

    def test_patch_state_only_does_not_change_date_modified(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        original_modified = bookmark.date_modified
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])

        self.patch(url, {"unread": True}, expected_status_code=status.HTTP_200_OK)
        self.patch(url, {"shared": True}, expected_status_code=status.HTTP_200_OK)

        bookmark.refresh_from_db()
        self.assertTrue(bookmark.unread)
        self.assertTrue(bookmark.shared)
        self.assertEqual(bookmark.date_modified, original_modified)

    def test_patch_content_changes_date_modified(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        original_modified = bookmark.date_modified
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])

        self.patch(
            url, {"title": "Updated title"}, expected_status_code=status.HTTP_200_OK
        )

        bookmark.refresh_from_db()
        self.assertEqual(bookmark.title, "Updated title")
        self.assertGreater(bookmark.date_modified, original_modified)

    def test_patch_state_only_does_not_write_tags(self):
        self.authenticate()
        tag = self.setup_tag()
        bookmark = self.setup_bookmark(tags=[tag])
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])

        with CaptureQueriesContext(connection) as ctx:
            self.patch(url, {"unread": True}, expected_status_code=status.HTTP_200_OK)

        tag_writes = [
            query["sql"]
            for query in ctx.captured_queries
            if "bookmarks_bookmark_tags" in query["sql"]
            and query["sql"].lstrip().upper().startswith(("INSERT", "DELETE"))
        ]
        self.assertEqual(tag_writes, [])
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.unread)
        self.assertEqual(list(bookmark.tag_names), [tag.name])

    def test_patch_ignores_readonly_fields(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        data = {
            "web_archive_snapshot_url": "test",
            "website_title": "test",
            "website_description": "test",
        }
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertNotEqual(
            data["web_archive_snapshot_url"], updated_bookmark.web_archive_snapshot_url
        )
        self.assertNotEqual(data["website_title"], updated_bookmark.website_title)
        self.assertNotEqual(
            data["website_description"], updated_bookmark.website_description
        )

    def test_patch_with_empty_payload_does_not_modify_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark(
            is_archived=True, unread=True, shared=True, tags=[self.setup_tag()]
        )

        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, {}, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertEqual(updated_bookmark.url, bookmark.url)
        self.assertEqual(updated_bookmark.title, bookmark.title)
        self.assertEqual(updated_bookmark.description, bookmark.description)
        self.assertEqual(updated_bookmark.notes, bookmark.notes)
        self.assertEqual(updated_bookmark.is_archived, bookmark.is_archived)
        self.assertEqual(updated_bookmark.unread, bookmark.unread)
        self.assertEqual(updated_bookmark.shared, bookmark.shared)
        self.assertListEqual(updated_bookmark.tag_names, bookmark.tag_names)

    def test_patch_bookmark_adds_tags_from_auto_tagging(self):
        bookmark = self.setup_bookmark()
        tag1 = self.setup_tag()
        tag2 = self.setup_tag()

        self.authenticate()
        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = f"example.com {tag2.name}"
        profile.save()

        data = {"tag_names": [tag1.name]}
        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.patch(url, data, expected_status_code=status.HTTP_200_OK)
        updated_bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertCountEqual(updated_bookmark.tags.all(), [tag1, tag2])

    def test_delete_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        url = reverse("linkding:bookmark-detail", args=[bookmark.id])
        self.delete(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        self.assertEqual(len(Bookmark.objects.filter(id=bookmark.id)), 0)

    def test_archive(self):
        self.authenticate()
        bookmark = self.setup_bookmark()

        url = reverse("linkding:bookmark-archive", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertTrue(bookmark.is_archived)

    def test_unarchive(self):
        self.authenticate()
        bookmark = self.setup_bookmark(is_archived=True)

        url = reverse("linkding:bookmark-unarchive", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        bookmark = Bookmark.objects.get(id=bookmark.id)
        self.assertFalse(bookmark.is_archived)

    def test_refresh_preview_image_forces_download(self):
        self.authenticate()
        bookmark = self.setup_bookmark(
            url="https://example.com/article",
        )
        bookmark.preview_image_remote_url = "https://example.com/preview.png"
        bookmark.save(update_fields=["preview_image_remote_url"])

        url = reverse(
            "linkding:bookmark-refresh-preview-image", args=[bookmark.id]
        )
        with patch.object(tasks, "load_preview_image") as mock_load_preview_image:
            response = self.post(
                url, expected_status_code=status.HTTP_200_OK
            )

        mock_load_preview_image.assert_called_once_with(
            self.user, bookmark, force=True
        )
        self.assertIsNone(response.data["preview_image_url"])

    def test_check_returns_no_bookmark_if_url_is_not_bookmarked(self):
        self.authenticate()

        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus("https://example.com")
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        bookmark_data = response.data["bookmark"]

        self.assertIsNone(bookmark_data)

    def test_check_returns_scraped_metadata_if_url_is_not_bookmarked(self):
        self.authenticate()

        with patch.object(
            website_loader, "load_website_metadata"
        ) as mock_load_website_metadata:
            expected_metadata = WebsiteMetadata(
                "https://example.com",
                "Scraped metadata",
                "Scraped description",
                "https://example.com/preview.png",
            )
            mock_load_website_metadata.return_value = expected_metadata

            url = reverse("linkding:bookmark-check")
            check_url = urllib.parse.quote_plus("https://example.com")
            response = self.get(
                f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
            )
            metadata = response.data["metadata"]

            self.assertIsNotNone(metadata)
            self.assertEqual(expected_metadata.url, metadata["url"])
            self.assertEqual(expected_metadata.title, metadata["title"])
            self.assertEqual(expected_metadata.description, metadata["description"])
            self.assertEqual(expected_metadata.preview_image, metadata["preview_image"])

    def test_check_with_from_client_rewrites_browser_metadata(self):
        self.authenticate()

        with patch.object(
            website_loader, "rewrite_website_metadata"
        ) as mock_rewrite_metadata:
            expected_metadata = WebsiteMetadata(
                "https://example.com",
                "Rewritten title",
                "Rewritten description",
                None,
                "Rewritten author",
            )
            mock_rewrite_metadata.return_value = expected_metadata

            url = reverse("linkding:bookmark-check")
            check_url = urllib.parse.quote_plus("https://example.com")
            response = self.get(
                f"{url}?url={check_url}&from_client=1"
                "&title=Client%20title&description=Client%20description"
                "&author=Client%20author",
                expected_status_code=status.HTTP_200_OK,
            )
            metadata = response.data["metadata"]

            self.assertIsNotNone(metadata)
            self.assertEqual(expected_metadata.url, metadata["url"])
            self.assertEqual("Rewritten title", metadata["title"])
            self.assertEqual("Rewritten description", metadata["description"])
            self.assertEqual("Rewritten author", metadata["author"])
            mock_rewrite_metadata.assert_called_once_with(
                "https://example.com",
                title="Client title",
                description="Client description",
                author="Client author",
                username=self.user.username,
            )

    def test_check_returns_bookmark_if_url_is_bookmarked(self):
        import os
        import shutil
        import tempfile

        self.authenticate()
        from bookmarks.models import FaviconCache
        FaviconCache.objects.create(
            domain="example.com", favicon_file="example_com.png", status="success"
        )

        bookmark = self.setup_bookmark(
            url="https://example.com",
            title="Example title",
            description="Example description",
            preview_image_file="preview.png",
        )

        preview_dir = tempfile.mkdtemp()
        try:
            # 预览图文件真实存在时，接口应返回本地预览图 URL
            with open(os.path.join(preview_dir, "preview.png"), "w") as f:
                f.write("test")
            with override_settings(LD_PREVIEW_FOLDER=preview_dir):
                url = reverse("linkding:bookmark-check")
                check_url = urllib.parse.quote_plus("https://example.com")
                response = self.get(
                    f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
                )
                bookmark_data = response.data["bookmark"]

            self.assertIsNotNone(bookmark_data)
            self.assertEqual(bookmark.id, bookmark_data["id"])
            self.assertEqual(bookmark.url, bookmark_data["url"])
            self.assertEqual(bookmark.title, bookmark_data["title"])
            self.assertEqual(bookmark.description, bookmark_data["description"])
            self.assertEqual(bookmark.author, bookmark_data["author"])
            self.assertEqual(
                "http://testserver/favicon/example.com", bookmark_data["favicon_url"]
            )
            self.assertEqual(
                "http://testserver/static/preview.png", bookmark_data["preview_image_url"]
            )
        finally:
            shutil.rmtree(preview_dir)

    def test_check_returns_null_preview_when_file_missing_on_disk(self):
        self.authenticate()
        from bookmarks.models import FaviconCache
        FaviconCache.objects.create(
            domain="example.com", favicon_file="example_com.png", status="success"
        )

        bookmark = self.setup_bookmark(
            url="https://example.com",
            preview_image_file="missing-preview.png",
        )
        bookmark.preview_image_remote_url = "https://example.com/remote.png"
        bookmark.save(update_fields=["preview_image_remote_url"])

        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus("https://example.com")
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        bookmark_data = response.data["bookmark"]

        # DB 里有 preview_image_file 但磁盘文件缺失，不能谎称有本地预览图，
        # 否则前端会跳过强制重新下载。
        self.assertIsNone(bookmark_data["preview_image_url"])
        self.assertEqual(
            "https://example.com/remote.png",
            bookmark_data["preview_image_remote_url"],
        )

    def test_check_returns_scraped_metadata_if_url_is_bookmarked(self):
        self.authenticate()

        self.setup_bookmark(
            url="https://example.com",
        )

        with patch.object(
            website_loader, "load_website_metadata"
        ) as mock_load_website_metadata:
            expected_metadata = WebsiteMetadata(
                "https://example.com",
                "Scraped metadata",
                "Scraped description",
                "https://example.com/preview.png",
            )
            mock_load_website_metadata.return_value = expected_metadata

            url = reverse("linkding:bookmark-check")
            check_url = urllib.parse.quote_plus("https://example.com")
            response = self.get(
                f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
            )
            metadata = response.data["metadata"]

            self.assertIsNotNone(metadata)
            self.assertEqual(expected_metadata.url, metadata["url"])
            self.assertEqual(expected_metadata.title, metadata["title"])
            self.assertEqual(expected_metadata.description, metadata["description"])
            self.assertEqual(expected_metadata.preview_image, metadata["preview_image"])

    def test_check_returns_bookmark_using_normalized_url(self):
        self.authenticate()

        # Create bookmark with one URL variant
        bookmark = self.setup_bookmark(
            url="https://EXAMPLE.COM/path/?z=1&a=2",
            title="Example title",
            description="Example description",
        )

        # Check with different URL variant that should normalize to the same URL
        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus("https://example.com/path?a=2&z=1")
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        bookmark_data = response.data["bookmark"]

        # Should find the existing bookmark despite URL differences
        self.assertIsNotNone(bookmark_data)
        self.assertEqual(bookmark.id, bookmark_data["id"])
        self.assertEqual(bookmark.title, bookmark_data["title"])

    def test_check_returns_no_auto_tags_if_none_configured(self):
        self.authenticate()

        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus("https://example.com")
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        auto_tags = response.data["auto_tags"]

        self.assertCountEqual(auto_tags, [])

    def test_check_returns_matching_auto_tags(self):
        self.authenticate()

        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = "example.com tag1 tag2"
        profile.save()

        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus("https://example.com")
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        auto_tags = response.data["auto_tags"]

        self.assertCountEqual(auto_tags, ["tag1", "tag2"])

    def test_auto_tags_returns_matching_tags_without_scraping(self):
        self.authenticate()

        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = "example.com tag1 tag2"
        profile.save()

        url = reverse("linkding:bookmark-auto-tags")
        response = self.get(
            f"{url}?url={urllib.parse.quote_plus('https://example.com')}",
            expected_status_code=status.HTTP_200_OK,
        )

        self.assertCountEqual(response.data["auto_tags"], ["tag1", "tag2"])
        self.assertFalse(response.data["bookmark_exists"])

    def test_auto_tags_reports_existing_bookmark(self):
        self.authenticate()

        profile = self.get_or_create_test_user().profile
        profile.auto_tagging_rules = "example.com tag1"
        profile.save()
        bookmark = self.setup_bookmark(url="https://example.com/existing")

        url = reverse("linkding:bookmark-auto-tags")

        response = self.get(
            f"{url}?url={urllib.parse.quote_plus('https://example.com/existing')}",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertTrue(response.data["bookmark_exists"])
        self.assertEqual(response.data["bookmark_id"], bookmark.id)

        response = self.get(
            f"{url}?url={urllib.parse.quote_plus('https://example.com/new')}",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertFalse(response.data["bookmark_exists"])
        self.assertFalse(response.data["bookmark_is_deleted"])
        self.assertIsNone(response.data["bookmark_id"])

    def test_auto_tags_reports_trashed_bookmark(self):
        self.authenticate()

        bookmark = self.setup_bookmark(url="https://example.com/trashed")
        bookmark.is_deleted = True
        bookmark.save()

        url = reverse("linkding:bookmark-auto-tags")
        response = self.get(
            f"{url}?url={urllib.parse.quote_plus('https://example.com/trashed')}",
            expected_status_code=status.HTTP_200_OK,
        )
        self.assertTrue(response.data["bookmark_exists"])
        self.assertTrue(response.data["bookmark_is_deleted"])
        self.assertEqual(response.data["bookmark_id"], bookmark.id)

    def test_check_ignore_cache(self):
        self.authenticate()

        with patch.object(
            website_loader, "load_website_metadata"
        ) as mock_load_website_metadata:
            expected_metadata = WebsiteMetadata(
                "https://example.com",
                "Scraped metadata",
                "Scraped description",
                "https://example.com/preview.png",
            )
            mock_load_website_metadata.return_value = expected_metadata

            # Does not ignore cache by default
            url = reverse("linkding:bookmark-check")
            check_url = urllib.parse.quote_plus("https://example.com")
            self.get(
                f"{url}?url={check_url}",
                expected_status_code=status.HTTP_200_OK,
            )

            mock_load_website_metadata.assert_called_once_with(
                "https://example.com", ignore_cache=False, username="testuser"
            )
            mock_load_website_metadata.reset_mock()

            # Ignores cache based on query param
            self.get(
                f"{url}?url={check_url}&ignore_cache=true",
                expected_status_code=status.HTTP_200_OK,
            )

            mock_load_website_metadata.assert_called_once_with(
                "https://example.com", ignore_cache=True, username="testuser"
            )

    def test_check_returns_empty_metadata_on_retryable_failure(self):
        self.authenticate()

        with patch.object(
            website_loader,
            "load_website_metadata",
            side_effect=website_loader.RetryableMetadataError("boom"),
        ):
            url = reverse("linkding:bookmark-check")
            check_url = urllib.parse.quote_plus("https://example.com")
            response = self.get(
                f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
            )

        metadata = response.data["metadata"]
        self.assertEqual(metadata["url"], "https://example.com")
        self.assertIsNone(metadata["title"])
        self.assertIsNone(metadata["description"])
        self.assertIsNone(metadata["preview_image"])

    def test_can_only_access_own_bookmarks(self):
        self.authenticate()
        self.setup_bookmark()
        self.setup_bookmark(is_archived=True)

        other_user = User.objects.create_user(
            "otheruser", "otheruser@example.com", "password123"
        )
        inaccessible_bookmark = self.setup_bookmark(user=other_user)
        inaccessible_shared_bookmark = self.setup_bookmark(user=other_user, shared=True)
        self.setup_bookmark(user=other_user, is_archived=True)

        url = reverse("linkding:bookmark-list")
        response = self.get(url, expected_status_code=status.HTTP_200_OK)
        self.assertEqual(len(response.data["results"]), 1)

        url = reverse("linkding:bookmark-archived")
        response = self.get(url, expected_status_code=status.HTTP_200_OK)
        self.assertEqual(len(response.data["results"]), 1)

        url = reverse("linkding:bookmark-detail", args=[inaccessible_bookmark.id])
        self.get(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse(
            "linkding:bookmark-detail", args=[inaccessible_shared_bookmark.id]
        )
        self.get(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse("linkding:bookmark-detail", args=[inaccessible_bookmark.id])
        self.put(
            url,
            {url: "https://example.com/"},
            expected_status_code=status.HTTP_404_NOT_FOUND,
        )
        self.patch(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse(
            "linkding:bookmark-detail", args=[inaccessible_shared_bookmark.id]
        )
        self.put(
            url,
            {url: "https://example.com/"},
            expected_status_code=status.HTTP_404_NOT_FOUND,
        )
        self.patch(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse("linkding:bookmark-detail", args=[inaccessible_bookmark.id])
        self.delete(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse(
            "linkding:bookmark-detail", args=[inaccessible_shared_bookmark.id]
        )
        self.delete(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse("linkding:bookmark-archive", args=[inaccessible_bookmark.id])
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse(
            "linkding:bookmark-archive", args=[inaccessible_shared_bookmark.id]
        )
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse("linkding:bookmark-unarchive", args=[inaccessible_bookmark.id])
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse(
            "linkding:bookmark-unarchive", args=[inaccessible_shared_bookmark.id]
        )
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)

        url = reverse("linkding:bookmark-check")
        check_url = urllib.parse.quote_plus(inaccessible_bookmark.url)
        response = self.get(
            f"{url}?url={check_url}", expected_status_code=status.HTTP_200_OK
        )
        self.assertIsNone(response.data["bookmark"])

    def assertUserProfile(self, response: Response, profile: UserProfile):
        self.assertEqual(response.data["theme"], profile.theme)
        self.assertEqual(
            response.data["bookmark_date_display"], profile.bookmark_date_display
        )
        self.assertEqual(
            response.data["bookmark_link_target"], profile.bookmark_link_target
        )
        self.assertEqual(
            response.data["web_archive_integration"], profile.web_archive_integration
        )
        self.assertEqual(response.data["tag_search"], profile.tag_search)
        self.assertEqual(response.data["enable_sharing"], profile.enable_sharing)
        self.assertEqual(
            response.data["enable_public_sharing"], profile.enable_public_sharing
        )
        self.assertEqual(response.data["enable_favicons"], profile.enable_favicons)
        self.assertEqual(response.data["display_url"], profile.display_url)
        self.assertEqual(response.data["permanent_notes"], profile.permanent_notes)
        self.assertEqual(
            response.data["search_preferences"], profile.search_preferences
        )
        self.assertEqual(response.data["version"], app_version)

    def test_user_profile(self):
        self.authenticate()

        # default profile
        profile = self.user.profile
        url = reverse("linkding:user-profile")
        response = self.get(url, expected_status_code=status.HTTP_200_OK)

        self.assertUserProfile(response, profile)

        # update profile
        profile.theme = "dark"
        profile.bookmark_date_display = "absolute"
        profile.bookmark_link_target = "_self"
        profile.web_archive_integration = "enabled"
        profile.tag_search = "lax"
        profile.enable_sharing = True
        profile.enable_public_sharing = True
        profile.enable_favicons = True
        profile.display_url = True
        profile.permanent_notes = True
        profile.search_preferences = {
            "sort": BookmarkSearch.SORT_TITLE_ASC,
            "shared": BookmarkSearch.FILTER_SHARED_OFF,
            "unread": BookmarkSearch.FILTER_UNREAD_YES,
        }
        profile.save()

        url = reverse("linkding:user-profile")
        response = self.get(url, expected_status_code=status.HTTP_200_OK)

        self.assertUserProfile(response, profile)

    def create_singlefile_upload_body(self):
        url = "https://example.com"
        file_content = b"dummy content"
        file = io.BytesIO(file_content)
        file.name = "snapshot.html"

        return {"url": url, "file": file}

    def test_singlefile_upload(self):
        bookmark = self.setup_bookmark(url="https://example.com")

        self.authenticate()
        response = self.client.post(
            reverse("linkding:bookmark-singlefile"),
            self.create_singlefile_upload_body(),
            format="multipart",
            expected_status_code=status.HTTP_201_CREATED,
        )

        self.assertEqual(response.data["message"], "Snapshot uploaded successfully.")

        self.mock_assets_upload_snapshot.assert_called_once()
        self.mock_assets_upload_snapshot.assert_called_with(bookmark, b"dummy content")

    def test_singlefile_creates_bookmark_if_not_exists(self):
        other_user = self.setup_user()
        self.setup_bookmark(url="https://example.com", user=other_user)

        self.authenticate()
        self.client.post(
            reverse("linkding:bookmark-singlefile"),
            self.create_singlefile_upload_body(),
            format="multipart",
            expected_status_code=status.HTTP_201_CREATED,
        )

        self.assertEqual(Bookmark.objects.count(), 2)

        bookmark = Bookmark.objects.get(
            url="https://example.com", owner=self.get_or_create_test_user()
        )
        self.mock_assets_upload_snapshot.assert_called_once()
        self.mock_assets_upload_snapshot.assert_called_with(bookmark, b"dummy content")

    def test_singlefile_updates_own_bookmark_if_exists(self):
        bookmark = self.setup_bookmark(url="https://example.com")
        other_user = self.setup_user()
        self.setup_bookmark(url="https://example.com", user=other_user)

        self.authenticate()
        self.client.post(
            reverse("linkding:bookmark-singlefile"),
            self.create_singlefile_upload_body(),
            format="multipart",
            expected_status_code=status.HTTP_201_CREATED,
        )

        self.assertEqual(Bookmark.objects.count(), 2)
        self.mock_assets_upload_snapshot.assert_called_once()
        self.mock_assets_upload_snapshot.assert_called_with(bookmark, b"dummy content")

    def test_singlefile_creates_bookmark_without_creating_snapshot(self):
        with (
            patch(
                "bookmarks.services.bookmarks.create_bookmark"
            ) as mock_create_bookmark,
            patch("bookmarks.services.bookmarks.enhance_with_website_metadata"),
        ):
            self.authenticate()
            self.client.post(
                reverse("linkding:bookmark-singlefile"),
                self.create_singlefile_upload_body(),
                format="multipart",
                expected_status_code=status.HTTP_201_CREATED,
            )

            mock_create_bookmark.assert_called_once()
            mock_create_bookmark.assert_called_with(
                ANY, "", self.get_or_create_test_user(), disable_html_snapshot=True
            )

    def test_singlefile_upload_missing_parameters(self):
        self.authenticate()

        # Missing 'url'
        file_content = b"dummy content"
        file = io.BytesIO(file_content)
        file.name = "snapshot.html"
        response = self.client.post(
            reverse("linkding:bookmark-singlefile"),
            {"file": file},
            format="multipart",
            expected_status_code=status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            response.data["error"], "Both 'url' and 'file' parameters are required."
        )

        # Missing 'file'
        response = self.client.post(
            reverse("linkding:bookmark-singlefile"),
            {"url": "https://example.com"},
            format="multipart",
            expected_status_code=status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            response.data["error"], "Both 'url' and 'file' parameters are required."
        )

    @override_settings(LD_DISABLE_ASSET_UPLOAD=True)
    def test_singlefile_upload_disabled(self):
        self.authenticate()
        self.client.post(
            reverse("linkding:bookmark-singlefile"),
            self.create_singlefile_upload_body(),
            format="multipart",
            expected_status_code=status.HTTP_403_FORBIDDEN,
        )

    def test_trash_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-trash", args=[bookmark.id])
        response = self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)
        # 不会出现在正常列表
        list_url = reverse("linkding:bookmark-list")
        response = self.get(list_url, expected_status_code=status.HTTP_200_OK)
        self.assertNotIn(bookmark.id, [b["id"] for b in response.data["results"]])

    def test_trash_bookmark_permission(self):
        self.authenticate()
        other_user = self.setup_user()
        bookmark = self.setup_bookmark(user=other_user)
        url = reverse("linkding:bookmark-trash", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)
        bookmark.refresh_from_db()
        self.assertFalse(bookmark.is_deleted)

    def test_trash_bookmark_idempotent(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-trash", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)

    def test_remove_bookmark(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)
        # 立刻落成回收站态并排上硬删任务；真正删除由到点的任务执行
        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)
        self.assertIsNotNone(bookmark.purge_after)

    def test_remove_bookmark_defers_hard_delete(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        with patch(
            "bookmarks.services.bookmarks.tasks.schedule_hard_delete"
        ) as schedule_hard_delete:
            self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)

        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)
        self.assertIsNotNone(bookmark.purge_after)
        self.assertGreater(bookmark.purge_after, timezone.now())
        schedule_hard_delete.assert_called_once_with(bookmark.id)

        # 待硬删的行不算「在回收站里」：用户看不到，也不能在这里恢复
        self.assertFalse(
            queries.query_trashed_bookmarks(
                self.user, self.user.profile, BookmarkSearch()
            )
            .filter(id=bookmark.id)
            .exists()
        )
        self.assertFalse(
            queries.query_bookmarks(self.user, self.user.profile, BookmarkSearch())
            .filter(id=bookmark.id)
            .exists()
        )

    def test_remove_bookmark_from_trash_cancel_keeps_it_in_trash(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        bookmarks.services.bookmarks.trash_bookmark(bookmark)
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        with patch("bookmarks.services.bookmarks.tasks.schedule_hard_delete"):
            self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)

        cancel_url = reverse("linkding:bookmark-cancel-remove", args=[bookmark.id])
        self.post(
            cancel_url,
            {"restore": False},
            expected_status_code=status.HTTP_204_NO_CONTENT,
        )

        bookmark.refresh_from_db()
        self.assertTrue(bookmark.is_deleted)
        self.assertIsNone(bookmark.purge_after)
        self.assertTrue(
            queries.query_trashed_bookmarks(
                self.user, self.user.profile, BookmarkSearch()
            )
            .filter(id=bookmark.id)
            .exists()
        )

    def test_remove_bookmark_cancel_restores_to_library(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        with patch("bookmarks.services.bookmarks.tasks.schedule_hard_delete"):
            self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)

        cancel_url = reverse("linkding:bookmark-cancel-remove", args=[bookmark.id])
        self.post(
            cancel_url,
            {"restore": True},
            expected_status_code=status.HTTP_204_NO_CONTENT,
        )

        bookmark.refresh_from_db()
        self.assertFalse(bookmark.is_deleted)
        self.assertIsNone(bookmark.purge_after)
        self.assertTrue(
            queries.query_bookmarks(self.user, self.user.profile, BookmarkSearch())
            .filter(id=bookmark.id)
            .exists()
        )

    def test_cancel_remove_bookmark_permission(self):
        self.authenticate()
        other_user = self.setup_user()
        bookmark = self.setup_bookmark(user=other_user)
        url = reverse("linkding:bookmark-cancel-remove", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)
        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())

    def test_cancel_remove_bookmark_after_hard_delete_returns_404(self):
        self.authenticate()
        bookmark = self.setup_bookmark()
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        with patch("bookmarks.services.bookmarks.tasks.schedule_hard_delete"):
            self.post(url, expected_status_code=status.HTTP_204_NO_CONTENT)

        Bookmark.objects.filter(id=bookmark.id).delete()

        cancel_url = reverse("linkding:bookmark-cancel-remove", args=[bookmark.id])
        self.post(
            cancel_url,
            {"restore": True},
            expected_status_code=status.HTTP_404_NOT_FOUND,
        )

    def test_create_bookmark_cancels_pending_purge(self):
        # 待删窗口里把同一 URL 加回来：撤销待删，别让到点的任务把它删掉
        self.authenticate()
        url = "https://example.com/purge-and-recreate"
        bookmark = self.setup_bookmark(url=url)
        with patch("bookmarks.services.bookmarks.tasks.schedule_hard_delete"):
            self.post(
                reverse("linkding:bookmark-remove", args=[bookmark.id]),
                expected_status_code=status.HTTP_204_NO_CONTENT,
            )

        self.post(
            reverse("linkding:bookmark-list"),
            {"url": url, "title": "Added again"},
            status.HTTP_201_CREATED,
        )

        bookmark.refresh_from_db()
        self.assertIsNone(bookmark.purge_after)
        self.assertFalse(bookmark.is_deleted)
        self.assertEqual(bookmark.title, "Added again")

    def test_remove_bookmark_permission(self):
        self.authenticate()
        other_user = self.setup_user()
        bookmark = self.setup_bookmark(user=other_user)
        url = reverse("linkding:bookmark-remove", args=[bookmark.id])
        self.post(url, expected_status_code=status.HTTP_404_NOT_FOUND)
        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())
