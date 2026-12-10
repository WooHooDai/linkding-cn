"""`+xxx` / `-xxx` 存在性语法的查询行为。

维度清单本身由 search_dimensions 与 search_syntax 钉住（见
test_search_dimensions / test_search_syntax），这里只验证落到查询上的语义。
"""

import tempfile
from pathlib import Path

from django.test import TestCase

from bookmarks.models import Annotation, BookmarkAsset, BookmarkSearch, FaviconCache
from bookmarks.queries import query_bookmarks
from bookmarks.services.favicon_domains import invalidate_visible_domains
from bookmarks.services.search_query_parser import (
    expression_to_string,
    parse_search_query,
)
from bookmarks.tests.helpers import BookmarkFactoryMixin

PNG_BYTES = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40

# provider 给无图标站点返回的「字母牌」：只有圆和文字，没有任何路径
MONOGRAM_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">\n'
    b'  <circle cx="50" cy="50" r="40" fill="#808080" />\n'
    b'  <text x="50" y="65" font-family="Times New Roman, serif" font-size="50"'
    b' fill="white" text-anchor="middle">Q</text>\n'
    b"</svg>"
)


class SearchPresenceTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.user = self.get_or_create_test_user()
        self.profile = self.user.profile

    def query(self, q):
        return list(query_bookmarks(self.user, self.profile, BookmarkSearch(q=q)))

    def setup_annotated(self, title, selected_text="text", note_content=""):
        bookmark = self.setup_bookmark(title=title)
        Annotation.objects.create(
            bookmark=bookmark,
            selector={"type": "TextQuoteSelector", "exact": selected_text},
            selected_text=selected_text,
            note_content=note_content,
        )
        return bookmark

    def test_tags(self):
        tagged = self.setup_bookmark(tags=[self.setup_tag(name="t")])
        untagged = self.setup_bookmark()

        self.assertEqual(self.query("+tag"), [tagged])
        self.assertEqual(self.query("-tag"), [untagged])
        # 与既有关键词同义：`!untagged` 是老写法
        self.assertEqual(self.query("-tag"), self.query("!untagged"))

    def test_highlights_and_annotations_are_distinct(self):
        # 只有划线、没有批注文字的书签：有高亮、没有批注
        highlight_only = self.setup_annotated("Highlight only", note_content="")
        annotated = self.setup_annotated("Annotated", note_content="note")
        plain = self.setup_bookmark(title="Plain")

        self.assertCountEqual(self.query("+hl"), [highlight_only, annotated])
        self.assertCountEqual(self.query("-hl"), [plain])
        self.assertCountEqual(self.query("+ann"), [annotated])
        self.assertCountEqual(self.query("-ann"), [highlight_only, plain])

    def test_snapshot_covers_data_snapshots_not_only_html(self):
        from bookmarks.tests.helpers import BookmarkFactoryMixin as _mixin  # noqa: F401

        html = self.setup_bookmark(title="HTML")
        html.latest_snapshot = self.setup_asset(
            bookmark=html, content_type="text/html"
        )
        html.save(update_fields=["latest_snapshot"])

        # json 数据快照也算「有快照」，这是把参数从 html_snapshot 改名成
        # snapshot 的直接原因
        data = self.setup_bookmark(title="JSON")
        data.latest_snapshot = self.setup_asset(
            bookmark=data, content_type="application/json"
        )
        data.save(update_fields=["latest_snapshot"])

        none = self.setup_bookmark(title="None")

        self.assertCountEqual(self.query("+snapshot"), [html, data])
        self.assertEqual(self.query("-snapshot"), [none])

    def test_preview_image_either_source_counts(self):
        local = self.setup_bookmark(title="Local", preview_image_file="shot.png")
        remote = self.setup_bookmark(title="Remote")
        remote.preview_image_remote_url = "https://example.com/shot.png"
        remote.save(update_fields=["preview_image_remote_url"])
        none = self.setup_bookmark(title="None")

        self.assertCountEqual(self.query("+preview_image"), [local, remote])
        self.assertEqual(self.query("-preview_image"), [none])

    def test_favicon_follows_render_normalization(self):
        with tempfile.TemporaryDirectory() as tmp, self.settings(LD_FAVICON_FOLDER=tmp):
            (Path(tmp) / "xhslink.ico").write_bytes(PNG_BYTES)
            FaviconCache.objects.create(
                domain="xhslink.com",
                favicon_file="xhslink.ico",
                status=FaviconCache.STATUS_SUCCESS,
            )
            alias = self.setup_bookmark(title="Alias", url="https://xhslink.cn/note")
            target = self.setup_bookmark(title="Target", url="https://xhslink.com/note")
            unrelated = self.setup_bookmark(
                title="Unrelated", url="https://example.com/x"
            )

            self.profile.custom_domain_root = "xhslink.cn -> xhslink.com"
            self.profile.save()
            invalidate_visible_domains()

            self.assertCountEqual(self.query("+favicon"), [alias, target])
            self.assertEqual(self.query("-favicon"), [unrelated])

    def test_favicon_counts_retained_file_after_failed_refresh(self):
        """抓取失败时旧文件会保留（过期图标仍可用），列表里看得见 → 必须算「有」。"""
        with tempfile.TemporaryDirectory() as tmp, self.settings(LD_FAVICON_FOLDER=tmp):
            (Path(tmp) / "kept.example.com.png").write_bytes(PNG_BYTES)
            FaviconCache.objects.create(
                domain="kept.example.com",
                favicon_file="kept.example.com.png",
                status=FaviconCache.STATUS_FAILED,
                retry_count=2,
            )
            kept = self.setup_bookmark(title="Kept", url="https://kept.example.com/a")
            no_icon = self.setup_bookmark(title="NoIcon", url="https://none.example.com/b")
            invalidate_visible_domains()

            self.assertEqual(self.query("+favicon"), [kept])
            self.assertEqual(self.query("-favicon"), [no_icon])

    def test_favicon_placeholder_file_counts_as_missing(self):
        """provider 的字母牌占位图不是站点图标，渲染时会被兜底图替代 → 算「没有」。"""
        with tempfile.TemporaryDirectory() as tmp, self.settings(LD_FAVICON_FOLDER=tmp):
            (Path(tmp) / "mono.example.com.svg").write_bytes(MONOGRAM_SVG)
            FaviconCache.objects.create(
                domain="mono.example.com",
                favicon_file="mono.example.com.svg",
                status=FaviconCache.STATUS_SUCCESS,
            )
            mono = self.setup_bookmark(title="Mono", url="https://mono.example.com/a")
            other = self.setup_bookmark(title="Other", url="https://other.example.com/b")
            invalidate_visible_domains()

            self.assertEqual(self.query("+favicon"), [])
            self.assertCountEqual(self.query("-favicon"), [mono, other])

    def test_favicon_separates_local_instances_by_port(self):
        """非默认端口进缓存键：同一主机不同端口的实例各有自己的图标，不互相串。"""
        with tempfile.TemporaryDirectory() as tmp, self.settings(LD_FAVICON_FOLDER=tmp):
            (Path(tmp) / "localhost_8000.png").write_bytes(PNG_BYTES)
            FaviconCache.objects.create(
                domain="localhost:8000",
                favicon_file="localhost_8000.png",
                status=FaviconCache.STATUS_SUCCESS,
            )
            port_8000 = self.setup_bookmark(
                title="Dev 8000", url="http://localhost:8000/bookmarks"
            )
            port_3000 = self.setup_bookmark(
                title="Dev 3000", url="http://localhost:3000/bookmarks"
            )
            invalidate_visible_domains()

            self.assertEqual(port_8000.domain, "localhost:8000")
            self.assertEqual(self.query("+favicon"), [port_8000])
            self.assertCountEqual(self.query("-favicon"), [port_3000])

    def test_favicon_negation_matches_all_without_visible_domains(self):
        """一个能渲染真图标的域名都没有时，所有书签都是兜底图，`-favicon` 应命全部。

        面板/URL 路径用 None 表示「不加条件」，语法路径要把这种情况显式当成 Q()，
        否则 `-favicon` 会错误地什么都不匹配。
        """
        a = self.setup_bookmark(title="A", url="https://a.example.com/x")
        b = self.setup_bookmark(title="B", url="https://b.example.com/y")
        invalidate_visible_domains()

        self.assertEqual(self.query("+favicon"), [])
        self.assertCountEqual(self.query("-favicon"), [a, b])

    def test_favicon_file_missing_on_disk_counts_as_missing(self):
        """库里还记着文件名但磁盘上没有文件 → 渲染是兜底图，筛选也不能算「有」。"""
        with tempfile.TemporaryDirectory() as tmp, self.settings(LD_FAVICON_FOLDER=tmp):
            FaviconCache.objects.create(
                domain="gone.example.com",
                favicon_file="gone.example.com.png",
                status=FaviconCache.STATUS_SUCCESS,
            )
            gone = self.setup_bookmark(title="Gone", url="https://gone.example.com/a")
            invalidate_visible_domains()

            self.assertEqual(self.query("+favicon"), [])
            self.assertEqual(self.query("-favicon"), [gone])

    def test_text_dimensions(self):
        full = self.setup_bookmark(
            title="Titled",
            description="Desc",
            author="Author",
            notes="Note",
        )
        bare = self.setup_bookmark(title="", description="", author="", notes="")

        for name in ("title", "desc", "author", "note"):
            self.assertEqual(self.query(f"+{name}"), [full], name)
            self.assertEqual(self.query(f"-{name}"), [bare], name)

    def test_unknown_dimension_stays_a_plain_term(self):
        # 拼错或不是维度的词不该变成「匹配全部」的条件，也不该被吞掉
        bookmark = self.setup_bookmark(title="x +foo y")
        self.setup_bookmark(title="plain")

        self.assertEqual(self.query("+foo"), [bookmark])
        self.assertEqual(self.query("+tagrest"), [])

    def test_case_insensitive_and_composable(self):
        tagged = self.setup_bookmark(tags=[self.setup_tag(name="t")], unread=True)
        untagged = self.setup_bookmark()

        self.assertEqual(self.query("+TAG"), [tagged])
        self.assertEqual(self.query("+tag -snapshot"), [tagged])
        # not 与减号等价
        self.assertEqual(self.query("not +tag"), self.query("-tag"))

    def test_round_trip(self):
        for q in ("+tag", "-favicon", "+snapshot -note", "not (+tag or -hl)"):
            self.assertEqual(expression_to_string(parse_search_query(q)), q)
