# 站点键改成 hostname + 非默认端口后，历史行的 domain 需要重算一次。

from django.db import migrations


def backfill_domain_with_port(apps, schema_editor):
    """按新口径（含显式非默认端口）重算 domain。

    只有带非默认端口的书签（本地多实例、自建服务的特殊端口）会发生变化，
    其余书签算出来的值与现状一致，不做无谓写入。
    """
    from bookmarks.utils import extract_domain_key

    Bookmark = apps.get_model("bookmarks", "Bookmark")
    batch = []
    for bookmark in (
        Bookmark.objects.all().only("id", "url", "domain").iterator(chunk_size=1000)
    ):
        domain = extract_domain_key(bookmark.url)
        if bookmark.domain != domain:
            bookmark.domain = domain
            batch.append(bookmark)
        if len(batch) >= 500:
            Bookmark.objects.bulk_update(batch, ["domain"], batch_size=500)
            batch = []
    if batch:
        Bookmark.objects.bulk_update(batch, ["domain"], batch_size=500)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0126_fold_bundle_dimension_params"),
    ]

    operations = [
        migrations.RunPython(backfill_domain_with_port, noop),
    ]
