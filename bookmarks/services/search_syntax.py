"""搜索语法的唯一定义处。

字段名与特殊关键词同时决定三件事：后端怎么解析查询、前端补全出什么候选、
胶囊怎么校验。这三件事各写一份清单必然漂移——字段名区分大小写，拼错的关键词
后端会静默忽略（返回空 Q，等于条件消失），前端却把它渲染成一个正常胶囊。

所以这里定义一次：后端直接引用，前端通过 head.html 里注入的 ld-search-syntax
读取，不再有第二份清单。
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _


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


SEARCH_FIELDS = (
    SearchField("title", _("Title")),
    SearchField("desc", _("Description")),
    SearchField("notes", _("Notes")),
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

FIELD_NAMES = tuple(field.name for field in SEARCH_FIELDS)
KEYWORD_NAMES = tuple(keyword.name for keyword in SEARCH_KEYWORDS)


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
        "keywords": [{"name": keyword.name, "label": str(keyword.label)} for keyword in SEARCH_KEYWORDS],
    }
