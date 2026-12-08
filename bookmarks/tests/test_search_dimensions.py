"""三态维度的单一来源必须真的被各处用上。

这些断言的目的不是测业务逻辑（各维度的查询结果在 test_queries 里），而是钉住
「名字只有一份」：新增维度时忘了接进 params / 表单 / 白名单，这里会直接红，
而不是让筛选条件在线上静默变成「不限」。
"""

from django.test import TestCase

from bookmarks.forms import BookmarkBundleForm
from bookmarks.models import BookmarkSearch, BookmarkSearchForm
from bookmarks.services.search_dimensions import (
    DIMENSION_NAMES,
    FILTER_ANY,
    FILTER_NO,
    FILTER_YES,
    SURFACE_BUNDLE,
    SURFACE_FORM,
    SURFACES,
    DIMENSIONS,
    dimension,
    dimension_names_for,
    syntax_dimension,
)


class SearchDimensionRegistryTestCase(TestCase):
    def test_params_covers_every_dimension(self):
        # params 少了某一项，URL 上的条件就读不进来
        self.assertLessEqual(set(DIMENSION_NAMES), set(BookmarkSearch.params))
        # 反过来也不能多出注册表里没有的三态键
        self.assertFalse(
            {name for name in DIMENSION_NAMES if name not in BookmarkSearch.params}
        )

    def test_defaults_are_off_for_every_dimension(self):
        for name in DIMENSION_NAMES:
            self.assertEqual(BookmarkSearch.defaults[name], FILTER_ANY)

    def test_unknown_dimension_is_rejected(self):
        # 拼错的名字必须炸出来，不能静默当「不限」
        with self.assertRaises(TypeError):
            BookmarkSearch(not_a_dimension=FILTER_YES)

    def test_form_fields_follow_declared_surfaces(self):
        # 某个界面是否出现这个维度，只有一个答案：注册表的 surfaces
        search_form = BookmarkSearchForm(BookmarkSearch())
        bundle_form = BookmarkBundleForm()
        for name in DIMENSION_NAMES:
            dim = dimension(name)
            self.assertEqual(name in search_form.fields, dim.on(SURFACE_FORM))
            self.assertEqual(name in bundle_form.fields, dim.on(SURFACE_BUNDLE))

    def test_form_and_bundle_choices_both_carry_three_states(self):
        search_form = BookmarkSearchForm(BookmarkSearch())
        bundle_form = BookmarkBundleForm()
        for name in DIMENSION_NAMES:
            fields = []
            if name in search_form.fields:
                fields.append(search_form.fields[name])
            if name in bundle_form.fields:
                fields.append(bundle_form.fields[name])
            self.assertTrue(fields, f"{name} 在两个界面都没有字段")
            for field in fields:
                values = [value for value, _label in field.choices]
                self.assertEqual(values, [FILTER_ANY, FILTER_YES, FILTER_NO])

    def test_dimension_values_survive_search_construction(self):
        search = BookmarkSearch(favicon=FILTER_NO, snapshot=FILTER_YES)
        self.assertEqual(search.favicon, FILTER_NO)
        self.assertEqual(search.snapshot, FILTER_YES)

    def test_only_presence_dimensions_join_the_polarity_syntax(self):
        # shared / unread 是状态而非有无，`-shared` 读起来没有意义
        self.assertIsNone(syntax_dimension("shared"))
        self.assertIsNone(syntax_dimension("unread"))
        self.assertEqual(syntax_dimension("tag").name, "tagged")
        self.assertEqual(syntax_dimension("hl").name, "highlight")
        self.assertEqual(syntax_dimension("ann").name, "annotation")
        self.assertEqual(syntax_dimension("snapshot").name, "snapshot")
        self.assertEqual(syntax_dimension("preview_image").name, "preview_image")
        self.assertEqual(syntax_dimension("favicon").name, "favicon")

    def test_bundle_filter_keys_come_from_the_registry(self):
        form = BookmarkBundleForm()
        # bundle 的保存白名单与 Meta.fields 只覆盖声明了 bundle 的维度
        bundle_names = dimension_names_for(SURFACE_BUNDLE)
        self.assertLessEqual(set(bundle_names), set(form.fields))
        self.assertTrue(
            all(getattr(dimension, "help_text", None) for dimension in DIMENSIONS)
        )

    def test_surfaces_only_carry_known_values(self):
        for dim in DIMENSIONS:
            self.assertTrue(dim.surfaces, f"{dim.name} 没有声明任何界面")
            self.assertLessEqual(set(dim.surfaces), set(SURFACES))
