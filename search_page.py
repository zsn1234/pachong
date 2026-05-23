#!/usr/bin/env python3
"""
Parse *search result pages* on major sites (step 1 of search-then-crawl).

Each function: open the site search URL → return (url, title, snippet) from SERP only.
Step 2 is batch_links / extract_web_page on those URLs.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from web_page_extract import DEFAULT_UA, fetch_url

try:
    from bs4 import BeautifulSoup

    _HAS_BS4 = True
except ImportError:
    BeautifulSoup = None  # type: ignore
    _HAS_BS4 = False


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str = ""
    platform: str = ""


def _search_url(platform: str, query: str) -> str:
    q = urllib.parse.quote(query.strip())
    templates = {
        "bing": f"https://www.bing.com/search?q={q}&ensearch=0",
        "bilibili": f"https://search.bilibili.com/all?keyword={q}",
        "csdn": f"https://so.csdn.net/so/search?q={q}&t=all&o=vip&s=0&l=&f=&p=1",
        "zhihu": f"https://www.zhihu.com/search?type=content&q={q}",
        "juejin": f"https://juejin.cn/search?query={q}",
        "segmentfault": f"https://segmentfault.com/search?q={q}",
        "github": f"https://github.com/search?q={q}&type=repositories",
    }
    key = platform.lower()
    if key in ("web", "ddg", "duckduckgo"):
        return f"https://html.duckduckgo.com/html/?q={q}"
    if key not in templates:
        raise ValueError(f"unsupported search platform: {platform}")
    return templates[key]


def _resolve_ddg_href(href: str) -> str:
    h = (href or "").strip()
    if h.startswith("//"):
        h = "https:" + h
    if "uddg=" in h:
        try:
            parsed = urllib.parse.urlparse(h)
            q = urllib.parse.parse_qs(parsed.query)
            target = q.get("uddg", [""])[0]
            if target:
                return urllib.parse.unquote(target)
        except (ValueError, IndexError):
            return ""
    if h.startswith("http"):
        return h
    return ""


def _dedupe_hits(hits: list[SearchHit]) -> list[SearchHit]:
    out: list[SearchHit] = []
    seen: set[str] = set()
    for h in hits:
        u = h.url.split("#")[0].rstrip("/")
        if not u or u in seen:
            continue
        seen.add(u)
        out.append(SearchHit(url=u, title=h.title, snippet=h.snippet, platform=h.platform))
    return out


def search_bing(
    query: str,
    cookie: str | None,
    *,
    limit: int = 30,
) -> tuple[list[SearchHit], str | None]:
    """Bing SERP → external article/video URLs."""
    url = _search_url("bing", query)
    try:
        final, html = fetch_url(url, cookie, timeout=22.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = []
    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a")
            if not a:
                continue
            link = (a.get("href") or "").strip()
            if not link.startswith("http"):
                continue
            title = a.get_text(" ", strip=True)
            cap = li.select_one(".b_caption p, p")
            snippet = cap.get_text(" ", strip=True) if cap else ""
            hits.append(SearchHit(url=link, title=title, snippet=snippet, platform="bing"))
    else:
        for m in re.finditer(
            r'<li class="b_algo"[^>]*>.*?<h2><a href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            re.I | re.S,
        ):
            link = m.group(1)
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            hits.append(SearchHit(url=link, title=title, platform="bing"))

    return _dedupe_hits(hits)[:limit], None


def _bilibili_hits_from_embedded_json(html: str) -> list[SearchHit]:
    """Parse __INITIAL_STATE__ / window.__pinia from Bilibili search HTML."""
    hits: list[SearchHit] = []
    for pat in (
        r"window\.__pinia\s*=\s*(\{.+?\})\s*;?\s*</script>",
        r"window\.__INITIAL_STATE__\s*=\s*(\{.+?\})\s*;?\s*</script>",
    ):
        m = re.search(pat, html, re.S)
        if not m:
            continue
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue

        def walk(node: object) -> None:
            if isinstance(node, dict):
                bvid = node.get("bvid") or node.get("BV")
                title = str(node.get("title") or node.get("name") or "").strip()
                if bvid and isinstance(bvid, str) and bvid.upper().startswith("BV"):
                    link = f"https://www.bilibili.com/video/{bvid}"
                    hits.append(
                        SearchHit(url=link, title=title or link, platform="bilibili")
                    )
                arc = node.get("arcurl") or node.get("uri")
                if isinstance(arc, str) and "/video/BV" in arc:
                    if arc.startswith("//"):
                        arc = "https:" + arc
                    hits.append(
                        SearchHit(url=arc.split("?")[0], title=title or arc, platform="bilibili")
                    )
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data)
        if hits:
            break
    return hits


def search_bilibili(
    query: str,
    cookie: str | None,
    *,
    limit: int = 30,
) -> tuple[list[SearchHit], str | None]:
    """Bilibili search page → video / column URLs with real titles."""
    url = _search_url("bilibili", query)
    try:
        _final, html = fetch_url(url, cookie, timeout=22.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = _bilibili_hits_from_embedded_json(html)
    seen: set[str] = {h.url for h in hits}

    for m in re.finditer(
        r'"title"\s*:\s*"([^"\\]+(?:\\.[^"\\]*)*)"\s*,\s*"bvid"\s*:\s*"(BV[0-9A-Za-z]{10})"',
        html,
    ):
        title = m.group(1).encode().decode("unicode_escape", errors="replace")
        bvid = m.group(2)
        link = f"https://www.bilibili.com/video/{bvid}"
        if link not in seen:
            seen.add(link)
            hits.append(SearchHit(url=link, title=title, platform="bilibili"))

    for m in re.finditer(
        r"https://www\.bilibili\.com/video/(BV[0-9A-Za-z]{10})",
        html,
        re.I,
    ):
        bvid = m.group(1)
        link = f"https://www.bilibili.com/video/{bvid}"
        if link in seen:
            continue
        seen.add(link)
        hits.append(SearchHit(url=link, title=f"视频 {bvid}", platform="bilibili"))

    for m in re.finditer(
        r"https://www\.bilibili\.com/read/cv(\d+)",
        html,
        re.I,
    ):
        link = f"https://www.bilibili.com/read/cv{m.group(1)}"
        if link in seen:
            continue
        seen.add(link)
        hits.append(SearchHit(url=link, title=f"专栏 cv{m.group(1)}", platform="bilibili"))

    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.select("a[href*='/video/BV'], a[href*='/read/cv']"):
            href = a.get("href") or ""
            if href.startswith("//"):
                href = "https:" + href
            if not href.startswith("http"):
                continue
            title = a.get_text(" ", strip=True) or a.get("title", "") or href
            if href not in seen:
                seen.add(href)
                hits.append(SearchHit(url=href, title=title, platform="bilibili"))

    return _dedupe_hits(hits)[:limit], None


def search_csdn(
    query: str,
    cookie: str | None,
    *,
    limit: int = 30,
) -> tuple[list[SearchHit], str | None]:
    """CSDN: try JSON search API, fallback HTML regex."""
    q = urllib.parse.quote(query.strip())
    api = (
        f"https://so.csdn.net/api/v3/search?"
        f"q={q}&t=all&p=1&s=0&tm=0&lv=-1&ft=0&l=&u=&platform=pc"
    )
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "application/json, text/plain, */*",
        "Referer": f"https://so.csdn.net/so/search?q={q}",
    }
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()

    hits: list[SearchHit] = []
    try:
        req = urllib.request.Request(api, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            raw = resp.read(800_000).decode("utf-8", errors="replace")
        data = json.loads(raw)
        items = []
        if isinstance(data, dict):
            inner = data.get("data") or data
            if isinstance(inner, dict):
                for key in ("list", "result_vos", "items", "data"):
                    if isinstance(inner.get(key), list):
                        items = inner[key]
                        break
        for it in items:
            if not isinstance(it, dict):
                continue
            link = str(it.get("url") or it.get("articleUrl") or it.get("link") or "")
            if not link.startswith("http"):
                link = "https://blog.csdn.net" + link if link.startswith("/") else ""
            title = str(it.get("title") or it.get("articleTitle") or "").strip()
            title = re.sub(r"<[^>]+>", "", title)
            desc = str(it.get("description") or it.get("digest") or "").strip()
            desc = re.sub(r"<[^>]+>", "", desc)
            if link and "/article/details/" in link:
                hits.append(SearchHit(url=link, title=title or link, snippet=desc, platform="csdn"))
    except Exception as api_err:
        url = _search_url("csdn", query)
        try:
            _final, html = fetch_url(url, cookie, timeout=20.0)
            for m in re.finditer(
                r"https://blog\.csdn\.net/[\w-]+/article/details/\d+",
                html,
                re.I,
            ):
                link = m.group(0)
                hits.append(SearchHit(url=link, title=link, platform="csdn"))
        except Exception as html_err:
            return [], f"csdn api: {api_err}; html: {html_err}"

    return _dedupe_hits(hits)[:limit], None


def search_zhihu(
    query: str,
    cookie: str | None,
    *,
    limit: int = 20,
) -> tuple[list[SearchHit], str | None]:
    url = _search_url("zhihu", query)
    try:
        _final, html = fetch_url(url, cookie, timeout=20.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = []
    for m in re.finditer(r"https://zhuanlan\.zhihu\.com/p/\d+", html):
        link = m.group(0)
        hits.append(SearchHit(url=link, title=link, platform="zhihu"))
    for m in re.finditer(r"https://www\.zhihu\.com/question/\d+", html):
        link = m.group(0)
        hits.append(SearchHit(url=link, title=link, platform="zhihu"))

    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a.get("href", "")
            if "zhuanlan.zhihu.com/p/" in href or "/question/" in href:
                if href.startswith("/"):
                    href = "https://www.zhihu.com" + href
                title = a.get_text(" ", strip=True)
                hits.append(SearchHit(url=href, title=title or href, platform="zhihu"))

    return _dedupe_hits(hits)[:limit], None


def search_juejin(
    query: str,
    cookie: str | None,
    *,
    limit: int = 20,
) -> tuple[list[SearchHit], str | None]:
    url = _search_url("juejin", query)
    try:
        _final, html = fetch_url(url, cookie, timeout=20.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = []
    for m in re.finditer(r"https://juejin\.cn/post/\d+", html):
        hits.append(SearchHit(url=m.group(0), title=m.group(0), platform="juejin"))
    return _dedupe_hits(hits)[:limit], None


def search_segmentfault(
    query: str,
    cookie: str | None,
    *,
    limit: int = 20,
) -> tuple[list[SearchHit], str | None]:
    url = _search_url("segmentfault", query)
    try:
        _final, html = fetch_url(url, cookie, timeout=20.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = []
    for m in re.finditer(r"https://segmentfault\.com/a/\d{8,}", html):
        hits.append(SearchHit(url=m.group(0), title=m.group(0), platform="segmentfault"))
    return _dedupe_hits(hits)[:limit], None


def search_duckduckgo(
    query: str,
    cookie: str | None,
    *,
    limit: int = 25,
) -> tuple[list[SearchHit], str | None]:
    url = _search_url("web", query)
    try:
        _final, html = fetch_url(url, cookie, timeout=25.0)
    except Exception as e:
        return [], str(e)

    hits: list[SearchHit] = []
    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for block in soup.select("div.result"):
            a = block.select_one("a.result__a")
            if not a:
                continue
            link = _resolve_ddg_href(a.get("href") or "")
            if not link:
                continue
            title = a.get_text(" ", strip=True)
            sn = block.select_one(".result__snippet")
            snippet = sn.get_text(" ", strip=True) if sn else ""
            hits.append(SearchHit(url=link, title=title, snippet=snippet, platform="web"))
    return _dedupe_hits(hits)[:limit], None


SEARCH_PAGE_HANDLERS: dict[str, Callable[..., tuple[list[SearchHit], str | None]]] = {
    "bing": search_bing,
    "bilibili": search_bilibili,
    "csdn": search_csdn,
    "zhihu": search_zhihu,
    "juejin": search_juejin,
    "segmentfault": search_segmentfault,
    "web": search_duckduckgo,
    "duckduckgo": search_duckduckgo,
    "ddg": search_duckduckgo,
}


def crawl_search_page(
    platform: str,
    query: str,
    cookie: str | None,
    *,
    limit: int = 30,
    sleep_s: float = 0.3,
) -> tuple[list[SearchHit], str | None]:
    """Step 1: fetch one site's search SERP and parse result links."""
    key = platform.strip().lower()
    if key == "github":
        return [], "github 搜索为仓库列表，请用 bing/web 获取文章链接"
    handler = SEARCH_PAGE_HANDLERS.get(key)
    if handler is None:
        return [], f"无搜索页解析器: {platform}"
    hits, err = handler(query, cookie, limit=limit)
    if sleep_s > 0:
        time.sleep(sleep_s)
    return hits, err
