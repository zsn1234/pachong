#!/usr/bin/env python3
"""
Extract structured information from arbitrary web pages (stdlib + optional BeautifulSoup).

Strategies (merged by score):
  - Open Graph / Twitter Card / standard meta
  - JSON-LD (schema.org Article, VideoObject, ItemList, NewsArticle, …)
  - HTML tables (header row + data rows with links)
  - CMS / list heuristics (WordPress, article cards, repeated link blocks)
  - RSS/Atom feed discovery (fetch first feed if found)
  - Embedded application/json scripts
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

try:
    from bs4 import BeautifulSoup

    _HAS_BS4 = True
except ImportError:
    BeautifulSoup = None  # type: ignore
    _HAS_BS4 = False

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.I)
_META_RE = re.compile(
    r'<meta\s+[^>]*(?:property|name)=["\']([^"\']+)["\'][^>]*content=["\']([^"\']*)["\'][^>]*/?>',
    re.I,
)
_META_RE2 = re.compile(
    r'<meta\s+[^>]*content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']([^"\']+)["\'][^>]*/?>',
    re.I,
)
_JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)
_TITLE_RE = re.compile(r"<title[^>]*>([^<]+)</title>", re.I | re.S)
_LINK_FEED_RE = re.compile(
    r'<link[^>]+rel=["\'](?:alternate)["\'][^>]+type=["\'](?:application/rss\+xml|application/atom\+xml)["\'][^>]*>',
    re.I,
)
_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.I | re.S)
_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
_TH_TD_RE = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.I | re.S)
_TAG_STRIP = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


@dataclass
class WebPageItem:
    title: str
    url: str = ""
    description: str = ""
    image: str = ""
    source: str = "unknown"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "description": self.description,
            "image": self.image,
            "source": self.source,
            "extra": self.extra,
        }


@dataclass
class WebMedia:
    kind: str  # image | video
    url: str
    title: str = ""
    alt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "url": self.url,
            "title": self.title,
            "alt": self.alt,
        }


@dataclass
class WebTable:
    caption: str = ""
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    source: str = "table"

    def to_dict(self) -> dict[str, Any]:
        return {
            "caption": self.caption,
            "headers": self.headers,
            "rows": self.rows,
            "source": self.source,
        }


@dataclass
class WebExtractResult:
    input_url: str
    final_url: str = ""
    title: str = ""
    description: str = ""
    site_name: str = ""
    language: str = ""
    open_graph: dict[str, str] = field(default_factory=dict)
    items: list[WebPageItem] = field(default_factory=list)
    tables: list[WebTable] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    feed_url: str = ""
    article_text: str = ""
    images: list[WebMedia] = field(default_factory=list)
    videos: list[WebMedia] = field(default_factory=list)
    fetch_engine: str = ""

    def to_dict(
        self,
        *,
        report_format: str = "txt",
        max_body_chars: int = 12_000,
    ) -> dict[str, Any]:
        cards = [_item_as_card(i) for i in self.items]
        for img in self.images:
            cards.append(_media_as_card(img))
        for vid in self.videos:
            cards.append(_media_as_card(vid))
        return {
            "ok": True,
            "input_url": self.input_url,
            "final_url": self.final_url,
            "title": self.title,
            "description": self.description,
            "site_name": self.site_name,
            "language": self.language,
            "open_graph": self.open_graph,
            "article_text": self.article_text,
            "images": [m.to_dict() for m in self.images],
            "videos": [m.to_dict() for m in self.videos],
            "items": [i.to_dict() for i in self.items],
            "tables": [t.to_dict() for t in self.tables],
            "methods": self.methods,
            "errors": self.errors,
            "feed_url": self.feed_url,
            "fetch_engine": self.fetch_engine or "",
            "report": format_web_report(
                self,
                report_format=report_format,
                max_body_chars=max_body_chars,
            ),
            "homepage_items": cards,
            "kind": "web",
        }


def _item_as_card(item: WebPageItem) -> dict[str, Any]:
    """Shape compatible with Bilibili list UI (no bvid)."""
    return {
        "title": item.title,
        "url": item.url,
        "description": item.description,
        "cover": item.image,
        "source": item.source,
        "bvid": "",
        "play": 0,
        "like": 0,
        "owner_name": item.extra.get("author", "") or item.source,
        "created_label": item.extra.get("date", ""),
    }


def _media_as_card(media: WebMedia) -> dict[str, Any]:
    label = "图片" if media.kind == "image" else "视频"
    return {
        "title": media.title or media.alt or label,
        "url": media.url,
        "description": media.alt,
        "cover": media.url if media.kind == "image" else "",
        "source": media.kind,
        "bvid": "",
        "play": 0,
        "like": 0,
        "owner_name": label,
        "created_label": "",
    }


_ARTICLE_SELECTORS = (
    "#content_views",
    "#article_content",
    "#js_content",
    ".article-content",
    ".blog-content-box",
    ".markdown-body",
    "#article-detail",
    ".RichContent",
    ".Post-RichText",
    ".post_article",
    ".entry-content",
    ".post-content",
    "article",
    "[role='article']",
    "main",
)

_SKIP_IMG_RE = re.compile(
    r"(avatar|icon|logo|emoji|spacer|pixel|1x1|blank\.|loading\.|lazy-load)",
    re.I,
)
_FILE_EXT_RE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|mp4|mkv|webm)(\?|$)", re.I)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.I)


def _strip_html(fragment: str) -> str:
    t = _TAG_STRIP.sub(" ", fragment or "")
    return _WS.sub(" ", t).strip()


def _abs_url(base: str, href: str) -> str:
    h = (href or "").strip()
    if not h or h.startswith("#") or h.lower().startswith("javascript:"):
        return ""
    return urllib.parse.urljoin(base, h)


def _encode_request_url(url: str) -> str:
    """Percent-encode path/query so urllib on Windows accepts non-ASCII."""
    p = urllib.parse.urlsplit(url.strip())
    path = urllib.parse.quote(p.path, safe="/%")
    if p.query:
        pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        query = urllib.parse.urlencode(pairs, encoding="utf-8", errors="strict")
    else:
        query = ""
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, query, p.fragment))


def fetch_url(
    url: str,
    cookie: str | None = None,
    *,
    timeout: float = 25.0,
    max_bytes: int = 2_500_000,
    fetch_mode: str = "auto",
) -> tuple[str, str]:
    """Fetch HTML; uses Scrapling when installed (see ``fetch_mode``)."""
    from scrapling_fetch import FetchConfig, fetch_page_html

    fr = fetch_page_html(
        url,
        cookie,
        FetchConfig(mode=fetch_mode, timeout=timeout, max_bytes=max_bytes),
    )
    return fr.final_url, fr.html


def extract_meta_tags(html: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for m in _META_RE.finditer(html):
        meta[m.group(1).lower()] = m.group(2).strip()
    for m in _META_RE2.finditer(html):
        meta[m.group(2).lower()] = m.group(1).strip()
    return meta


def extract_open_graph(meta: dict[str, str], html: str) -> dict[str, str]:
    og: dict[str, str] = {}
    for k, v in meta.items():
        if k.startswith("og:") or k.startswith("twitter:") or k in (
            "description",
            "keywords",
            "author",
        ):
            og[k] = v
    tm = _TITLE_RE.search(html)
    if tm and "og:title" not in og:
        og["title"] = _strip_html(tm.group(1))
    return og


def _parse_json_ld_objects(html: str) -> list[Any]:
    out: list[Any] = []
    for m in _JSONLD_RE.finditer(html):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            out.extend(data)
        else:
            out.append(data)
    return out


def _items_from_json_ld(obj: Any, base_url: str) -> list[WebPageItem]:
    items: list[WebPageItem] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            t = node.get("@type") or node.get("type")
            types = t if isinstance(t, list) else [t] if t else []
            type_str = " ".join(str(x).lower() for x in types if x)
            name = str(node.get("name") or node.get("headline") or "").strip()
            url = str(node.get("url") or node.get("@id") or "").strip()
            desc = str(node.get("description") or "").strip()
            img = node.get("image")
            image = ""
            if isinstance(img, str):
                image = img
            elif isinstance(img, dict):
                image = str(img.get("url", ""))
            elif isinstance(img, list) and img:
                first = img[0]
                image = first if isinstance(first, str) else str((first or {}).get("url", ""))

            if name and any(
                x in type_str
                for x in (
                    "article",
                    "newsarticle",
                    "blogposting",
                    "videoobject",
                    "product",
                    "listitem",
                    "webpage",
                )
            ):
                items.append(
                    WebPageItem(
                        title=name[:500],
                        url=_abs_url(base_url, url),
                        description=desc[:2000],
                        image=_abs_url(base_url, image),
                        source="json-ld",
                        extra={"@type": type_str},
                    )
                )
            for key in ("itemListElement", "hasPart", "mainEntity", "graph", "@graph"):
                if key in node:
                    walk(node[key])
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(obj)
    return items


def _extract_tables_regex(html: str, base_url: str, *, max_tables: int = 5) -> list[WebTable]:
    tables: list[WebTable] = []
    for tm in _TABLE_RE.finditer(html):
        if len(tables) >= max_tables:
            break
        block = tm.group(1)
        rows_raw = _TR_RE.findall(block)
        if len(rows_raw) < 2:
            continue
        parsed_rows: list[list[str]] = []
        for tr in rows_raw:
            cells = [_strip_html(c) for c in _TH_TD_RE.findall(tr)]
            if cells and any(cells):
                parsed_rows.append(cells)
        if len(parsed_rows) < 2:
            continue
        headers = parsed_rows[0]
        data = parsed_rows[1:]
        if len(headers) < 2:
            continue
        tables.append(WebTable(headers=headers, rows=data[:80], source="html-table"))
    return tables


def _extract_tables_bs4(soup: Any, base_url: str, *, max_tables: int = 8) -> list[WebTable]:
    tables: list[WebTable] = []
    for tbl in soup.find_all("table")[:max_tables]:
        caption = ""
        cap = tbl.find("caption")
        if cap:
            caption = cap.get_text(" ", strip=True)
        rows_el = tbl.find_all("tr")
        if len(rows_el) < 2:
            continue
        parsed: list[list[str]] = []
        for tr in rows_el:
            cells = tr.find_all(["th", "td"])
            row = [c.get_text(" ", strip=True) for c in cells]
            if row and any(row):
                parsed.append(row)
        if len(parsed) < 2 or len(parsed[0]) < 2:
            continue
        tables.append(
            WebTable(
                caption=caption,
                headers=parsed[0],
                rows=parsed[1:80],
                source="html-table",
            )
        )
    return tables


def _table_row_items(table: WebTable, base_url: str) -> list[WebPageItem]:
    items: list[WebPageItem] = []
    url_col = -1
    title_col = 0
    for i, h in enumerate(table.headers):
        hl = h.lower()
        if any(x in hl for x in ("链接", "url", "link", "href", "地址")):
            url_col = i
        if any(x in hl for x in ("标题", "title", "名称", "name", "视频")):
            title_col = i
    for row in table.rows:
        if len(row) <= max(title_col, url_col):
            continue
        title = row[title_col] if title_col < len(row) else row[0]
        link = ""
        if url_col >= 0 and url_col < len(row):
            m = _HREF_RE.search(row[url_col]) or re.search(r"https?://\S+", row[url_col])
            if m:
                link = m.group(1) if m.lastindex else m.group(0)
            else:
                link = row[url_col].strip()
        link = _abs_url(base_url, link)
        if not title.strip():
            continue
        items.append(
            WebPageItem(
                title=title.strip()[:500],
                url=link,
                description=" | ".join(row[:6])[:300],
                source="table-row",
            )
        )
    return items


_CMS_SELECTORS: list[tuple[str, str]] = [
    ("wordpress", "article .entry-title a, article h2 a, .post-title a, h2.entry-title a"),
    ("wordpress", "article a[rel=bookmark]"),
    ("ghost", "article.post-card a.post-card-title, .post-card-title"),
    ("medium", "article h2 a, article h3 a"),
    ("generic-article", "article h2 a, article h3 a, article .title a"),
    ("card-list", ".card a[href], .item a[href], .list-item a[href], li.news-item a"),
    ("headline", "h2 a[href], h3 a[href], .headline a[href]"),
]


def _extract_cms_bs4(soup: Any, base_url: str, *, limit: int = 60) -> list[WebPageItem]:
    items: list[WebPageItem] = []
    seen: set[str] = set()
    for cms, selector in _CMS_SELECTORS:
        if len(items) >= limit:
            break
        try:
            nodes = soup.select(selector)
        except Exception:
            continue
        for a in nodes:
            href = a.get("href") or ""
            url = _abs_url(base_url, href)
            if not url or url in seen:
                continue
            title = a.get_text(" ", strip=True)
            if not title or len(title) < 2:
                continue
            seen.add(url)
            items.append(
                WebPageItem(
                    title=title[:500],
                    url=url,
                    source=f"cms:{cms}",
                )
            )
            if len(items) >= limit:
                break
    return items


def _extract_links_regex(html: str, base_url: str, *, limit: int = 40) -> list[WebPageItem]:
    """Fallback: prominent h2/h3 links."""
    items: list[WebPageItem] = []
    seen: set[str] = set()
    for pat in (
        r"<h2[^>]*>\s*<a[^>]+href=['\"]([^'\"]+)['\"][^>]*>([^<]+)</a>",
        r"<h3[^>]*>\s*<a[^>]+href=['\"]([^'\"]+)['\"][^>]*>([^<]+)</a>",
    ):
        for m in re.finditer(pat, html, re.I | re.S):
            url = _abs_url(base_url, m.group(1))
            title = _strip_html(m.group(2))
            if not url or not title or url in seen:
                continue
            seen.add(url)
            items.append(WebPageItem(title=title[:500], url=url, source="headline-regex"))
            if len(items) >= limit:
                return items
    return items


def _discover_feed_url(html: str, base_url: str) -> str:
    for m in re.finditer(r"<link[^>]+>", html, re.I):
        tag = m.group(0)
        if "alternate" not in tag.lower():
            continue
        if "rss" not in tag.lower() and "atom" not in tag.lower():
            continue
        hm = re.search(r'href=["\']([^"\']+)["\']', tag, re.I)
        if hm:
            return _abs_url(base_url, hm.group(1))
    return ""


def _parse_feed_xml(xml_text: str, base_url: str, *, limit: int = 40) -> list[WebPageItem]:
    items: list[WebPageItem] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    # RSS 2.0
    for it in root.findall(".//item")[:limit]:
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = (it.findtext("description") or "").strip()
        if title:
            items.append(
                WebPageItem(
                    title=title[:500],
                    url=_abs_url(base_url, link),
                    description=_strip_html(desc)[:1000],
                    source="rss",
                )
            )
    if items:
        return items
    # Atom
    for entry in root.findall(".//atom:entry", ns)[:limit]:
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link", ns)
        link = link_el.get("href", "") if link_el is not None else ""
        summary = (entry.findtext("atom:summary", default="", namespaces=ns) or "").strip()
        if title:
            items.append(
                WebPageItem(
                    title=title[:500],
                    url=_abs_url(base_url, link),
                    description=summary[:1000],
                    source="atom",
                )
            )
    return items


def _pick_article_root(soup: Any) -> Any | None:
    """Pick the DOM node with the longest article-like text."""
    best: Any | None = None
    best_len = 0
    for sel in _ARTICLE_SELECTORS:
        try:
            nodes = soup.select(sel)
        except Exception:
            nodes = []
        for el in nodes:
            text = el.get_text("\n", strip=True)
            n = len(text)
            if n > best_len:
                best_len = n
                best = el
    if best is not None and best_len >= 80:
        return best
    return None


def _normalize_img_url(base: str, src: str) -> str:
    s = (src or "").strip()
    if not s or s.startswith("data:"):
        return ""
    return _abs_url(base, s)


def extract_article_body(
    soup: Any,
    base_url: str,
    *,
    page_title: str = "",
) -> tuple[str, list[WebMedia], list[WebMedia], list[WebPageItem]]:
    """
    Extract main article plaintext, inline images/videos, and file/download links.
    """
    root = _pick_article_root(soup)
    if root is None:
        return "", [], [], []

    text = root.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    images: list[WebMedia] = []
    videos: list[WebMedia] = []
    file_items: list[WebPageItem] = []
    seen_img: set[str] = set()
    seen_vid: set[str] = set()
    seen_file: set[str] = set()

    for img in root.find_all("img"):
        src = _normalize_img_url(
            base_url,
            img.get("src")
            or img.get("data-src")
            or img.get("data-original")
            or img.get("data-lazy-src")
            or img.get("data-original-src")
            or img.get("data-url")
            or "",
        )
        if not src and img.get("data-srcset"):
            first = str(img.get("data-srcset") or "").split(",")[0].strip().split()[0]
            src = _normalize_img_url(base_url, first)
        if not src or src in seen_img:
            continue
        alt = str(img.get("alt", "") or "").strip()
        if _SKIP_IMG_RE.search(src) or _SKIP_IMG_RE.search(alt):
            continue
        w = str(img.get("width", "") or "")
        h = str(img.get("height", "") or "")
        if w.isdigit() and h.isdigit() and int(w) < 32 and int(h) < 32:
            continue
        seen_img.add(src)
        images.append(
            WebMedia(
                kind="image",
                url=src,
                title=alt or page_title,
                alt=alt,
            )
        )

    for vid in root.find_all("video"):
        src = _normalize_img_url(base_url, vid.get("src") or "")
        if not src:
            for src_el in vid.find_all("source"):
                src = _normalize_img_url(base_url, src_el.get("src") or "")
                if src:
                    break
        if src and src not in seen_vid:
            seen_vid.add(src)
            videos.append(WebMedia(kind="video", url=src, title=page_title))

    for iframe in root.find_all("iframe"):
        src = _normalize_img_url(base_url, iframe.get("src") or "")
        if not src or src in seen_vid:
            continue
        low = src.lower()
        if any(
            x in low
            for x in (
                "youtube.com",
                "youtu.be",
                "bilibili.com",
                "player.",
                "v.qq.com",
                "youku.com",
            )
        ):
            seen_vid.add(src)
            videos.append(WebMedia(kind="video", url=src, title=page_title, alt="iframe"))

    def _add_file_link(href: str, label: str) -> None:
        if not href or href in seen_file:
            return
        if not (_FILE_EXT_RE.search(href) or "download.csdn.net" in href.lower()):
            return
        seen_file.add(href)
        file_items.append(
            WebPageItem(
                title=(label or href)[:500],
                url=href,
                description="附件/下载链接",
                source="attachment",
            )
        )

    for a in root.find_all("a", href=True):
        href = _abs_url(base_url, a.get("href") or "")
        label = a.get_text(" ", strip=True) or href
        _add_file_link(href, label)

    for m in _URL_IN_TEXT_RE.finditer(text):
        href = m.group(0).rstrip(".,;:)\"'")
        _add_file_link(href, href)

    return text, images, videos, file_items


def _dedupe_items(items: list[WebPageItem], *, limit: int) -> list[WebPageItem]:
    out: list[WebPageItem] = []
    seen: set[str] = set()
    for it in items:
        key = it.url or it.title
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
        if len(out) >= limit:
            break
    return out


def _extract_body_from_html(
    result: WebExtractResult,
    html: str,
    cookie: str | None,
    *,
    limit: int,
    fetch_feed: bool,
    rich_mode: bool,
    fetch_mode: str = "auto",
) -> None:
    """Parse HTML into ``result`` (mutates result)."""
    meta = extract_meta_tags(html)
    og = extract_open_graph(meta, html)
    result.open_graph = og
    result.title = og.get("og:title") or og.get("twitter:title") or og.get("title") or ""
    result.description = (
        og.get("og:description") or og.get("twitter:description") or og.get("description") or ""
    )
    result.site_name = og.get("og:site_name", "")
    result.language = meta.get("og:locale") or meta.get("language", "")

    if not result.title:
        tm = _TITLE_RE.search(html)
        if tm:
            result.title = _strip_html(tm.group(1))

    all_items: list[WebPageItem] = []

    for blob in _parse_json_ld_objects(html):
        all_items.extend(_items_from_json_ld(blob, result.final_url))
    if all_items:
        result.methods.append("json-ld")

    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        article_text, article_imgs, article_vids, file_links = extract_article_body(
            soup,
            result.final_url,
            page_title=result.title,
        )
        min_body = 40 if rich_mode else 60
        if article_text and len(article_text) >= min_body:
            result.article_text = article_text
            result.images = article_imgs[:100] if rich_mode else article_imgs
            result.videos = article_vids
            all_items.extend(file_links)
            result.methods.append("article-body")
            if article_imgs:
                result.methods.append("article-images")
            if article_vids:
                result.methods.append("article-videos")
        result.tables.extend(_extract_tables_bs4(soup, result.final_url))
        if not result.article_text:
            all_items.extend(_extract_cms_bs4(soup, result.final_url, limit=limit))
            if any(i.source.startswith("cms:") for i in all_items):
                result.methods.append("cms-heuristic")
    else:
        result.tables.extend(_extract_tables_regex(html, result.final_url))
        all_items.extend(_extract_links_regex(html, result.final_url, limit=limit))
        result.errors.append("未安装 beautifulsoup4，表格/CMS 解析能力受限（pip install beautifulsoup4）")

    if result.tables:
        result.methods.append("html-table")
        for tbl in result.tables[:3]:
            all_items.extend(_table_row_items(tbl, result.final_url))

    if fetch_feed:
        feed_url = _discover_feed_url(html, result.final_url)
        if feed_url:
            result.feed_url = feed_url
            try:
                _, feed_xml = fetch_url(
                    feed_url,
                    cookie,
                    timeout=15.0,
                    max_bytes=1_500_000,
                    fetch_mode=fetch_mode,
                )
                feed_items = _parse_feed_xml(feed_xml, result.final_url, limit=limit)
                if feed_items:
                    all_items = feed_items + all_items
                    result.methods.append("rss/atom")
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
                result.errors.append(f"订阅源抓取: {e}")

    # On article pages, drop json-ld list rows (metadata duplicate of title/body)
    if result.article_text:
        all_items = [i for i in all_items if i.source != "json-ld"]
        desc = (result.description or "").strip()
        if desc:
            if len(desc) > len(result.article_text):
                result.article_text = desc + "\n\n" + result.article_text
            elif rich_mode and desc not in result.article_text:
                result.article_text = desc + "\n\n" + result.article_text
    elif rich_mode and result.description and len(result.description) >= 120:
        result.article_text = result.description.strip()

    result.items = _dedupe_items(all_items, limit=limit)

    if og and not result.methods:
        result.methods.append("open-graph")

    if not result.items and not result.title and not result.article_text:
        result.errors.append("未能提取到标题或列表；页面可能需 JavaScript 渲染或登录。")


def _reset_parse_fields(result: WebExtractResult) -> None:
    result.title = ""
    result.description = ""
    result.site_name = ""
    result.language = ""
    result.open_graph = {}
    result.items = []
    result.tables = []
    result.methods = []
    result.feed_url = ""
    result.article_text = ""
    result.images = []
    result.videos = []


def extract_web_page(
    url: str,
    cookie: str | None = None,
    *,
    limit: int = 50,
    fetch_feed: bool = True,
    rich_mode: bool = False,
    fetch_mode: str = "auto",
    dynamic_fallback: bool = False,
) -> WebExtractResult:
    """Main entry: extract metadata + list items from any HTTP(S) page."""
    from scrapling_fetch import FetchConfig, fetch_page_html, scrapling_fetchers_available

    result = WebExtractResult(input_url=url.strip())
    if not result.input_url:
        result.errors.append("URL 为空")
        return result

    if not re.match(r"^https?://", result.input_url, re.I):
        result.input_url = "https://" + result.input_url.lstrip("/")

    min_fb = 200 if rich_mode else 120
    cfg = FetchConfig(
        mode=fetch_mode or "auto",
        dynamic_fallback=dynamic_fallback,
        min_body_for_fallback=min_fb,
    )

    try:
        fr = fetch_page_html(result.input_url, cookie, cfg)
        result.final_url = fr.final_url
        result.fetch_engine = fr.engine
        for note in fr.notes:
            if note and note not in result.errors:
                result.errors.append(note)
        html = fr.html
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        result.errors.append(f"页面抓取失败: {e}")
        return result
    except RuntimeError as e:
        result.errors.append(str(e))
        return result

    _extract_body_from_html(
        result,
        html,
        cookie,
        limit=limit,
        fetch_feed=fetch_feed,
        rich_mode=rich_mode,
        fetch_mode=cfg.mode,
    )

    body_len = len((result.article_text or "").strip())
    if (
        dynamic_fallback
        and body_len < min_fb
        and scrapling_fetchers_available()
        and cfg.mode not in ("dynamic", "stealth")
    ):
        try:
            br_cfg = FetchConfig(
                mode="dynamic",
                timeout=max(cfg.timeout, 35.0),
                max_bytes=cfg.max_bytes,
            )
            br = fetch_page_html(result.input_url, cookie, br_cfg)
            prev_engine = result.fetch_engine
            _reset_parse_fields(result)
            result.final_url = br.final_url
            result.fetch_engine = br.engine
            result.errors.append(
                f"正文过短({body_len}字)，已用浏览器重抓（原: {prev_engine}）"
            )
            _extract_body_from_html(
                result,
                br.html,
                cookie,
                limit=limit,
                fetch_feed=False,
                rich_mode=rich_mode,
                fetch_mode="dynamic",
            )
        except Exception as e:
            result.errors.append(f"浏览器回退失败: {e}")

    return result


def format_web_report(
    result: WebExtractResult,
    *,
    max_body_chars: int = 12_000,
    report_format: str = "txt",
) -> str:
    fmt = (report_format or "txt").strip().lower()
    if fmt == "md":
        return _format_web_report_md(result, max_body_chars=max_body_chars)
    lines = [
        "=== 网页提取报告 ===",
        f"输入: {result.input_url}",
        f"最终: {result.final_url or result.input_url}",
        "",
    ]
    if result.fetch_engine:
        lines.append(f"抓取引擎: {result.fetch_engine}")
    if result.title:
        lines.append(f"标题: {result.title}")
    if result.site_name:
        lines.append(f"站点: {result.site_name}")
    if result.description:
        lines.append(f"摘要: {result.description[:800]}")
    if result.methods:
        lines.append(f"提取方式: {', '.join(result.methods)}")
    if result.feed_url:
        lines.append(f"订阅源: {result.feed_url}")
    lines.append("")

    if result.open_graph:
        lines.append("【Open Graph / Meta】")
        for k in sorted(result.open_graph.keys())[:20]:
            v = result.open_graph[k]
            if v:
                lines.append(f"  {k}: {v[:200]}")
        lines.append("")

    if result.article_text:
        lines.append("【正文】")
        body = result.article_text
        cap = max(2000, max_body_chars)
        if len(body) > cap:
            lines.append(body[:cap])
            lines.append(f"…（正文已截断，共 {len(body)} 字）")
        else:
            lines.append(body)
        lines.append("")

    img_cap = 80 if max_body_chars >= 30_000 else 30
    if result.images:
        lines.append(f"【图片】共 {len(result.images)} 张")
        for i, img in enumerate(result.images[:img_cap], 1):
            lines.append(f"[{i}] {img.alt or img.title or '图片'}")
            lines.append(f"    {img.url}")
        if len(result.images) > img_cap:
            lines.append(f"… 另有 {len(result.images) - img_cap} 张")
        lines.append("")

    if result.videos:
        lines.append(f"【视频/嵌入】共 {len(result.videos)} 个")
        for i, vid in enumerate(result.videos, 1):
            lines.append(f"[{i}] {vid.url}")
        lines.append("")

    if result.tables:
        lines.append(f"【HTML 表格】共 {len(result.tables)} 个")
        for ti, tbl in enumerate(result.tables[:3], 1):
            if tbl.caption:
                lines.append(f"  表{ti}: {tbl.caption}")
            lines.append(f"  列: {' | '.join(tbl.headers[:8])}")
            for row in tbl.rows[:8]:
                lines.append(f"    {' | '.join(str(c)[:40] for c in row[:8])}")
            if len(tbl.rows) > 8:
                lines.append(f"    … 另有 {len(tbl.rows) - 8} 行")
        lines.append("")

    if result.items:
        lines.append(f"【条目列表】共 {len(result.items)} 条")
        for i, it in enumerate(result.items[:40], 1):
            lines.append(f"[{i}] [{it.source}] {it.title}")
            if it.url:
                lines.append(f"    {it.url}")
            if it.description:
                lines.append(f"    {it.description[:120]}")
        if len(result.items) > 40:
            lines.append(f"… 另有 {len(result.items) - 40} 条")
        lines.append("")

    if result.errors:
        lines.append("【说明】")
        for e in result.errors:
            lines.append(f"  - {e}")

    return "\n".join(lines).rstrip() + "\n"


def _format_web_report_md(result: WebExtractResult, *, max_body_chars: int = 12_000) -> str:
    lines = [
        "# 网页提取报告",
        "",
        f"- **输入**: {result.input_url}",
        f"- **最终**: {result.final_url or result.input_url}",
    ]
    if result.fetch_engine:
        lines.append(f"- **抓取引擎**: `{result.fetch_engine}`")
    if result.title:
        lines.append(f"- **标题**: {result.title}")
    if result.site_name:
        lines.append(f"- **站点**: {result.site_name}")
    if result.description:
        lines.append(f"- **摘要**: {result.description[:800]}")
    if result.methods:
        lines.append(f"- **提取方式**: {', '.join(result.methods)}")
    if result.feed_url:
        lines.append(f"- **订阅源**: {result.feed_url}")
    lines.append("")

    if result.article_text:
        lines.append("## 正文")
        lines.append("")
        body = result.article_text
        cap = max(2000, max_body_chars)
        if len(body) > cap:
            lines.append(body[:cap])
            lines.append("")
            lines.append(f"*（正文已截断，共 {len(body)} 字）*")
        else:
            lines.append(body)
        lines.append("")

    if result.images:
        lines.append(f"## 图片（{len(result.images)}）")
        lines.append("")
        for i, img in enumerate(result.images[:40], 1):
            alt = img.alt or img.title or f"图片{i}"
            lines.append(f"![{alt}]({img.url})")
        lines.append("")

    if result.videos:
        lines.append(f"## 视频/嵌入（{len(result.videos)}）")
        lines.append("")
        for vid in result.videos[:20]:
            lines.append(f"- {vid.url}")
        lines.append("")

    if result.items:
        lines.append(f"## 条目列表（{len(result.items)}）")
        lines.append("")
        for i, it in enumerate(result.items[:30], 1):
            if it.url:
                lines.append(f"{i}. [{it.title}]({it.url})")
            else:
                lines.append(f"{i}. {it.title}")
        lines.append("")

    if result.errors:
        lines.append("## 说明")
        lines.append("")
        for e in result.errors:
            lines.append(f"- {e}")

    return "\n".join(lines).rstrip() + "\n"


def is_http_url(text: str) -> bool:
    s = text.strip()
    if re.match(r"^https?://", s, re.I):
        return True
    if s.startswith("www.") and " " not in s:
        return True
    return False


def is_bilibili_url(text: str) -> bool:
    try:
        from bilibili_link import looks_like_bilibili_url

        return looks_like_bilibili_url(text)
    except ImportError:
        return bool(re.search(r"bilibili\.com|b23\.tv", text, re.I)) or bool(
            re.search(r"\bBV[0-9A-Za-z]{10}\b", text, re.I)
        )
