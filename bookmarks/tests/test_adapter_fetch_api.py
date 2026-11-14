"""测试：适配器 issue（登记/闭合、code 映射、前置守卫、快照、元数据、健康、状态组装）。"""

import os
import shutil
import tempfile
import time
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from bookmarks.models import AdapterIssue, BookmarkAsset
from bookmarks.services import assets, health_checker
from bookmarks.services.preflight import PreflightError, snapshot_preflight
from bookmarks.services.website_loader import WebsiteMetadata
from bookmarks.tests.helpers import BookmarkFactoryMixin, disable_logging
from site_adapters.services import issues
from site_adapters.services.issues import (
    CODE_ACCESS_BLOCKED,
    CODE_CREDENTIAL_MISSING,
    CODE_ENGINE_EMPTY,
    CODE_ENGINE_FAILED,
    CODE_NETWORK_ERROR,
    CODE_PARSE_EMPTY,
)


def _cfg(domain="example.com", ctype="login", user_cookie=""):
    return {
        "_domain_key": domain,
        "_adapter": "official-standard",
        "auth": {"cookie": {"type": ctype}},
        "cookie": {
            "type": ctype,
            "verify": {
                "http_head_probe": {"enabled": True, "invalid_status": [401, 403]},
                "content_check": {"enabled": True},
            },
        },
        "_user_cookie": user_cookie,
    }


class FetchStatusEndpointTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.bookmark = self.setup_bookmark()

    def test_owner_gets_json(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("linkding:bookmarks.fetch_status", args=[self.bookmark.id])
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["state"], "none")
        self.assertFalse(payload["pending"])
        self.assertEqual(len(payload["phases"]), 3)

    def test_other_user_gets_404(self):
        other = self.setup_user()
        self.client.force_login(other)
        response = self.client.get(
            reverse("linkding:bookmarks.fetch_status", args=[self.bookmark.id])
        )
        self.assertEqual(response.status_code, 404)
