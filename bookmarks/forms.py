import json
import re

from django import forms
from django.forms.utils import ErrorList
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from bookmarks import table_columns
from bookmarks.models import (
    Bookmark,
    BookmarkBundle,
    BookmarkSearch,
    BookmarkSearchForm,
    Tag,
    UserProfile,
    build_tag_string,
    parse_tag_string,
    sanitize_tag_name,
)
from bookmarks.services import auto_tagging, bundles
from bookmarks.services.bookmarks import create_bookmark, update_bookmark
from bookmarks.type_defs import HttpRequest
from bookmarks.utils import extract_url, normalize_bundle_name
from bookmarks.validators import BookmarkURLValidator


class CustomErrorList(ErrorList):
    template_name = "shared/error_list.html"


def _merge_tag_string(tag_string: str, tag_names: list[str]) -> str:
    """按输入框的空格分隔语法拼接，与已有标签同名（忽略大小写）的不重复追加。"""
    names = (tag_string or "").split()
    seen = {name.lower() for name in names}
    for tag_name in tag_names:
        if tag_name.lower() not in seen:
            names.append(tag_name)
            seen.add(tag_name.lower())
    return " ".join(names)


class BookmarkForm(forms.ModelForm):
    # Use URLField for URL
    url = forms.CharField(validators=[BookmarkURLValidator()])
    tag_string = forms.CharField(required=False)
    # Do not require title and description as they may be empty
    title = forms.CharField(required=False)
    description = forms.CharField(required=False, widget=forms.Textarea())
    author = forms.CharField(required=False)
    unread = forms.BooleanField(required=False)
    shared = forms.BooleanField(required=False)
    # Hidden field that determines whether to close window/tab after saving the bookmark
    auto_close = forms.CharField(required=False, widget=forms.HiddenInput())
    # 表单里被取消勾选的规则标签，服务端据此跳过——API 传不了它，所以始终按规则补
    excluded_auto_tags = forms.CharField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = Bookmark
        fields = [
            "url",
            "tag_string",
            "title",
            "description",
            "author",
            "notes",
            "preview_image_remote_url",
            "unread",
            "shared",
            "auto_close",
        ]

    def __init__(self, request: HttpRequest, instance: Bookmark = None):
        self.request = request
        # 中间件在真实请求上挂 user_profile；脱离请求上下文构造表单（测试、
        # 脚本、后台任务）时没有这个属性，这里退化成「用户级偏好为空」的默认值。
        user_profile = getattr(request, "user_profile", None)
        # 同理：脱离请求上下文时没有 user，跳过「是否已收藏」的预查
        user = getattr(request, "user", None)

        # 命中自动标签规则的标签随首屏一起填进标签框：等 check 接口抓完网页元数据
        # 再补，用户可能已经离开标签框，甚至已经提交
        url = request.GET.get("url")
        if request.method == "POST":
            url = request.POST.get("url")
        if not url and instance is not None:
            url = instance.url
        self.auto_tags = auto_tagging.get_tags_for_url(
            user_profile.auto_tagging_rules if user_profile else [], url
        )
        # 已经收藏过的 URL 只展示规则标签、不预填：保存时会走更新分支，标签应当以
        # 书签原有标签为准，凭空多出来的规则标签会盖掉用户当初的选择
        self.auto_tags_applied = []
        if instance is None:
            already_bookmarked = bool(
                url
                and user is not None
                and getattr(user, "is_authenticated", False)
                and Bookmark.query_existing(user, url).exists()
            )
            if not already_bookmarked:
                self.auto_tags_applied = self.auto_tags

        initial = None
        if instance is None and request.method == "GET":
            initial = {
                "url": request.GET.get("url"),
                "title": request.GET.get("title"),
                "description": request.GET.get("description"),
                "author": request.GET.get("author"),
                "notes": request.GET.get("notes"),
                "tag_string": _merge_tag_string(
                    request.GET.get("tags"), self.auto_tags_applied
                ),
                "auto_close": "auto_close" in request.GET,
                "unread": bool(user_profile and user_profile.default_mark_unread),
                "shared": bool(user_profile and user_profile.default_mark_shared),
            }
        if instance is not None and request.method == "GET":
            initial = {"tag_string": build_tag_string(instance.tag_names, " ")}
        data = request.POST if request.method == "POST" else None
        super().__init__(
            data, instance=instance, initial=initial, error_class=CustomErrorList
        )

        # 首屏就把按钮的选中态渲染对，免得先按下去再被脚本改回来
        tag_string = self["tag_string"].value() or ""
        present = {name.lower() for name in tag_string.split()}
        self.auto_tag_chips = [(tag, tag.lower() in present) for tag in self.auto_tags]

    @property
    def is_auto_close(self):
        return self.data.get("auto_close", False) == "True" or self.initial.get(
            "auto_close", False
        )

    @property
    def has_notes(self):
        return self.initial.get("notes", None) or (
            self.instance and self.instance.notes
        )

    def save(self, commit=False):
        tag_string = convert_tag_string(self.data["tag_string"])
        excluded_auto_tags = self.data.get("excluded_auto_tags", "").split()
        bookmark = super().save(commit=False)
        if self.instance.pk:
            return update_bookmark(
                bookmark,
                tag_string,
                self.request.user,
                excluded_auto_tags=excluded_auto_tags,
            )
        else:
            return create_bookmark(
                bookmark,
                tag_string,
                self.request.user,
                schedule_metadata_enrichment=True,
                excluded_auto_tags=excluded_auto_tags,
            )

    def clean_url(self):
        # When creating a bookmark, the service logic prevents duplicate URLs by
        # updating the existing bookmark instead, which is also communicated in
        # the form's UI. When editing a bookmark, there is no assumption that
        # it would update a different bookmark if the URL is a duplicate, so
        # raise a validation error in that case.
        url = extract_url(self.cleaned_data["url"])
        self.cleaned_data["url"] = url
        if self.instance.pk:
            is_duplicate = (
                Bookmark.query_existing(self.instance.owner, url)
                .exclude(pk=self.instance.pk)
                .exists()
            )
            if is_duplicate:
                raise forms.ValidationError(
                    _("A bookmark with this URL already exists.")
                )

        return url


def convert_tag_string(tag_string: str):
    # Tag strings coming from inputs are space-separated, however services.bookmarks functions expect comma-separated
    # strings
    return tag_string.replace(" ", ",")


BUNDLE_TRISTATE_CHOICES = [
    (BookmarkSearch.FILTER_TAGGED_OFF, _("Any")),
    (BookmarkSearch.FILTER_TAGGED_TAGGED, _("Has")),
    (BookmarkSearch.FILTER_TAGGED_UNTAGGED, _("None")),
]
BUNDLE_HIGHLIGHT_CHOICES = [
    (BookmarkSearch.FILTER_HIGHLIGHT_OFF, _("Any")),
    (BookmarkSearch.FILTER_HIGHLIGHT_YES, _("Has")),
    (BookmarkSearch.FILTER_HIGHLIGHT_NO, _("None")),
]
BUNDLE_ANNOTATION_CHOICES = [
    (BookmarkSearch.FILTER_ANNOTATION_OFF, _("Any")),
    (BookmarkSearch.FILTER_ANNOTATION_YES, _("Has")),
    (BookmarkSearch.FILTER_ANNOTATION_NO, _("None")),
]
BUNDLE_ASSET_CHOICES = [
    (BookmarkSearch.FILTER_ASSET_OFF, _("Any")),
    (BookmarkSearch.FILTER_ASSET_YES, _("Has")),
    (BookmarkSearch.FILTER_ASSET_NO, _("None")),
]


class BookmarkBundleForm(forms.ModelForm):
    view_mode = forms.ChoiceField(
        choices=[
            ("", _("Follow global")),
            (UserProfile.BOOKMARK_VIEW_MODE_LIST, _("Default")),
            (UserProfile.BOOKMARK_VIEW_MODE_COMPACT, _("Compact")),
            (UserProfile.BOOKMARK_VIEW_MODE_TABLE, _("Table")),
        ],
        label=_("List view"),
        required=False,
    )
    # 表格视图列配置（顺序/显隐/列宽）：隐藏字段，由预览里的列工具条就地修改
    table_columns = forms.JSONField(
        required=False,
        initial=list,
        widget=forms.HiddenInput(attrs={"id": "bundle-table-columns-input"}),
    )
    sort = forms.ChoiceField(
        choices=BookmarkSearchForm.SORT_CHOICES, label=_("Sort"), required=False
    )
    shared = forms.ChoiceField(
        choices=BookmarkSearchForm.FILTER_SHARED_CHOICES,
        widget=forms.RadioSelect,
        label=_("Shared"),
        help_text=_("Only show shared bookmarks, or only unshared ones."),
        required=False,
    )
    unread = forms.ChoiceField(
        choices=BookmarkSearchForm.FILTER_UNREAD_CHOICES,
        widget=forms.RadioSelect,
        label=_("Unread"),
        help_text=_("Only show unread bookmarks, or only read ones."),
        required=False,
    )
    tagged = forms.ChoiceField(
        choices=BUNDLE_TRISTATE_CHOICES,
        widget=forms.RadioSelect,
        label=_("Has tags"),
        help_text=_("Only show bookmarks that have tags, or only ones without tags."),
        required=False,
    )
    date_filter_by = forms.ChoiceField(
        choices=BookmarkSearchForm.FILTER_DATE_BY_CHOICES,
        widget=forms.Select,
        label=_("Date filter"),
        help_text=_("Filter by when the bookmark was added, modified, or deleted."),
        required=False,
    )
    date_filter_type = forms.ChoiceField(
        choices=BookmarkSearchForm.FILTER_DATE_TYPE_CHOICES,
        widget=forms.RadioSelect,
        label=_("Filter type"),
        help_text=_(
            "Choose between a fixed date range and a moving window such as “last 7 days”."
        ),
        required=False,
    )
    date_filter_start = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("Start date"),
    )
    date_filter_end = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("End date"),
    )
    date_filter_relative_string = forms.CharField(
        required=False, label=_("Relative date string")
    )
    html_snapshot = forms.ChoiceField(
        choices=BUNDLE_ASSET_CHOICES,
        widget=forms.RadioSelect,
        label=_("Snapshot"),
        help_text=_(
            "Only show bookmarks that have an HTML snapshot, or only ones without."
        ),
        required=False,
    )
    preview_image = forms.ChoiceField(
        choices=BUNDLE_ASSET_CHOICES,
        widget=forms.RadioSelect,
        label=_("Preview image"),
        help_text=_(
            "Only show bookmarks that have a preview image, or only ones without."
        ),
        required=False,
    )
    favicon = forms.ChoiceField(
        choices=BUNDLE_ASSET_CHOICES,
        widget=forms.RadioSelect,
        label=_("Favicon"),
        help_text=_("Only show bookmarks that have a favicon, or only ones without."),
        required=False,
    )
    highlight = forms.ChoiceField(
        choices=BUNDLE_HIGHLIGHT_CHOICES,
        widget=forms.RadioSelect,
        label=_("Has highlights"),
        help_text=_("Only show bookmarks with highlights, or only ones without."),
        required=False,
    )
    annotation = forms.ChoiceField(
        choices=BUNDLE_ANNOTATION_CHOICES,
        widget=forms.RadioSelect,
        label=_("Has annotations"),
        help_text=_("Only show bookmarks with annotations, or only ones without."),
        required=False,
    )

    parent_path = forms.CharField(
        required=False,
        label=_("Parent bundle"),
        widget=forms.TextInput(
            attrs={
                "class": "form-input",
                "autocomplete": "off",
                "placeholder": _("e.g. Life/Music (empty for top level)"),
            }
        ),
    )
    icon = forms.CharField(
        required=False,
        max_length=8,
        label=_("Icon"),
        widget=forms.HiddenInput,
    )
    icon_name = forms.CharField(
        required=False,
        max_length=128,
        widget=forms.HiddenInput,
    )

    demote_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    confirm_demote = forms.BooleanField(required=False)

    class Meta:
        model = BookmarkBundle
        fields = [
            "name",
            "icon",
            "icon_name",
            "search",
            "any_tags",
            "all_tags",
            "excluded_tags",
            "show_count",
            "filters_enabled",
            "view_mode",
            "table_columns",
            "sort",
            "shared",
            "unread",
            "tagged",
            "date_filter_by",
            "date_filter_type",
            "date_filter_start",
            "date_filter_end",
            "date_filter_relative_string",
            "html_snapshot",
            "preview_image",
            "favicon",
            "highlight",
            "annotation",
        ]

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

        # 新建时筛选条件开关默认关闭；模型层默认 True 只是方便脚本直接写条件
        if not self.is_bound and not self.instance.pk:
            self.initial["filters_enabled"] = False

        # 层级字段：新建时为空（根级），编辑时回填当前父级路径
        if self.instance.pk and self.instance.parent_id:
            segments = [self.instance.parent.name]
            parent = self.instance.parent.parent
            while parent is not None:
                segments.insert(0, parent.name)
                parent = parent.parent
            self.fields["parent_path"].initial = bundles.PATH_SEPARATOR.join(segments)
        if self.user is not None:
            self.available_paths = bundles.bundle_paths(self.user)
        else:
            self.available_paths = []

        # 给前端做保存前预检：全部已有路径 + 是否带筛选条件
        self.existing_paths_json = json.dumps(
            [
                {"path": item["path"], "has_filter": item["has_filter"]}
                for item in self.available_paths
            ],
            ensure_ascii=False,
        )

        self.own_path = self._own_path() if self.instance.pk else ""

        # 编辑时把"自己 + 自己的子树"从父级候选里去掉：这些路径必然成环
        if self.instance.pk:
            own_path = self.own_path
            self.available_paths = [
                item
                for item in self.available_paths
                if not (
                    item["path"] == own_path
                    or item["path"].startswith(own_path + bundles.PATH_SEPARATOR)
                )
            ]

        # 优先使用非空search_params
        params = getattr(self.instance, "search_params", None)
        if params:
            for field_name, value in params.items():
                if field_name in self.fields:
                    self.fields[field_name].initial = value
            return

        # 否则，使用默认值
        defaults = BookmarkSearch.defaults
        for field_name in [
            "sort",
            "shared",
            "unread",
            "tagged",
            "date_filter_by",
            "date_filter_type",
            "html_snapshot",
            "preview_image",
            "favicon",
            "highlight",
            "annotation",
        ]:
            if field_name in self.fields:
                self.fields[field_name].initial = defaults.get(field_name)

    def _own_path(self):
        """当前实例的完整路径，用于排除"自己"这一支的父级候选。"""
        segments = [self.instance.name]
        parent = self.instance.parent
        guard = 0
        while parent is not None and guard < 64:
            segments.insert(0, parent.name)
            parent = parent.parent
            guard += 1
        return bundles.PATH_SEPARATOR.join(segments)

    def clean_icon(self):
        icon = (self.cleaned_data.get("icon") or "").strip()
        # 允许组合 emoji（多码点），但不能写成一段文字
        if len(icon) > 4:
            raise forms.ValidationError(_("Please enter a single character."))
        return icon

    def clean_icon_name(self):
        icon_name = (self.cleaned_data.get("icon_name") or "").strip()
        if icon_name and not re.fullmatch(r"[a-z0-9-]+:[a-z0-9-]+", icon_name):
            raise forms.ValidationError(_("Invalid icon."))
        return icon_name

    def clean_table_columns(self):
        # 字段缺席（脚本/API 之外的旧调用）时保留原配置；空值表示跟随全局
        if "table_columns" not in self.data:
            return self.instance.table_columns or []
        return table_columns.normalize(self.cleaned_data.get("table_columns"))

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError(_("Please enter a name."))
        if bundles.PATH_SEPARATOR in name:
            raise forms.ValidationError(
                _(
                    'The name cannot contain "%(separator)s", '
                    "which is used as the level separator."
                )
                % {"separator": bundles.PATH_SEPARATOR}
            )
        return name

    def clean_parent_path(self):
        path = (self.cleaned_data.get("parent_path") or "").strip()
        if not path or self.user is None:
            return path

        prefix, missing = bundles.resolve_path_prefix(self.user, path)
        if any(
            not segment.strip() or bundles.PATH_SEPARATOR in segment
            for segment in missing
        ):
            raise forms.ValidationError(_("Invalid level name in the path."))

        if prefix is not None:
            # 不变量：带筛选条件的节点不能作为父级，必须先显式转为分组
            if prefix.has_filter():
                raise forms.ValidationError(
                    _(
                        '"%(name)s" has filter conditions and cannot hold child '
                        "bundles. Convert it into a group first."
                    )
                    % {"name": prefix.name}
                )
            # 防环：不能移进自己的子树
            if self.instance.pk:
                current = prefix
                while current is not None:
                    if current.pk == self.instance.pk:
                        raise forms.ValidationError(
                            _("A bundle cannot be moved into its own subtree.")
                        )
                    current = current.parent
        return path

    def clean(self):
        cleaned_data = super().clean()
        # 开关打开但没有子节点才允许；有子节点时筛选条件无处安放
        if (
            cleaned_data.get("filters_enabled")
            and self.instance.pk
            and self.instance.children.exists()
        ):
            self.add_error(
                "filters_enabled",
                _(
                    "This bundle has child bundles, so filter conditions "
                    "cannot be turned on. Move its children out first."
                ),
            )
        # 两种图标互斥：换了 iconify 图标就清掉字符图标，反之亦然，
        # 避免同一个过滤器留下两份互相矛盾的图标数据。
        if cleaned_data.get("icon_name"):
            cleaned_data["icon"] = ""
        elif cleaned_data.get("icon"):
            cleaned_data["icon_name"] = ""
        name = cleaned_data.get("name")
        path = cleaned_data.get("parent_path") or ""
        if not name or self.user is None:
            return cleaned_data

        prefix, missing = bundles.resolve_path_prefix(self.user, path)
        # 路径尾部要新建层级时，父级还不存在，不可能有同级重名
        if missing:
            return cleaned_data

        parent_id = prefix.pk if prefix else None
        siblings = BookmarkBundle.objects.filter(
            owner=self.user,
            parent_id=parent_id,
            name_key=normalize_bundle_name(name),
        )
        if self.instance.pk:
            siblings = siblings.exclude(pk=self.instance.pk)
        if siblings.exists():
            self.add_error(
                "name",
                forms.ValidationError(
                    _("A bundle with this name already exists at this level.")
                ),
            )
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)

        search_params = {}
        search_field_names = [
            "sort",
            "shared",
            "unread",
            "tagged",
            "date_filter_by",
            "date_filter_type",
            "date_filter_start",
            "date_filter_end",
            "date_filter_relative_string",
            "html_snapshot",
            "preview_image",
            "favicon",
            "highlight",
            "annotation",
        ]

        for field_name in search_field_names:
            if field_name in self.cleaned_data:
                value = self.cleaned_data[field_name]
                if value is not None and value != "":
                    if field_name in ["date_filter_start", "date_filter_end"] and value:
                        search_params[field_name] = value.isoformat()
                    else:
                        search_params[field_name] = value
                elif field_name in [
                    "date_filter_by",
                    "date_filter_type",
                ]:  # 日期筛选项若为空，使用默认值
                    search_params[field_name] = value or BookmarkSearch.defaults.get(
                        field_name
                    )

        instance.search_params = search_params

        if commit:
            instance.save()
        return instance


class TagForm(forms.ModelForm):
    class Meta:
        model = Tag
        fields = ["name"]

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs, error_class=CustomErrorList)
        self.user = user

    def clean_name(self):
        name = self.cleaned_data.get("name", "").strip()

        name = sanitize_tag_name(name)

        queryset = Tag.objects.filter(name__iexact=name, owner=self.user)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)

        if queryset.exists():
            raise forms.ValidationError(
                _('Tag "%(tag_name)s" already exists.') % {"tag_name": name}
            )

        return name

    def save(self, commit=True):
        tag = super().save(commit=False)
        if not self.instance.pk:
            tag.owner = self.user
            tag.date_added = timezone.now()
        else:
            tag.date_modified = timezone.now()
        if commit:
            tag.save()
        return tag


class TagMergeForm(forms.Form):
    target_tag = forms.CharField()
    merge_tags = forms.CharField()

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs, error_class=CustomErrorList)
        self.user = user

    def clean_target_tag(self):
        target_tag_name = self.cleaned_data.get("target_tag", "")

        target_tag_names = parse_tag_string(target_tag_name, " ")
        if len(target_tag_names) != 1:
            raise forms.ValidationError(
                _("Please enter only one tag name for the target tag.")
            )

        target_tag_name = target_tag_names[0]

        try:
            target_tag = Tag.objects.get(name__iexact=target_tag_name, owner=self.user)
        except Tag.DoesNotExist:
            raise forms.ValidationError(
                _('Tag "%(tag_name)s" does not exist.') % {"tag_name": target_tag_name}
            ) from None

        return target_tag

    def clean_merge_tags(self):
        merge_tags_string = self.cleaned_data.get("merge_tags", "")

        merge_tag_names = parse_tag_string(merge_tags_string, " ")
        if not merge_tag_names:
            raise forms.ValidationError(_("Please enter at least one tag to merge."))

        merge_tags = []
        for tag_name in merge_tag_names:
            try:
                tag = Tag.objects.get(name__iexact=tag_name, owner=self.user)
                merge_tags.append(tag)
            except Tag.DoesNotExist:
                raise forms.ValidationError(
                    _('Tag "%(tag_name)s" does not exist.') % {"tag_name": tag_name}
                ) from None

        target_tag = self.cleaned_data.get("target_tag")
        if target_tag and target_tag in merge_tags:
            raise forms.ValidationError(
                _("The target tag cannot be selected for merging.")
            )

        return merge_tags
