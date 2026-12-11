"""最新发布版本查询。

优先读 releases 的 Atom feed：它是 CDN 上的静态 XML，不受 REST API 的匿名
频率限制（60 次/小时/IP）影响，机场 VPN 与国内直连也更容易成功。feed 不可用
时回退到 REST API。结果按小时缓存在进程内，浏览器只跟本站要数据。
"""

import logging
import re
import xml.etree.ElementTree as ET
from functools import lru_cache

import bleach
import markdown
import requests
from bleach_allowlist import markdown_attrs, markdown_tags
from bs4 import BeautifulSoup

from bookmarks.templatetags.shared import markdown_attrs_with_class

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


def version_parts(version: str) -> tuple[int, ...]:
    """把版本号切成数字段用于比较，非数字段按 0 处理。"""
    parts = []
    for part in normalize_version(version).split("."):
        digits = "".join(char for char in part if char.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_newer_version(candidate: str, base: str) -> bool:
    """candidate 是否比 base 新；缺失的段按 0 补齐。"""
    candidate_parts = list(version_parts(candidate))
    base_parts = list(version_parts(base))
    length = max(len(candidate_parts), len(base_parts))
    candidate_parts += [0] * (length - len(candidate_parts))
    base_parts += [0] * (length - len(base_parts))
    return tuple(candidate_parts) > tuple(base_parts)


# release 说明不只是 Markdown：GitHub 产出的 HTML 里有折叠块（details/summary）、
# 表格、告警块（markdown-alert）和内联 SVG 图标。bleach_allowlist 的 markdown
# 白名单不认识这些，会把标签转义成源码显示，所以这里补一份更宽的展示型列表。
# 只放宽"静态展示"用的标签和属性；脚本类标签、style、事件属性依旧会被清掉。
RELEASE_TAGS = [
    *markdown_tags,
    # 折叠与分区
    "details",
    "summary",
    "section",
    "figure",
    "figcaption",
    "dl",
    # 排版
    "kbd",
    "mark",
    "s",
    "del",
    "ins",
    "u",
    "abbr",
    "time",
    "q",
    "cite",
    "small",
    "center",
    # 表格
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
    "caption",
    "col",
    "colgroup",
    # 内联 SVG 图标（octicon 这类纯图形）
    "svg",
    "path",
    "g",
    "circle",
    "rect",
    "line",
    "polyline",
    "polygon",
    "ellipse",
]

RELEASE_ATTRS = {
    **markdown_attrs_with_class,
    "a": [*markdown_attrs.get("a", []), "rel", "target"],
    "img": [*markdown_attrs.get("img", []), "width", "height"],
    "details": ["open"],
    "td": ["colspan", "rowspan", "align"],
    "th": ["colspan", "rowspan", "align", "scope"],
    "time": ["datetime"],
    "ol": ["start", "type"],
    "svg": [
        "class",
        "viewBox",
        "version",
        "width",
        "height",
        "fill",
        "stroke",
        "aria-hidden",
        "role",
        "focusable",
        "xmlns",
    ],
    "path": [
        "d",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-linejoin",
        "fill-rule",
        "clip-rule",
    ],
    "g": ["fill", "stroke", "transform"],
    "circle": ["cx", "cy", "r", "fill", "stroke"],
    "rect": ["x", "y", "width", "height", "rx", "ry", "fill", "stroke"],
    "line": ["x1", "y1", "x2", "y2", "fill", "stroke"],
    "polyline": ["points", "fill", "stroke"],
    "polygon": ["points", "fill", "stroke"],
    "ellipse": ["cx", "cy", "rx", "ry", "fill", "stroke"],
}


def _strip_leading_version_heading(html_text: str, version: str) -> str:
    """去掉开头与版本号重复的 h1。

    弹窗顶部已经显示版本名和日期，正文第一行往往是 GitHub 自动加的
    `<h1>v1.4.0 (2026/11/22)</h1>`，留着就是同一句话出现两遍。
    """
    if not html_text or not version:
        return html_text

    soup = BeautifulSoup(html_text, "html.parser")
    for child in soup.find_all(True):
        if child.name != "h1":
            break
        if version in child.get_text(" ", strip=True):
            child.decompose()
            break
        break
    return str(soup)


def _set_link_target(html_text: str) -> str:
    """说明里的链接一律新窗口打开，并断开 opener。"""
    soup = BeautifulSoup(html_text, "html.parser")
    for anchor in soup.find_all("a", href=True):
        anchor["target"] = "_blank"
        anchor["rel"] = ["noopener", "noreferrer"]
    return _restore_svg_attr_case(str(soup))


# html.parser 会把属性名小写化，而 SVG 的属性名区分大小写——`viewbox` 小写后图标
# 的坐标系失效，图形会按原始坐标（16×16）铺开。这里把用到的几个还原回去。
_SVG_ATTR_CASE = {"viewbox": "viewBox", "preserveaspectratio": "preserveAspectRatio"}


def _restore_svg_attr_case(html_text: str) -> str:
    for lower, camel in _SVG_ATTR_CASE.items():
        html_text = re.sub(rf"\b{lower}=", f"{camel}=", html_text, flags=re.IGNORECASE)
    return html_text


def _sanitize(html: str, version: str = "") -> str:
    """清洗 release 说明 HTML：Atom 里已是渲染好的 HTML，Markdown 路径先转 HTML。

    `strip=True` 很关键：bleach 默认把不认识的标签转义成文字，弹窗里就会看到
    `<svg>`、`<details>` 这类源码。这里让它们被丢弃、只保留正文文字。
    """
    if not html:
        return ""
    cleaned = bleach.clean(html, RELEASE_TAGS, RELEASE_ATTRS, strip=True)
    cleaned = _strip_leading_version_heading(cleaned, normalize_version(version))
    return _set_link_target(cleaned)


# ── Markdown 路径（API 回退）的预处理 ──
# Atom feed 里的 HTML 是 GitHub 渲染好的，什么都不用做；REST API 只给 Markdown
# 原文，需要自己补上 GitHub 的几个约定，否则回退时排版会明显变差。

_ALERT_TITLES = {
    "note": "Note",
    "tip": "Tip",
    "important": "Important",
    "warning": "Warning",
    "caution": "Caution",
}
_ALERT_HEADER_RE = re.compile(
    r"^>\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.IGNORECASE
)
_DETAILS_TAG_RE = re.compile(r"<details\b(?![^>]*\bmarkdown=)", re.IGNORECASE)


def _expand_alerts(markdown_text: str) -> str:
    """把 `> [!TIP]` 引用块转成 GitHub 风格的告警块（markdown-alert）。"""
    lines = markdown_text.split("\n")
    output = []
    index = 0
    while index < len(lines):
        header = _ALERT_HEADER_RE.match(lines[index].strip())
        if not header:
            output.append(lines[index])
            index += 1
            continue

        kind = header.group(1).lower()
        index += 1
        body = []
        while index < len(lines) and lines[index].lstrip().startswith(">"):
            body.append(re.sub(r"^\s*>\s?", "", lines[index], count=1))
            index += 1

        # markdown="1" 让 md_in_html 把块内内容按 Markdown 处理，清洗时会被剥掉
        output.append(
            f'<div class="markdown-alert markdown-alert-{kind}" markdown="1">'
        )
        output.append(f'<p class="markdown-alert-title">{_ALERT_TITLES[kind]}</p>')
        output.append("")
        output.extend(body)
        output.append("")
        output.append("</div>")
    return "\n".join(output)


def _mark_markdown_blocks(markdown_text: str) -> str:
    """给裸 `<details>` 补 `markdown="1"`，让折叠块里的 Markdown 也被渲染。"""
    return _DETAILS_TAG_RE.sub('<details markdown="1"', markdown_text)


def _release_renderer():
    return markdown.Markdown(
        extensions=["fenced_code", "nl2br", "tables", "md_in_html"]
    )


def _parse_atom(xml_text: str):
    entry = ET.fromstring(xml_text).find("atom:entry", _ATOM_NS)
    if entry is None:
        return None

    link = entry.find("atom:link[@rel='alternate']", _ATOM_NS)
    url = (link.get("href") or "").strip() if link is not None else ""
    title = (entry.findtext("atom:title", "", _ATOM_NS) or "").strip()
    # 条目标题就是 release 名（v1.3.4），链接末段才是 tag
    tag = url.rstrip("/").rsplit("/", 1)[-1] if url else ""

    version = normalize_version(tag or title)
    return {
        "version": version,
        "name": title or tag,
        "html": _sanitize(
            entry.findtext("atom:content", "", _ATOM_NS) or "", version=version
        ),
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
        from bookmarks.templatetags.shared import markdown_to_html

        # API 给的是 Markdown 原文，先按 Markdown 渲染，再用同一份展示型白名单清洗，
        # 这样正文里手写的 details/summary、表格、告警块、内联 SVG 也能正常生效。
        html = _sanitize(
            markdown_to_html(
                _mark_markdown_blocks(_expand_alerts(body)),
                tags=RELEASE_TAGS,
                attrs=RELEASE_ATTRS,
                renderer=_release_renderer(),
            ),
            version=normalize_version(tag),
        )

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
