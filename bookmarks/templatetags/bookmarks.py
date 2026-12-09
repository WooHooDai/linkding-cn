from django import template
from django.utils.translation import gettext as _

from bookmarks.models import (
    BookmarkSearch,
    BookmarkSearchForm,
    User,
)
from bookmarks.services.search_dimensions import (
    DIMENSION_NAMES,
    SURFACE_FORM,
    dimension_names_for,
)
from bookmarks.utils import parse_relative_date_string

register = template.Library()

# 面板上可编辑的维度完全由注册表决定：某个维度不再出现在 form 界面时，
# 这里和模板里的 `{% if %}` 一起失效，不需要再改第二处。
PANEL_DIMENSION_NAMES = dimension_names_for(SURFACE_FORM)
# 回收站只留前三个，且同样受注册表约束
TRASH_PANEL_DIMENSION_NAMES = tuple(
    name for name in ("shared", "unread", "tagged") if name in PANEL_DIMENSION_NAMES
)
DATE_FILTER_NAMES = [
    "date_filter_by",
    "date_filter_type",
    "date_filter_start",
    "date_filter_end",
    "date_filter_relative_string",
]


@register.inclusion_tag(
    "bookmarks/search.html", name="bookmark_search", takes_context=True
)
def bookmark_search(context, search: BookmarkSearch, mode: str = ""):
    search_form = BookmarkSearchForm(search, editable_fields=["q"])

    if mode == "shared":
        preferences_form = BookmarkSearchForm(
            search,
            editable_fields=["health_status", *DATE_FILTER_NAMES],
        )
    elif mode == "trash":
        preferences_form = BookmarkSearchForm(
            search,
            editable_fields=[
                *TRASH_PANEL_DIMENSION_NAMES,
                "health_status",
                *DATE_FILTER_NAMES,
            ],
        )
        deleted_date_label = _("Date deleted")
        trash_date_filter_choices = [
            (BookmarkSearch.FILTER_DATE_BY_DELETED, deleted_date_label),
        ]
        preferences_form.fields["date_filter_by"].choices = (
            preferences_form.fields["date_filter_by"].choices
            + trash_date_filter_choices
        )
        # 排序也要补回收站独有的两项：视图工具栏用 trash_sort_choices，
        # 筛选面板这里漏了，两边下拉不一致
        preferences_form.fields["sort"].choices = BookmarkSearchForm.trash_sort_choices()
    else:
        preferences_form = BookmarkSearchForm(
            search,
            editable_fields=[
                *PANEL_DIMENSION_NAMES,
                "health_status",
                *DATE_FILTER_NAMES,
            ],
        )

    # 解析相对日期字符串，用于前端显示
    date_filter_relative_value, date_filter_relative_unit = parse_relative_date_string(
        search.date_filter_relative_string
    )

    bundles_context = context.get("bundles")
    bundle_options = (
        bundles_context.suggestion_payload()
        if hasattr(bundles_context, "suggestion_payload")
        else []
    )
    # 面板里的排序 / 分组要和工具栏显示同一份状态
    sort_choices = (
        BookmarkSearchForm.trash_sort_choices()
        if mode == "trash"
        else BookmarkSearchForm.SORT_CHOICES
    )
    bookmark_list = context.get("bookmark_list")
    group_by_date = bool(getattr(bookmark_list, "group_by_date", False))

    return {
        "request": context["request"],
        "search": search,
        "search_form": search_form,
        "preferences_form": preferences_form,
        "mode": mode,
        "date_filter_relative_value": date_filter_relative_value,
        "date_filter_relative_unit": date_filter_relative_unit,
        # 健康状态收敛为「不筛选 / 筛选」两态，筛选态才展开多选勾选框
        "health_filter_active": bool(search.health_status),
        # 搜索框 `~` 候选：一次组装好注入前端，避免从懒加载的树里爬
        "bundle_options": bundle_options,
        "sort_choices": sort_choices,
        "group_by_date": group_by_date,
    }


@register.inclusion_tag(
    "bookmarks/user_select.html", name="user_select", takes_context=True
)
def user_select(context, search: BookmarkSearch, users: list[User]):
    sorted_users = sorted(users, key=lambda x: str.lower(x.username))
    form = BookmarkSearchForm(search, editable_fields=["user"], users=sorted_users)
    return {
        "search": search,
        "users": sorted_users,
        "form": form,
    }


# 允许通过随机按钮传递的查询参数白名单
# 包含所有 BookmarkSearch 的筛选参数（排除 sort，因为随机按钮会设置 sort=random）
# 参考：BookmarkSearch.params 模型定义
RANDOM_SORT_ALLOWED_PARAMS = {
    "q",
    "user",
    "bundle",
    "date_filter_by",
    "date_filter_type",
    "date_filter_relative_string",
    "date_filter_start",
    "date_filter_end",
    "modified_since",
    "added_since",
    "deleted_since",
    # 三态「有无」维度由注册表统一提供，漏一项就会在随机按钮里静默丢条件
    *DIMENSION_NAMES,
}


@register.inclusion_tag("bookmarks/random_sort.html", name="random_sort", takes_context=True)
def random_sort(context, search, enabled=True):
    """
    随机排序模板标签，生成包含所有筛选条件的随机排序按钮。

    从当前 URL 的查询参数中提取所有筛选条件，生成隐藏字段，
    确保点击随机按钮时保留所有筛选条件。

    Args:
        context: 模板上下文，包含 request 对象
        search: BookmarkSearch 对象，用于模板标签调用接口一致性
                （模板中使用 {% random_sort search %}）
        enabled: 「工具管理」里的启用状态。禁用时照旧渲染，只带 hidden，
                这样抽屉里改状态能就地翻显隐

    Returns:
        dict: 包含 search 和 filtered_params 的字典
              - search: BookmarkSearch 对象
              - filtered_params: 过滤后的查询参数字典
              - profile: UserProfile 对象（包含随机按钮设置）
    """
    request = context.get("request")
    # 空安全检查：如果 request 不存在，返回空参数
    if not request:
        return {
            "search": search,
            "filtered_params": {},
            "profile": None,
            "item_enabled": enabled,
        }

    # 使用白名单过滤参数，排除空值，确保安全性
    filtered_params = {
        k: v
        for k, v in request.GET.items()
        if k in RANDOM_SORT_ALLOWED_PARAMS and v  # 排除空值
    }
    profile = getattr(request, "user_profile", None)
    return {
        "search": search,
        "filtered_params": filtered_params,
        "profile": profile,
        "item_enabled": enabled,
    }


@register.simple_tag(takes_context=True)
def bookmark_action_config(context):
    """
    抽屉里的「书签动作」列表：回收站用自己那份配置（字段与顺序都独立），
    其余页面用书签页的那份。
    """
    request = context.get("request")
    profile = getattr(request, "user_profile", None)
    if profile is None:
        return {"field": "bookmark_actions", "items": []}

    match = getattr(request, "resolver_match", None)
    if match and match.url_name == "bookmarks.trashed":
        return {
            "field": "trash_bookmark_actions",
            "items": profile.get_trash_bookmark_action_items(),
        }
    return {
        "field": "bookmark_actions",
        "items": profile.get_bookmark_action_items(),
    }
