import django.db.models.deletion
from django.db import migrations, models

# 与 BookmarkBundle.FILTER_PARAM_KEYS 保持一致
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


def _normalize(name):
    return (name or "").strip().casefold()


def _has_filter(bundle):
    if any(
        (value or "").strip()
        for value in (
            bundle.search,
            bundle.any_tags,
            bundle.all_tags,
            bundle.excluded_tags,
        )
    ):
        return True
    params = bundle.search_params or {}
    return any(params.get(key) not in FILTER_OFF_VALUES for key in FILTER_PARAM_KEYS)


def _unique_name(taken, parent_id, base):
    """在 taken（(parent_id, name_key) 集合）内挑一个不冲突的名字。"""
    candidate = base
    index = 2
    while (parent_id, _normalize(candidate)) in taken:
        candidate = f"{base} ({index})"
        index += 1
    taken.add((parent_id, _normalize(candidate)))
    return candidate


def backfill_tree(apps, schema_editor):
    """把"扁平 order + is_folder 相邻推断"还原成显式的父子关系与同级序号。"""
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")

    # 注意：模型带 Meta.ordering 时 values_list(...).distinct() 的 DISTINCT 会把
    # order/id 一起带进 SELECT，导致同一个 owner 出现多次、进而被重复回填（级联造出
    # 一堆多余分组）。这里必须先 order_by() 清掉默认排序再 distinct。
    owner_ids = list(
        BookmarkBundle.objects.order_by().values_list("owner_id", flat=True).distinct()
    )
    for owner_id in owner_ids:
        bundles = list(
            BookmarkBundle.objects.filter(owner_id=owner_id).order_by("order", "id")
        )

        # 1. 旧的二级语义：folder 为顶层分组的起点，其后的非 folder 条目都挂在它下面
        current_group = None
        sibling_counter = {}
        for bundle in bundles:
            if bundle.is_folder:
                current_group = bundle
                parent_id = None
            else:
                parent_id = current_group.pk if current_group else None
            bundle.parent_id = parent_id
            bundle.order = sibling_counter.get(parent_id, 0)
            sibling_counter[parent_id] = bundle.order + 1
            bundle.name_key = _normalize(bundle.name)

        # 2. 旧数据没有同级重名约束，这里补 (2)(3) 后缀
        taken = set()
        for bundle in bundles:
            key = (bundle.parent_id, bundle.name_key)
            if key in taken:
                bundle.name = _unique_name(taken, bundle.parent_id, bundle.name)
                bundle.name_key = _normalize(bundle.name)
            else:
                taken.add(key)

        # 3. 降级：既有子节点又带筛选条件的节点，改挂到一个新建的同级分组下
        children_by_parent = {}
        for bundle in bundles:
            if bundle.parent_id:
                children_by_parent.setdefault(bundle.parent_id, []).append(bundle)

        for bundle in bundles:
            children = children_by_parent.get(bundle.pk)
            if not children or not _has_filter(bundle):
                continue

            group_name = _unique_name(taken, bundle.parent_id, f"文件夹-{bundle.name}")
            group = BookmarkBundle(
                owner_id=owner_id,
                name=group_name,
                name_key=_normalize(group_name),
                parent_id=bundle.parent_id,
                order=bundle.order,
                search="",
                any_tags="",
                all_tags="",
                excluded_tags="",
                search_params={},
                show_count=bundle.show_count,
                is_folder=False,
            )
            group.save()

            for index, child in enumerate(children, start=1):
                child.parent_id = group.pk
                child.order = index

            bundle.parent_id = group.pk
            bundle.order = 0

        BookmarkBundle.objects.bulk_update(
            bundles,
            ["parent_id", "order", "name", "name_key"],
        )


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0111_userprofile_auto_mark_read"),
    ]

    operations = [

        migrations.AddField(
            model_name="bookmarkbundle",
            name="parent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="children",
                to="bookmarks.bookmarkbundle",
                verbose_name="Parent bundle",
            ),
        ),
        migrations.AddField(
            model_name="bookmarkbundle",
            name="name_key",
            field=models.CharField(blank=True, editable=False, max_length=256),
        ),
        migrations.AlterModelOptions(
            name="bookmarkbundle",
            options={"ordering": ["order", "id"]},
        ),

        migrations.RunPython(backfill_tree, migrations.RunPython.noop),

        migrations.AddConstraint(
            model_name="bookmarkbundle",
            constraint=models.UniqueConstraint(
                fields=("owner", "parent", "name_key"),
                name="uniq_bundle_name_per_parent",
            ),
        ),
        migrations.RemoveField(
            model_name="bookmarkbundle",
            name="is_folder",
        ),
    ]
