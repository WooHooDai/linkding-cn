from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from bookmarks.tests_e2e.helpers import LinkdingE2ETestCase


class LayoutDrawerInPlaceE2ETestCase(LinkdingE2ETestCase):
    """抽屉里的开关就地生效：工具栏按钮关掉就地隐藏，不整页刷新。"""

    def setUp(self) -> None:
        super().setUp()
        profile = self.get_or_create_test_user().profile
        profile.items_per_page = 10
        profile.save()
        self.setup_numbered_bookmarks(2, with_tags=True)

    def open_drawer(self, playwright, url=None):
        page = self.open(url or reverse("linkding:bookmarks.index"), playwright)
        page.wait_for_load_state("networkidle")
        page.locator("[data-layout-drawer-toggle]").first.click()
        page.locator("[data-layout-tab='page']").click()
        # 记一个标记：整页重载会把它清掉，就地更新则原样还在
        page.evaluate("window.__ldMarker = 'kept'")
        self.resetReloads()
        return page

    def test_dom_switch_applies_before_server_answers(self):
        with sync_playwright() as p:
            width = 1400
            page = self.open_drawer(p)
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_timeout(200)
            # 点下去到界面变样之间不夹一次网络往返：点完当场就该是新值
            before, after = page.evaluate(
                """
                () => {
                  const input = document.querySelector(
                    "input[name='sticky_header_controls']"
                  );
                  const header = document.querySelector('.section-header');
                  const before = header.getAttribute('data-sticky-on');
                  input.click();
                  return [before, header.getAttribute('data-sticky-on')];
                }
                """
            )
            self.assertNotEqual(before, after)
            self.assertEqual(after, "true" if before == "false" else "false")

    def test_push_sets_width_without_transition(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")
            page.set_viewport_size({"width": 1400, "height": 800})
            page.wait_for_timeout(200)
            # 让位宽度一旦做成过渡，就要每帧重排整份文档（25 行列表约 7ms/帧），
            # 开合时看着就是一顿一顿
            transition = page.evaluate(
                "() => getComputedStyle(document.body).transitionProperty"
            )
            self.assertNotIn("padding", transition)
            page.locator("[data-layout-drawer-toggle]").first.click()
            page.wait_for_timeout(50)
            # 第一帧就该是最终宽度，不靠过渡慢慢挪
            pushed = page.evaluate(
                """
                () => ({
                  push: document.body.classList.contains('layout-drawer-push'),
                  padding: getComputedStyle(document.body).paddingInlineStart,
                })
                """
            )
            self.assertTrue(pushed["push"])
            self.assertEqual(pushed["padding"], "372px")

    def test_search_chips_toggle_rerenders_in_place(self):
        with sync_playwright() as p:
            page = self.open_drawer(p)

            editor = page.locator(".search-token-editor")
            editor.click()
            page.keyboard.type("#alpha ")
            # 胶囊关闭时整串是普通文本，不会切成胶囊
            expect(page.locator(".search-chip")).to_have_count(0)

            page.locator("input[name='enable_search_chips']").check()
            expect(page.locator(".search-chip")).to_have_count(1)
            self.assertReloads(0)
            self.assertEqual(page.evaluate("window.__ldMarker"), "kept")

            # 关掉再回来：胶囊退化成普通文本，查询串本身不丢
            page.locator("input[name='enable_search_chips']").uncheck()
            expect(page.locator(".search-chip")).to_have_count(0)
            self.assertReloads(0)
            self.assertEqual(page.evaluate("window.__ldMarker"), "kept")
            self.assertEqual(
                page.locator("input[name='q']").input_value().strip(), "#alpha"
            )

    def test_chips_toggle_keeps_bundle_filter(self):
        profile = self.get_or_create_test_user().profile
        profile.enable_search_chips = True
        profile.save()

        with sync_playwright() as p:
            url = f"{reverse('linkding:bookmarks.index')}?bundle={self.bundle.id}"
            page = self.open_drawer(p, url)
            bundle_input = page.locator("input[name=bundle]").first
            expect(page.locator(".search-chip")).to_have_count(1)
            self.assertEqual(bundle_input.input_value(), str(self.bundle.id))

            # 关掉胶囊不是关掉过滤器：条件退成文本，bundle 参数原地不动
            page.locator("input[name='enable_search_chips']").uncheck()
            expect(page.locator(".search-chip")).to_have_count(0)
            expect(page.locator(".search-token-editor")).to_contain_text("~alpha-bundle")
            self.assertEqual(bundle_input.input_value(), str(self.bundle.id))
            self.assertReloads(0)
            self.assertEqual(page.evaluate("window.__ldMarker"), "kept")

            # 再打开：同一条件原样回到胶囊
            page.locator("input[name='enable_search_chips']").check()
            expect(page.locator(".search-chip")).to_have_count(1)
            self.assertEqual(bundle_input.input_value(), str(self.bundle.id))

    def test_table_columns_follow_panel_space(self):
        """表格列宽跟着让位后的可用宽度走，三轨共用一份，不会被上一状态的宽度卡住。"""
        profile = self.get_or_create_test_user().profile
        profile.bookmark_view_mode = "table"
        profile.save()

        cols_js = """
        () => {
          const read = (el) =>
            (el?.style.getPropertyValue("--ld-table-cols") || "")
              .trim()
              .split(" ")
              .filter(Boolean);
          const cols = read(document.querySelector("ul.view-table"));
          return {
            sum: cols.reduce((sum, v) => sum + parseInt(v, 10), 0),
            header: read(document.querySelector("ul.table-header-list")),
            body: cols,
          };
        }
        """
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")
            # 视口要够宽：抽屉让位是在「侧边栏 + 抽屉都放得下」时才发生的
            page.set_viewport_size({"width": 1680, "height": 900})
            page.wait_for_timeout(300)
            wide = page.evaluate(cols_js)
            self.assertTrue(wide["sum"] > 0)
            # 表头轨道与主体轨道必须是同一份列宽，否则表头和内容错位
            self.assertEqual(wide["header"], wide["body"])

            page.locator("[data-layout-drawer-toggle]").first.click()
            page.wait_for_timeout(400)
            pushed = page.evaluate(cols_js)
            # 让位吃掉了 360px，列宽要跟着收，不能停在旧宽度
            self.assertLess(pushed["sum"], wide["sum"])
            self.assertEqual(pushed["header"], pushed["body"])

            page.locator("[data-layout-drawer-close]").first.click()
            page.wait_for_timeout(400)
            restored = page.evaluate(cols_js)
            self.assertEqual(restored["sum"], wide["sum"])

    def test_tool_switch_toggles_button_in_place(self):
        with sync_playwright() as p:
            page = self.open_drawer(p)

            page.locator("[data-drawer-disclosure='toolbar-action-order']").click()
            toggle = page.locator(
                "[data-drawer-order-enabled][data-order-key='bulk_edit']"
            )
            button = page.locator("[data-toolbar-action='bulk_edit']").first
            expect(button).to_be_visible()

            # 关掉「批量编辑」：按钮就地隐藏，不重载
            toggle.uncheck()
            expect(button).to_be_hidden()
            self.assertReloads(0)
            self.assertEqual(page.evaluate("window.__ldMarker"), "kept")

            # 再打开：同一个元素回来，不用重新取页面
            toggle.check()
            expect(button).to_be_visible()
            self.assertReloads(0)
            self.assertEqual(page.evaluate("window.__ldMarker"), "kept")
