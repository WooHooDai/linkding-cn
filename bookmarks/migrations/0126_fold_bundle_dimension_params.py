from django.db import migrations

# 过滤器编辑页删掉的「有/无」控件，以及它们在存在性语法里的写法
FOLDED_KEYS = {
    "tagged": "tag",
    "highlight": "hl",
    "annotation": "ann",
    "snapshot": "snapshot",
    "preview_image": "preview_image",
    "favicon": "favicon",
}

FILTER_YES = "yes"
FILTER_NO = "no"


def fold_params(apps, schema_editor):
    """把存量的维度参数折成搜索串里的 `+tag` / `-hl` 之类。

    表单不再渲染这些字段，保存时也不会再写回 search_params。留在 JSON 里的
    键浏览时仍然生效（BookmarkSearch 照旧读取），但编辑页面看不到它们，
    用户既无法修改也无法清除——必须折进搜索串，条件和新引擎走同一条路径。
    """
    BookmarkBundle = apps.get_model("bookmarks", "BookmarkBundle")
    for bundle in BookmarkBundle.objects.iterator():
        params = dict(bundle.search_params or {})
        folded = [key for key in FOLDED_KEYS if key in params]
        if not folded:
            continue

        tokens = []
        for key in folded:
            value = params.pop(key)
            if value == FILTER_YES:
                tokens.append(f"+{FOLDED_KEYS[key]}")
            elif value == FILTER_NO:
                tokens.append(f"-{FOLDED_KEYS[key]}")

        bundle.search_params = params
        if tokens:
            bundle.search = " ".join(
                part for part in [bundle.search.strip(), *tokens] if part
            )[:256]
            bundle.save(update_fields=["search", "search_params"])
        else:
            # 「不限」没有对应的语法，直接丢掉这个键即可
            bundle.save(update_fields=["search_params"])


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0125_bookmark_purge_after"),
    ]

    operations = [
        # 反向不做：正向只做了语义等价的搬移，反向无法区分用户手写的 `+tag`
        migrations.RunPython(fold_params, migrations.RunPython.noop),
    ]
