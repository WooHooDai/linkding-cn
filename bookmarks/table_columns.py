"""表格视图列配置：常量、解析与校验。

列配置存在 UserProfile.bookmark_table_columns（全局），过滤器也可以各存一份
（BookmarkBundle.table_columns，空列表表示跟随全局）。两边共用这里的规则，
避免两套解析逻辑日后漂移。
"""

from django.utils.translation import gettext_lazy as _

# 表格视图可用列。status 聚合书签工具栏的三个状态按钮（顺序跟随工具栏配置），
# 默认不展示；覆盖率高的 title/domain/tags/desc/date 构成默认列。
COLUMN_KEYS = (
    "title",
    "author",
    "date",
    "tags",
    "desc",
    "notes",
    "status",
    "domain",
    "highlights",
    "annotations",
)

# 各列「可读」基准宽度（px）：视口富余时按 w 权重加宽，收窄到基准总宽以下转横向滚动。
BASE_PX = {
    "title": 220,
    "author": 110,
    "date": 96,
    "tags": 130,
    "desc": 200,
    "notes": 150,
    "status": 110,
    "domain": 120,
    "highlights": 80,
    "annotations": 80,
}
MIN_PX = 60
MAX_PX = 2000

# 默认展示（顺序与上面一致，只是不含 domain）
DEFAULT_COLUMNS = [
    {"key": "title", "w": 2.4},
    {"key": "author", "w": 1.1},
    {"key": "date", "w": 0.9},
    {"key": "tags", "w": 1.2},
    {"key": "desc", "w": 2.2},
    {"key": "notes", "w": 1.6},
    {"key": "status", "w": 1.1},
]

LABELS = {
    "title": _("Title"),
    "author": _("Author"),
    "tags": _("Tags"),
    "desc": _("Description"),
    "notes": _("Notes"),
    "date": _("Date"),
    "status": _("Status"),
    "domain": _("Domain"),
    "highlights": _("Highlights"),
    "annotations": _("Annotations"),
}

SORTABLE_KEYS = ("title", "date", "highlights", "annotations")


def parse_px(value):
    """显式列宽（px）；非法值视为未设置。"""
    if value in (None, ""):
        return None
    try:
        px = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return max(MIN_PX, min(MAX_PX, px))


def _parse_weight(value, key):
    defaults = {c["key"]: c["w"] for c in DEFAULT_COLUMNS}
    try:
        w = float(value)
    except (TypeError, ValueError):
        return defaults.get(key, 1.0)
    return round(max(0.35, min(8.0, w)), 2)


def build_column(key, entry):
    """单列的渲染结构：w 为余量权重，px 为手动拖过的像素宽（有则不参与分配），base 为基准宽。"""
    entry = entry if isinstance(entry, dict) else {}
    return {
        "key": key,
        "label": str(LABELS[key]),
        "w": _parse_weight(entry.get("w"), key),
        "base": BASE_PX[key],
        "px": parse_px(entry.get("px")),
        "sortable": key in SORTABLE_KEYS,
    }


def _iter_entries(raw):
    for entry in raw or []:
        key = entry.get("key") if isinstance(entry, dict) else None
        if key in COLUMN_KEYS:
            yield key, entry


def visible_columns(raw):  # noqa: C901
    """把列配置解析成模板可直接消费的结构。
    配置里 on=False 的列保留在存储中但不渲染；服务端重新校验脏数据；
    title 列是行选择与悬停操作的锚点，强制渲染。"""
    raw = raw or DEFAULT_COLUMNS
    columns, seen = [], set()
    for key, entry in _iter_entries(raw):
        if key in seen:
            continue
        seen.add(key)
        if entry.get("on", True) is False:
            continue
        columns.append(build_column(key, entry))
    if "title" not in [c["key"] for c in columns]:
        columns.insert(0, build_column("title", {}))
    return columns


def column_choices(raw):
    """偏好面板用：全部列 + 当前是否展示（title 恒为 on）。"""
    visible = {c["key"] for c in visible_columns(raw)}
    return [
        {
            "key": key,
            "label": str(LABELS[key]),
            "on": key in visible or key == "title",
            "fixed": key == "title",
        }
        for key in COLUMN_KEYS
    ]


def column_config(raw):
    """前端往返用的完整配置：全部列带 on 标志，可见列按展示序在前。
    on 语义由 visible_columns 消费，缺省视为展示。"""
    config, seen = [], set()

    def add(key, entry, on):
        column = build_column(key, entry)
        column["on"] = on
        config.append(column)

    for key, entry in _iter_entries(raw):
        if key in seen:
            continue
        seen.add(key)
        add(key, entry, entry.get("on", True) is not False)
    for entry in DEFAULT_COLUMNS:
        if entry["key"] not in seen:
            seen.add(entry["key"])
            add(entry["key"], entry, True)
    for key in COLUMN_KEYS:
        if key not in seen:
            add(key, {}, False)
    if not any(c["key"] == "title" and c["on"] for c in config):
        config.insert(0, {**build_column("title", {}), "on": True})
    return config


def normalize(raw):
    """把表单/API 传来的配置校验成可存储的结构；脏列静默丢弃。
    硬上限只防滥用；列池里已下架的键（如被移除的列）在此静默丢弃，
    否则旧版本存下的配置会让之后所有列设置保存 422。"""
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list) or len(raw) > 64:
        return []
    cleaned, seen = [], set()
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("key") not in COLUMN_KEYS:
            continue
        key = entry["key"]
        if key in seen:
            continue
        seen.add(key)
        item = {"key": key, "w": _parse_weight(entry.get("w", 1), key)}
        # 显式列宽（用户手动拖拽产生）；不设就继续按基准宽 + 权重分配
        px = parse_px(entry.get("px"))
        if px is not None:
            item["px"] = px
        item["on"] = entry.get("on", True) is not False or key == "title"
        cleaned.append(item)
    return cleaned
