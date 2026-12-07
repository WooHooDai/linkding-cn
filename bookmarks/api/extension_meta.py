"""浏览器扩展的能力与规则协商端点。

扩展要同时跑在本 fork 与上游 linkding 上，两边的端点/字段并不一致，且版本号
不可比（1.4.x 与上游 1.3x 是两套体系）。因此由服务端一次性声明支持范围，
客户端据此决定发什么请求、显示哪些 UI。

本文件只列客户端真正消费的条目；新增时扩展侧 capabilities.ts 需同时改。
"""

from django.conf import settings

from bookmarks.services.search_syntax import search_syntax_payload
from bookmarks.utils import app_version

SCHEMA_VERSION = 1
# 标签规则参数的版本，扩展用它做标签缓存失效键；改 TAG_RULES 的值时必须 bump
TAG_RULES_VERSION = 1

# 数值须与 tag-kernel.mjs 的 DEFAULT_TAG_RULES 一致，由测试解析 JS 源校验
TAG_RULES = {
    "max_suggestions": 100,
    "max_suggestions_compact": 10,
    "max_suggestions_search": 5,
    "cjk_after_non_cjk": True,
}

# 全部为相对路径，由客户端拼 baseUrl（兼容 LD_CONTEXT_PATH）；不含本端点自身
ENDPOINTS = {
    "bookmarks": "api/bookmarks/",
    "bookmark": "api/bookmarks/{id}/",
    "check": "api/bookmarks/check/",
    "auto_tags": "api/bookmarks/auto-tags/",
    "trash": "api/bookmarks/{id}/trash/",
    "restore": "api/bookmarks/{id}/restore/",
    "archive": "api/bookmarks/{id}/archive/",
    "unarchive": "api/bookmarks/{id}/unarchive/",
    "tags": "api/tags/",
    "profile": "api/user/profile/",
    "asset_upload": "api/bookmarks/{id}/assets/upload/",
    "reading_progress": "api/bookmarks/{id}/reading-progress/",
    "notes_html": "api/bookmarks/{id}/notes_html/",
    "render_markdown": "api/render-markdown/",
    "bundles": "api/bundles/",
    "annotations": "api/annotations/",
}


def _capabilities():
    return {
        # 标签接口带 pinyin_full / pinyin_first 与 bookmark_count
        "pinyin_tags": True,
        "tag_bookmark_count": True,
        # check 返回 auto_tags，另有独立端点可以不等网页抓取
        "auto_tags_in_check": True,
        "auto_tags_endpoint": True,
        "author": True,
        "preview_image_remote_url": True,
        # 删除进回收站而非物理删除
        "trash": True,
        "restore": True,
        "archive": True,
        "notes_html": True,
        "bundles": True,
        "annotations": True,
        # 带上它保存时服务端按提交的标签原样落库，不再按规则补一次
        "disable_auto_tags": True,
        # 资产上传是否可用取决于实例配置
        "snapshot_upload": not settings.LD_DISABLE_ASSET_UPLOAD,
        # 搜索字段 / 关键词 / `+`/`-` 存在性维度由 search_syntax 统一声明
        "search_syntax": True,
    }


def build_extension_meta(user):
    profile = user.profile
    return {
        "schema_version": SCHEMA_VERSION,
        "product": "linkding-cn",
        "version": app_version,
        "rules_version": TAG_RULES_VERSION,
        "tag_rules": TAG_RULES,
        "search_syntax": search_syntax_payload(),
        "capabilities": _capabilities(),
        "endpoints": ENDPOINTS,
        # 新建书签的默认值，扩展的「跟随实例」三态由此决定
        "features": {
            "enable_sharing": bool(profile.enable_sharing),
            "enable_public_sharing": bool(profile.enable_public_sharing),
            "default_mark_unread": bool(profile.default_mark_unread),
            "default_mark_shared": bool(profile.default_mark_shared),
            "enable_automatic_html_snapshots": bool(
                profile.enable_automatic_html_snapshots
            ),
        },
    }
