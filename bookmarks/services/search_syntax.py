"""搜索语法的唯一定义处。

字段名、特殊关键词、`+`/`-` 存在性维度同时决定三件事：后端怎么解析查询、前端
补全出什么候选、胶囊怎么校验。这三件事各写一份清单必然漂移——字段名区分大小写，
拼错的关键词后端会静默忽略（返回空 Q，等于条件消失），前端却把它渲染成一个正常
胶囊。

所以这里定义一次：后端直接引用，前端通过 head.html 里注入的 ld-search-syntax
读取，不再有第二份清单。
"""

from dataclasses import dataclass

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from bookmarks.services.search_dimensions import DIMENSIONS, FILTER_NO, FILTER_YES


@dataclass(frozen=True)
class SearchField:
    name: str
    label: str
    # 该字段的值可以由前端从页面数据里补全（domains / authors），没有就留空
    value_source: str | None = None


@dataclass(frozen=True)
class SearchKeyword:
    name: str
    label: str


@dataclass(frozen=True)
class PresenceField:
    """`+xxx` / `-xxx` 的存在性维度。

    sign 之外的部分是名字本身：`+tag` 有标签、`-tag` 无标签。
    dimension 指向 search_dimensions 里的三态维度（判定复用它的 syntax_q）；
    为空表示这是纯语法维度（title/desc/author/note，只存在于搜索框里）。
    """

    name: str
    label: str
    dimension: str | None = None
    # 候选说明里的中性名词：`+hl` 说「有高亮」、`-hl` 说「无高亮」，符号决定前缀，
    # 名词本身不能带「有/无」。为空时退回 label
    noun: str | None = None


SEARCH_FIELDS = (
    SearchField("title", _("Title")),
    SearchField("desc", _("Description")),
    SearchField("note", _("Note")),
    SearchField("url", _("URL")),
    SearchField("domain", _("Domain"), value_source="domains"),
    SearchField("author", _("Author"), value_source="authors"),
    SearchField("hl", _("Highlight text")),
    SearchField("ann", _("Annotation")),
)

SEARCH_KEYWORDS = (
    SearchKeyword("unread", _("Unread")),
    SearchKeyword("untagged", _("Without tags")),
)

# 顺序就是 `+`/`-` 候选列表的顺序：先是有无资源的，再是文本字段的。
# 三态维度只取注册表里声明了 syntax_name 的那些——shared/unread 是状态，
# 不是「有没有」，因此不出现在这里。
_DIMENSION_PRESENCE = [
    PresenceField(
        dimension.syntax_name,
        dimension.label,
        dimension.name,
        noun=dimension.noun_label,
    )
    for dimension in DIMENSIONS
    if dimension.syntax_name
]
_TEXT_PRESENCE = [
    PresenceField("title", _("Title")),
    PresenceField("desc", _("Description")),
    PresenceField("author", _("Author")),
    PresenceField("note", _("Note")),
]

PRESENCE_FIELDS = tuple(
    # favicon 提到 preview_image 前面：图标是最容易被想起的那个
    sorted(
        _DIMENSION_PRESENCE,
        key=lambda item: ["tag", "hl", "ann", "snapshot", "favicon", "preview_image"].index(
            item.name
        ),
    )
    + _TEXT_PRESENCE
)
PRESENCE_NAMES = tuple(presence.name for presence in PRESENCE_FIELDS)
TEXT_PRESENCE_NAMES = tuple(presence.name for presence in _TEXT_PRESENCE)
DIMENSION_PRESENCE_NAMES = tuple(presence.name for presence in _DIMENSION_PRESENCE)

FIELD_NAMES = tuple(field.name for field in SEARCH_FIELDS)
KEYWORD_NAMES = tuple(keyword.name for keyword in SEARCH_KEYWORDS)


def presence_labels(presence: PresenceField) -> tuple[str, str]:
    """候选说明的两种说法：`+xxx` 是「有 xx」，`-xxx` 是「无 xx」。

    极性只由符号决定，名词本身必须是中性的，否则 `-hl` 会跟着说成「有高亮」。
    """
    noun = presence.noun or presence.label
    return (
        format_lazy(_("Has {noun}"), noun=noun),
        format_lazy(_("No {noun}"), noun=noun),
    )


def dimension_tokens(values, names=None) -> list[str]:
    """把「有/无」维度的取值折成存在性语法。

    过滤器编辑页不再给这些控件（`+tag` / `-hl` 这类写法直接表达同一条条件，
    还能参与布尔组合），但存量过滤器与「从当前筛选新建过滤器」的链接里
    仍会带着 `tagged=yes` 这样的参数。折成语法写进搜索串，判定走同一条路径，
    条件不会静默消失。
    """
    tokens = []
    for dim in DIMENSIONS:
        if not dim.syntax_name or (names is not None and dim.name not in names):
            continue
        value = values.get(dim.name)
        if value not in (FILTER_YES, FILTER_NO):
            continue
        tokens.append(("+" if value == FILTER_YES else "-") + dim.syntax_name)
    return tokens


def search_syntax_payload() -> dict:
    """注入到前端的形态：扁平、可直接 JSON 序列化。"""
    return {
        "fields": [
            {
                "name": field.name,
                "label": str(field.label),
                "value_source": field.value_source,
            }
            for field in SEARCH_FIELDS
        ],
        "keywords": [
            {"name": keyword.name, "label": str(keyword.label)}
            for keyword in SEARCH_KEYWORDS
        ],
        "presence": [
            {
                "name": presence.name,
                "label": str(presence.label),
                "dimension": presence.dimension,
                "has_label": str(presence_labels(presence)[0]),
                "none_label": str(presence_labels(presence)[1]),
            }
            for presence in PRESENCE_FIELDS
        ],
    }
