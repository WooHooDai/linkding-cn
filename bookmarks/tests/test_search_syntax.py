import json
import re

from django.test import TestCase
from django.urls import reverse

from bookmarks.queries import _KEYWORD_CONDITIONS
from bookmarks.services.search_query_parser import SearchQueryTokenizer, TokenType
from bookmarks.services.search_dimensions import DIMENSIONS
from bookmarks.services.search_syntax import (
    FIELD_NAMES,
    KEYWORD_NAMES,
    PRESENCE_NAMES,
    search_syntax_payload,
)
from bookmarks.tests.helpers import BookmarkFactoryMixin


class SearchSyntaxTestCase(TestCase, BookmarkFactoryMixin):
    """字段名与关键词只定义在 search_syntax 里，这里守住「定义 → 解析 / 注入」两端。"""

    def setUp(self):
        self.client.force_login(self.get_or_create_test_user())

    def test_every_field_name_is_parsed_as_field_term(self):
        for name in FIELD_NAMES:
            tokens = SearchQueryTokenizer(f"{name}:value").tokenize()
            self.assertEqual(tokens[0].type, TokenType.FIELD_TERM, name)
            self.assertEqual(tokens[0].value, (name, "value"))

    def test_every_keyword_is_parsed_as_special_keyword(self):
        for name in KEYWORD_NAMES:
            tokens = SearchQueryTokenizer(f"!{name}").tokenize()
            self.assertEqual(tokens[0].type, TokenType.SPECIAL_KEYWORD, name)

    def test_every_presence_name_is_parsed_with_its_polarity(self):
        for name in PRESENCE_NAMES:
            for sign, present in (("+", True), ("-", False)):
                tokens = SearchQueryTokenizer(f"{sign}{name}").tokenize()
                self.assertEqual(tokens[0].type, TokenType.PRESENCE, f"{sign}{name}")
                self.assertEqual(tokens[0].value, (present, name))

    def test_presence_covers_every_syntax_dimension(self):
        # 注册表里声明了 syntax_name 的维度必须都进语法清单，否则 `-favicon`
        # 会退回成一个普通词去搜字面值
        declared = {
            dimension.syntax_name
            for dimension in DIMENSIONS
            if dimension.syntax_name is not None
        }
        self.assertLessEqual(declared, set(PRESENCE_NAMES))

    def test_unknown_presence_word_stays_a_term(self):
        tokens = SearchQueryTokenizer("-1 +nope").tokenize()
        self.assertEqual(tokens[0].type, TokenType.TERM)
        self.assertEqual(tokens[1].type, TokenType.TERM)

    def test_every_keyword_has_a_search_condition(self):
        self.assertEqual(set(KEYWORD_NAMES), set(_KEYWORD_CONDITIONS))

    def test_payload_lists_all_definitions(self):
        payload = search_syntax_payload()
        self.assertEqual(
            [field["name"] for field in payload["fields"]], list(FIELD_NAMES)
        )
        self.assertEqual(
            [keyword["name"] for keyword in payload["keywords"]], list(KEYWORD_NAMES)
        )
        self.assertEqual(
            [item["name"] for item in payload["presence"]], list(PRESENCE_NAMES)
        )

    def test_presence_labels_take_polarity_from_the_sign(self):
        # 极性只能由符号决定：每个维度都要有「有 xx」「无 xx」两种说法，
        # 不能把带「有」的 label 直接抄给 `-` 用
        for item in search_syntax_payload()["presence"]:
            self.assertTrue(item["has_label"].startswith("Has "), item)
            self.assertTrue(item["none_label"].startswith("No "), item)
            self.assertNotEqual(item["has_label"], item["none_label"], item)

    def test_payload_only_uses_implemented_value_sources(self):
        # 值候选由前端按来源从页面取数，写错一个就等于该字段没有补全
        sources = {
            field["value_source"]
            for field in search_syntax_payload()["fields"]
            if field["value_source"]
        }
        self.assertLessEqual(sources, {"domains", "authors"})

    def test_bookmarks_page_injects_syntax(self):
        response = self.client.get(reverse("linkding:bookmarks.index"))
        match = re.search(
            r'<script id="ld-search-syntax" type="application/json">(.*?)</script>',
            response.content.decode(),
            re.S,
        )
        self.assertIsNotNone(match, "首页没有注入 ld-search-syntax")

        payload = json.loads(match.group(1))
        self.assertEqual(
            [field["name"] for field in payload["fields"]], list(FIELD_NAMES)
        )
