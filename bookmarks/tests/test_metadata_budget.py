from unittest import mock

from django.test import SimpleTestCase, override_settings

from bookmarks.services import task_lease, website_loader
from bookmarks.services.website_loader import (
    RetryableMetadataError,
    WebsiteMetadata,
    _load_website_metadata,
    _load_website_metadata_cached,
    fetch_page_html,
    load_website_metadata,
)


class MetadataBudgetTestCase(SimpleTestCase):
    def setUp(self):
        _load_website_metadata_cached.cache_clear()
        website_loader._load_website_metadata_config_cached.cache_clear()
        self.metadata = WebsiteMetadata(
            url="https://example.com", title="T", description="D", preview_image=None
        )

    def tearDown(self):
        _load_website_metadata_cached.cache_clear()
        website_loader._load_website_metadata_config_cached.cache_clear()

    def _load_page_always_retryable(self):
        return mock.patch(
            "bookmarks.services.website_loader.load_page",
            side_effect=RetryableMetadataError("429", 429),
        )

    def test_background_should_retry_once(self):
        with (
            self._load_page_always_retryable() as load_page,
            mock.patch("bookmarks.services.website_loader.time.sleep"),
            task_lease.background_scope(),
        ):
            result = _load_website_metadata("https://example.com", {})

        self.assertEqual(load_page.call_count, 2)
        self.assertIsNotNone(result.error)

    def test_foreground_should_retry_three_times(self):
        with (
            self._load_page_always_retryable() as load_page,
            mock.patch("bookmarks.services.website_loader.time.sleep"),
        ):
            _load_website_metadata("https://example.com", {})

        self.assertEqual(load_page.call_count, 4)

    @override_settings(LD_BACKGROUND_METADATA_MAX_RETRIES=0)
    def test_background_should_allow_zero_retries(self):
        with (
            self._load_page_always_retryable() as load_page,
            mock.patch("bookmarks.services.website_loader.time.sleep"),
            task_lease.background_scope(),
        ):
            _load_website_metadata("https://example.com", {})

        self.assertEqual(load_page.call_count, 1)

    def _parse_ok(self):
        return mock.patch(
            "bookmarks.services.website_loader._parse_metadata_from_content",
            return_value=("Title", "Desc", None, None, {}),
        )

    def test_background_should_cap_timeout(self):
        with (
            mock.patch(
                "bookmarks.services.website_loader.load_page",
                return_value="<html></html>",
            ) as load_page,
            self._parse_ok(),
            task_lease.background_scope(),
        ):
            _load_website_metadata("https://example.com", {"timeout": 30})

        passed_config = load_page.call_args.args[1]
        self.assertEqual(passed_config["timeout"], 10)
        # 调用方的 dict 不能被就地改掉
        self.assertEqual(passed_config.get("_request_url"), None)

    def test_foreground_should_keep_site_timeout(self):
        with (
            mock.patch(
                "bookmarks.services.website_loader.load_page",
                return_value="<html></html>",
            ) as load_page,
            self._parse_ok(),
        ):
            _load_website_metadata("https://example.com", {"timeout": 30})

        self.assertEqual(load_page.call_args.args[1]["timeout"], 30)

    def test_hooks_should_receive_capped_timeout(self):
        config = {"timeout": 30, "scripts": [{"path": "/tmp/x.py"}]}
        with (
            mock.patch(
                "bookmarks.services.website_loader.get_metadata_config",
                return_value=config,
            ),
            mock.patch(
                "bookmarks.services.website_loader._load_with_hooks",
                return_value=self.metadata,
            ) as load_with_hooks,
            task_lease.background_scope(),
        ):
            load_website_metadata("https://example.com")

        passed_config = load_with_hooks.call_args.args[1]
        self.assertEqual(passed_config["timeout"], 10)

    def test_foreground_hooks_should_keep_timeout(self):
        config = {"timeout": 30, "scripts": [{"path": "/tmp/x.py"}]}
        with (
            mock.patch(
                "bookmarks.services.website_loader.get_metadata_config",
                return_value=config,
            ),
            mock.patch(
                "bookmarks.services.website_loader._load_with_hooks",
                return_value=self.metadata,
            ) as load_with_hooks,
        ):
            load_website_metadata("https://example.com")

        self.assertEqual(load_with_hooks.call_args.args[1]["timeout"], 30)

    def test_cache_hit_should_not_fetch(self):
        with mock.patch(
            "bookmarks.services.website_loader._load_website_metadata",
            return_value=self.metadata,
        ) as loader:
            _load_website_metadata_cached("https://example.com")
            _load_website_metadata_cached("https://example.com")

        self.assertEqual(loader.call_count, 1)

    def test_fetch_page_html_should_use_background_budget(self):
        with (
            mock.patch(
                "bookmarks.services.website_loader.load_page",
                side_effect=RetryableMetadataError("429", 429),
            ) as load_page,
            mock.patch("bookmarks.services.website_loader.time.sleep"),
            task_lease.background_scope(),self.assertRaises(RetryableMetadataError)
        ):
            fetch_page_html("https://example.com", {"timeout": 30})

        self.assertEqual(load_page.call_count, 2)
        self.assertEqual(load_page.call_args.args[1]["timeout"], 10)
