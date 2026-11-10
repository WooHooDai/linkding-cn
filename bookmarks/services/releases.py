"""最新发布版本查询。

优先读 releases 的 Atom feed：它是 CDN 上的静态 XML，不受 REST API 的匿名
频率限制（60 次/小时/IP）影响，机场 VPN 与国内直连也更容易成功。feed 不可用
时回退到 REST API。结果按小时缓存在进程内，浏览器只跟本站要数据。
"""

import logging
import xml.etree.ElementTree as ET
from functools import lru_cache

import bleach
import requests

logger = logging.getLogger(__name__)

GITHUB_REPO = "WooHooDai/linkding-cn"
RELEASES_ATOM_URL = f"https://github.com/{GITHUB_REPO}/releases.atom"
LATEST_RELEASE_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
REQUEST_TIMEOUT = 3

_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


def normalize_version(version: str) -> str:
    """`v1.3.4` 与 `1.3.4` 视为同一版本。"""
    return (version or "").strip().removeprefix("v").strip()


def _sanitize(html: str) -> str:
    """Atom 里已是 GitHub 渲染好的 HTML，套同一份白名单再输出给页面。"""
    if not html:
        return ""
    from bleach_allowlist import markdown_tags

    from bookmarks.templatetags.shared import markdown_attrs_with_class

    return bleach.clean(html, markdown_tags, markdown_attrs_with_class)


def _parse_atom(xml_text: str):
    entry = ET.fromstring(xml_text).find("atom:entry", _ATOM_NS)
    if entry is None:
        return None

    link = entry.find("atom:link[@rel='alternate']", _ATOM_NS)
    url = (link.get("href") or "").strip() if link is not None else ""
    title = (entry.findtext("atom:title", "", _ATOM_NS) or "").strip()
    # 条目标题就是 release 名（v1.3.4），链接末段才是 tag
    tag = url.rstrip("/").rsplit("/", 1)[-1] if url else ""

    return {
        "version": normalize_version(tag or title),
        "name": title or tag,
        "html": _sanitize(entry.findtext("atom:content", "", _ATOM_NS) or ""),
        "url": url or RELEASES_PAGE_URL,
        "published_at": entry.findtext("atom:updated", "", _ATOM_NS) or "",
    }


def _fetch_atom():
    try:
        response = requests.get(RELEASES_ATOM_URL, timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            return None
        return _parse_atom(response.text)
    except Exception:
        # 网络错误、代理返回的半截 XML 或 HTML 都算这次没拿到
        logger.debug("Reading release feed failed", exc_info=True)
        return None


def _fetch_api():
    try:
        response = requests.get(LATEST_RELEASE_API_URL, timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            return None
        data = response.json()
    except (requests.RequestException, ValueError):
        return None

    if not isinstance(data, dict):
        return None
    tag = (data.get("tag_name") or "").strip()
    if not tag:
        return None

    html = ""
    body = data.get("body") or ""
    if body:
        from bookmarks.templatetags.shared import render_markdown

        html = str(render_markdown({}, body))

    return {
        "version": normalize_version(tag),
        "name": (data.get("name") or tag).strip(),
        "html": html,
        "url": data.get("html_url") or RELEASES_PAGE_URL,
        "published_at": data.get("published_at") or "",
    }


@lru_cache(maxsize=1)
def get_latest_release(ttl_hash=None):
    """最新 release；两个来源都失败时返回 None。

    `ttl_hash` 参与缓存键，由调用方按小时生成（见 views.settings.get_ttl_hash）。
    """
    return _fetch_atom() or _fetch_api()
