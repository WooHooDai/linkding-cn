from django.db import transaction
from django.db.models import Max

from bookmarks.models import BookmarkBundle, User
from bookmarks.utils import normalize_bundle_name


class BundleMoveError(Exception):
    """层级移动被拒绝（成环、目标层带筛选等）。"""


class BundlePathError(Exception):
    """路径无法解析。"""


PATH_SEPARATOR = "/"


# ── 树与路径 ──────────────────────────────────────────────


def load_tree(user: User) -> list:
    """返回该用户的根节点，子节点挂在 ``child_nodes``，并标注 ``depth``。

    一次查询组装完毕，模板与前端不再做任何"看相邻条目推断父子"的事。
    """
    bundles = list(BookmarkBundle.objects.filter(owner=user).order_by("order", "id"))
    by_id = {bundle.pk: bundle for bundle in bundles}
    child_map = {}
    for bundle in bundles:
        bundle.child_nodes = []
        bundle.ancestor_ids = ()
        if bundle.parent_id and bundle.parent_id in by_id:
            child_map.setdefault(bundle.parent_id, []).append(bundle)
    for parent_id, children in child_map.items():
        by_id[parent_id].child_nodes = children

    roots = [bundle for bundle in bundles if bundle.parent_id is None]

    stack = [(root, 0, (), "") for root in reversed(roots)]
    while stack:
        bundle, depth, ancestor_ids, parent_path = stack.pop()
        bundle.depth = depth
        bundle.ancestor_ids = ancestor_ids
        # 带筛选条件的节点是叶子，不能再容纳子项（否则筛选条件会无处安放）
        bundle.can_accept_children = not bundle.has_filter()
        bundle.path = (
            parent_path + PATH_SEPARATOR + bundle.name if parent_path else bundle.name
        )
        for child in reversed(bundle.child_nodes):
            stack.append((child, depth + 1, ancestor_ids + (bundle.pk,), bundle.path))
    return roots


def bundle_paths(user: User) -> list:
    """所有节点及其完整路径，按真实树的先序与层级返回，供表单里的层级补全使用。

    返回项带 ``depth``（根级为 0），模板据此做缩进，顺序与侧边栏、管理页一致。
    父级候选列表不再自己做排序，避免和真实树顺序对不上。
    """
    bundles = list(BookmarkBundle.objects.filter(owner=user).order_by("order", "id"))
    child_map = {}
    for bundle in bundles:
        child_map.setdefault(bundle.parent_id, []).append(bundle)
    parent_ids = {bundle.parent_id for bundle in bundles if bundle.parent_id}

    paths = []
    stack = [(root, 0, "") for root in reversed(child_map.get(None, []))]
    while stack:
        bundle, depth, parent_path = stack.pop()
        path = (
            parent_path + PATH_SEPARATOR + bundle.name if parent_path else bundle.name
        )
        paths.append(
            {
                "id": bundle.pk,
                "name": bundle.name,
                "path": path,
                "depth": depth,
                "has_children": bundle.pk in parent_ids,
                "has_filter": bundle.has_filter(),
                "icon": bundle.icon,
                "icon_name": bundle.icon_name,
            }
        )
        for child in reversed(child_map.get(bundle.pk, [])):
            stack.append((child, depth + 1, path))
    return paths


def resolve_path_prefix(user: User, path: str):
    """不创建任何东西，返回 ``(最深的已存在节点, 尚未创建的分段列表)``。"""
    segments = [segment.strip() for segment in (path or "").split(PATH_SEPARATOR)]
    segments = [segment for segment in segments if segment]
    if not segments:
        return None, []

    parent = None
    missing = []
    for segment in segments:
        if missing:
            missing.append(segment)
            continue
        existing = BookmarkBundle.objects.filter(
            owner=user,
            parent_id=parent.pk if parent else None,
            name_key=normalize_bundle_name(segment),
        ).first()
        if existing:
            parent = existing
        else:
            missing = [segment]
    return parent, missing


def resolve_path(user: User, path: str, create_missing: bool = True):
    """按 ``生活/乐趣`` 逐级查找（必要时创建）层级，返回最末一级节点。

    返回 ``(bundle, created)``；``path`` 为空表示根级，返回 ``(None, [])``。
    """
    segments = [segment.strip() for segment in (path or "").split(PATH_SEPARATOR)]
    segments = [segment for segment in segments if segment]
    if not segments:
        return None, []

    parent = None
    created = []
    for segment in segments:
        key = normalize_bundle_name(segment)
        existing = BookmarkBundle.objects.filter(
            owner=user, parent_id=parent.pk if parent else None, name_key=key
        ).first()
        if existing:
            parent = existing
            continue
        if not create_missing:
            raise BundlePathError(f"Bundle path does not exist: {path}")

        bundle = BookmarkBundle(
            owner=user,
            name=segment,
            parent_id=parent.pk if parent else None,
            order=_next_order(user, parent.pk if parent else None),
            search="",
            any_tags="",
            all_tags="",
            excluded_tags="",
            search_params={},
        )
        bundle.save()
        created.append(bundle)
        parent = bundle
    return parent, created


# ── 写入 ──────────────────────────────────────────────────


def _next_order(user: User, parent_id: int | None) -> int:
    result = BookmarkBundle.objects.filter(owner=user, parent_id=parent_id).aggregate(
        Max("order", default=-1)
    )
    return result["order__max"] + 1


def _renumber(user: User, parent_id: int | None):
    """把某个父级下的同级序号重排连续。"""
    siblings = list(
        BookmarkBundle.objects.filter(owner=user, parent_id=parent_id).order_by(
            "order", "id"
        )
    )
    changed = []
    for index, sibling in enumerate(siblings):
        if sibling.order != index:
            sibling.order = index
            changed.append(sibling)
    if changed:
        BookmarkBundle.objects.bulk_update(changed, ["order"])


@transaction.atomic
def create_bundle(bundle: BookmarkBundle, current_user: User):
    bundle.owner = current_user
    if bundle.order is None:
        bundle.order = _next_order(current_user, bundle.parent_id)
    bundle.save()
    return bundle


@transaction.atomic
def move_bundle(
    bundle: BookmarkBundle,
    new_parent: BookmarkBundle | None,
    position: int | None = None,
):
    """移动节点到新父级（``None`` 为根级）的指定位置。

    ``position`` 为目标父级下的同级序号，省略时追加到末尾。
    """
    if new_parent is not None:
        if new_parent.pk == bundle.pk:
            raise BundleMoveError("A bundle cannot be its own parent.")
        if new_parent.pk in {node.pk for node in bundle.subtree()}:
            raise BundleMoveError("A bundle cannot be moved into its own subtree.")
        if new_parent.has_filter():
            raise BundleMoveError(
                "The target bundle has filter conditions. "
                "Convert it into a group first."
            )

    old_parent_id = bundle.parent_id
    new_parent_id = new_parent.pk if new_parent else None
    siblings = list(
        BookmarkBundle.objects.filter(owner=bundle.owner, parent_id=new_parent_id)
        .exclude(pk=bundle.pk)
        .order_by("order", "id")
    )
    if position is None or position > len(siblings):
        position = len(siblings)
    position = max(position, 0)
    siblings.insert(position, bundle)

    bundle.parent_id = new_parent_id
    for index, sibling in enumerate(siblings):
        sibling.order = index
    BookmarkBundle.objects.bulk_update(siblings, ["parent_id", "order"])

    if old_parent_id != new_parent_id:
        _renumber(bundle.owner, old_parent_id)
    return bundle


@transaction.atomic
def delete_bundle(bundle: BookmarkBundle):
    """删除节点及其整棵子树（FK 级联），并重排同级序号。"""
    parent_id = bundle.parent_id
    owner = bundle.owner
    bundle.delete()
    _renumber(owner, parent_id)


@transaction.atomic
def demote_to_group(bundle: BookmarkBundle) -> BookmarkBundle:
    """把带筛选条件的节点改成"分组 + 同名子节点"的组合。

    新建的同级分组占用原节点原来的位置，原节点连同它已有的子节点一起挂到分组下。
    迁移回填与运行时"转为分组"共用这一套位置规则。
    """
    if not bundle.has_filter():
        return bundle

    siblings = list(
        BookmarkBundle.objects.filter(
            owner=bundle.owner, parent_id=bundle.parent_id
        ).exclude(pk=bundle.pk)
    )
    taken = {(sibling.parent_id, sibling.name_key) for sibling in siblings}

    base_name = f"文件夹-{bundle.name}"
    name = base_name
    index = 2
    while (bundle.parent_id, normalize_bundle_name(name)) in taken:
        name = f"{base_name} ({index})"
        index += 1

    group = BookmarkBundle(
        owner=bundle.owner,
        name=name,
        parent_id=bundle.parent_id,
        order=bundle.order,
        search="",
        any_tags="",
        all_tags="",
        excluded_tags="",
        search_params={},
        show_count=bundle.show_count,
    )
    group.save()

    for offset, child in enumerate(bundle.get_children(), start=1):
        child.parent_id = group.pk
        child.order = offset
        child.save(update_fields=["parent", "order"])

    bundle.parent_id = group.pk
    bundle.order = 0
    bundle.save(update_fields=["parent", "order"])
    return group
