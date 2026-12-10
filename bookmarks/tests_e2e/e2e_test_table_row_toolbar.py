import re

from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from bookmarks.models import UserProfile
from bookmarks.tests_e2e.helpers import LinkdingE2ETestCase


class TableRowToolbarE2ETestCase(LinkdingE2ETestCase):
    """表格视图的行内操作栏：按分隔线分行，点击按钮后钉住，再点行尾入口收起。"""

    def setup_table_profile(self):
        profile = self.get_or_create_test_user().profile
        profile.bookmark_view_mode = UserProfile.BOOKMARK_VIEW_MODE_TABLE
        profile.bookmark_quick_tags = [
            {"tag_name": "reading", "label": "Read", "display_mode": "icon"},
            {"tag_name": "work", "label": "Work", "display_mode": "icon"},
        ]
        profile.save()

    def test_panel_is_hydrated_on_demand(self):
        self.setup_table_profile()
        self.setup_bookmark(title="Target")
        self.setup_bookmark(title="Other")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1440, "height": 900})

            item = self.locate_bookmark("Target")

            # 首屏：操作栏还在惰性模板里，既不占渲染树也不匹配样式
            self.assertEqual(0, item.locator(".actions").count())
            self.assertEqual(1, item.locator("template.row-ops-tpl").count())
            # 行尾入口必须一开始就在，否则没有可点的地方
            expect(item.locator(".row-ops-btn")).to_be_visible()

            # 指针进到行里才水合，而且只水合这一行
            item.locator(".cell-title").hover()
            expect(item.locator(".actions")).to_have_count(1)
            self.assertEqual(
                1, page.locator("ul.view-table li[ld-bookmark-item] .actions").count()
            )
            expect(item.locator(".actions")).to_be_hidden()

            # 水合后交互与原来一致：悬停行尾入口显形
            item.locator(".row-ops-btn").hover()
            expect(item.locator(".actions")).to_be_visible()

    def test_panel_hydrates_on_keyboard_focus(self):
        self.setup_table_profile()
        self.setup_bookmark(title="Target")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1440, "height": 900})

            item = self.locate_bookmark("Target")
            self.assertEqual(0, item.locator(".actions").count())

            # 键盘走到行尾入口：面板在聚焦那一刻水合，后续 Tab 才进得去
            item.locator(".row-ops-btn").focus()
            expect(item.locator(".actions")).to_have_count(1)

    def test_action_panel_splits_into_rows(self):
        self.setup_table_profile()
        tags = [self.setup_tag(name=name) for name in ("reading", "work")]
        self.setup_bookmark(title="Target", tags=tags)
        self.setup_bookmark(title="Other")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1440, "height": 900})

            item = self.locate_bookmark("Target")
            lines = item.locator(".actions-line")
            panel = item.locator(".actions")

            item.locator(".row-ops-btn").hover()
            expect(panel).to_be_visible()

            # 日期在表格视图里是独立列，那一组不占行；它尾部的分隔线也要一起收掉，
            # 否则行首会多出一根竖线（窄屏横排时最明显）
            expect(lines.first).to_be_hidden()
            expect(lines.last).to_be_visible()
            expect(item.locator(".actions > .toolbar-sep").first).to_be_hidden()

            # 每组一行：纵向堆叠，右缘贴齐行尾入口
            first = lines.nth(1).bounding_box()
            second = lines.nth(2).bounding_box()
            last = lines.last.bounding_box()
            self.assertLess(first["y"], second["y"])
            self.assertLess(second["y"], last["y"])
            self.assertAlmostEqual(
                first["x"] + first["width"], last["x"] + last["width"], delta=2
            )

            # 分隔线已经换成换行，面板里不该再出现竖线
            expect(item.locator(".actions .toolbar-sep:visible")).to_have_count(0)

    def test_click_pins_panel_until_toggled(self):
        self.setup_table_profile()
        tags = [self.setup_tag(name=name) for name in ("reading", "work")]
        self.setup_bookmark(title="Target", tags=tags)

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1440, "height": 900})

            item = self.locate_bookmark("Target")
            panel = item.locator(".actions")
            ops = item.locator(".row-ops-btn")

            ops.hover()
            expect(panel).to_be_visible()
            expect(item).not_to_have_class(re.compile(r"\btoolbar-visible\b"))

            # 点一下面板里的按钮：面板钉住，指针移开也不收
            item.locator(".quick-tag-btn").first.click()
            expect(item).to_have_class(re.compile(r"\btoolbar-visible\b"))
            page.mouse.move(200, 800)
            expect(panel).to_be_visible()

            # 再点行尾入口：收起
            ops.click()
            expect(panel).to_be_hidden()
            expect(item).not_to_have_class(re.compile(r"\btoolbar-visible\b"))

            # 悬停预览没有被影响：移开再回来仍然显形
            page.mouse.move(200, 800)
            ops.hover()
            expect(panel).to_be_visible()

            # 点开钉住，点表格外收起
            ops.click()
            page.mouse.move(200, 800)
            expect(panel).to_be_visible()
            page.locator(".page-title h1").click()
            expect(panel).to_be_hidden()

    def test_panel_flips_up_on_last_row(self):
        self.setup_table_profile()
        for index in range(30):
            self.setup_bookmark(title=f"Bookmark {index}")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1280, "height": 720})
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(300)

            # 末行下面就是吸底分页器，面板只能往上翻，不能被分页器压住一半
            last_item = self.locate_bookmark("Bookmark 0")
            last_item.locator(".row-ops-btn").hover()
            panel = last_item.locator(".actions")
            expect(panel).to_be_visible()
            expect(last_item).to_have_class(re.compile(r"\bactions-flip-up\b"))
            panel_box = panel.bounding_box()
            pager_box = page.locator(".bookmark-pagination").bounding_box()
            self.assertLessEqual(panel_box["y"] + panel_box["height"], pager_box["y"])

    def test_panel_opens_downward_on_first_row(self):
        self.setup_table_profile()
        for index in range(8):
            self.setup_bookmark(title=f"Bookmark {index}")

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.set_viewport_size({"width": 1440, "height": 900})

            # 首行上方就是吸顶表头，面板只能往下长，不能被裁掉
            first_item = self.locate_bookmark("Bookmark 7")
            first_item.locator(".row-ops-btn").hover()
            panel = first_item.locator(".actions")
            expect(panel).to_be_visible()
            panel_box = panel.bounding_box()
            scroll_box = page.locator(".table-body-scroll").bounding_box()
            self.assertGreaterEqual(panel_box["y"], scroll_box["y"])
            self.assertLessEqual(
                panel_box["y"] + panel_box["height"],
                scroll_box["y"] + scroll_box["height"],
            )
