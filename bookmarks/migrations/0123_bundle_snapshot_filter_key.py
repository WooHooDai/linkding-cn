from django.db import migrations


OLD_KEY = "html_snapshot"
NEW_KEY = "snapshot"


def rename_key(apps, schema_editor):
    """筛选条件键名 html_snapshot -> snapshot（快照已不止 html）。"""
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")
    for bundle in BookmarkBundle.objects.all():
        params = bundle.search_params or {}
        if OLD_KEY not in params:
            continue
        params[NEW_KEY] = params.pop(OLD_KEY)
        bundle.search_params = params
        bundle.save(update_fields=["search_params"])


def restore_key(apps, schema_editor):
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")
    for bundle in BookmarkBundle.objects.all():
        params = bundle.search_params or {}
        if NEW_KEY not in params:
            continue
        params[OLD_KEY] = params.pop(NEW_KEY)
        bundle.search_params = params
        bundle.save(update_fields=["search_params"])


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0122_bookmark_domain"),
    ]

    operations = [
        migrations.RunPython(rename_key, restore_key),
    ]
