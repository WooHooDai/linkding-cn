from urllib.parse import parse_qs, urlparse

from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from bookmarks.tests_e2e.helpers import LinkdingE2ETestCase


class LayoutDrawerInPlaceE2ETestCase(LinkdingE2ETestCase):
    """抽屉里的开关就地生效：搜索词胶囊就地重切、工具栏按钮就地翻显隐，都不整页刷新。"""

    def setUp(self) -> None:
        super().setUp()
        profile = self.get_or_create_test_user().profile
        profile.items_per_page = 10
        profile.save()
        self.setup_numbered_bookmarks(2, with_tags=True)
        self.setup_tag(name="alpha")
        self.bundle = self.setup_bundle(name="alpha-bundle")
        self.bundle_beta = self.setup_bundle(name="beta-bundle")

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

    # ---------- `~` 过滤器语法：开关只管长相，不管能不能用 ----------

    def type_word(self, page, word):
        page.locator(".search-token-editor").click()
        page.keyboard.type(word)
        # 候选是防抖取的（250ms），等它落地再判断菜单
        page.wait_for_timeout(800)

    def submit_word(self, page, word):
        self.type_word(page, word)
        # 菜单开着时回车会落到候选（`~` 的说明行也占位），先收起再点回车按钮
        page.keyboard.press("Escape")
        page.locator("form#search button.search-submit").click()
        # 提交会带走一串参数；等地址栏真的换掉了，再回头读它
        page.wait_for_function("() => location.search.length > 0")

    def test_filter_suggestions_available_when_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            self.type_word(page, "~alpha")
            # 菜单是防抖取的，等它真的开出来再数行
            expect(page.locator("ld-search-autocomplete .menu.open")).to_have_count(1)
            # 胶囊关着只是不画胶囊，`~` 的候选照样要给
            expect(
                page.locator(".menu-item.group-item", has_text="Filters")
            ).to_have_count(1)
            expect(
                page.locator(".menu-item", has_text="alpha-bundle")
            ).to_have_count(1)

    def test_filter_candidate_picks_as_text_when_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            # 触发词前面还有别的条件：选中过滤器不能把它们一起冲掉
            self.type_word(page, "#alpha ~alp")
            expect(page.locator("ld-search-autocomplete .menu.open")).to_have_count(1)
            page.locator(".menu-item", has_text="alpha-bundle").first.click()
            # 选完落成一段纯文本，其余条件原样还在
            expect(page.locator(".search-chip")).to_have_count(0)
            expect(page.locator(".search-token-editor")).to_contain_text("~alpha-bundle")
            expect(page.locator(".search-token-editor")).to_contain_text("#alpha")
            self.assertEqual(
                page.locator("input[name=q]").input_value().strip(), "#alpha"
            )
            self.assertEqual(
                page.locator("input[name=bundle]").input_value(), str(self.bundle.id)
            )

            # 带着这串条件提交：过滤器进 bundle，其余仍是 q
            page.keyboard.press("Escape")
            page.locator("form#search button.search-submit").click()
            page.wait_for_function("() => location.search.length > 0")
            query = parse_qs(urlparse(page.url).query)
            self.assertEqual(query.get("bundle"), [str(self.bundle.id)])
            self.assertEqual(query.get("q", [""])[0].strip(), "#alpha")

    def test_filter_word_submits_as_bundle_when_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            self.submit_word(page, "~alpha-bundle")
            query = parse_qs(urlparse(page.url).query)
            # 命中的过滤器走 bundle 参数，并且不残留在 q 里
            self.assertEqual(query.get("bundle"), [str(self.bundle.id)])
            self.assertEqual(query.get("q", [""])[0].strip(), "")
            # 胶囊关着：它是一段普通文本，不是胶囊
            expect(page.locator(".search-chip")).to_have_count(0)
            # 回来的那一页把过滤器写成文本摆出来
            expect(page.locator(".search-token-editor")).to_contain_text("alpha-bundle")

    def test_filter_candidate_pick_drops_previous_filter(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            self.type_word(page, "~alpha-bundle 我 ~be")
            expect(page.locator("ld-search-autocomplete .menu.open")).to_have_count(1)
            # 候选上屏的那一刻，先前那枚过滤器当场让位
            page.locator(".menu-item", has_text="beta-bundle").first.click()
            editor = page.locator(".search-token-editor")
            expect(editor).not_to_contain_text("alpha-bundle")
            expect(editor).to_contain_text("~beta-bundle")
            expect(editor).to_contain_text("我")
            self.assertEqual(page.locator("input[name=q]").input_value().strip(), "我")
            self.assertEqual(
                page.locator("input[name=bundle]").input_value(),
                str(self.bundle_beta.id),
            )

    def test_hand_typed_filter_word_waits_for_space(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            editor = page.locator(".search-token-editor")
            editor.click()
            # 手打的名字还没按空格：这一枚还没「写完」，先不动前面的过滤器
            page.keyboard.type("~alpha-bundle 我 ~beta-bundle")
            expect(editor).to_contain_text("alpha-bundle")
            # 补上那个空格，先前那枚才让位
            page.keyboard.type(" ")
            expect(editor).not_to_contain_text("alpha-bundle")
            expect(editor).to_contain_text("~beta-bundle")
            self.assertEqual(
                page.locator("input[name=bundle]").input_value(),
                str(self.bundle_beta.id),
            )

    def test_last_filter_word_wins_while_typing_with_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            editor = page.locator(".search-token-editor")
            editor.click()
            page.keyboard.type("~alpha-bundle 我 ~beta-bundle ")
            # 服务端只认一枚过滤器：后写的算数，前一枚在打字过程中就让位了，
            # 不用等提交
            expect(editor).not_to_contain_text("alpha-bundle")
            expect(editor).to_contain_text("~beta-bundle")
            expect(editor).to_contain_text("我")
            self.assertEqual(page.locator("input[name=q]").input_value().strip(), "我")
            self.assertEqual(
                page.locator("input[name=bundle]").input_value(),
                str(self.bundle_beta.id),
            )

            page.keyboard.press("Escape")
            page.locator("form#search button.search-submit").click()
            page.wait_for_function("() => location.search.length > 0")
            query = parse_qs(urlparse(page.url).query)
            self.assertEqual(query.get("bundle"), [str(self.bundle_beta.id)])
            self.assertEqual(query.get("q", [""])[0].strip(), "我")

    def test_unknown_filter_word_survives_a_later_filter_with_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            # 后半截不是过滤器，就算写在后面也不能删：它只是个普通搜索词
            self.submit_word(page, "~alpha-bundle 我 ~nosuchfilter ")
            query = parse_qs(urlparse(page.url).query)
            self.assertEqual(query.get("bundle"), [str(self.bundle.id)])
            self.assertEqual(query.get("q", [""])[0].strip(), "我 ~nosuchfilter")

    def test_unknown_filter_word_stays_search_term_when_chips_disabled(self):
        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            self.submit_word(page, "~nosuchfilter")
            query = parse_qs(urlparse(page.url).query)
            # 没命中任何过滤器：`~` 就是个普通搜索词，原样进 q
            self.assertEqual(query.get("q", [""])[0].strip(), "~nosuchfilter")
            self.assertNotIn("bundle", query)

    def test_filter_word_becomes_chip_when_chips_enabled(self):
        profile = self.get_or_create_test_user().profile
        profile.enable_search_chips = True
        profile.save()

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            self.submit_word(page, "~alpha-bundle")
            query = parse_qs(urlparse(page.url).query)
            # 胶囊开着：同一句话变成胶囊，走的还是 bundle 参数
            self.assertEqual(query.get("bundle"), [str(self.bundle.id)])
            expect(page.locator(".search-chip")).to_have_count(1)

    def test_last_filter_word_wins_with_chips_enabled(self):
        profile = self.get_or_create_test_user().profile
        profile.enable_search_chips = True
        profile.save()

        with sync_playwright() as p:
            page = self.open(reverse("linkding:bookmarks.index"), p)
            page.wait_for_load_state("networkidle")

            editor = page.locator(".search-token-editor")
            editor.click()
            page.keyboard.type("~alpha-bundle 我 ~beta-bundle ")
            # 胶囊模式同一口径：只留最后写的那枚过滤器胶囊
            expect(page.locator(".search-chip.is-bundle")).to_have_count(1)
            expect(page.locator(".search-chip.is-bundle")).to_contain_text("beta-bundle")
            self.assertEqual(page.locator("input[name=q]").input_value().strip(), "我")
            self.assertEqual(
                page.locator("input[name=bundle]").input_value(),
                str(self.bundle_beta.id),
            )
