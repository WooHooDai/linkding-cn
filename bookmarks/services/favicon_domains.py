"""favicon 的「哪些域名真有图标」名单。

图标是域名级资源：列表渲染时先 ``resolve_favicon_domain(hostname)`` 归一到
规范域名，再用 ``/favicon/{domain}`` 查缓存：缓存里有能用的图片文件就返回它，
否则返回占位图。所以「这个书签显示的是真图标还是占位图」取决于**归一后的域名
有没有可用的图片文件**——不是缓存行的 status。抓取失败时旧文件会刻意保留
（过期图标仍可使用），只认 ``status=success`` 会把「列表里看得见」的判成「没有」。

筛选与渲染共用 ``favicon_loader.usable_favicon`` 这一个谓词，避免两边打架。
早期实现还按 URL 前缀逐个域名匹配，既认不出子域名，也把别名两侧各算了一遍。

这份名单读一次全表、放进进程内缓存；``FaviconCache`` 增删改时由信号清空。
"""

import threading
from time import monotonic

from bookmarks.utils import parse_domain_roots, resolve_favicon_domain

# 抓取是异步的，名单允许短暂落后；TTL 只是兜底，正常靠信号失效
_TTL_SECONDS = 60.0

_lock = threading.Lock()
_domains: set[str] | None = None
_domains_at = 0.0


def invalidate_visible_domains():
    """清空名单缓存（FaviconCache 变更后调用）。"""
    global _domains, _domains_at
    with _lock:
        _domains = None
        _domains_at = 0.0


def get_visible_domains() -> set[str]:
    """能渲染出真实图标的域名（缓存表里的键本身就是规范域名）。

    谓词与 ``favicon_image`` 视图一致：有 ``favicon_file`` 且该文件可用
    （存在、是图片、不是占位图）。磁盘校验只能在这里做，所以名单构建需要
    逐行 stat + 嗅探文件头；表规模在万级以内、且结果有进程内缓存，
    比在 SQL 里拼 status 条件更准确。
    """
    global _domains, _domains_at

    now = monotonic()
    with _lock:
        if _domains is not None and now - _domains_at < _TTL_SECONDS:
            return _domains

    from bookmarks.models import FaviconCache
    from bookmarks.services.favicon_loader import usable_favicon

    rows = (
        FaviconCache.objects.exclude(favicon_file="")
        .values_list("domain", "favicon_file")
    )
    domains = {
        domain
        for domain, favicon_file in rows
        if usable_favicon(favicon_file) is not None
    }

    with _lock:
        _domains = domains
        _domains_at = now
    return domains


def get_presence_bases(custom_domain_root: str = "") -> tuple[set[str], set[str]]:
    """返回 (精确基底, 可带子域名的基底)，供 SQL 端匹配。

    判定口径与渲染完全一致：``resolve(hostname)`` 落在「能渲染真实图标的域名」里才算有图标。
    反推回主机名时分两种情况：

    - **精确基底**：有图标的域名自身，只匹配 ``domain == base``。没配别名规则时
      归一就是原样，子域名各算各的。
    - **可带子域名**：只有当 base 出现在别名规则里（是某条规则的源或目标）时，
      ``host == base`` 与 ``host.endswith(".base")`` 都会被归一到 base，所以
      子域名也要算进来。

    缓存里那些本身就不是规范名、却存着图标文件的行（例如 ``cfr43oytcy.feishu.cn`` 会归一到
    ``feishu.cn``）要丢掉：渲染时查的是 ``feishu.cn``，查不到就是占位图，
    把这些行算进名单会让筛选凭空多出「有图标」的书签。

    别名归一是用户级配置，只在查询时应用，不落到存储里——否则换个账号、
    改一次配置，历史数据就得全部重算。
    """
    visible = get_visible_domains()
    if not visible:
        return set(), set()

    config = parse_domain_roots(custom_domain_root)

    canonical = {
        domain
        for domain in visible
        if resolve_favicon_domain(domain, config=config) == domain
    }

    exact = set(canonical)
    suffix = set(canonical & set(config.roots))
    for alias, target in config.aliases.items():
        if resolve_favicon_domain(alias, config=config) in canonical:
            exact.add(alias)
            suffix.add(alias)

    return exact, suffix
