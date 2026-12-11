import html as html_utils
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

# GitHub 渲染出的 HTML 里除了 Markdown 还会带 details/summary、表格和内联 SVG，
# 之前这些标签会被 bleach 转义成源码露在弹窗里。
_RELEASE_BODY_HTML = (
    "<h1>v1.4.0 (2026/11/22)</h1>"
    '<div class="markdown-alert markdown-alert-tip">'
    '<p class="markdown-alert-title">'
    '<svg class="octicon octicon-light-bulb" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
    '<path d="M8 1.5c-2.363 0-4 1.69-4 3.75 0 .984">'
    "</path></svg>Tip</p>"
    "<p><strong>变更提示</strong></p></div>"
    "<details><summary>展开看细节</summary><ul><li>列表项</li></ul></details>"
    "<table><thead><tr><th>列</th><th>值</th></tr></thead>"
    "<tbody><tr><td>a</td><td>b</td></tr></tbody></table>"
    '<p><a href="https://example.com/notes">说明</a></p>'
    '<p><a href="javascript:alert(1)" onerror="alert(1)">危险链接</a></p>'
)

ATOM_FEED_WITH_HTML = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en-US">
  <title>Release notes from linkding-cn</title>
  <updated>2026-11-22T14:42:03Z</updated>
  <entry>
    <id>tag:github.com,2008:Repository/1013823571/v1.4.0</id>
    <updated>2026-11-22T14:42:03Z</updated>
    <link rel="alternate" type="text/html" href="https://github.com/WooHooDai/linkding-cn/releases/tag/v1.4.0"/>
    <title>v1.4.0</title>
    <content type="html">{html_utils.escape(_RELEASE_BODY_HTML)}</content>
  </entry>
</feed>
"""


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
        # 开头与版本号重复的 h1 会去掉，正文从实际内容开始
        self.assertIn("<p>皮肤功能</p>", release["html"])
        self.assertNotIn("<h1>", release["html"])

    def test_strips_scripts_from_feed_html(self):
        response = Mock(status_code=200, text=ATOM_FEED)
        with patch.object(requests, "get", return_value=response):
            release = self._fetch()

        self.assertNotIn("<script", release["html"])
        self.assertNotIn("&lt;script", release["html"])

    def test_keeps_html_blocks_from_feed(self):
        """details/summary、表格、内联 SVG 都要渲染成结构，而不是露出源码。"""
        response = Mock(status_code=200, text=ATOM_FEED_WITH_HTML)
        with patch.object(requests, "get", return_value=response):
            release = self._fetch()

        html = release["html"]
        self.assertIn("<details", html)
        self.assertIn("<summary>展开看细节</summary>", html)
        self.assertIn("<table>", html)
        self.assertIn("<tr>", html)
        self.assertIn("<svg", html)
        self.assertIn('viewBox="0 0 16 16"', html)
        self.assertNotIn("&lt;details", html)
        self.assertNotIn("&lt;svg", html)

    def test_keeps_feed_tables_and_links_safe(self):
        response = Mock(status_code=200, text=ATOM_FEED_WITH_HTML)
        with patch.object(requests, "get", return_value=response):
            release = self._fetch()

        html = release["html"]
        self.assertIn('target="_blank"', html)
        self.assertIn("noopener", html)
        self.assertNotIn("onerror", html)
        self.assertNotIn("javascript:", html)

    def test_falls_back_to_api_when_feed_is_unavailable(self):
        atom_response = Mock(status_code=503, text="")
        api_response = Mock(status_code=200, json=lambda: API_RESPONSE)
        with patch.object(requests, "get", side_effect=[atom_response, api_response]):
            release = self._fetch()

        self.assertEqual(release["version"], "1.4.0")
        self.assertEqual(release["name"], "v1.4.0")
        self.assertIn("<strong>新增</strong>", release["html"])

    def test_api_markdown_renders_html_blocks(self):
        """回退到 REST API 时，Markdown 里的 HTML 块和表格同样要渲染。"""
        body = (
            "## 标题\n\n"
            "> [!TIP]\n"
            "> **变更提示**\n"
            "> 后台队列先跑完再升级\n\n"
            "<details>\n"
            "<summary>展开看细节</summary>\n\n"
            "- 列表 **粗体**\n\n"
            "</details>\n\n"
            "| 列 | 值 |\n"
            "| --- | --- |\n"
            "| a | b |\n"
        )
        payload = {**API_RESPONSE, "body": body}
        atom_response = Mock(status_code=503, text="")
        api_response = Mock(status_code=200, json=lambda: payload)
        with patch.object(requests, "get", side_effect=[atom_response, api_response]):
            release = self._fetch()

        html = release["html"]
        self.assertIn('class="markdown-alert markdown-alert-tip"', html)
        self.assertIn("<details", html)
        self.assertIn("<summary>展开看细节</summary>", html)
        self.assertIn("<li>列表 <strong>粗体</strong></li>", html)
        self.assertIn("<table>", html)
        self.assertIn("<td>b</td>", html)
        self.assertNotIn("&lt;details", html)
        self.assertNotIn("[!TIP]", html)

    def test_returns_none_when_all_sources_fail(self):
        with patch.object(
            requests, "get", side_effect=requests.exceptions.RequestException()
        ):
            self.assertIsNone(self._fetch())

    def test_is_newer_version_compares_numeric_segments(self):
        self.assertTrue(releases.is_newer_version("1.10.0", "1.9.9"))
        self.assertFalse(releases.is_newer_version("1.5.1", "1.5.1"))
        self.assertFalse(releases.is_newer_version("1.5.10", "1.6.0"))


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
