import json
import logging
import time
from http import HTTPStatus
from pathlib import Path

from django import forms as django_forms
from django.conf import settings as django_settings
from django.conf.locale import LANG_INFO
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import prefetch_related_objects
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse, translate_url
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.i18n import LANGUAGE_QUERY_PARAMETER

from bookmarks.services.icon_loader import PRESET_ICON_NAMES

from bookmarks.models import (
    ApiToken,
    Bookmark,
    FeedToken,
    GlobalSettings,
    GlobalSettingsForm,
    UserProfile,
    UserProfileAutoTaggingRulesForm,
    UserProfileCustomCssForm,
    UserProfileCustomDomainRootForm,
    UserProfileHealthForm,
    UserProfileHighlightCopyFormatForm,
    UserProfileHomeTargetForm,
    UserProfileQuickSettingsForm,
    UserProfileShortcutsForm,
)
from bookmarks.services import exporter, importer, releases, tasks
from bookmarks.type_defs import HttpRequest
from bookmarks.utils import app_version
from bookmarks.views import access
from bookmarks.views import turbo

logger = logging.getLogger(__name__)
LANGUAGE_OTHER_SENTINEL = "__other__"
LANGUAGE_NONE_SENTINEL = "__none__"


def update_language(request: HttpRequest):
    next_url = request.POST.get("next", request.GET.get("next"))
    if (
        next_url or request.accepts("text/html")
    ) and not url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = request.META.get("HTTP_REFERER")
        if not url_has_allowed_host_and_scheme(
            url=next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = "/"

    response = HttpResponseRedirect(next_url) if next_url else HttpResponse(status=204)
    if request.method != "POST":
        return response

    lang_code = request.POST.get(LANGUAGE_QUERY_PARAMETER)
    if not lang_code:
        return response

    supported_languages = _get_supported_interface_languages()
    lang_code = supported_languages.get(_normalize_language_code(lang_code))
    if not lang_code:
        return response

    if request.user.is_authenticated:
        profile = request.user.profile
        if profile.language != lang_code:
            profile.language = lang_code
            profile.save(update_fields=["language"])

    if next_url:
        next_translated = translate_url(next_url, lang_code)
        if next_translated != next_url:
            response = HttpResponseRedirect(next_translated)

    response.set_cookie(
        django_settings.LANGUAGE_COOKIE_NAME,
        lang_code,
        max_age=django_settings.LANGUAGE_COOKIE_AGE,
        path=django_settings.LANGUAGE_COOKIE_PATH,
        domain=django_settings.LANGUAGE_COOKIE_DOMAIN,
        secure=django_settings.LANGUAGE_COOKIE_SECURE,
        httponly=django_settings.LANGUAGE_COOKIE_HTTPONLY,
        samesite=django_settings.LANGUAGE_COOKIE_SAMESITE,
    )
    return response


def _build_quick_tag_icon_context(profile_quick_form) -> dict:
    """快捷标签图标：当前用到的 + 预置图标，供前端直接渲染 SVG。"""
    from bookmarks.services.icon_loader import load_quick_tags_icon

    icon_data_map = {}
    for item in profile_quick_form.bookmark_quick_tag_items:
        icon_name = item.get("icon_name")
        if icon_name:
            data = load_quick_tags_icon(icon_name)
            if data:
                icon_data_map[icon_name] = data
    # 预置图标（首次从 API 获取，后续从文件缓存）
    for icon_name in PRESET_ICON_NAMES:
        if icon_name not in icon_data_map:
            data = load_quick_tags_icon(icon_name)
            if data:
                icon_data_map[icon_name] = data

    return {
        "quick_tag_icon_data_json": (
            json.dumps(icon_data_map, ensure_ascii=False) if icon_data_map else None
        ),
        "preset_icon_names_json": json.dumps(PRESET_ICON_NAMES, ensure_ascii=False),
    }


@login_required
def general(request: HttpRequest, status=200, context_overrides=None):
    enable_refresh_favicons = django_settings.LD_ENABLE_REFRESH_FAVICONS
    has_snapshot_support = django_settings.LD_ENABLE_SNAPSHOTS
    success_message = _find_message_with_tag(
        messages.get_messages(request), "settings_success_message"
    )
    error_message = _find_message_with_tag(
        messages.get_messages(request), "settings_error_message"
    )
    version_info = get_version_info(get_ttl_hash())

    profile_quick_form = UserProfileQuickSettingsForm(instance=request.user_profile)
    home_target_form = UserProfileHomeTargetForm(
        instance=request.user_profile, user=request.user
    )
    custom_css_form = UserProfileCustomCssForm(instance=request.user_profile)
    # 全局默认值（环境变量），供设置页帮助文案动态展示
    health_defaults = {
        "max_age_days": django_settings.LINK_HEALTH_MAX_AGE_DAYS,
        "workers": django_settings.LD_HEALTH_CHECK_WORKERS,
        "domain_interval": django_settings.LD_METADATA_DOMAIN_COOLDOWN_SEC,
    }
    # 输入框始终显示当前生效值：未显式设置（None）时填入全局默认值
    _health_initial = {}
    if request.user_profile.health_max_age_days is None:
        _health_initial["health_max_age_days"] = health_defaults["max_age_days"]
    if request.user_profile.health_check_workers is None:
        _health_initial["health_check_workers"] = health_defaults["workers"]
    if request.user_profile.health_domain_interval is None:
        _health_initial["health_domain_interval"] = health_defaults["domain_interval"]
    health_form = UserProfileHealthForm(
        instance=request.user_profile, initial=_health_initial
    )
    auto_tagging_rules_form = UserProfileAutoTaggingRulesForm(
        instance=request.user_profile
    )
    custom_domain_root_form = UserProfileCustomDomainRootForm(
        instance=request.user_profile
    )
    shortcuts_form = UserProfileShortcutsForm(instance=request.user_profile)
    global_settings_form = None
    if request.user.is_superuser:
        global_settings_form = GlobalSettingsForm(instance=GlobalSettings.get())

    if context_overrides is None:
        context_overrides = {}

    primary_language_choices = _get_primary_language_choices()
    other_language_choices = _get_other_language_choices()
    current_language = _normalize_language_code(
        request.user_profile.language or django_settings.LANGUAGE_CODE
    )
    primary_language_codes = {
        _normalize_language_code(code) for code, _label in primary_language_choices
    }
    other_language_codes = {
        _normalize_language_code(code) for code, _label in other_language_choices
    }
    language_segment_value = (
        current_language
        if current_language in primary_language_codes
        else LANGUAGE_OTHER_SENTINEL
    )

    return render(
        request,
        "settings/general.html",
        {
            "profile_quick_form": profile_quick_form,
            "home_target_form": home_target_form,
            "custom_css_form": custom_css_form,
            "health_form": health_form,
            "health_defaults": health_defaults,
            "auto_tagging_rules_form": auto_tagging_rules_form,
            "custom_domain_root_form": custom_domain_root_form,
            "shortcuts_form": shortcuts_form,
            "global_settings_form": global_settings_form,
            "primary_language_choices": primary_language_choices,
            "other_language_choices": other_language_choices,
            "language_segment_value": language_segment_value,
            "language_other_sentinel": LANGUAGE_OTHER_SENTINEL,
            "language_other_current_code": (
                current_language if current_language in other_language_codes else ""
            ),
            "language_none_sentinel": LANGUAGE_NONE_SENTINEL,
            "settings_general_url": reverse("linkding:settings.general"),
            "enable_refresh_favicons": enable_refresh_favicons,
            "has_snapshot_support": has_snapshot_support,
            "success_message": success_message,
            "error_message": error_message,
            "version_info": version_info,
            **context_overrides,
        },
        status=status,
    )


@login_required
def quick_tags_fragment(request: HttpRequest):
    """抽屉弹窗用：只回快捷标签编辑器本身，含图标数据脚本。"""
    profile_quick_form = UserProfileQuickSettingsForm(instance=request.user_profile)
    return render(
        request,
        "settings/quick_tags_form.html",
        {
            "profile_quick_form": profile_quick_form,
            **_build_quick_tag_icon_context(profile_quick_form),
        },
    )


@login_required
def update(request: HttpRequest):
    if request.method == "POST":
        if "refresh_favicons" in request.POST:
            tasks.schedule_refresh_favicons(request.user)
            messages.success(
                request,
                _("Scheduled favicon update. This may take a while..."),
                "settings_success_message",
            )
        if "create_missing_html_snapshots" in request.POST:
            count = tasks.create_missing_html_snapshots(request.user)
            if count > 0:
                messages.success(
                    request,
                    ngettext(
                        "Queued %(count)s missing snapshot. This may take a while...",
                        "Queued %(count)s missing snapshots. This may take a while...",
                        count,
                    )
                    % {"count": count},
                    "settings_success_message",
                )
            else:
                messages.success(
                    request,
                    _("No missing snapshots found."),
                    "settings_success_message",
                )

    return HttpResponseRedirect(reverse("linkding:settings.general"))


def _schedule_profile_side_effects(
    request: HttpRequest,
    profile_before: dict,
    profile_after,
):
    if profile_after.enable_favicons and not profile_before["enable_favicons"]:
        tasks.schedule_bookmarks_without_favicons(request.user)

    if (
        profile_after.enable_preview_images
        and not profile_before["enable_preview_images"]
    ):
        tasks.schedule_bookmarks_without_previews(request.user)


def _json_form_error_response(form):
    return JsonResponse(
        {
            "status": "error",
            "errors": form.errors.get_json_data(escape_html=True),
        },
        status=HTTPStatus.UNPROCESSABLE_ENTITY,
    )


def _prefers_json_response(request: HttpRequest) -> bool:
    accept_header = request.headers.get("Accept", "")
    return request.headers.get("X-Requested-With") == "XMLHttpRequest" or (
        "application/json" in accept_header and "text/html" not in accept_header
    )


def _form_context_key(form_id: str) -> str | None:
    return {
        "profile_quick": "profile_quick_form",
        "profile_home": "home_target_form",
        "profile_custom_css": "custom_css_form",
        "profile_highlight_copy_format": "highlight_copy_format_form",
        "profile_hl_item_format": "highlight_copy_format_form",
        "profile_hl_separator": "highlight_copy_format_form",
        "profile_auto_tagging_rules": "auto_tagging_rules_form",
        "profile_custom_domain_root": "custom_domain_root_form",
        "profile_shortcuts": "shortcuts_form",
        "global_quick": "global_settings_form",
    }.get(form_id)


def _build_form_error_response(
    request: HttpRequest, form_id: str, form
) -> JsonResponse | HttpResponse:
    if _prefers_json_response(request):
        return _json_form_error_response(form)

    context_key = _form_context_key(form_id)
    context_overrides = {
        "error_message": _("Settings update failed, check the form below for errors"),
        "error_details": [
            message for field_errors in form.errors.values() for message in field_errors
        ],
    }
    if context_key:
        context_overrides[context_key] = form
    return general(request, 422, context_overrides)


def _build_form_success_response(
    request: HttpRequest, form_id: str
) -> JsonResponse | HttpResponseRedirect:
    if _prefers_json_response(request):
        return JsonResponse({"status": "ok"})

    success_message = (
        _("Global settings updated")
        if form_id == "global_quick"
        else _("Profile updated")
    )
    messages.success(request, success_message, "settings_success_message")
    return HttpResponseRedirect(reverse("linkding:settings.general"))


def _parse_form_fields(raw_value: str | None) -> set[str]:
    if not raw_value:
        return set()
    return {
        field_name.strip() for field_name in raw_value.split(",") if field_name.strip()
    }


def _build_profile_quick_form_data(profile, request_post) -> dict:
    form = UserProfileQuickSettingsForm(instance=profile)
    submitted_fields = _parse_form_fields(request_post.get("form_fields"))
    if not submitted_fields:
        return request_post

    form_data = {}
    for field_name, field in form.fields.items():
        if field_name in submitted_fields:
            if isinstance(field, django_forms.BooleanField):
                if field_name in request_post:
                    form_data[field_name] = request_post.get(field_name)
                else:
                    # BooleanField 不在 POST 中表示未勾选，显式设置为 False
                    form_data[field_name] = False
            else:
                if field_name in request_post:
                    form_data[field_name] = request_post.get(field_name)
                else:
                    value = form[field_name].value()
                    if value not in (None, ""):
                        form_data[field_name] = value
            continue

        value = form[field_name].value()
        if isinstance(field, django_forms.BooleanField):
            if value:
                form_data[field_name] = "on"
        elif value not in (None, ""):
            form_data[field_name] = value

    return form_data


def skin_css(request: HttpRequest, skin_id: str):
    """输出皮肤文件。内置皮肤在 static 下，用户皮肤在 data/skins 下，
    统一从这里取，模板不必区分来源。"""
    from bookmarks.skins import default_skin_css, skin_path

    if skin_id == "default":
        css = default_skin_css()
        if css is None:
            raise Http404()
        return HttpResponse(css, content_type="text/css")

    path = skin_path(skin_id)
    if not path:
        raise Http404()
    response = HttpResponse(path.read_bytes(), content_type="text/css")
    response["Cache-Control"] = "public, max-age=300"
    return response


@login_required
def skin_delete(request: HttpRequest):
    """删除用户导入的皮肤；内置皮肤不可删。"""
    from bookmarks.skins import skin_path, user_skin_dir

    target_url = reverse("linkding:settings.general")

    if request.method != "POST":
        return HttpResponseRedirect(target_url)

    skin_id = (request.POST.get("skin_id") or "").strip()
    path = skin_path(skin_id)
    if not path or path.parent != user_skin_dir():
        messages.error(request, _("Only imported skins can be deleted."))
        return HttpResponseRedirect(target_url)

    path.unlink()

    profile = request.user.profile
    if profile.skin == skin_id:
        profile.skin = ""
        profile.save(update_fields=["skin"])

    messages.success(request, _("Skin deleted."))
    return HttpResponseRedirect(target_url)


@login_required
def skin_import(request: HttpRequest):
    """导入用户皮肤：校验 @skin 元数据后写入 data/skins/。"""
    from bookmarks.skins import (
        MAX_SKIN_BYTES,
        SKIN_ID_RE,
        builtin_skin_dir,
        parse_meta,
        user_skin_dir,
    )

    target_url = reverse("linkding:settings.general")

    def fail(message):
        messages.error(request, message)
        return HttpResponseRedirect(target_url)

    if request.method != "POST":
        return fail(_("Skin import expects a file upload."))

    upload = request.FILES.get("skin_file")
    if not upload:
        return fail(_("Choose a CSS file to import."))
    if upload.size > MAX_SKIN_BYTES:
        return fail(_("Skin files must be smaller than 256 KB."))

    try:
        css = upload.read().decode("utf-8")
    except UnicodeDecodeError:
        return fail(_("Skin files must be UTF-8 encoded."))

    meta = parse_meta(css)
    skin_id = str(meta.get("id") or "").strip()
    if not SKIN_ID_RE.match(skin_id):
        return fail(_("The file needs an @skin block with a lowercase id."))
    if skin_id == "default":
        return fail(_("This id is reserved for the built-in skin."))
    # 内置皮肤优先，导入文件不得占用它们的 id
    if any(path.stem == skin_id for path in builtin_skin_dir().glob("*.css")):
        return fail(_("A built-in skin already uses this id."))

    target = user_skin_dir()
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{skin_id}.css").write_text(css, encoding="utf-8")

    messages.success(request, _("Skin imported."))
    return HttpResponseRedirect(target_url)


def _save_highlights_group_by(request: HttpRequest, profile) -> JsonResponse:
    """把「高亮分组」写进高亮筛选偏好里的 group_by。"""
    from bookmarks.views.highlights import GROUP_CHOICES

    field = "highlights_group_by"
    value = request.POST.get(field, "")
    if value not in dict(GROUP_CHOICES):
        return JsonResponse(
            {
                "status": "error",
                "errors": {field: [{"message": _("Please review the highlighted fields.")}]},
            },
            status=HTTPStatus.UNPROCESSABLE_ENTITY,
        )

    preferences = dict(profile.highlights_search_preferences or {})
    preferences["group_by"] = value
    profile.highlights_search_preferences = preferences
    profile.save(update_fields=["highlights_search_preferences"])
    return JsonResponse({"status": "ok"})


@login_required
def save(request: HttpRequest):
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Method not allowed"},
            status=HTTPStatus.METHOD_NOT_ALLOWED,
        )

    form_id = request.POST.get("form_id")
    profile = request.user.profile

    # 高亮分组不是独立字段：抽屉里的「高亮分组」写的是筛选偏好里的 group_by，
    # 与筛选面板的「保存为默认」共享同一份存储。
    if form_id == "profile_highlights_group_by":
        return _save_highlights_group_by(request, profile)

    profile_before = {
        "enable_favicons": profile.enable_favicons,
        "enable_preview_images": profile.enable_preview_images,
        "custom_domain_root": profile.custom_domain_root,
    }

    if form_id == "profile_quick":
        # 记录修改前的图标名称，用于后续清理
        old_icon_names = {
            qt.get("icon_name") for qt in profile.get_bookmark_quick_tags()
            if qt.get("icon_name")
        }
        form_data = _build_profile_quick_form_data(profile, request.POST)
        form = UserProfileQuickSettingsForm(
            form_data,
            instance=profile,
        )
    elif form_id == "profile_custom_css":
        form = UserProfileCustomCssForm(request.POST, instance=profile)
    elif form_id == "profile_home":
        form = UserProfileHomeTargetForm(
            request.POST, instance=profile, user=request.user
        )
    elif form_id == "profile_health":
        form = UserProfileHealthForm(request.POST, instance=profile)
    elif form_id == "profile_auto_tagging_rules":
        form = UserProfileAutoTaggingRulesForm(request.POST, instance=profile)
    elif form_id == "profile_custom_domain_root":
        form = UserProfileCustomDomainRootForm(request.POST, instance=profile)
    elif form_id == "profile_shortcuts":
        form = UserProfileShortcutsForm(request.POST, instance=profile)
    elif form_id in ("profile_highlight_copy_format", "profile_hl_item_format", "profile_hl_separator"):
        submitted_fields = _parse_form_fields(request.POST.get("form_fields"))
        existing_fmt = profile.highlight_copy_format or {}
        # 只提交一个字段时，其余字段要带上现值；从未设置过就填默认值，
        # 否则单独改分隔符会把格式一并清成空串
        form_data = {
            "highlight_copy_default_action": profile.highlight_copy_default_action,
            "item_format": existing_fmt.get(
                "item_format", UserProfileHighlightCopyFormatForm.DEFAULT_ITEM_FORMAT
            ),
            "separator": existing_fmt.get(
                "separator", UserProfileHighlightCopyFormatForm.DEFAULT_SEPARATOR
            ),
        }
        for field_name in submitted_fields:
            if field_name in request.POST:
                form_data[field_name] = request.POST.get(field_name)
        form = UserProfileHighlightCopyFormatForm(form_data, instance=profile)
    elif form_id == "global_quick":
        if not request.user.is_superuser:
            raise PermissionDenied()
        form = GlobalSettingsForm(request.POST, instance=GlobalSettings.get())
    else:
        return JsonResponse(
            {"status": "error", "message": "Unknown form"},
            status=HTTPStatus.BAD_REQUEST,
        )

    if not form.is_valid():
        return _build_form_error_response(request, form_id, form)

    saved_instance = form.save()
    if form_id == "profile_quick":
        # 「随机」这一项的启用状态沿用旧的 enable_random_button，
        # 只有确实提交了工具排序时才回写，避免别的单字段保存把它带偏
        if "toolbar_action_order" in _parse_form_fields(request.POST.get("form_fields")):
            order = form.cleaned_data.get("toolbar_action_order") or []
            random_enabled = next(
                (item["enabled"] for item in order if item.get("key") == "random"),
                saved_instance.enable_random_button,
            )
            if saved_instance.enable_random_button != random_enabled:
                saved_instance.enable_random_button = random_enabled
                saved_instance.save(update_fields=["enable_random_button"])
        _schedule_profile_side_effects(request, profile_before, saved_instance)
        # 清理不再使用的图标缓存文件
        new_icon_names = {
            qt.get("icon_name") for qt in saved_instance.get_bookmark_quick_tags()
            if qt.get("icon_name")
        }
        from bookmarks.services.icon_loader import cleanup_unused_icons
        cleanup_unused_icons(new_icon_names, old_icon_names)
    elif form_id == "profile_custom_domain_root":
        old_domain_root = profile_before.get("custom_domain_root") or ""
        new_domain_root = saved_instance.custom_domain_root or ""
        if old_domain_root != new_domain_root:
            tasks.rename_favicon_for_domain_config(
                request.user, old_domain_root, new_domain_root
            )

    return _build_form_success_response(request, form_id)


# 结果按 get_ttl_hash 的粒度缓存一小时，见 services.releases
def get_version_info(ttl_hash=None):
    release = releases.get_latest_release(ttl_hash)
    latest_version = releases.normalize_version(release["version"]) if release else ""
    if not latest_version:
        return app_version
    if latest_version == app_version:
        return f"{app_version} (latest)"
    if not releases.is_newer_version(latest_version, app_version):
        # 当前版本领先线上最新 release（例如只推了镜像、没发 release），
        # 不要把更旧的版本号挂在后面
        return app_version
    return f"{app_version} (latest: {latest_version})"


@login_required
def release_info(request: HttpRequest):
    """导航菜单的版本提示：GitHub 由服务端每小时查一次，浏览器只问本站。"""
    release = releases.get_latest_release(get_ttl_hash())
    return JsonResponse(release or {"version": ""})


def get_ttl_hash(seconds=3600):
    """Return the same value within `seconds` time period"""
    return round(time.time() / seconds)


@login_required
def integrations(request):
    application_url = request.build_absolute_uri(reverse("linkding:bookmarks.new"))
    # 仅生产环境（uWSGI）存在 buffer-size 限制；开发环境 runserver 不受限，
    # 传 None 表示不截断元数据。
    bookmarklet_max_url_length = getattr(
        django_settings, "LD_BUFFER_SIZE", None
    )
    api_tokens = ApiToken.objects.filter(user=request.user).order_by("-created")
    api_token_key = request.session.pop("api_token_key", None)
    api_token_name = request.session.pop("api_token_name", None)
    api_success_message = _find_message_with_tag(
        messages.get_messages(request), "api_success_message"
    )
    feed_token = FeedToken.objects.get_or_create(user=request.user)[0]
    all_feed_url = reverse("linkding:feeds.all", args=[feed_token.key])
    unread_feed_url = reverse("linkding:feeds.unread", args=[feed_token.key])
    shared_feed_url = reverse("linkding:feeds.shared", args=[feed_token.key])
    public_shared_feed_url = reverse("linkding:feeds.public_shared")
    return render(
        request,
        "settings/integrations.html",
        {
            "application_url": application_url,
            "bookmarklet_max_url_length": bookmarklet_max_url_length,
            "api_tokens": api_tokens,
            "api_token_key": api_token_key,
            "api_token_name": api_token_name,
            "api_success_message": api_success_message,
            "all_feed_url": all_feed_url,
            "unread_feed_url": unread_feed_url,
            "shared_feed_url": shared_feed_url,
            "public_shared_feed_url": public_shared_feed_url,
        },
    )


@login_required
def create_api_token(request: HttpRequest):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        if not name:
            name = "API Token"

        token = ApiToken(user=request.user, name=name)
        token.save()

        messages.success(
            request,
            _('API token "%(token_name)s" created successfully')
            % {"token_name": token.name},
            "api_success_message",
        )

        if turbo.accept(request) and turbo.is_frame(request, "api-modal"):
            integration_context = {
                "api_tokens": ApiToken.objects.filter(user=request.user).order_by(
                    "-created"
                ),
                "api_token_key": token.key,
                "api_token_name": token.name,
                "api_success_message": _find_message_with_tag(
                    messages.get_messages(request), "api_success_message"
                ),
            }
            api_section_stream = turbo.replace(
                request,
                "api-section",
                "settings/integrations_api_section.html",
                integration_context,
                method="morph",
            )
            api_modal_stream = turbo.replace(
                request,
                "api-modal",
                "settings/empty_modal_frame.html",
                {},
                method="morph",
            )
            # key 只在这次响应里回填，不再进 session；否则下次整页加载
            # 会从 session 里再取出来显示一遍，令牌就不是「只显示一次」了
            return HttpResponse(
                api_section_stream.content.decode() + api_modal_stream.content.decode(),
                content_type="text/vnd.turbo-stream.html",
            )

        request.session["api_token_key"] = token.key
        request.session["api_token_name"] = token.name

        return HttpResponseRedirect(reverse("linkding:settings.integrations"))

    if turbo.is_frame(request, "api-modal") and request.GET.get("close") == "1":
        return render(request, "settings/empty_modal_frame.html")

    return render(request, "settings/create_api_token_modal.html")


@login_required
def delete_api_token(request: HttpRequest):
    if request.method == "POST":
        token_id = request.POST.get("token_id")
        token = access.api_token_write(request, token_id)
        token_name = token.name
        token.delete()
        messages.success(
            request,
            _('API token "%(token_name)s" has been deleted.')
            % {"token_name": token_name},
            "api_success_message",
        )

    return HttpResponseRedirect(reverse("linkding:settings.integrations"))


@login_required
def bookmark_import(request: HttpRequest):
    import_file = request.FILES.get("import_file")
    import_options = importer.ImportOptions(
        map_private_flag=request.POST.get("map_private_flag") == "on"
    )

    if import_file is None:
        messages.error(
            request, _("Please select a file to import."), "settings_error_message"
        )
        return HttpResponseRedirect(reverse("linkding:settings.general"))

    try:
        content = import_file.read().decode()
        result = importer.import_netscape_html(content, request.user, import_options)
        success_msg = ngettext(
            "%(count)s bookmark was imported successfully.",
            "%(count)s bookmarks were imported successfully.",
            result.success,
        ) % {"count": result.success}
        messages.success(request, success_msg, "settings_success_message")
        if result.failed > 0:
            err_msg = ngettext(
                "%(count)s bookmark could not be imported. Please check the logs for more details.",
                "%(count)s bookmarks could not be imported. Please check the logs for more details.",
                result.failed,
            ) % {"count": result.failed}
            messages.error(request, err_msg, "settings_error_message")
    except Exception:
        logging.exception("Unexpected error during bookmark import")
        messages.error(
            request,
            _("An error occurred during bookmark import."),
            "settings_error_message",
        )

    return HttpResponseRedirect(reverse("linkding:settings.general"))


@login_required
def bookmark_export(request: HttpRequest):
    # noinspection PyBroadException
    try:
        bookmarks = Bookmark.objects.filter(owner=request.user)
        # Prefetch tags to prevent n+1 queries
        prefetch_related_objects(bookmarks, "tags")
        file_content = exporter.export_netscape_html(list(bookmarks))

        # Generate filename with current date and time
        current_time = timezone.now()
        filename = current_time.strftime("bookmarks_%Y-%m-%d_%H-%M-%S.html")

        response = HttpResponse(content_type="text/plain; charset=UTF-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response.write(file_content)

        return response
    except Exception:
        return general(
            request,
            context_overrides={
                "export_error": _("An error occurred during bookmark export.")
            },
        )


def _find_message_with_tag(messages, tag):
    for message in messages:
        if message.extra_tags == tag:
            return message
    return None


def _normalize_language_code(language_code: str) -> str:
    return language_code.replace("_", "-").lower()


def _get_primary_language_choices():
    return [
        (UserProfile.LANGUAGE_ZH_HANS, "简体中文"),
        (UserProfile.LANGUAGE_EN, "English"),
    ]


def _get_other_language_choices():
    primary_language_codes = {
        _normalize_language_code(code)
        for code, _label in _get_primary_language_choices()
    }
    discovered_languages = []
    seen_codes = set()

    for po_file in Path(django_settings.BASE_DIR).glob(
        "locale/*/LC_MESSAGES/django.po"
    ):
        language_code = _normalize_language_code(po_file.parent.parent.name)
        if language_code in primary_language_codes or language_code in seen_codes:
            continue

        seen_codes.add(language_code)
        discovered_languages.append(
            (
                language_code,
                _get_language_display_name(language_code, po_file.parent.parent.name),
            )
        )

    return sorted(discovered_languages, key=lambda item: item[1].casefold())


def _get_language_display_name(language_code: str, fallback: str) -> str:
    language_info = LANG_INFO.get(language_code) or LANG_INFO.get(
        language_code.split("-")[0]
    )
    if not language_info:
        return fallback

    return language_info.get("name_local") or language_info.get("name") or fallback


def build_language_segment_context(profile) -> dict:
    """语言分段控件的上下文：设置页与列表页的「布局」抽屉共用一套逻辑。"""
    primary_language_choices = _get_primary_language_choices()
    other_language_choices = _get_other_language_choices()
    current_language = _normalize_language_code(
        profile.language or django_settings.LANGUAGE_CODE
    )
    primary_codes = {code for code, _label in primary_language_choices}
    other_codes = {code for code, _label in other_language_choices}

    return {
        "primary_language_choices": primary_language_choices,
        "other_language_choices": other_language_choices,
        "language_segment_value": (
            current_language
            if current_language in primary_codes
            else LANGUAGE_OTHER_SENTINEL
        ),
        "language_other_sentinel": LANGUAGE_OTHER_SENTINEL,
        "language_other_current_code": (
            current_language if current_language in other_codes else ""
        ),
    }


def _get_supported_interface_languages():
    return {
        _normalize_language_code(code): code
        for code, _label in (
            _get_primary_language_choices() + _get_other_language_choices()
        )
    }
