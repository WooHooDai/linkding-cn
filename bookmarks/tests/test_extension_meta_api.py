import json
import re
from pathlib import Path

from django.test import override_settings
from django.urls import Resolver404, resolve, reverse
from rest_framework import status

from bookmarks.api.extension_meta import ENDPOINTS, TAG_RULES, TAG_RULES_VERSION
from bookmarks.tests.helpers import BookmarkFactoryMixin, LinkdingApiTestCase

KERNEL_DIR = (
    Path(__file__).resolve().parents[2] / "bookmarks" / "frontend" / "utils"
)
KERNEL_PATH = KERNEL_DIR / "tag-kernel.mjs"
FIXTURES_PATH = KERNEL_DIR / "tag-kernel.fixtures.json"


def read_kernel_rules():
    """从 tag-kernel.mjs 里解析出 DEFAULT_TAG_RULES。"""
    source = KERNEL_PATH.read_text(encoding="utf-8")
    block = re.search(
        r"DEFAULT_TAG_RULES\s*=\s*Object\.freeze\(\{(.*?)\}\)", source, re.S
    )
    assert block, "tag-kernel.mjs 里找不到 DEFAULT_TAG_RULES"

    rules = {}
    for key, raw_value in re.findall(r"(\w+)\s*:\s*([^,\n]+)", block.group(1)):
        value = raw_value.strip()
        if value == "true":
            rules[key] = True
        elif value == "false":
            rules[key] = False
        else:
            rules[key] = int(value)
    return rules


class ExtensionMetaApiTestCase(LinkdingApiTestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.user = self.get_or_create_test_user()
        self.authenticate()

    def test_requires_authentication(self):
        self.client.credentials()
        response = self.client.get(reverse("linkding:api.extension_meta"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_returns_schema_rules_and_capabilities(self):
        response = self.get(reverse("linkding:api.extension_meta"))
        data = response.data

        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["product"], "linkding-cn")
        self.assertEqual(data["rules_version"], TAG_RULES_VERSION)
        self.assertEqual(data["tag_rules"], TAG_RULES)

        capabilities = data["capabilities"]
        # fork 相对上游的差异能力，扩展据此决定是否显示对应 UI
        for capability in [
            "pinyin_tags",
            "tag_bookmark_count",
            "auto_tags_endpoint",
            "author",
            "preview_image_remote_url",
            "trash",
            "restore",
            "archive",
            "search_syntax",
        ]:
            self.assertIn(capability, capabilities)
            self.assertTrue(capabilities[capability], capability)

        search_syntax = data["search_syntax"]
        self.assertEqual(
            [item["name"] for item in search_syntax["fields"]],
            ["title", "desc", "note", "url", "domain", "author", "hl", "ann"],
        )
        self.assertEqual(
            [item["name"] for item in search_syntax["presence"]],
            [
                "tag",
                "hl",
                "ann",
                "snapshot",
                "favicon",
                "preview_image",
                "title",
                "desc",
                "author",
                "note",
            ],
        )

        endpoints = data["endpoints"]
        self.assertEqual(endpoints["check"], "api/bookmarks/check/")
        self.assertEqual(endpoints["auto_tags"], "api/bookmarks/auto-tags/")
        self.assertEqual(endpoints["trash"], "api/bookmarks/{id}/trash/")
        # 端点路径必须是相对路径，扩展会自己拼 baseUrl（支持 LD_CONTEXT_PATH 部署）
        for path in endpoints.values():
            self.assertFalse(path.startswith("/"), path)

    def test_features_reflect_profile(self):
        profile = self.user.profile
        profile.enable_sharing = False
        profile.default_mark_unread = True
        profile.default_mark_shared = True
        profile.enable_automatic_html_snapshots = False
        profile.save()

        data = self.get(reverse("linkding:api.extension_meta")).data
        self.assertFalse(data["features"]["enable_sharing"])
        self.assertTrue(data["features"]["default_mark_unread"])
        self.assertTrue(data["features"]["default_mark_shared"])
        self.assertFalse(data["features"]["enable_automatic_html_snapshots"])
        # 契约只声明客户端真正消费的键，别在这里堆「预留」字段
        self.assertEqual(
            set(data["features"]),
            {
                "enable_sharing",
                "enable_public_sharing",
                "default_mark_unread",
                "default_mark_shared",
                "enable_automatic_html_snapshots",
            },
        )

    def test_declared_endpoints_resolve(self):
        """声明即须可解析，否则契约说完美、实际 404。"""
        for name, path in ENDPOINTS.items():
            url = "/" + path.format(id=1)
            try:
                resolve(url)
            except Resolver404:
                self.fail(f"endpoints[{name}] 声明为 {path}，但 {url} 无法解析")

    def test_rules_version_matches_fixtures(self):
        fixtures = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))

        self.assertEqual(fixtures["rules_version"], TAG_RULES_VERSION)

    @override_settings(LD_DISABLE_ASSET_UPLOAD=True)
    def test_snapshot_capability_follows_setting(self):
        data = self.get(reverse("linkding:api.extension_meta")).data
        self.assertFalse(data["capabilities"]["snapshot_upload"])

    def test_tag_rules_match_frontend_kernel(self):
        """Python 与 JS 的规则默认值必须一致。"""
        kernel_rules = read_kernel_rules()

        self.assertEqual(TAG_RULES, kernel_rules)
        self.assertIn("max_suggestions_compact", kernel_rules)
        self.assertIn("max_suggestions_search", kernel_rules)

