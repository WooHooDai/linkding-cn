"""三态「有无」筛选维度的唯一定义处。

这类维度（shared / unread / tagged / highlight / annotation / snapshot /
preview_image / favicon）此前要在四个地方各写一遍名字：BookmarkSearch 的
params、defaults、__init__ 签名、user_params。漏掉一处不会报错，只会静默变成
「不限」——筛选条件凭空消失。判定逻辑、bundle 表单的标签文案、URL 参数白名单
也各有一份。

所以这里定义成数据：名字、标签、两套三态选项、判定方式、出现在哪些界面
（surfaces）、以及 `+`/`-` 存在性语法里叫什么。其余地方只许从这里派生。
"""

from dataclasses import dataclass
from typing import Callable

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils.translation import gettext_lazy as _

# 三态取值。search 参数、bundle 的 search_params、URL 都用这三个字符串；
# `+`/`-` 语法只是它的打字外壳，落到这里仍然是 yes / no。
FILTER_ANY = "off"
FILTER_YES = "yes"
FILTER_NO = "no"

# 维度出现在哪些界面。存在性语法（`+`/`-`）另由 syntax_name 声明，
# 一个维度可以只在语法里存在，不再出现在任何表单控件上。
SURFACE_FORM = "form"
SURFACE_BUNDLE = "bundle"
SURFACES = (SURFACE_FORM, SURFACE_BUNDLE)

Choice = list


def _any_yes_no() -> Choice:
    return [(FILTER_ANY, _("Any")), (FILTER_YES, _("Yes")), (FILTER_NO, _("No"))]


def _any_has_none() -> Choice:
    return [(FILTER_ANY, _("Any")), (FILTER_YES, _("Has")), (FILTER_NO, _("None"))]


def _any_has_missing() -> Choice:
    # 面板里这三个维度用 Off/Has/Missing，与 bundle 的 Any/Has/None 不同
    return [(FILTER_ANY, _("Off")), (FILTER_YES, _("Has")), (FILTER_NO, _("Missing"))]


def _match_nothing() -> Q:
    """空条件不生成 icontains=""（那会匹配全部）：明确表达「什么都不匹配」."""
    return Q(pk__in=[])


def _boolean(field: str) -> Callable[[bool, object], Q]:
    return lambda present, profile: Q(**{field: present})


def _tagged_q(present: bool, profile) -> Q:
    return Q(tags__isnull=not present)


def _tagged_syntax_q(present: bool, profile) -> Q:
    from bookmarks.models import Bookmark

    # AST 里拼 Q 的人不会知道要给 join 出来的重复行补 distinct，所以走 Exists
    if not present:
        return Q(tags__isnull=True)
    return Q(Exists(Bookmark.objects.filter(id=OuterRef("id"), tags__isnull=False)))


def _apply_tagged(query_set: QuerySet, value: str, profile) -> QuerySet:
    if value == FILTER_YES:
        return query_set.filter(tags__isnull=False).distinct()
    if value == FILTER_NO:
        return query_set.filter(tags__isnull=True)
    return query_set


def _snapshot_q(present: bool, profile) -> Q:
    # 任意快照类型都算：html / pdf / json / xml 数据快照都挂在 latest_snapshot 上
    return Q(latest_snapshot__isnull=not present)


def _preview_image_q(present: bool, profile) -> Q:
    # 两个来源任一非空即算「有预览图」，与列表渲染同口径
    empty = Q(preview_image_file="") & Q(preview_image_remote_url="")
    return ~empty if present else empty


def _favicon_q(present: bool, profile) -> Q | None:
    from bookmarks.services.favicon_domains import get_presence_bases

    # 和列表渲染同一个口径：书签 hostname 归一到规范域名后，缓存里有没有
    # 真图标。用 bookmarks.domain 而不是 url 前缀匹配，才认得出子域名与别名。
    exact, suffix = get_presence_bases(
        (getattr(profile, "custom_domain_root", "") or "").strip()
    )
    if not exact:
        # 没有任何域名能渲染出真图标。面板/URL 路径里 None 表示「不加条件」
        # （结果本来就是全部）；语法路径要显式给 Q()，见 _favicon_syntax_q
        return None if not present else _match_nothing()
    domain_q = Q(domain__in=exact)
    for base in suffix:
        domain_q |= Q(domain__endswith=f".{base}")
    return domain_q if present else ~domain_q


def _favicon_syntax_q(present: bool, profile) -> Q:
    """`+favicon` / `-favicon` 的判定。

    与面板路径的区别只在「一个域名都没有图标」这一种情况：此时 `-favicon`
    应当命中全部（所有书签都显示兜底图），而 `Dimension.apply` 的 None 会
    被 `syntax_q` 统一解释成「什么都不匹配」。
    """
    q = _favicon_q(present, profile)
    return Q() if q is None else q


def _highlight_q(present: bool, profile) -> Q:
    from bookmarks.models import Annotation

    exists = Exists(Annotation.objects.filter(bookmark=OuterRef("id")))
    return exists if present else ~exists


def _annotation_q(present: bool, profile) -> Q:
    from bookmarks.models import Annotation

    exists = Exists(
        Annotation.objects.filter(bookmark=OuterRef("id"), note_content__gt="")
    )
    return exists if present else ~exists


@dataclass(frozen=True)
class Dimension:
    name: str
    label: str
    build_q: Callable[[bool, object], Q | None]
    # 面板与 bundle 的两套三态选项：面板里资源三项是 Off/Has/Missing，
    # bundle 统一成 Any/Has/None
    form_choices: Choice
    bundle_choices: Choice
    help_text: str | None = None
    # `+`/`-` 里的写法；None 表示不进存在性语法（shared/unread 是状态，
    # 不是「有没有」）
    syntax_name: str | None = None
    aliases: tuple[str, ...] = ()
    # 少数维度不能简单 filter：标签要 distinct，它们在这里覆盖
    apply_override: Callable[[QuerySet, str, object], QuerySet] | None = None
    # AST 里的判定与面板可能不同（标签走 Exists），默认同 build_q
    syntax_build_q: Callable[[bool, object], Q] | None = None
    # 面板表单里这几项是可选的（资源三项与高亮/批注）
    form_required: bool = True
    # 出现在哪些界面。默认两处都有；某个界面退场时只改这里，
    # 表单字段与模板分支都跟着消失。
    surfaces: tuple[str, ...] = SURFACES
    # 存在性候选里的中性名词：`+hl` 说「有高亮」、`-hl` 说「无高亮」，
    # 极性由符号决定。默认沿用 label，label 自带「有」的几项要单独给
    noun_label: str | None = None

    def on(self, surface: str) -> bool:
        return surface in self.surfaces

    def apply(self, query_set: QuerySet, value: str, profile) -> QuerySet:
        if self.apply_override is not None:
            return self.apply_override(query_set, value, profile)
        if value not in (FILTER_YES, FILTER_NO):
            return query_set
        q = self.build_q(value == FILTER_YES, profile)
        return query_set.filter(q) if q is not None else query_set

    def syntax_q(self, present: bool, profile) -> Q:
        if self.syntax_build_q is not None:
            return self.syntax_build_q(present, profile)
        q = self.build_q(present, profile)
        return _match_nothing() if q is None else q


DIMENSIONS: tuple[Dimension, ...] = (
    Dimension(
        "shared",
        _("Shared"),
        _boolean("shared"),
        _any_yes_no(),
        _any_yes_no(),
        help_text=_("Only show shared bookmarks, or only unshared ones."),
    ),
    Dimension(
        "unread",
        _("Unread"),
        _boolean("unread"),
        _any_yes_no(),
        _any_yes_no(),
        help_text=_("Only show unread bookmarks, or only read ones."),
    ),
    Dimension(
        "tagged",
        _("Has tags"),
        _tagged_q,
        _any_yes_no(),
        _any_has_none(),
        help_text=_("Only show bookmarks that have tags, or only ones without tags."),
        syntax_name="tag",
        apply_override=_apply_tagged,
        syntax_build_q=_tagged_syntax_q,
        # `+tag` / `-tag` 已经能表达，且能参与布尔组合，两个界面都不再给控件
        surfaces=(),
        noun_label=_("Tags"),
    ),
    Dimension(
        "highlight",
        _("Has highlights"),
        _highlight_q,
        _any_yes_no(),
        _any_has_none(),
        help_text=_("Only show bookmarks with highlights, or only ones without."),
        syntax_name="hl",
        form_required=False,
        surfaces=(),
        noun_label=_("Highlights"),
    ),
    Dimension(
        "annotation",
        _("Has annotations"),
        _annotation_q,
        _any_has_none(),
        _any_has_none(),
        help_text=_("Only show bookmarks with annotations, or only ones without."),
        syntax_name="ann",
        form_required=False,
        surfaces=(),
        noun_label=_("Annotations"),
    ),
    Dimension(
        "snapshot",
        _("Snapshot"),
        _snapshot_q,
        _any_has_missing(),
        _any_has_none(),
        help_text=_("Only show bookmarks that have a snapshot, or only ones without."),
        syntax_name="snapshot",
        form_required=False,
        surfaces=(),
    ),
    Dimension(
        "preview_image",
        _("Preview image"),
        _preview_image_q,
        _any_has_missing(),
        _any_has_none(),
        help_text=_(
            "Only show bookmarks that have a preview image, or only ones without."
        ),
        syntax_name="preview_image",
        form_required=False,
        surfaces=(),
    ),
    Dimension(
        "favicon",
        _("Favicon"),
        _favicon_q,
        _any_has_missing(),
        _any_has_none(),
        help_text=_("Only show bookmarks that have a favicon, or only ones without."),
        syntax_name="favicon",
        syntax_build_q=_favicon_syntax_q,
        form_required=False,
        surfaces=(),
        # 候选里说「有图标 / 无图标」，比直接摆英文 Favicon 好读
        noun_label=_("Icon"),
    ),
)

DIMENSION_NAMES = tuple(dimension.name for dimension in DIMENSIONS)
DIMENSION_BY_NAME = {dimension.name: dimension for dimension in DIMENSIONS}


def dimension(name: str) -> Dimension:
    return DIMENSION_BY_NAME[name]


def dimension_names_for(surface: str) -> tuple[str, ...]:
    """声明了该界面的维度名，顺序与注册表一致。"""
    return tuple(d.name for d in DIMENSIONS if d.on(surface))


def dimension_choices(name: str, surface: str) -> Choice:
    dim = dimension(name)
    return list(dim.bundle_choices if surface == SURFACE_BUNDLE else dim.form_choices)


def dimension_field(name: str, surface: str):
    """生成三态字段，让标签、帮助文案、选项只有一份."""
    from django import forms

    dim = dimension(name)
    if surface == "bundle":
        return forms.ChoiceField(
            choices=dim.bundle_choices,
            widget=forms.RadioSelect,
            label=dim.label,
            help_text=dim.help_text,
            required=False,
        )
    # 筛选面板的标签由模板提供，字段本身不带 label
    return forms.ChoiceField(
        choices=dim.form_choices,
        widget=forms.RadioSelect,
        required=dim.form_required,
    )


def apply_dimensions(query_set: QuerySet, search, profile) -> QuerySet:
    for dim in DIMENSIONS:
        query_set = dim.apply(query_set, getattr(search, dim.name), profile)
    return query_set


def syntax_dimension(name: str) -> Dimension | None:
    """`+`/`-` 后跟的名字 → 维度，别名也认。"""
    lowered = name.lower()
    for dim in DIMENSIONS:
        if dim.syntax_name is None:
            continue
        if lowered == dim.syntax_name or lowered in dim.aliases:
            return dim
    return None
