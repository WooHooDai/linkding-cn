import itertools
import os

from django import forms
from django.contrib import admin, messages
from django.contrib.admin import AdminSite
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, QuerySet
from django.shortcuts import render
from django.urls import path
from django.utils import timezone
from django.utils.translation import gettext, ngettext
from huey.contrib.djhuey import HUEY as huey

from bookmarks.models import (
    ApiToken,
    Bookmark,
    BookmarkAsset,
    BookmarkBundle,
    FeedToken,
    Tag,
    TaskLease,
    TaskRun,
    Toast,
    UserProfile,
)
from bookmarks.services.bookmarks import archive_bookmark, unarchive_bookmark


# Custom paginator to paginate through Huey tasks
class TaskPaginator(Paginator):
    """分页展示排队中的任务。

    只用 Huey storage 的公开 API（``enqueued_items`` / ``deserialize_task``），
    不再手拼 SQL 读私有表——Huey 升级时少一处会静默错位的地方。

    只取「优先级最高的前 ``MAX_TASKS`` 条」：``enqueued_items`` 本来就是按
    priority 排的迭代器，全量转成 Task 对象在有几千条退避重试时会把页面拖死，
    而管理员真正要看的就是最靠前的那批。
    """

    MAX_TASKS = 1000

    def __init__(self, per_page: int = 100):
        super().__init__(self, per_page)
        self._tasks = None

    def tasks(self):
        if self._tasks is None:
            getter = getattr(huey.storage, "enqueued_items", None)
            if getter is None:
                self._tasks = []
            else:
                self._tasks = [
                    _to_task(item)
                    for item in itertools.islice(getter(), self.MAX_TASKS + 1)
                ]
        return self._tasks

    @property
    def sampled(self) -> bool:
        """队列比采样上限还长：页面只展示了一部分。"""
        return len(self.tasks()) > self.MAX_TASKS

    @property
    def visible_tasks(self):
        return self.tasks()[: self.MAX_TASKS]

    @property
    def total_queued(self) -> int:
        """真实队列长度（含延迟任务）；storage 不支持计数时退回采样长度。"""
        size = getattr(huey.storage, "queue_size", None)
        if size is not None:
            try:
                return int(size())
            except Exception:
                pass
        return len(self.tasks())

    @property
    def count(self):
        return len(self.visible_tasks)

    def page(self, number):
        number = self.validate_number(number)
        offset = (number - 1) * self.per_page
        return self._get_page(
            self.visible_tasks[offset : offset + self.per_page],
            number,
            self,
        )


def _to_task(item):
    """storage 在 SQLite 下返回序列化字符串，内存存储则直接给 Task 对象。"""
    if isinstance(item, (bytes, str)):
        return huey.deserialize_task(item)
    return item


# Custom view to display Huey tasks in the admin
def background_task_view(request):
    page_number = int(request.GET.get("p", 1))
    paginator = TaskPaginator()
    page = paginator.get_page(page_number)
    page_range = paginator.get_elided_page_range(page_number, on_each_side=2, on_ends=2)
    context = {
        **linkding_admin_site.each_context(request),
        "title": "Background tasks",
        "page": page,
        "page_range": page_range,
        "tasks": page.object_list,
        "sampled": paginator.sampled,
        "visible_tasks": TaskPaginator.MAX_TASKS,
        "total_queued": paginator.total_queued,
    }
    return render(request, "admin/background_tasks.html", context)


def background_task_runs_view(request):
    """最近的任务执行记录（含排队等待、耗时、失败原因），可按状态/任务名筛选。"""
    status = request.GET.get("status", "")
    task_name = request.GET.get("task", "")
    qs = TaskRun.objects.all()
    if status:
        qs = qs.filter(status=status)
    if task_name:
        qs = qs.filter(task_name=task_name)

    page_number = int(request.GET.get("p", 1))
    paginator = Paginator(qs, 100)
    page = paginator.get_page(page_number)
    page_range = paginator.get_elided_page_range(page_number, on_each_side=2, on_ends=2)

    query = request.GET.copy()
    query.pop("p", None)
    context = {
        **linkding_admin_site.each_context(request),
        "title": "History",
        "page": page,
        "page_range": page_range,
        "runs": page.object_list,
        "statuses": TaskRun.STATUS_CHOICES,
        "selected_status": status,
        "task_names": TaskRun.objects.order_by("task_name")
        .values_list("task_name", flat=True)
        .distinct(),
        "selected_task": task_name,
        "query": query.urlencode(),
    }
    return render(request, "admin/task_runs.html", context)


def background_task_leases_view(request):
    """租约一眼报表：谁占着共享资源、什么时候到期、还剩几秒（9.4 的第二页）。"""
    now = timezone.now()
    rows = []
    for lease in TaskLease.objects.all():
        remaining = (lease.expires_at - now).total_seconds()
        rows.append({"lease": lease, "remaining": remaining, "held": remaining > 0})

    context = {
        **linkding_admin_site.each_context(request),
        "title": "Leases",
        "rows": rows,
        "held_count": sum(1 for row in rows if row["held"]),
    }
    return render(request, "admin/task_leases.html", context)


class LinkdingAdminSite(AdminSite):
    site_header = "linkding administration"
    site_title = "linkding Admin"

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "tasks/",
                self.admin_view(background_task_view),
                name="background_tasks",
            ),
            path(
                "task-runs/",
                self.admin_view(background_task_runs_view),
                name="background_task_runs",
            ),
            path(
                "task-leases/",
                self.admin_view(background_task_leases_view),
                name="background_task_leases",
            ),
        ]
        return custom_urls + urls

    def get_app_list(self, request, app_label=None):
        app_list = super().get_app_list(request, app_label)
        context_path = os.getenv("LD_CONTEXT_PATH", "")
        app_list += [
            {
                "name": "Domain",
                "app_label": "domain_app",
                "models": [
                    {
                        "name": "Site Adapters",
                        "object_name": "site_adapters",
                        "admin_url": f"/{context_path}admin/site-adapters",
                        "view_only": True,
                    }
                ],
            },
            {
                "name": "Background",
                "app_label": "huey_app",
                "models": [
                    {
                        "name": "Queue",
                        "object_name": "background_tasks",
                        "admin_url": f"/{context_path}admin/tasks/",
                        "view_only": True,
                    },
                    {
                        "name": "Leases",
                        "object_name": "background_task_leases",
                        "admin_url": f"/{context_path}admin/task-leases/",
                        "view_only": True,
                    },
                    {
                        "name": "History",
                        "object_name": "background_task_runs",
                        "admin_url": f"/{context_path}admin/task-runs/",
                        "view_only": True,
                    },
                ],
            },
        ]
        return app_list


class AdminBookmark(admin.ModelAdmin):
    list_display = ("resolved_title", "url", "is_archived", "owner", "date_added")
    search_fields = (
        "title",
        "description",
        "website_title",
        "website_description",
        "url",
        "tags__name",
    )
    list_filter = (
        "owner__username",
        "is_archived",
        "unread",
        "tags",
    )
    ordering = ("-date_added",)
    actions = [
        "delete_selected_bookmarks",
        "trash_selected_bookmarks",
        "archive_selected_bookmarks",
        "unarchive_selected_bookmarks",
        "mark_as_read",
        "mark_as_unread",
    ]

    def get_actions(self, request):
        actions = super().get_actions(request)
        # Remove default delete action, which gets replaced by delete_selected_bookmarks below
        # The default action shows a confirmation page which can fail in production when selecting all bookmarks and the
        # number of objects to delete exceeds the value in DATA_UPLOAD_MAX_NUMBER_FIELDS (1000 by default)
        del actions["delete_selected"]
        return actions

    def delete_selected_bookmarks(self, request, queryset: QuerySet):
        bookmarks_count = queryset.count()
        for bookmark in queryset:
            bookmark.delete()
        self.message_user(
            request,
            ngettext(
                "%d bookmark was successfully deleted.",
                "%d bookmarks were successfully deleted.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )

    def trash_selected_bookmarks(self, request, queryset: QuerySet):
        bookmarks_count = queryset.count()
        for bookmark in queryset:
            bookmark.is_deleted = True
            bookmark.save()
        self.message_user(
            request,
            ngettext(
                "%d bookmark was successfully moved to trash.",
                "%d bookmarks were successfully moved to trash.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )

    def archive_selected_bookmarks(self, request, queryset: QuerySet):
        for bookmark in queryset:
            archive_bookmark(bookmark)
        bookmarks_count = queryset.count()
        self.message_user(
            request,
            ngettext(
                "%d bookmark was successfully archived.",
                "%d bookmarks were successfully archived.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )

    def unarchive_selected_bookmarks(self, request, queryset: QuerySet):
        for bookmark in queryset:
            unarchive_bookmark(bookmark)
        bookmarks_count = queryset.count()
        self.message_user(
            request,
            ngettext(
                "%d bookmark was successfully unarchived.",
                "%d bookmarks were successfully unarchived.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )

    def mark_as_read(self, request, queryset: QuerySet):
        bookmarks_count = queryset.count()
        queryset.update(unread=False)
        self.message_user(
            request,
            ngettext(
                "%d bookmark marked as read.",
                "%d bookmarks marked as read.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )

    def mark_as_unread(self, request, queryset: QuerySet):
        bookmarks_count = queryset.count()
        queryset.update(unread=True)
        self.message_user(
            request,
            ngettext(
                "%d bookmark marked as unread.",
                "%d bookmarks marked as unread.",
                bookmarks_count,
            )
            % bookmarks_count,
            messages.SUCCESS,
        )


class AdminBookmarkAsset(admin.ModelAdmin):
    @admin.display(description="Display Name")
    def custom_display_name(self, obj):
        return str(obj)

    list_display = ("custom_display_name", "date_created", "status")
    search_fields = (
        "display_name",
        "file",
    )
    list_filter = ("status",)


class AdminTag(admin.ModelAdmin):
    list_display = ("name", "bookmarks_count", "owner", "date_added")
    search_fields = ("name", "owner__username")
    list_filter = ("owner__username",)
    ordering = ("-date_added",)
    actions = ["delete_unused_tags"]

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        queryset = queryset.annotate(bookmarks_count=Count("bookmark"))
        return queryset

    def bookmarks_count(self, obj):
        return obj.bookmarks_count

    bookmarks_count.admin_order_field = "bookmarks_count"

    def delete_unused_tags(self, request, queryset: QuerySet):
        unused_tags = queryset.filter(bookmark__isnull=True)
        unused_tags_count = unused_tags.count()
        for tag in unused_tags:
            tag.delete()

        if unused_tags_count > 0:
            self.message_user(
                request,
                ngettext(
                    "%d unused tag was successfully deleted.",
                    "%d unused tags were successfully deleted.",
                    unused_tags_count,
                )
                % unused_tags_count,
                messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                gettext(
                    "There were no unused tags in the selection",
                ),
                messages.SUCCESS,
            )


class AdminBookmarkBundle(admin.ModelAdmin):
    list_display = (
        "name",
        "owner",
        "order",
        "search",
        "any_tags",
        "all_tags",
        "excluded_tags",
        "date_created",
    )
    search_fields = ["name", "search", "any_tags", "all_tags", "excluded_tags"]
    list_filter = ("owner__username",)


class AdminUserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = "Profile"
    fk_name = "user"
    readonly_fields = ("search_preferences",)


class AdminCustomUser(UserAdmin):
    inlines = (AdminUserProfileInline,)

    def get_inline_instances(self, request, obj=None):
        if not obj:
            return list()
        return super().get_inline_instances(request, obj)


class AdminToast(admin.ModelAdmin):
    list_display = ("key", "message", "owner", "acknowledged")
    search_fields = ("key", "message")
    list_filter = ("owner__username",)


class AdminFeedToken(admin.ModelAdmin):
    list_display = ("key", "user")
    search_fields = ["key"]
    list_filter = ("user__username",)


class ApiTokenAdminForm(forms.ModelForm):
    class Meta:
        model = ApiToken
        fields = ("name", "user")


class AdminApiToken(admin.ModelAdmin):
    form = ApiTokenAdminForm
    list_display = ("name", "user", "created")
    search_fields = ["name", "user__username"]
    list_filter = ("user__username",)
    ordering = ("-created",)


linkding_admin_site = LinkdingAdminSite()
linkding_admin_site.register(Bookmark, AdminBookmark)
linkding_admin_site.register(BookmarkAsset, AdminBookmarkAsset)
linkding_admin_site.register(Tag, AdminTag)
linkding_admin_site.register(BookmarkBundle, AdminBookmarkBundle)
linkding_admin_site.register(User, AdminCustomUser)
linkding_admin_site.register(ApiToken, AdminApiToken)
linkding_admin_site.register(Toast, AdminToast)
linkding_admin_site.register(FeedToken, AdminFeedToken)
