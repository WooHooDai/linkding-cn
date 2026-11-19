from django.db import migrations, models

FILTER_PARAM_KEYS = (
    "unread",
    "shared",
    "tagged",
    "html_snapshot",
    "preview_image",
    "favicon",
    "highlight",
    "annotation",
    "date_filter_by",
)
FILTER_OFF_VALUES = ("", "off", None)


def enable_existing_filters(apps, schema_editor):
    """原本就有筛选条件的节点，迁移后保持生效（开关打开）。"""
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")
    for bundle in BookmarkBundle.objects.all():
        params = bundle.search_params or {}
        has_params = any(
            params.get(key) not in FILTER_OFF_VALUES for key in FILTER_PARAM_KEYS
        )
        has_text = any(
            (bundle.search, bundle.any_tags, bundle.all_tags, bundle.excluded_tags)
        )
        # 有子节点的只能当分组，开关必须关着（历史的筛选条件在迁移时已降级出父节点）
        if bundle.children.exists():
            continue
        if has_params or has_text:
            bundle.filters_enabled = True
            bundle.save(update_fields=["filters_enabled"])


def disable_all_filters(apps, schema_editor):
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")
    BookmarkBundle.objects.update(filters_enabled=False)


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0112_bundle_tree"),
    ]

    operations = [
        migrations.AddField(
            model_name="bookmarkbundle",
            name="filters_enabled",
            field=models.BooleanField(default=True, verbose_name="Filter conditions"),
        ),
        migrations.RunPython(enable_existing_filters, disable_all_filters),
    ]
