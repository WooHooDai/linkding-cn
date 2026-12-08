import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from bookmarks.forms import BookmarkBundleForm
from bookmarks.models import BookmarkBundle, BookmarkSearch, CheckJob
from bookmarks import table_columns
from bookmarks.services import bundles
from bookmarks.services.bundles import BundleMoveError
from bookmarks.services.icon_loader import PRESET_ICON_NAMES
from bookmarks.services.search_dimensions import (
    DIMENSION_NAMES,
    SURFACE_BUNDLE,
    dimension_names_for,
)
from bookmarks.services.search_syntax import dimension_tokens
from bookmarks.services.search_query_parser import (
    AndExpression,
    SearchQueryParseError,
    SpecialKeywordExpression,
    TagExpression,
    TermExpression,
    parse_search_query,
)
from bookmarks.utils import parse_relative_date_string
from bookmarks.views import access
from bookmarks.views import health_check as health_check_views
from bookmarks.views.contexts import ActiveBookmarkListContext

# 过滤器表单上仍有控件的维度；其余维度的地址栏参数要折成存在性语法
BUNDLE_DIMENSION_NAMES = dimension_names_for(SURFACE_BUNDLE)
SYNTAX_ONLY_DIMENSION_NAMES = [
    name for name in DIMENSION_NAMES if name not in BUNDLE_DIMENSION_NAMES
]


@login_required
def index(request: HttpRequest):
    context = {
        "bundles": bundles.load_tree(request.user),
        "bundle_paths": bundles.bundle_paths(request.user),
        "preset_icon_names_json": json.dumps(PRESET_ICON_NAMES, ensure_ascii=False),
    }
    context["active_check_job"] = health_check_views.get_active_check_job(
        request.user
    )  # 活跃健康检查任务（供进度胶囊轮询；与书签列表页一致）
    return render(request, "bundles/index.html", context)


@login_required
def action(request: HttpRequest):
    if "remove_bundle" in request.POST:
        remove_bundle_id = request.POST.get("remove_bundle")
        bundle = access.bundle_write(request, remove_bundle_id)
        if bundle.children.exists():
            messages.error(
                request,
                _(
                    "Bundle '%(bundle_name)s' has sub-items and cannot be deleted "
                    "directly. Delete its sub-items first."
                )
                % {"bundle_name": bundle.name},
            )
            return HttpResponseRedirect(reverse("linkding:bundles.index"))
        bundle_name = bundle.name
        bundles.delete_bundle(bundle)
        messages.success(
            request,
            _("Bundle '%(bundle_name)s' removed successfully.")
            % {"bundle_name": bundle_name},
        )

    elif "move_bundle" in request.POST:
        bundle_id = request.POST.get("move_bundle")
        bundle_to_move = access.bundle_write(request, bundle_id)
        parent_id = request.POST.get("parent_id") or ""
        parent = access.bundle_write(request, parent_id) if parent_id else None
        raw_position = request.POST.get("position")
        position = int(raw_position) if raw_position not in (None, "") else None
        try:
            bundles.move_bundle(bundle_to_move, parent, position)
        except BundleMoveError as exc:
            messages.error(request, str(exc))

    elif "demote_bundle" in request.POST:
        bundle = access.bundle_write(request, request.POST.get("demote_bundle"))
        group = bundles.demote_to_group(bundle)
        messages.success(
            request,
            _(
                "Bundle '%(bundle_name)s' was converted into a group "
                "and moved under '%(group_name)s'."
            )
            % {"bundle_name": bundle.name, "group_name": group.name},
        )

    elif "check_bundle" in request.POST:
        bundle = access.bundle_write(request, request.POST.get("check_bundle"))
        if CheckJob.objects.filter(
            owner=request.user, state__in=("pending", "running", "interrupted")
        ).exists():
            messages.error(request, _("A health check job is already running."))
        else:
            job = CheckJob.objects.create(
                owner=request.user,
                scope={"mode": "bundle", "bundle_id": bundle.pk},
            )
            try:
                from bookmarks.services.health_checker import resolve_job_bookmarks

                total = resolve_job_bookmarks(job).count()
                CheckJob.objects.filter(pk=job.pk).update(total=total)
                health_check_views._spawn_check_job(job)
                messages.success(
                    request,
                    _("Health check started for filter '%(name)s'.")
                    % {"name": bundle.name},
                )
            except RuntimeError as exc:
                CheckJob.objects.filter(pk=job.pk).update(
                    state=CheckJob.STATE_FAILED,
                    error=str(exc)[:2000],
                    finished_at=timezone.now(),
                )
                messages.error(request, _("Failed to start health check job."))

    return HttpResponseRedirect(reverse("linkding:bundles.index"))


def _flatten_and_expression(expr) -> list:
    if isinstance(expr, AndExpression):
        return _flatten_and_expression(expr.left) + _flatten_and_expression(expr.right)
    return [expr]


def _prefill_from_query(query: str) -> dict:
    """把「从当前筛选新建过滤器」的 ?q= 拆成表单字段。

    只有 AND 串起来的普通词、标签、!unread 能分别落到 search / all_tags / unread
    三个表单项；出现字段条件、or、not 或括号时整条原文塞进 search，交给和新引擎
    共用语法的过滤器解析，避免拆解时丢条件。
    """
    try:
        ast = parse_search_query(query)
    except SearchQueryParseError:
        return {"search": query.strip()}

    if ast is None:
        return {}

    terms = []
    tags = []
    keywords = []
    unread = False

    for expr in _flatten_and_expression(ast):
        if isinstance(expr, TermExpression):
            terms.append(expr.term)
        elif isinstance(expr, TagExpression):
            tags.append(expr.tag)
        elif isinstance(expr, SpecialKeywordExpression):
            if expr.keyword.lower() == "unread":
                unread = True
            else:
                keywords.append(f"!{expr.keyword}")
        else:
            return {"search": query.strip()}

    # 带空格或断词的普通词去掉引号后会变回几个词，只能保留原文
    if any(char.isspace() or char in "()\"'#!" for term in terms for char in term):
        return {"search": query.strip()}

    data = {}
    search_terms = terms + keywords
    if search_terms:
        data["search"] = " ".join(search_terms)
    if tags:
        data["all_tags"] = " ".join(tags)
    if unread:
        data["unread"] = BookmarkSearch.FILTER_UNREAD_YES
    return data


def _handle_edit(request: HttpRequest, template: str, bundle: BookmarkBundle = None):
    form_data = request.POST if request.method == "POST" else None
    initial_data = {}
    demote_bundle = None

    demote_param = (
        request.POST.get("demote_id")
        if request.method == "POST"
        else request.GET.get("demote")
    )
    if demote_param:
        demote_bundle = access.bundle_write(request, demote_param)
        initial_data["demote_id"] = demote_bundle.pk

    if bundle is None and request.method == "GET":
        # Prefill from query parameters
        query_param = request.GET.get("q")
        if query_param:
            initial_data.update(_prefill_from_query(query_param))

        # Prefill sort
        sort_param = request.GET.get("sort")
        if sort_param:
            initial_data["sort"] = sort_param

        # Prefill shared
        shared_param = request.GET.get("shared")
        if shared_param:
            initial_data["shared"] = shared_param

        # Prefill unread, potentially overriding !unread from query
        unread_param = request.GET.get("unread")
        if unread_param:
            initial_data["unread"] = unread_param

        # 健康状态：面板序列化成逗号分隔的单参数，旧表单也可能传多个同名参数
        health_values = []
        for raw_value in request.GET.getlist("health_status"):
            health_values.extend(
                value.strip()
                for value in raw_value.split(",")
                if value.strip() and value.strip() != "all"
            )
        if health_values:
            initial_data["health_status"] = health_values

        # Prefill date filters
        date_filter_fields = [
            "date_filter_by",
            "date_filter_type",
            "date_filter_start",
            "date_filter_end",
            "date_filter_relative_preset",
            "date_filter_relative_value",
            "date_filter_relative_unit",
            "relative_filter_mode",
        ]
        for field in date_filter_fields:
            param_value = request.GET.get(field)
            if param_value:
                initial_data[field] = param_value

        # 表单上已经没有这些维度控件了（`+tag` / `-hl` 语法替它们），但地址栏里
        # 仍可能带着参数，比如「从当前筛选新建过滤器」。折成语法写进搜索串，
        # 否则这几个条件会被静默丢掉
        tokens = dimension_tokens(request.GET, names=SYNTAX_ONLY_DIMENSION_NAMES)
        if tokens:
            initial_data["search"] = " ".join(
                part for part in [initial_data.get("search", ""), *tokens] if part
            )

        # 从搜索栏「存为过滤器」进来时，查询参数就是筛选条件，开关直接打开
        filter_fields = {
            "search",
            "any_tags",
            "all_tags",
            "excluded_tags",
            "health_status",
            "date_filter_by",
            *BUNDLE_DIMENSION_NAMES,
        }
        if any(
            initial_data.get(field) not in (None, "", "off") for field in filter_fields
        ):
            initial_data["filters_enabled"] = True

    form = BookmarkBundleForm(
        form_data, instance=bundle, initial=initial_data, user=request.user
    )

    if request.method == "POST" and form.is_valid():
        if (
            demote_bundle is not None
            and demote_bundle.has_filter()
            and not form.cleaned_data.get("confirm_demote")
        ):
            form.add_error(
                None,
                _(
                    'Please confirm converting "%(name)s" into a group before '
                    "adding a sub-item."
                )
                % {"name": demote_bundle.name},
            )
            return _render_edit(
                request, template, bundle, form, initial_data, demote_bundle
            )

        instance = form.save(commit=False)
        if demote_bundle is not None:
            parent = (
                bundles.demote_to_group(demote_bundle)
                if demote_bundle.has_filter()
                else demote_bundle
            )
        else:
            parent, _created = bundles.resolve_path(
                request.user, form.cleaned_data.get("parent_path") or ""
            )

        if bundle is None:
            instance.parent = parent
            instance.order = None
            bundles.create_bundle(instance, request.user)
        else:
            instance.save()
            if instance.parent_id != (parent.pk if parent else None):
                try:
                    bundles.move_bundle(instance, parent, None)
                except BundleMoveError as exc:
                    messages.error(request, str(exc))

        messages.success(request, _("Bundle saved successfully."))
        return HttpResponseRedirect(reverse("linkding:bundles.index"))

    return _render_edit(request, template, bundle, form, initial_data, demote_bundle)


def _render_edit(request, template, bundle, form, initial_data, demote_bundle=None):
    status = 422 if request.method == "POST" and not form.is_valid() else 200
    bookmark_list = _get_bookmark_list_preview(request, bundle, initial_data)

    # 解析相对日期字符串，用于前端显示
    bundle_date_filter_relative_value = None
    bundle_date_filter_relative_unit = None
    if (
        bundle
        and bundle.search_params
        and "date_filter_relative_string" in bundle.search_params
    ):
        bundle_date_filter_relative_value, bundle_date_filter_relative_unit = (
            parse_relative_date_string(
                bundle.search_params["date_filter_relative_string"]
            )
        )

    context = {
        "form": form,
        "bundle": bundle,
        "bookmark_list": bookmark_list,
        "bundle_child_count": bundle.children.count() if bundle else 0,
        "bundle_has_filter": bool(bundle and bundle.has_filter()),
        "bundle_date_filter_relative_value": bundle_date_filter_relative_value,
        "bundle_date_filter_relative_unit": bundle_date_filter_relative_unit,
        "demote_bundle": (
            demote_bundle if demote_bundle and demote_bundle.has_filter() else None
        ),
        "preset_icon_names_json": json.dumps(PRESET_ICON_NAMES, ensure_ascii=False),
        # 「自定义表格」开关打开时用它作为初始列配置，和全局列保持一致
        "global_table_config_json": json.dumps(
            table_columns.column_config(
                request.user.profile.bookmark_table_columns
                or table_columns.DEFAULT_COLUMNS
            ),
            ensure_ascii=False,
        ),
        "bundle_parent_help": "\n".join(
            [
                _("Leave it empty to keep this filter at the top level."),
                _(
                    "Pick an existing filter. Filters that already have filter conditions "
                    "cannot be a parent, so they are not listed here."
                ),
                _(
                    "You can also type a path with “/” for multiple levels, "
                    "e.g. “Level 1/Level 2/Level 3”. Missing levels are created automatically."
                ),
            ]
        ),
    }

    return render(request, template, context, status=status)


@login_required
def new(request: HttpRequest):
    return _handle_edit(request, "bundles/new.html")


@login_required
def edit(request: HttpRequest, bundle_id: int):
    bundle = access.bundle_write(request, bundle_id)

    return _handle_edit(request, "bundles/edit.html", bundle)


@login_required
def preview(request: HttpRequest):
    bookmark_list = _get_bookmark_list_preview(request)
    context = {"bookmark_list": bookmark_list}
    return render(request, "bundles/preview.html", context)


def _get_bookmark_list_preview(
    request: HttpRequest,
    bundle: BookmarkBundle | None = None,
    initial_data: dict = None,
):
    candidate_name = ""
    parent_path = ""

    if request.method == "GET" and bundle:
        preview_bundle = bundle
        candidate_name = bundle.name
        parent_path = _bundle_path(bundle.parent) if bundle.parent else ""
    else:
        form_data = (
            request.POST.copy() if request.method == "POST" else request.GET.copy()
        )
        if initial_data:
            for key, value in initial_data.items():
                form_data[key] = value

        candidate_name = (form_data.get("name") or "").strip()
        parent_path = (form_data.get("parent_path") or "").strip()
        form_data["name"] = "Preview Bundle"  # Set dummy name for form validation
        _process_date_filter_fields(form_data)  # 处理日期筛选字段

        form = BookmarkBundleForm(form_data, user=request.user)
        if not form.is_valid():
            # 表单还没通过校验（比如父级路径指向了带筛选的节点）时不能 save()，
            # 否则 ModelForm 会抛 ValueError，整页变成报错页。
            # 预览只关心筛选条件，丢掉父级再重建一次即可。
            form_data["parent_path"] = ""
            form = BookmarkBundleForm(form_data, user=request.user)

        if form.is_valid():
            preview_bundle = form.save(commit=False)
        else:
            preview_bundle = BookmarkBundle(name="Preview Bundle")

    if preview_bundle.filters_enabled:
        # 开关打开 = 叶子过滤器：条件全默认时就是全部书签
        search = preview_bundle.search_object
        preview_kind = "leaf"
        preview_children = 0
    else:
        # 开关关闭 = 分组：预览是子过滤器的并集，没有子项则为空
        existing = _find_bundle_by_path(request.user, parent_path, candidate_name)
        preview_kind = "group"
        if existing is not None and existing.children.exists():
            search = existing.search_object
            preview_children = existing.children.count()
        else:
            search = preview_bundle.search_object
            search.group_leaves = []
            preview_children = 0

    bookmark_list = ActiveBookmarkListContext(request, search)
    bookmark_list.is_preview = True
    # 预览标题右侧的计数文案按节点类型区分
    bookmark_list.preview_kind = preview_kind
    bookmark_list.preview_children = preview_children
    bookmark_list.preview_label = _preview_count_label(
        preview_kind, preview_children, bookmark_list.bookmarks_total
    )
    return bookmark_list


def _preview_count_label(kind: str, children: int, count: int) -> str:
    """预览标题右侧的文案：分组统计子过滤器与去重书签，叶子只报匹配数量。"""
    if kind == "group":
        return _(
            "%(children)s child filters, containing %(count)s unique bookmarks"
        ) % {"children": children, "count": count}
    return ngettext(
        "Containing %(count)s matching bookmark",
        "Containing %(count)s matching bookmarks",
        count,
    ) % {"count": count}


def _bundle_path(bundle: BookmarkBundle) -> str:
    segments = []
    node = bundle
    while node is not None:
        segments.insert(0, node.name)
        node = node.parent
    return bundles.PATH_SEPARATOR.join(segments)


def _find_bundle_by_path(user, parent_path: str, name: str):
    """按「父级路径 + 名称」找到已存在的过滤器，找不到返回 None。"""
    from bookmarks.utils import normalize_bundle_name

    if not name:
        return None
    parent, missing = bundles.resolve_path_prefix(user, parent_path)
    if missing:
        return None
    return BookmarkBundle.objects.filter(
        owner=user,
        parent=parent,
        name_key=normalize_bundle_name(name),
    ).first()


def _process_date_filter_fields(form_data):
    """处理日期筛选字段，生成相对日期字符串"""
    form_data["date_filter_relative_string"] = ""

    date_filter_by = form_data.get("date_filter_by")
    date_filter_type = form_data.get("date_filter_type")
    if date_filter_by == "off" or date_filter_type != "relative":
        return

    relative_filter_mode = form_data.get("relative_filter_mode")
    if relative_filter_mode == "preset":
        preset_value = form_data.get("date_filter_relative_preset")
        form_data["date_filter_relative_string"] = preset_value if preset_value else ""
    if relative_filter_mode == "custom":
        value = form_data.get("date_filter_relative_value")
        unit = form_data.get("date_filter_relative_unit")
        unit = unit[:-1] if unit.endswith("s") else unit
        form_data["date_filter_relative_string"] = (
            f"last_{value}_{unit}" if value and unit else ""
        )
