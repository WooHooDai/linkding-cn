"""favicon 的「哪些域名真有图标」名单。

图标是域名级资源：列表渲染时先 ``resolve_favicon_domain(hostname)`` 归一到
规范域名，再用 ``/favicon/{domain}`` 查缓存，缓存里没有就返回占位图。所以
「这个书签显示的是真图标还是占位图」只取决于**归一后的域名**在缓存里有没有
成功记录。

筛选必须走同一条路径，否则会出现「列表里有图标、筛出来却说没有」：早期实现
按 URL 前缀逐个域名匹配，既认不出子域名，也把别名两侧各自算了一遍。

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


def invalidate_success_domains():
    """清空名单缓存（FaviconCache 变更后调用）。"""
    global _domains, _domains_at
    with _lock:
        _domains = None
        _domains_at = 0.0


def get_success_domains() -> set[str]:
    """成功抓到过真实图标的域名（缓存表里的键本身就是规范域名）。"""
    global _domains, _domains_at

    now = monotonic()
    with _lock:
        if _domains is not None and now - _domains_at < _TTL_SECONDS:
            return _domains

    from bookmarks.models import FaviconCache

    domains = set(
        FaviconCache.objects.filter(status=FaviconCache.STATUS_SUCCESS)
        .exclude(favicon_file="")
        .values_list("domain", flat=True)
    )

    with _lock:
        _domains = domains
        _domains_at = now
    return domains


def get_presence_bases(custom_domain_root: str = "") -> tuple[set[str], set[str]]:
    """返回 (精确基底, 可带子域名的基底)，供 SQL 端匹配。

    判定口径与渲染完全一致：``resolve(hostname)`` 落在「成功域名」里才算有图标。
    反推回主机名时分两种情况：

    - **精确基底**：成功域名自身，只匹配 ``domain == base``。没配别名规则时
      归一就是原样，子域名各算各的。
    - **可带子域名**：只有当 base 出现在别名规则里（是某条规则的源或目标）时，
      ``host == base`` 与 ``host.endswith(".base")`` 都会被归一到 base，所以
      子域名也要算进来。

    缓存里那些本身就不是规范名的行（例如 ``cfr43oytcy.feishu.cn`` 会归一到
    ``feishu.cn``）要丢掉：渲染时查的是 ``feishu.cn``，查不到就是占位图，
    把这些行算进名单会让筛选凭空多出「有图标」的书签。

    别名归一是用户级配置，只在查询时应用，不落到存储里——否则换个账号、
    改一次配置，历史数据就得全部重算。
    """
    success = get_success_domains()
    if not success:
        return set(), set()

    config = parse_domain_roots(custom_domain_root)

    canonical = {
        domain
        for domain in success
        if resolve_favicon_domain(domain, config=config) == domain
    }

    exact = set(canonical)
    suffix = set(canonical & set(config.roots))
    for alias, target in config.aliases.items():
        if resolve_favicon_domain(alias, config=config) in canonical:
            exact.add(alias)
            suffix.add(alias)

    return exact, suffix
