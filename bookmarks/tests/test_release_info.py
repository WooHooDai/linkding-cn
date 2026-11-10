import random
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from bookmarks.services import releases

ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en-US">
  <title>Release notes from linkding-cn</title>
  <updated>2026-11-10T09:48:51Z</updated>
  <entry>
    <id>tag:github.com,2008:Repository/1013823571/v1.3.4</id>
    <updated>2026-11-10T09:49:39Z</updated>
    <link rel="alternate" type="text/html" href="https://github.com/WooHooDai/linkding-cn/releases/tag/v1.3.4"/>
    <title>v1.3.4</title>
    <content type="html">&lt;h1&gt;v1.3.4&lt;/h1&gt;&lt;p&gt;皮肤功能&lt;/p&gt;&lt;script&gt;alert(1)&lt;/script&gt;</content>
  </entry>
  <entry>
    <id>tag:github.com,2008:Repository/1013823571/v1.3.3</id>
    <updated>2026-11-08T06:56:50Z</updated>
    <link rel="alternate" type="text/html" href="https://github.com/WooHooDai/linkding-cn/releases/tag/v1.3.3"/>
    <title>v1.3.3</title>
    <content type="html">&lt;h1&gt;v1.3.3&lt;/h1&gt;</content>
  </entry>
</feed>
"""

API_RESPONSE = {
    "tag_name": "v1.4.0",
    "name": "v1.4.0",
    "body": "**新增**：测试",
    "html_url": "https://github.com/WooHooDai/linkding-cn/releases/tag/v1.4.0",
    "published_at": "2026-12-01T00:00:00Z",
}


class LatestReleaseTest(TestCase):
    def _fetch(self):
        # ttl_hash 每次不同，绕开进程内缓存
        return releases.get_latest_release(random.random())

    def test_reads_first_entry_from_atom_feed(self):
        response = Mock(status_code=200, text=ATOM_FEED)
        with patch.object(requests, "get", return_value=response) as mock_get:
            release = self._fetch()

        self.assertEqual(mock_get.call_args.args[0], releases.RELEASES_ATOM_URL)
        self.assertEqual(release["version"], "1.3.4")
        self.assertEqual(release["name"], "v1.3.4")
        self.assertEqual(
            release["url"],
            "https://github.com/WooHooDai/linkding-cn/releases/tag/v1.3.4",
        )
        self.assertEqual(release["published_at"], "2026-11-10T09:49:39Z")
        self.assertIn("<h1>v1.3.4</h1>", release["html"])

    def test_strips_scripts_from_feed_html(self):
        response = Mock(status_code=200, text=ATOM_FEED)
        with patch.object(requests, "get", return_value=response):
            release = self._fetch()

        self.assertNotIn("<script", release["html"])

    def test_falls_back_to_api_when_feed_is_unavailable(self):
        atom_response = Mock(status_code=503, text="")
        api_response = Mock(status_code=200, json=lambda: API_RESPONSE)
        with patch.object(requests, "get", side_effect=[atom_response, api_response]):
            release = self._fetch()

        self.assertEqual(release["version"], "1.4.0")
        self.assertEqual(release["name"], "v1.4.0")
        self.assertIn("<strong>新增</strong>", release["html"])

    def test_returns_none_when_all_sources_fail(self):
        with patch.object(
            requests, "get", side_effect=requests.exceptions.RequestException()
        ):
            self.assertIsNone(self._fetch())


class ReleaseInfoViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("release_user", password="secret")
        self.client.force_login(self.user)
        self.url = reverse("linkding:api.release_info")

    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_returns_release_payload(self):
        payload = {
            "version": "1.3.4",
            "name": "v1.3.4",
            "html": "<p>notes</p>",
            "url": "https://example.com",
            "published_at": "2026-11-10T09:49:39Z",
        }
        with patch(
            "bookmarks.views.settings.releases.get_latest_release",
            return_value=payload,
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)

    def test_returns_empty_version_without_release(self):
        with patch(
            "bookmarks.views.settings.releases.get_latest_release",
            return_value=None,
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.json(), {"version": ""})
