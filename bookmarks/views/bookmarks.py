import hashlib
import logging
import random as rng
import urllib.parse
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import QuerySet
from django.http import (
    FileResponse,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from bookmarks import queries, utils
from bookmarks.forms import BookmarkForm
from bookmarks.middlewares import (
    PREF_COOKIE_AUTHOR_GROUPING,
    PREF_COOKIE_AUTHOR_MODE,
    PREF_COOKIE_AUTHOR_SORT,
    PREF_COOKIE_DOMAIN_COMPACT_MODE,
    PREF_COOKIE_DOMAIN_VIEW_MODE,
    PREF_COOKIE_TAG_GROUPING,
)
from bookmarks.models import (
    Bookmark,
    BookmarkSearch,
    BookmarkSearchForm,
    GlobalSettings,
    GlobalSettingsForm,
    UserProfile,
)
from bookmarks.services import assets as asset_actions
from bookmarks.services import (
    favicon_loader,
    preview_image_loader,
    tasks,
)
from bookmarks.services.bookmarks import (
    METADATA_EDIT_LIMIT,
    archive_bookmark,
    archive_bookmarks,
    bulk_edit_metadata,
    create_html_articles,
    create_html_snapshots,
    delete_bookmarks,
    enrich_bookmarks_metadata,
    mark_bookmarks_as_read,
    mark_bookmarks_as_unread,
    parse_metadata_ops,
    preview_metadata_edits,
    refresh_bookmarks_favicons,
    refresh_bookmarks_metadata,
    remove_all_html_articles,
    remove_all_html_snapshots,
    remove_bookmark,
    restore_bookmark,
    restore_bookmarks,
    share_bookmarks,
    tag_bookmarks,
    trash_bookmark,
    trash_bookmarks,
    unarchive_bookmark,
    unarchive_bookmarks,
    unshare_bookmarks,
    untag_bookmarks,
)
from bookmarks.type_defs import HttpRequest
from bookmarks.utils import get_safe_return_url
from bookmarks.views import access, contexts, partials, turbo
from bookmarks.views.sidebar_content import (
    SIDEBAR_SCOPE_BOOKMARKS,
    SIDEBAR_MODULE_TEMPLATES,
    enabled_module_keys,
    sidebar_module_state,
)
from bookmarks.views.health_check import (
    get_active_check_job,
    start_ids_job,
)

logger = logging.getLogger(__name__)


def _build_sidebar_modules(request: HttpRequest, context: dict) -> list[dict]:
    available_modules = {
        UserProfile.SIDEBAR_MODULE_SUMMARY: bool(context.get("sidebar_summary")),
        UserProfile.SIDEBAR_MODULE_BUNDLES: context.get("bundles") is not None,
        UserProfile.SIDEBAR_MODULE_DOMAINS: context.get("domains") is not None,
        UserProfile.SIDEBAR_MODULE_TAGS: context.get("tag_cloud") is not None,
        UserProfile.SIDEBAR_MODULE_AUTHORS: context.get("author_cloud") is not None,
    }
    wrapper_ids = {
        UserProfile.SIDEBAR_MODULE_SUMMARY: "sidebar-user-summary-container",
    }

    modules = []
    for item in request.user_profile.get_sidebar_modules():
        key = item["key"]
        if not item["enabled"] or not available_modules.get(key):
            continue
        modules.append(
            {
                "key": key,
                "template_name": SIDEBAR_MODULE_TEMPLATES[key],
                "wrapper_id": wrapper_ids.get(key),
            }
        )

    return modules


SUMMARY_ACTIONS = {"toggle_mode", "toggle_show_weekdays", "toggle_show_details", "nav_month", "nav_week"}
DOMAIN_ACTIONS = {"toggle_domain_view_mode", "toggle_domain_compact_mode"}
TAG_ACTIONS = {"toggle_tag_grouping"}
AUTHOR_ACTIONS = {"toggle_author_mode"}

# Maps preference actions to cookie names for anonymous users
_ANONYMOUS_PREF_COOKIE_MAP = {
    "toggle_domain_view_mode": PREF_COOKIE_DOMAIN_VIEW_MODE,
    "toggle_domain_compact_mode": PREF_COOKIE_DOMAIN_COMPACT_MODE,
    "toggle_tag_grouping": PREF_COOKIE_TAG_GROUPING,
    "toggle_author_mode": PREF_COOKIE_AUTHOR_MODE,
}
_PREF_COOKIE_MAX_AGE = 365 * 24 * 60 * 60  # 1 year


def _set_anonymous_pref_cookies(response, action: str, value: str):
    """Set preference cookies on the response for anonymous users."""
    cookie_name = _ANONYMOUS_PREF_COOKIE_MAP.get(action)
    if cookie_name:
        response.set_cookie(cookie_name, value, max_age=_PREF_COOKIE_MAX_AGE, httponly=True)


def _get_domain_tag_contexts(request: HttpRequest):
    """Return the appropriate (DomainsContext, TagCloudContext) classes for the current page."""
    path = request.path
    if "/shared" in path:
        return contexts.SharedDomainsContext, contexts.SharedTagCloudContext
    if "/archived" in path:
        return contexts.ArchivedDomainsContext, contexts.ArchivedTagCloudContext
    if "/trash" in path:
        return contexts.TrashedDomainsContext, contexts.TrashedTagCloudContext
    return contexts.ActiveDomainsContext, contexts.ActiveTagCloudContext


def _get_author_context(request: HttpRequest):
    """Return the AuthorCloudContext class for the current page."""
    path = request.path
    if "/shared" in path:
        return contexts.SharedAuthorCloudContext
    if "/archived" in path:
        return contexts.ArchivedAuthorCloudContext
    if "/trash" in path:
        return contexts.TrashedAuthorCloudContext
    return contexts.ActiveAuthorCloudContext


def _handle_preference_toggle(request: HttpRequest):
    action = request.POST["pref_action"]
    profile = request.user_profile
    is_anonymous = not request.user.is_authenticated

    if action == "toggle_mode":
        profile.sum_mode = request.POST["value"]
    elif action == "toggle_show_weekdays":
        profile.sum_show_weekdays = request.POST["value"] == "1"
    elif action == "toggle_show_details":
        profile.sum_show_details = request.POST["value"] == "1"
    elif action == "toggle_domain_view_mode":
        profile.domain_view_mode = request.POST["value"]
    elif action == "toggle_domain_compact_mode":
        profile.domain_compact_mode = request.POST["value"] == "1"
    elif action == "toggle_tag_grouping":
        profile.tag_grouping = request.POST["value"]
    elif action == "toggle_author_mode":
        (
            profile.author_grouping,
            profile.author_sort,
        ) = UserProfile.author_grouping_sort_for(request.POST["value"])

    if is_anonymous:
        request.user_profile = profile
    else:
        profile.save()
    # Update request.user_profile so the current request uses the new settings
    request.user_profile = profile

    # For nav_month/nav_week, inject the target value into GET so the context picks it up
    if action == "nav_month":
        request.GET = request.GET.copy()
        request.GET["sum_month"] = request.POST["value"]
    elif action == "nav_week":
        request.GET = request.GET.copy()
        request.GET["sum_week"] = request.POST["value"]

    search = BookmarkSearch.from_request(
        request, request.GET, profile.search_preferences
    )

    if action in SUMMARY_ACTIONS:
        sidebar_summary = contexts.SidebarUserSummaryContext(request, search)
        response = turbo.update(
            request,
            "sidebar-user-summary-container",
            "bookmarks/sidebar/modules/summary/index.html",
            {"sidebar_summary": sidebar_summary},
        )
    elif action in DOMAIN_ACTIONS:
        DomainsCtx, _ = _get_domain_tag_contexts(request)
        domains = DomainsCtx(request, search)
        response = turbo.update(
            request,
            "domain-section-container",
            "bookmarks/sidebar/modules/domains/index.html",
            {"domains": domains},
        )
    elif action in TAG_ACTIONS:
        _, TagCloudCtx = _get_domain_tag_contexts(request)
        tag_cloud = TagCloudCtx(request, search)
        response = turbo.update(
            request,
            "tag-section-container",
            "bookmarks/sidebar/modules/tags/index.html",
            {"tag_cloud": tag_cloud},
        )
    elif action in AUTHOR_ACTIONS:
        AuthorCloudCtx = _get_author_context(request)
        author_cloud = AuthorCloudCtx(request, search)
        response = turbo.update(
            request,
            "author-section-container",
            "bookmarks/sidebar/modules/authors/index.html",
            {"author_cloud": author_cloud},
        )
    else:
        return HttpResponseRedirect(reverse("linkding:bookmarks.index"))

    if is_anonymous:
        _set_anonymous_pref_cookies(response, action, request.POST["value"])

    return response


@login_required
def index(request: HttpRequest):
    if request.method == "POST":
        if "pref_action" in request.POST:
            return _handle_preference_toggle(request)
        return search_action(request)

    # Turbo frame 请求只需详情上下文，跳过其余昂贵查询
    if turbo.is_frame(request, "details-modal"):
        details = contexts.get_details_context(
            request, contexts.ActiveBookmarkDetailsContext
        )
        return render(
            request,
            "bookmarks/updates/details-modal-frame.html",
            {"details": details},
        )

    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    create_bundle_query_string = _get_create_bundle_query_string(search)
    _rotate_random_sort_seed(request, search)
    bookmark_list = contexts.ActiveBookmarkListContext(request, search)
    if _is_list_partial_request(request):
        return _render_list_partial(request, bookmark_list)
    sidebar_summary = contexts.SidebarUserSummaryContext(request, search)
    bundles = contexts.BundlesContext(request)
    domains = contexts.ActiveDomainsContext(request, search)
    tag_cloud = contexts.ActiveTagCloudContext(request, search)
    author_cloud = contexts.ActiveAuthorCloudContext(request, search)
    bookmark_details = contexts.get_details_context(
        request, contexts.ActiveBookmarkDetailsContext
    )

    return render_bookmarks_view(
        request,
        "bookmarks/index.html",
        {
            "page_title": _("Bookmarks - Linkding"),
            "bookmark_list": bookmark_list,
            "sort_choices": BookmarkSearchForm.SORT_CHOICES,
            "sidebar_summary": sidebar_summary,
            "bundles": bundles,
            "domains": domains,
            "tag_cloud": tag_cloud,
            "author_cloud": author_cloud,
            "details": bookmark_details,
            "create_bundle_query_string": create_bundle_query_string,
        },
    )


# 布局抽屉改完偏好后只换列表：请求页面自己的 URL 并带上这个头，
# 页面里只渲染列表容器。片段与页面共用同一个地址，片段内的链接才不会再指回一个
# 只有列表的端点（分页器按 request.path 生成链接）。
LIST_PARTIAL_HEADER = "X-LD-List-Partial"
# 片段响应头带回当前结果总数，前端据此同步标题里的 (N)，不必为这一个数字再拉整页
BOOKMARKS_TOTAL_HEADER = "X-LD-Bookmarks-Total"


def _is_list_partial_request(request: HttpRequest) -> bool:
    return request.headers.get(LIST_PARTIAL_HEADER) == "1"


def _render_list_partial(request: HttpRequest, bookmark_list):
    response = render(
        request,
        "bookmarks/list/container.html",
        {
            "bookmark_list": bookmark_list,
            "is_trash_page": getattr(bookmark_list, "is_trash_page", False),
            "sticky_pagination": request.user_profile.sticky_pagination,
            "active_check_job": get_active_check_job(request.user),
        },
    )
    # 同一个 URL 有两种表示，不能让缓存把片段发给整页导航
    response["Cache-Control"] = "no-store"
    response[BOOKMARKS_TOTAL_HEADER] = str(bookmark_list.bookmarks_total)
    return response


@login_required
def archived(request: HttpRequest):
    if request.method == "POST":
        if "pref_action" in request.POST:
            return _handle_preference_toggle(request)
        return search_action(request)

    if turbo.is_frame(request, "details-modal"):
        details = contexts.get_details_context(
            request, contexts.ArchivedBookmarkDetailsContext
        )
        return render(
            request,
            "bookmarks/updates/details-modal-frame.html",
            {"details": details},
        )

    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    create_bundle_query_string = _get_create_bundle_query_string(search)
    _rotate_random_sort_seed(request, search)
    bookmark_list = contexts.ArchivedBookmarkListContext(request, search)
    if _is_list_partial_request(request):
        return _render_list_partial(request, bookmark_list)
    bundles = contexts.BundlesContext(request)
    domains = contexts.ArchivedDomainsContext(request, search)
    tag_cloud = contexts.ArchivedTagCloudContext(request, search)
    author_cloud = contexts.ArchivedAuthorCloudContext(request, search)
    bookmark_details = contexts.get_details_context(
        request, contexts.ArchivedBookmarkDetailsContext
    )

    return render_bookmarks_view(
        request,
        "bookmarks/archive.html",
        {
            "page_title": _("Archived bookmarks - Linkding"),
            "bookmark_list": bookmark_list,
            "sort_choices": BookmarkSearchForm.SORT_CHOICES,
            "bundles": bundles,
            "domains": domains,
            "tag_cloud": tag_cloud,
            "author_cloud": author_cloud,
            "details": bookmark_details,
            "create_bundle_query_string": create_bundle_query_string,
        },
    )


def shared(request: HttpRequest):
    if request.method == "POST":
        if "pref_action" in request.POST:
            return _handle_preference_toggle(request)
        return search_action(request)

    if turbo.is_frame(request, "details-modal"):
        details = contexts.get_details_context(
            request, contexts.SharedBookmarkDetailsContext
        )
        return render(
            request,
            "bookmarks/updates/details-modal-frame.html",
            {"details": details},
        )

    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    create_bundle_query_string = _get_create_bundle_query_string(search)
    _rotate_random_sort_seed(request, search)
    bookmark_list = contexts.SharedBookmarkListContext(request, search)
    if _is_list_partial_request(request):
        return _render_list_partial(request, bookmark_list)
    domains = contexts.SharedDomainsContext(request, search)
    tag_cloud = contexts.SharedTagCloudContext(request, search)
    author_cloud = contexts.SharedAuthorCloudContext(request, search)
    bookmark_details = contexts.get_details_context(
        request, contexts.SharedBookmarkDetailsContext
    )
    public_only = not request.user.is_authenticated
    users = queries.query_shared_bookmark_users(
        request.user_profile, bookmark_list.search, public_only
    )
    return render_bookmarks_view(
        request,
        "bookmarks/shared.html",
        {
            "page_title": _("Shared bookmarks - Linkding"),
            "bookmark_list": bookmark_list,
            "sort_choices": BookmarkSearchForm.SORT_CHOICES,
            "domains": domains,
            "tag_cloud": tag_cloud,
            "author_cloud": author_cloud,
            "details": bookmark_details,
            "users": users,
            "rss_feed_url": reverse("linkding:feeds.public_shared"),
            "create_bundle_query_string": create_bundle_query_string,
        },
    )


@login_required
def trashed(request: HttpRequest):
    if request.method == "POST":
        if "pref_action" in request.POST:
            return _handle_preference_toggle(request)
        return search_action(request)

    if turbo.is_frame(request, "details-modal"):
        details = contexts.get_details_context(
            request, contexts.TrashedBookmarkDetailsContext
        )
        return render(
            request,
            "bookmarks/updates/details-modal-frame.html",
            {"details": details},
        )

    # Use inline default if user has no trash search preferences yet
    trash_prefs = request.user_profile.trash_search_preferences or {
        "sort": BookmarkSearch.SORT_DELETED_DESC
    }

    search = BookmarkSearch.from_request(
        request, request.GET, trash_prefs
    )
    create_bundle_query_string = _get_create_bundle_query_string(search)
    _rotate_random_sort_seed(request, search)
    bookmark_list = contexts.TrashedBookmarkListContext(request, search)
    if _is_list_partial_request(request):
        return _render_list_partial(request, bookmark_list)
    bundles = contexts.BundlesContext(request)
    domains = contexts.TrashedDomainsContext(request, search)
    tag_cloud = contexts.TrashedTagCloudContext(request, search)
    author_cloud = contexts.TrashedAuthorCloudContext(request, search)
    bookmark_details = contexts.get_details_context(
        request, contexts.TrashedBookmarkDetailsContext
    )

    return render_bookmarks_view(
        request,
        "bookmarks/trash.html",
        {
            "page_title": _("Trash - Linkding"),
            "bookmark_list": bookmark_list,
            "sort_choices": BookmarkSearchForm.trash_sort_choices(),
            "bundles": bundles,
            "domains": domains,
            "tag_cloud": tag_cloud,
            "author_cloud": author_cloud,
            "details": bookmark_details,
            "create_bundle_query_string": create_bundle_query_string,
        },
    )


def _should_lazy_load_sidebar(request) -> bool:
    """
    判断是否应该懒加载侧边栏内容。
    只在以下条件同时满足时才懒加载：
    1. 用户设置 show_sidebar=False
    2. Cookie 中没有记录侧边栏为打开状态（即用户从未打开过侧边栏）
    """
    if request.user_profile.show_sidebar:
        return False
    
    # 检查 Cookie：如果用户曾经打开过侧边栏，Cookie 会记录为 "1"
    cookie_name = "ld_sidebar_bookmarks"
    if hasattr(request, 'path') and '/highlights' in request.path:
        cookie_name = "ld_sidebar_highlights"
    
    sidebar_cookie = request.COOKIES.get(cookie_name)
    if sidebar_cookie == "1":
        return False
    
    return True


def render_bookmarks_view(request: HttpRequest, template_name, context):
    # 懒加载：当用户设置关闭且从未打开过侧边栏时，跳过昂贵的侧边栏查询
    if _should_lazy_load_sidebar(request):
        context.setdefault("sidebar_summary", None)
        context.setdefault("bundles", None)
        context.setdefault("domains", None)
        context.setdefault("tag_cloud", None)
        context.setdefault("author_cloud", None)
        context["sidebar_lazy_load"] = True

    # Domain config fingerprint for client-side sessionStorage cache busting
    raw = request.user_profile.custom_domain_root or ""
    context["domain_config_fingerprint"] = hashlib.md5(raw.encode()).hexdigest()[:12] if raw else "default"
    
    context["sidebar_modules"] = _build_sidebar_modules(request, context)
    context["sidebar_module_state"] = sidebar_module_state(
        request.user_profile, SIDEBAR_SCOPE_BOOKMARKS
    )
    if context.get("sidebar_lazy_load"):
        # 懒加载占位只列 key：内容由 /sidebar-content 按同一顺序补齐
        context["sidebar_lazy_modules"] = ",".join(
            enabled_module_keys(request.user_profile, SIDEBAR_SCOPE_BOOKMARKS)
        )

    # 活跃健康检查任务（供前端轮询、完成时 toast 通知）

    context["active_check_job"] = None
    if request.user.is_authenticated:
        context["active_check_job"] = get_active_check_job(request.user)

    profile = request.user_profile
    # 抽屉里的语言分段控件：与设置页同一套「常用语言 + 其他」逻辑
    from bookmarks.views.settings import build_language_segment_context

    for key, value in build_language_segment_context(profile).items():
        context.setdefault(key, value)

    # 抽屉「预取内部链接」是全局设置，只有超级管理员能改
    if request.user.is_superuser:
        context.setdefault(
            "global_settings_form", GlobalSettingsForm(instance=GlobalSettings.get())
        )
    context.setdefault("show_sidebar", profile.show_sidebar)
    context.setdefault("sticky_side_panel", profile.sticky_side_panel)
    context.setdefault("sticky_pagination", profile.sticky_pagination)
    context.setdefault("sticky_header_controls", profile.sticky_header_controls)

    if context["details"]:
        context["page_title"] = _("Bookmark details - Linkding")

    if turbo.is_frame(request, "details-modal"):
        return render(
            request,
            "bookmarks/updates/details-modal-frame.html",
            context,
        )

    if turbo.accept_bookmark_page_stream(request):
        turbo_renderers = {
            "bookmarks/index.html": lambda: partials.render_bookmark_update(
                request,
                context["bookmark_list"],
                context["tag_cloud"],
                context["details"],
                context["bundles"],
                context["domains"],
                context.get("sidebar_summary"),
            ),
            "bookmarks/archive.html": lambda: partials.render_bookmark_update(
                request,
                context["bookmark_list"],
                context["tag_cloud"],
                context["details"],
                context["bundles"],
                context["domains"],
            ),
            "bookmarks/shared.html": lambda: partials.render_bookmark_update(
                request,
                context["bookmark_list"],
                context["tag_cloud"],
                context["details"],
                context["bundles"],
                context["domains"],
            ),
            "bookmarks/trash.html": lambda: partials.render_bookmark_update(
                request,
                context["bookmark_list"],
                context["tag_cloud"],
                context["details"],
                context["bundles"],
                context["domains"],
            ),
        }
        renderer = turbo_renderers.get(template_name)
        if renderer:
            return renderer()

    return render(
        request,
        template_name,
        context,
    )


def _get_create_bundle_query_string(search: BookmarkSearch) -> str:
    """
    Generates a URL query string for the 'create bundle' link.
    This includes both explicit query parameters and default preferences.
    """
    params = search.query_params.copy()
    ensure_params = [
        "sort",
        "shared",
        "unread",
        "date_filter_by",
        "date_filter_type",
        "date_filter_relative_string",
    ]

    for param in ensure_params:
        if param not in params:
            value = getattr(search, param)
            if value is not None and value != "":
                params[param] = value

    if search.date_filter_type == "absolute":
        if "date_filter_start" not in params and search.date_filter_start:
            params["date_filter_start"] = search.date_filter_start.isoformat()
        if "date_filter_end" not in params and search.date_filter_end:
            params["date_filter_end"] = search.date_filter_end.isoformat()

    return urllib.parse.urlencode(params, doseq=True)


def _search_preferences_field(request: HttpRequest) -> str:
    """回收站有独立的偏好，其余页面共用一份。"""
    if request.path.endswith("/trash") or request.path.endswith("/trash/"):
        return "trash_search_preferences"
    return "search_preferences"


def _save_sort_preference(request: HttpRequest):
    """排序改即存：与分组、视图一样属于「怎么看」的偏好，不走面板的「应用」。"""
    if not request.user.is_authenticated:
        return JsonResponse({"status": "error"}, status=403)

    value = request.POST.get("set_sort", "")
    field = _search_preferences_field(request)
    choices = (
        BookmarkSearchForm.trash_sort_choices()
        if field == "trash_search_preferences"
        else BookmarkSearchForm.SORT_CHOICES
    )
    if value not in dict(choices):
        return JsonResponse({"status": "error"}, status=422)

    profile = request.user_profile
    preferences = dict(getattr(profile, field) or {})
    preferences["sort"] = value
    setattr(profile, field, preferences)
    profile.save(update_fields=[field])
    return JsonResponse({"status": "ok"})


def _rotate_random_sort_seed(request: HttpRequest, search: BookmarkSearch):
    """随机排序每次首屏重新洗牌；翻页沿用同一轮，否则下一页会和上一页重复。"""
    if search.sort != BookmarkSearch.SORT_RANDOM or "page" in request.GET:
        return
    request.session["random_sort_seed"] = rng.randrange(1, 2**31)


def search_action(request: HttpRequest):
    if "set_sort" in request.POST:
        return _save_sort_preference(request)

    # 面板已经即时生效，不再有「保存为默认」：这里只剩「把 POST 里的参数折成
    # 地址栏参数」这一种用途（旧表单、外部工具仍可能这么提交）

    # Handle single random bookmark request
    if "random_single" in request.POST:

        search = BookmarkSearch.from_request(
            request, request.POST, request.user_profile.search_preferences
        )
        # 使用当前筛选条件查询书签，排除 sort=random
        search.sort = BookmarkSearch.SORT_ADDED_DESC
        bookmark_query = queries.query_bookmarks(request.user, request.user_profile, search)
        bookmark_ids = list(bookmark_query.values_list("id", flat=True))

        if not bookmark_ids:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"url": request.path})
            return HttpResponseRedirect(request.path)

        # 随机选取一个
        random_id = rng.choice(bookmark_ids)
        bookmark = Bookmark.objects.get(id=random_id)

        target = request.POST.get("random_target", "url")

        if target == "url":
            url = bookmark.url
        elif target == "reader":
            url = reverse("linkding:bookmarks.read", args=[bookmark.id])
        elif target == "snapshot":
            if bookmark.latest_snapshot:
                url = reverse("linkding:assets.view", args=[bookmark.latest_snapshot.id])
            else:
                # 无快照时回退到阅读模式
                url = reverse("linkding:bookmarks.read", args=[bookmark.id])
        elif target == "details":
            # 回到书签列表并打开详情弹窗（通过 query param details=xxx）
            url = f"{request.path}?details={random_id}"
        else:
            url = bookmark.url

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"url": url})
        return HttpResponseRedirect(url)

    # redirect to base url including new query params
    search = BookmarkSearch.from_request(
        request, request.POST, request.user_profile.search_preferences
    )
    base_url = request.path
    query_params = search.query_params
    query_string = urllib.parse.urlencode(query_params, doseq=True)
    url = base_url if not query_string else base_url + "?" + query_string
    return HttpResponseRedirect(url)


def convert_tag_string(tag_string: str):
    # Tag strings coming from inputs are space-separated, however services.bookmarks functions expect comma-separated
    # strings
    return tag_string.replace(" ", ",")


@login_required
def new(request: HttpRequest):
    form = BookmarkForm(request)
    if request.method == "POST" and form.is_valid():
        form.save()
        if form.is_auto_close:
            return HttpResponseRedirect(reverse("linkding:bookmarks.close"))
        else:
            return HttpResponseRedirect(reverse("linkding:bookmarks.index"))

    status = 422 if request.method == "POST" and not form.is_valid() else 200
    context = {"form": form, "return_url": reverse("linkding:bookmarks.index")}

    return render(request, "bookmarks/new.html", context, status=status)


@login_required
def edit(request: HttpRequest, bookmark_id: int):
    bookmark = access.bookmark_write(request, bookmark_id)
    form = BookmarkForm(request, instance=bookmark)
    return_url = get_safe_return_url(
        request.GET.get("return_url"), reverse("linkding:bookmarks.index")
    )

    if request.method == "POST" and form.is_valid():
        form.save()
        if form.is_auto_close:
            return HttpResponseRedirect(reverse("linkding:bookmarks.close"))
        return HttpResponseRedirect(return_url)

    status = 422 if request.method == "POST" and not form.is_valid() else 200
    context = {
        "form": form,
        "bookmark_id": bookmark_id,
        "return_url": return_url,
        "preview_image_file": bookmark.preview_image_file,
    }

    return render(request, "bookmarks/edit.html", context, status=status)


def remove(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    # 与 API 同一套语义：写待删时刻，窗口内可撤销，到点由后台任务硬删
    remove_bookmark(bookmark)


def trash(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    trash_bookmark(bookmark)


def restore(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    restore_bookmark(bookmark)


def archive(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    archive_bookmark(bookmark)


def unarchive(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    unarchive_bookmark(bookmark)


def unshare(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    bookmark.shared = False
    bookmark.save()


def mark_as_read(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    bookmark.unread = False
    bookmark.save()


def mark_as_unread(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    bookmark.unread = True
    bookmark.save()


def share(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    bookmark.shared = True
    bookmark.save()


# 兜底 favicon.svg 的解析结果缓存（路径 + 内容指纹），进程内只解析一次。
# 注意：uwsgi worker 常驻，部署后替换兜底图需重启 worker 才生效（可接受，见 docstring）。
_FALLBACK_FAVICON_FILENAME = "favicon.svg"
_FALLBACK_FAVICON_CACHE: tuple[str | None, str] | None = None


def _resolve_fallback_favicon() -> tuple[str | None, str]:
    """解析兜底 favicon 的磁盘路径与内容指纹，模块级缓存。返回 (path, md5[:12])。

    优先用 staticfiles finder（开发环境 bookmarks/static 存在时命中）；
    生产镜像（docker/default.Dockerfile 在 collectstatic 后执行
    `rm -rf bookmarks/static`，且 prod settings 的 STATICFILES_DIRS 为空）
    下 find() 返回 None，此时回退到 STATIC_ROOT / BASE_DIR 下的 favicon.svg，
    避免兜底图标 404 导致浏览器显示损坏图标。文件都缺失时返回 (None, "no-fallback")。
    """
    global _FALLBACK_FAVICON_CACHE
    if _FALLBACK_FAVICON_CACHE is not None:
        return _FALLBACK_FAVICON_CACHE

    path = None
    try:
        from django.contrib.staticfiles.finders import find

        found = find(_FALLBACK_FAVICON_FILENAME)
        if found:
            path = found
    except Exception:
        # 任何 finder 异常都降级到文件回退链，不阻断兜底解析
        pass

    if not path:
        for candidate in (
            Path(settings.STATIC_ROOT) / _FALLBACK_FAVICON_FILENAME,
            Path(settings.BASE_DIR) / "bookmarks" / "static" / _FALLBACK_FAVICON_FILENAME,
            Path(settings.BASE_DIR) / "static" / _FALLBACK_FAVICON_FILENAME,
        ):
            if candidate.is_file():
                path = str(candidate)
                break

    if path:
        digest = hashlib.md5(Path(path).read_bytes()).hexdigest()[:12]
    else:
        digest = "no-fallback"
    _FALLBACK_FAVICON_CACHE = (path, digest)
    return _FALLBACK_FAVICON_CACHE


def _build_etag(domain: str, cache, has_file: bool, favicon_filepath: Path | None = None) -> str:
    """构建 ETag：domain + cache 状态 + 文件标识（或兜底图标 hash）。

    真实图标：domain + favicon_file + 文件大小/mtime → 文件内容被覆盖时 ETag 也能变化。
    兜底图标：domain + status + fallback_svg_hash → 状态变更或兜底图替换时 ETag 变化。
    """
    if has_file and cache:
        raw = f"{domain}|{cache.status}|{cache.favicon_file}"
        if favicon_filepath is not None:
            try:
                st = favicon_filepath.stat()
                raw += f"|{st.st_mtime_ns}|{st.st_size}"
            except OSError:
                pass  # 文件在 ETag 计算间隙被删除，退化为文件名指纹
    elif cache:
        raw = f"{domain}|{cache.status}|{_resolve_fallback_favicon()[1]}"
    else:
        raw = f"{domain}|none|{_resolve_fallback_favicon()[1]}"
    return hashlib.md5(raw.encode()).hexdigest()


def favicon_image(request: HttpRequest, domain: str):
    """Favicon serving 端点。

    查找 FaviconCache → 有可用文件则返回图片，无则返回默认 favicon.svg。
    可用与否由 ``favicon_loader.usable_favicon`` 判定，与筛选端
    ``get_visible_domains`` 共用同一口径（不看 status、排除占位图）。
    真实图标使用强缓存（24h）+ ETag；兜底图标使用 no-cache + ETag，
    确保后台任务完成后浏览器能立即拉取真实图标。
    """
    from bookmarks.models import FaviconCache

    # 基本输入校验
    # domain 是站点键，可能带非默认端口（含 IPv6 的 ``[::1]:8000``），
    # 只挡路径分隔符、空白和超长值，避免路径穿越与非预期字符进入缓存键。
    domain = (domain or "").strip()
    if (
        not domain
        or len(domain) > 260
        or "/" in domain
        or "\\" in domain
        or any(ch.isspace() for ch in domain)
    ):
        return HttpResponseNotFound()

    # 启用 favicon 功能的用户才触发后台获取
    enable_favicons = request.user_profile.enable_favicons

    cache = FaviconCache.objects.filter(domain=domain).first()

    # 判断是否有真实图标文件可用（路径穿越防护 + 内容校验 + 占位图排除都在 usable_favicon 内）
    real_favicon = (
        favicon_loader.usable_favicon(cache.favicon_file) if cache else None
    )

    # 占位图/损坏文件不能当图标用：删掉并把该行降级为 MISSING，让它重新排队
    if (
        cache
        and cache.favicon_file
        and real_favicon is None
        and favicon_loader.discard_unusable_favicon(cache.favicon_file)
    ):
        FaviconCache.objects.filter(pk=cache.pk).update(
            favicon_file="",
            status=FaviconCache.STATUS_MISSING,
            retry_count=0,
            next_retry_at=None,
        )
        cache.refresh_from_db()

    real_file_available = real_favicon is not None
    favicon_filepath = real_favicon[0] if real_favicon else None
    favicon_content_type = real_favicon[1] if real_favicon else None

    # 判断是否需要触发后台获取（在返回旧图标之前，确保 MISSING/FAILED 能触发重试）
    should_fetch = False
    if enable_favicons and request.user.is_authenticated:
        if not cache:
            should_fetch = True
        elif cache.status == FaviconCache.STATUS_PENDING:
            # 已有任务在队列中或正在执行，无需重复入队
            pass
        elif not real_file_available and (
            # 没有可用图标：SUCCESS 但文件丢了/被清掉，或 FAILED/MISSING 到期重试
            cache.status == FaviconCache.STATUS_SUCCESS
            or (
                cache.status
                in (FaviconCache.STATUS_FAILED, FaviconCache.STATUS_MISSING)
                and cache.next_retry_at
                and cache.next_retry_at <= timezone.now()
            )
        ):
            should_fetch = True
    if should_fetch:
        from bookmarks.services.tasks import favicon as favicon_tasks

        if not cache:
            # 先创建 PENDING 记录作为跨进程入队去重标记。
            # 复用任务系统的标准入口（内置 IntegrityError 竞态处理），避免两套逻辑漂移
            favicon_tasks._set_favicon_pending_for_enqueue(domain)
        favicon_tasks._enqueue_favicon_task(request.user.id, domain)

    etag = _build_etag(domain, cache, real_file_available, favicon_filepath)

    # 处理条件请求：ETag 匹配则返回 304
    if_none_match = request.headers.get("If-None-Match", "")
    if if_none_match and if_none_match.strip('"') == etag:
        resp = HttpResponse(status=304)
        resp["ETag"] = f'"{etag}"'
        if real_file_available:
            resp["Cache-Control"] = "public, max-age=86400"
        else:
            resp["Cache-Control"] = "no-cache"
        return resp

    # 有缓存文件且磁盘存在 → 返回图片（无论状态，过期图标仍可使用）
    if real_file_available:
        # 类型直接用上面已检测的结果（避免 guess_type 对无扩展名文件误判为 image/png）
        content_type = favicon_content_type or "image/png"
        resp = FileResponse(favicon_filepath.open('rb'), content_type=content_type)
        resp["Cache-Control"] = "public, max-age=86400"
        resp["ETag"] = f'"{etag}"'
        return resp

    # 返回默认 favicon.svg（find() 失败时回退 STATIC_ROOT 等位置，见 _resolve_fallback_favicon）
    default_path = _resolve_fallback_favicon()[0]
    if default_path:
        resp = FileResponse(Path(default_path).open('rb'), content_type='image/svg+xml')
    else:
        resp = HttpResponseNotFound()
    resp["Cache-Control"] = "no-cache"
    resp["ETag"] = f'"{etag}"'
    return resp


def load_temporary_preview_image(request: HttpRequest):
    image_url = request.GET.get("url")
    if not image_url:
        return HttpResponseBadRequest(_("URL parameter is missing"))
    # SSRF protection: validate URL scheme and reject private IPs
    try:
        import ipaddress
        from urllib.parse import urlparse
        parsed = urlparse(image_url)
        if parsed.scheme not in ("http", "https"):
            return HttpResponseBadRequest(_("Only HTTP(S) URLs are allowed"))
        hostname = parsed.hostname
        if hostname:
            try:
                addr = ipaddress.ip_address(hostname)
                if addr.is_private or addr.is_loopback or addr.is_link_local:
                    return HttpResponseBadRequest(_("URL targets a private address"))
            except ValueError:
                pass  # hostname is a domain name, not an IP literal
    except Exception:
        pass
    try:
        image_name = preview_image_loader.load_temporary_preview_image(
            image_url,
            username=request.user.username
            if request.user.is_authenticated
            else "",
        )
        image_path = preview_image_loader._get_temporary_image_path(image_name)
        tasks.delete_preview_image_temp_file.schedule(args=(image_path,), delay=600)

        temp_path = settings.STATIC_URL + "tmp" + "/" + image_name
        result = {"temp_path": temp_path}
        return JsonResponse(result)
    except Exception as e:
        return HttpResponseBadRequest(
            _("Failed to download image: %(error)s") % {"error": e}
        )


def create_html_snapshot(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    tasks.create_html_snapshot(
        bookmark, priority=tasks.PRIORITY_MANUAL_SNAPSHOT
    )


def upload_asset(request: HttpRequest, bookmark_id: int | str):
    if settings.LD_DISABLE_ASSET_UPLOAD:
        return HttpResponseForbidden(_("Asset upload is disabled"))

    bookmark = access.bookmark_write(request, bookmark_id)
    file = request.FILES.get("upload_asset_file")
    if not file:
        return HttpResponseBadRequest(_("No file provided"))

    asset_actions.upload_asset(bookmark, file)


def remove_asset(request: HttpRequest, asset_id: int | str):
    asset = access.asset_write(request, asset_id)
    asset_actions.remove_asset(asset)


def rename_asset(request: HttpRequest, asset_id: int | str):
    asset = access.asset_write(request, asset_id)
    new_display_name = request.POST.get("new_display_name", "").strip()
    asset_actions.rename_asset(asset, new_display_name)


def update_state(request: HttpRequest, bookmark_id: int | str):
    bookmark = access.bookmark_write(request, bookmark_id)
    bookmark.is_archived = request.POST.get("is_archived") == "on"
    bookmark.unread = request.POST.get("unread") == "on"
    bookmark.shared = request.POST.get("shared") == "on"
    bookmark.save()


@login_required
def index_action(request: HttpRequest):
    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    query = queries.query_bookmarks(request.user, request.user_profile, search)

    response = handle_action(request, query)
    if response:
        return response

    if turbo.accept(request):
        return partials.active_bookmark_update(request)

    return utils.redirect_with_query(request, reverse("linkding:bookmarks.index"))


@login_required
def archived_action(request: HttpRequest):
    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    query = queries.query_archived_bookmarks(request.user, request.user_profile, search)

    response = handle_action(request, query)
    if response:
        return response

    if turbo.accept(request):
        return partials.archived_bookmark_update(request)

    return utils.redirect_with_query(request, reverse("linkding:bookmarks.archived"))


@login_required
def shared_action(request: HttpRequest):
    if "bulk_execute" in request.POST:
        return HttpResponseBadRequest(_("View does not support bulk actions"))

    response = handle_action(request)
    if response:
        return response

    if turbo.accept(request):
        return partials.shared_bookmark_update(request)

    return utils.redirect_with_query(request, reverse("linkding:bookmarks.shared"))


@login_required
def trashed_action(request: HttpRequest):
    trash_prefs = request.user_profile.trash_search_preferences or {
        "sort": BookmarkSearch.SORT_DELETED_DESC
    }

    search = BookmarkSearch.from_request(
        request, request.GET, trash_prefs
    )
    query = queries.query_trashed_bookmarks(request.user, request.user_profile, search)

    response = handle_action(request, query)
    if response:
        return response

    if turbo.accept(request):
        return partials.trashed_bookmark_update(request)

    return utils.redirect_with_query(request, reverse("linkding:bookmarks.trashed"))


def _resolve_bulk_selection(request: HttpRequest, query: QuerySet[Bookmark]) -> list:
    if request.POST.get("bulk_select_across") == "on":
        # Query full list of bookmarks across all pages
        bookmark_ids = list(query.only("id").values_list("id", flat=True))
        # Exclude bookmarks that were explicitly unchecked while selecting all
        exclude_ids = {
            int(x)
            for x in request.POST.getlist("bulk_exclude_id")
            if x.lstrip("-").isdigit()
        }
        if exclude_ids:
            bookmark_ids = [i for i in bookmark_ids if i not in exclude_ids]
    else:
        # Use only selected bookmarks
        bookmark_ids = request.POST.getlist("bookmark_id")

    # Guard against duplicate ids: the bulk edit form submits checkboxes
    # together with injected hidden fields for selections on other pages,
    # so the same id can arrive twice. Deduplicate to keep toast counts
    # and job totals accurate.
    return list(dict.fromkeys(bookmark_ids))


def _metadata_edit_message(stats: dict) -> str:
    labels = {
        "title": _("Title"),
        "description": _("Description"),
        "author": _("Author"),
        "notes": _("Note"),
    }
    details = [
        f"{label} {stats['fields'].get(field, 0)}"
        for field, label in labels.items()
        if stats["fields"].get(field, 0)
    ]

    tags = stats["tags"]
    if tags["added"]:
        details.append(f"{_('Tags')} +{tags['added']}")
    if tags["removed"]:
        details.append(f"{_('Tags')} -{tags['removed']}")
    if tags["cleared"]:
        details.append(f"{_('Tags cleared')} {tags['cleared']}")

    if not details:
        return _("No metadata was changed.")

    return _("Updated %(count)s bookmarks: %(details)s") % {
        "count": stats["updated"],
        "details": ", ".join(details),
    }


@login_required
@require_POST
def metadata_preview(request: HttpRequest):
    mode = request.POST.get("mode", "index")
    search = BookmarkSearch.from_request(
        request, request.GET, request.user_profile.search_preferences
    )
    if mode == "archived":
        query = queries.query_archived_bookmarks(
            request.user, request.user_profile, search
        )
    else:
        query = queries.query_bookmarks(request.user, request.user_profile, search)

    bookmark_ids = _resolve_bulk_selection(request, query)
    ops = parse_metadata_ops(request.POST.get("bulk_metadata_ops"))
    stats = preview_metadata_edits(bookmark_ids, ops, request.user)

    return JsonResponse(
        {
            "stats": stats,
            "count": len(bookmark_ids),
            "limit": METADATA_EDIT_LIMIT,
            "exceeded": len(bookmark_ids) > METADATA_EDIT_LIMIT,
        }
    )


def handle_action(request: HttpRequest, query: QuerySet[Bookmark] = None):
    # Single bookmark actions
    if "archive" in request.POST:
        return archive(request, request.POST["archive"])
    if "unarchive" in request.POST:
        return unarchive(request, request.POST["unarchive"])
    if "remove" in request.POST:
        return remove(request, request.POST["remove"])
    if "mark_as_read" in request.POST:
        return mark_as_read(request, request.POST["mark_as_read"])
    if "mark_as_unread" in request.POST:
        return mark_as_unread(request, request.POST["mark_as_unread"])
    if "share" in request.POST:
        return share(request, request.POST["share"])
    if "unshare" in request.POST:
        return unshare(request, request.POST["unshare"])
    if "create_html_snapshot" in request.POST:
        return create_html_snapshot(request, request.POST["create_html_snapshot"])
    if "upload_asset" in request.POST:
        return upload_asset(request, request.POST["upload_asset"])
    if "remove_asset" in request.POST:
        return remove_asset(request, request.POST["remove_asset"])
    if "rename_asset" in request.POST:
        return rename_asset(request, request.POST["rename_asset"])
    if "trash" in request.POST:
        return trash(request, request.POST["trash"])
    if "restore" in request.POST:
        return restore(request, request.POST["restore"])

    # State updates
    if "update_state" in request.POST:
        return update_state(request, request.POST["update_state"])

    # Bulk actions
    if "bulk_execute" in request.POST:
        if query is None:
            raise ValueError("Query must be provided for bulk actions")

        bulk_action = request.POST.get("bulk_action", "")

        bookmark_ids = _resolve_bulk_selection(request, query)

        if bulk_action == "bulk_archive":
            return archive_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_unarchive":
            return unarchive_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_delete":
            return delete_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_tag":
            tag_string = convert_tag_string(request.POST.get("bulk_tag_string", ""))
            return tag_bookmarks(bookmark_ids, tag_string, request.user)
        if bulk_action == "bulk_untag":
            tag_string = convert_tag_string(request.POST.get("bulk_tag_string", ""))
            return untag_bookmarks(bookmark_ids, tag_string, request.user)
        if bulk_action == "bulk_read":
            return mark_bookmarks_as_read(bookmark_ids, request.user)
        if bulk_action == "bulk_unread":
            return mark_bookmarks_as_unread(bookmark_ids, request.user)
        if bulk_action == "bulk_share":
            return share_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_unshare":
            return unshare_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_enrich_metadata":
            return enrich_bookmarks_metadata(bookmark_ids, request.user)
        if bulk_action == "bulk_refresh_metadata":
            return refresh_bookmarks_metadata(bookmark_ids, request.user)
        if bulk_action == "bulk_edit_metadata":
            # 超限直接整体拒绝：不可逆改写不能以"只改了一部分"收场
            if len(bookmark_ids) > METADATA_EDIT_LIMIT:
                messages.error(
                    request,
                    _(
                        "Selected %(count)s bookmarks exceed the limit of %(limit)s. Narrow the selection and try again."
                    )
                    % {"count": len(bookmark_ids), "limit": METADATA_EDIT_LIMIT},
                )
            else:
                ops = parse_metadata_ops(request.POST.get("bulk_metadata_ops"))
                stats = bulk_edit_metadata(bookmark_ids, ops, request.user)
                if stats["updated"]:
                    messages.success(request, _metadata_edit_message(stats))
                else:
                    messages.info(request, _metadata_edit_message(stats))

            return redirect(
                request.META.get("HTTP_REFERER")
                or reverse("linkding:bookmarks.index")
            )
        if bulk_action == "bulk_refresh_favicon":
            return refresh_bookmarks_favicons(bookmark_ids, request.user)
        if bulk_action == "bulk_trash":
            return trash_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_restore":
            return restore_bookmarks(bookmark_ids, request.user)
        if bulk_action == "bulk_check_health":

            job, error = start_ids_job(request.user, list(bookmark_ids))
            if error:
                messages.error(request, error)
            else:
                messages.success(
                    request,
                    _("Health check started for %(count)s bookmarks.")
                    % {"count": len(list(bookmark_ids))},
                )
            return redirect(
                request.META.get("HTTP_REFERER")
                or reverse("linkding:bookmarks.index")
            )
        if bulk_action == "bulk_snapshot":
            return create_html_snapshots(bookmark_ids, request.user)
        if bulk_action == "bulk_remove_snapshot":
            return remove_all_html_snapshots(bookmark_ids, request.user)
        if bulk_action == "bulk_article":
            return create_html_articles(bookmark_ids, request.user)
        if bulk_action == "bulk_remove_article":
            return remove_all_html_articles(bookmark_ids, request.user)

        logger.warning(
            "Rejecting unknown bulk action. action=%s user=%s count=%s",
            bulk_action,
            request.user.username,
            len(bookmark_ids),
        )
        return HttpResponseBadRequest(_("Unknown action"))

    # 没有任何已知动作：常见于提交按钮漏了 name，或被 requestSubmit() 裸提交。
    # 以前这里隐式返回 None，调用方会当成"刷新列表"，于是 200 + 局部刷新，
    # 前端表现就是"点了没反应"，日志里也看不到异常。宁可明确报错。
    logger.warning(
        "Rejecting request without a known action. path=%s user=%s fields=%s",
        request.path,
        request.user.username,
        sorted(request.POST.keys()),
    )
    return HttpResponseBadRequest(_("Unknown action"))


@login_required
def close(request: HttpRequest):
    return render(request, "bookmarks/close.html")
