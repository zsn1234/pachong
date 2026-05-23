#!/usr/bin/env python3
"""
Search-then-crawl pipeline (two phases):
  1) Open each site's search/SERP page → parse result links + titles (search_page.py)
  2) Enter each selected URL → extract article body (batch_links content_mode)

Example (模型 / LLM 相关):
  python search_collect.py --query "大模型 LoRA 微调" --platforms csdn,juejin,bilibili
  python search_collect.py --query "Transformer 原理" --top 30 --fetch -o reports/transformer.txt
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from batch_links import format_batch_report, run_batch
from discover_links import write_links_file
from search_page import SearchHit, crawl_search_page
from bilibili_video_copy import resolve_cookie_header

# platform id → search URL template ({query} = urllib-encoded)
SEARCH_TEMPLATES: dict[str, str] = {
    "csdn": "https://so.csdn.net/so/search?q={query}&t=all&o=vip&s=0&l=&f=&p=1",
    "juejin": "https://juejin.cn/search?query={query}",
    "zhihu": "https://www.zhihu.com/search?type=content&q={query}",
    "bilibili": "https://search.bilibili.com/all?keyword={query}",
    "github": "https://github.com/search?q={query}&type=repositories",
    "segmentfault": "https://segmentfault.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}",
}

# 站内搜索模板之外的特殊源
WEB_SEARCH_PLATFORMS = frozenset({"web", "duckduckgo", "ddg"})

ALL_SEARCH_PLATFORMS: tuple[str, ...] = (
    "web",
    "bilibili",
    "csdn",
    "juejin",
    "zhihu",
    "github",
    "segmentfault",
    "bing",
)

DEFAULT_PLATFORMS = ALL_SEARCH_PLATFORMS

_SKIP_URL_SUBSTR = (
    "/login",
    "/register",
    "/signup",
    "/download?",
    "javascript:",
    "doubleclick.net",
    "googleads",
)

# 标题噪声：与关键词同名但非主题内容（电影、球队、昵称等）
_NOISE_TITLE_RE = re.compile(
    r"电影|影视解说|麻将研究院|VS[\w\u4e00-\u9fff]*$|"
    r"超燃解说电影|黑色幽默喜剧|第一巴图鲁|宁王|吃鸡|无限进化|完结\]|战队",
    re.I,
)


@dataclass
class ScoredLink:
    url: str
    title: str
    score: float
    platform: str
    hub_url: str
    snippet: str = ""


@dataclass
class SearchCollectResult:
    query: str
    platforms: list[str]
    candidates: list[ScoredLink] = field(default_factory=list)
    selected: list[ScoredLink] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    ai_rejected: list[dict] = field(default_factory=list)
    crawl_plan: dict[str, Any] | None = None


def normalize_platforms(platforms: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in platforms:
        key = raw.strip().lower()
        if not key:
            continue
        if key in ("all", "*", "不限", "全部"):
            for p in ALL_SEARCH_PLATFORMS:
                if p not in seen:
                    seen.add(p)
                    out.append(p)
            continue
        if key in ("ddg",):
            key = "web"
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def build_search_url(platform: str, query: str) -> str:
    key = platform.strip().lower()
    if key in WEB_SEARCH_PLATFORMS:
        raise ValueError("web search uses discover_web_search()")
    tpl = SEARCH_TEMPLATES.get(key)
    if not tpl:
        known = sorted(set(SEARCH_TEMPLATES) | WEB_SEARCH_PLATFORMS | {"all"})
        raise ValueError(f"未知平台: {platform}，可选: {', '.join(known)}")
    q = urllib.parse.quote(query.strip())
    return tpl.format(query=q)


def _query_terms(query: str) -> list[str]:
    q = query.strip().lower()
    if not q:
        return []
    parts = re.split(r"[\s,，、/|]+", q)
    terms = [p for p in parts if len(p) >= 2]
    if q not in terms and len(q) >= 2:
        terms.insert(0, q)
    return terms


def _resolve_ddg_href(href: str) -> str:
    h = (href or "").strip()
    if not h:
        return ""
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
    if h.startswith("http://") or h.startswith("https://"):
        return h
    return ""


def is_noise_title(title: str, url: str = "") -> bool:
    t = f"{title} {url}"
    if _NOISE_TITLE_RE.search(t):
        return True
    if "《东北虎》" in title or "电影《东北虎》" in title:
        return True
    return False


def discover_web_search(
    query: str,
    cookie: str | None,
    *,
    limit: int = 40,
    sleep_s: float = 0.35,
) -> tuple[list[tuple[str, str]], str | None]:
    """DuckDuckGo HTML results — cross-site URLs with titles."""
    from web_page_extract import fetch_url

    q = urllib.parse.quote(query.strip())
    hub = f"https://html.duckduckgo.com/html/?q={q}"
    try:
        _final, html = fetch_url(hub, cookie, timeout=20.0)
    except Exception as e:
        return [], str(e)

    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for block in soup.select("div.result"):
            a = block.select_one("a.result__a")
            if not a:
                continue
            url = _resolve_ddg_href(a.get("href") or "")
            title = a.get_text(" ", strip=True)
            if not url or url in seen:
                continue
            if any(s in url.lower() for s in _SKIP_URL_SUBSTR):
                continue
            seen.add(url)
            pairs.append((url, title))
        if not pairs:
            for a in soup.select("a.result__a"):
                url = _resolve_ddg_href(a.get("href") or "")
                title = a.get_text(" ", strip=True)
                if url and url not in seen:
                    seen.add(url)
                    pairs.append((url, title))
    except ImportError:
        for m in re.finditer(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            re.I | re.S,
        ):
            url = _resolve_ddg_href(m.group(1))
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if url and url not in seen:
                seen.add(url)
                pairs.append((url, title))

    if sleep_s > 0:
        time.sleep(sleep_s)
    return pairs[:limit], None


def title_matches_query(query: str, title: str, url: str = "") -> bool:
    terms = _query_terms(query)
    if not terms:
        return True
    text = f"{title} {url}".lower()
    q_full = query.strip().lower()
    if q_full and q_full in text:
        return True
    return any(t in text for t in terms)


def content_matches_query(
    query: str,
    title: str,
    body: str,
    *,
    min_term_ratio: float = 0.5,
) -> bool:
    """Stricter than title-only: require keyword hits in title or body."""
    terms = _query_terms(query)
    if not terms:
        return True
    blob = f"{title} {body}".lower()
    q_full = query.strip().lower()
    if q_full and q_full in blob:
        return True
    hits = sum(1 for t in terms if t in blob)
    need = max(1, int(len(terms) * min_term_ratio + 0.999))
    if len(terms) == 1:
        need = 1
    return hits >= need


def score_link(
    query: str,
    url: str,
    label: str,
    *,
    from_web_search: bool = False,
    snippet: str = "",
) -> float:
    """Higher = more relevant to search query."""
    terms = _query_terms(query)
    if not terms:
        return 0.0
    snip = (snippet or "")[:500]
    text = f"{label} {snip} {url}".lower()
    score = 0.0
    q_full = query.strip().lower()
    if q_full and q_full in text:
        score += 6.0
    matched_title = False
    matched_snippet = False
    for t in terms:
        if t in text:
            score += 2.5
            matched_title = True
        if snip and t in snip.lower():
            score += 1.5
            matched_snippet = True
        if t in url.lower():
            score += 0.5
    if from_web_search and (matched_title or matched_snippet):
        score += 1.0
    if snip and len(snip) >= 80:
        score += min(2.0, len(snip) / 200.0)
    if not matched_title and not matched_snippet and not from_web_search:
        score *= 0.35
    if any(x in url.lower() for x in _SKIP_URL_SUBSTR):
        score -= 5.0
    return score


def search_and_collect(
    query: str,
    platforms: list[str],
    cookie: str | None,
    *,
    limit_per_platform: int = 60,
    min_score: float = 2.0,
    top: int = 50,
    sleep_s: float = 0.45,
    strict_relevance: bool = True,
    on_progress: Callable[[str, str, str], None] | None = None,
) -> SearchCollectResult:
    """
    Step 1 only: open each site's *search page*, parse SERP links, rank by relevance.
  Does not fetch article bodies (use collect_topic for step 2).
    """
    platforms = normalize_platforms(platforms)
    result = SearchCollectResult(query=query, platforms=platforms)
    all_scored: list[ScoredLink] = []

    for pi, plat in enumerate(platforms, 1):
        if on_progress:
            on_progress(f"serp[{pi}/{len(platforms)}]", plat, f"search:{query}")

        hits, err = crawl_search_page(
            plat,
            query,
            cookie,
            limit=limit_per_platform,
            sleep_s=0,
        )
        if err:
            result.errors.append(f"{plat}: {err}")
        if not hits and plat in WEB_SEARCH_PLATFORMS:
            labeled, err2 = discover_web_search(
                query,
                cookie,
                limit=limit_per_platform,
                sleep_s=0,
            )
            if err2:
                result.errors.append(f"{plat}-ddg: {err2}")
            hits = [
                SearchHit(url=u, title=t, snippet="", platform=plat) for u, t in labeled
            ]

        hub = f"search:{plat}:{query}"
        from_web = plat in WEB_SEARCH_PLATFORMS or plat == "bing"

        for hit in hits:
            label = hit.title
            if hit.snippet:
                label = f"{hit.title} — {hit.snippet[:120]}"
            url = hit.url
            if strict_relevance and not title_matches_query(
                query, hit.title, url
            ) and not title_matches_query(query, hit.snippet, url):
                continue
            if is_noise_title(hit.title, url):
                continue
            sc = score_link(
                query,
                url,
                hit.title,
                from_web_search=from_web,
                snippet=hit.snippet,
            )
            item = ScoredLink(
                url=url,
                title=hit.title or url,
                score=sc,
                platform=plat,
                hub_url=hub,
                snippet=hit.snippet or "",
            )
            result.candidates.append(item)
            if sc >= min_score:
                all_scored.append(item)

        if sleep_s > 0:
            time.sleep(sleep_s)

    # global dedupe by URL, keep best score
    best: dict[str, ScoredLink] = {}
    for item in all_scored:
        prev = best.get(item.url)
        if prev is None or item.score > prev.score:
            best[item.url] = item
    ranked = sorted(best.values(), key=lambda x: (-x.score, x.platform, x.url))
    result.selected = ranked[:top] if top > 0 else ranked
    return result


def format_search_preview_report(query: str, result: SearchCollectResult) -> str:
    """Phase-1 only: SERP links without page bodies."""
    lines = [
        "=== 关键词搜索 · 各站搜索结果页（阶段一）===",
        f"关键词: {query}",
        f"平台: {', '.join(result.platforms)}",
        f"候选: {len(result.candidates)} · 入选: {len(result.selected)}",
        "",
    ]
    if result.errors:
        lines.append("【警告】")
        for e in result.errors[:10]:
            lines.append(f"  - {e}")
        lines.append("")
    lines.append("【入选链接 — 下一步将逐个进入页面抓取正文】")
    for i, s in enumerate(result.selected, 1):
        lines.append(f"[{i:03d}] 分 {s.score:.1f} · {s.platform} · {s.title[:90]}")
        lines.append(f"      {s.url}")
    if not result.selected:
        lines.append("（无）— 可降低相关度或换平台/关键词重试")
    lines.append("")
    lines.append("下一步: python search_collect.py --query \"…\" --fetch")
    return "\n".join(lines)


def format_topic_report(
    query: str,
    search_result: SearchCollectResult,
    batch: object,
) -> str:
    """Merged report: phase-1 SERP list + phase-2 page content."""
    lines = [
        "=== 主题采集报告（先搜索 → 再进页抓正文）===",
        f"关键词: {query}",
        f"搜索平台: {', '.join(search_result.platforms)}",
        "",
        "【阶段一 · 各站搜索结果页】",
        f"候选 {len(search_result.candidates)} 条 · 入选 {len(search_result.selected)} 条",
        "",
    ]
    if search_result.crawl_plan:
        cp = search_result.crawl_plan
        plan_lines = [
            "【AI 采集计划】",
            f"  主查询: {cp.get('primary_query', '')}",
        ]
        if cp.get("sub_queries"):
            plan_lines.append(f"  子查询: {', '.join(cp.get('sub_queries') or [])}")
        plan_lines.append(f"  需求: {(cp.get('user_need') or '')[:240]}")
        if cp.get("notes"):
            plan_lines.append(f"  策略: {cp.get('notes')}")
        plan_lines.append("")
        lines = lines[:4] + plan_lines + lines[4:]
    if search_result.errors:
        lines.append("【搜索警告】")
        for e in search_result.errors[:12]:
            lines.append(f"  - {e}")
        lines.append("")
    if search_result.ai_rejected:
        lines.append(f"【AI 阶段一剔除 {len(search_result.ai_rejected)} 条】")
        for r in search_result.ai_rejected[:15]:
            lines.append(f"  - 分 {r.get('score', 0)} · {r.get('title', '')[:50]}")
            lines.append(f"    {r.get('reason', '')[:80]}")
            lines.append(f"    {r.get('url', '')}")
        lines.append("")
    for i, s in enumerate(search_result.selected, 1):
        lines.append(f"[S{i:03d}] {s.platform} · 分 {s.score:.1f} · {s.title[:90]}")
        lines.append(f"      {s.url}")
    lines.append("")
    lines.append("=" * 72)
    lines.append("【阶段二 · 进入链接抓取正文/元数据】")
    lines.append("")
    from batch_links import BatchLinkResult

    if isinstance(batch, BatchLinkResult):
        lines.append(
            format_batch_report(batch, source_label=f"主题:{query}").split("【目录】", 1)[-1]
        )
    return "\n".join(lines).rstrip() + "\n"


def search_and_collect_multi(
    queries: list[str],
    platforms: list[str],
    cookie: str | None,
    *,
    limit_per_platform: int = 40,
    min_score: float = 2.5,
    top: int = 40,
    sleep_s: float = 0.5,
    strict_relevance: bool = True,
    negative_hints: list[str] | None = None,
    on_progress: Callable[[str, str, str], None] | None = None,
) -> SearchCollectResult:
    """Run phase-1 search for multiple queries; merge and dedupe by URL."""
    primary = (queries[0] if queries else "").strip() or "主题"
    merged = SearchCollectResult(query=primary, platforms=normalize_platforms(platforms))
    seen_urls: set[str] = set()
    all_candidates: list[ScoredLink] = []

    for qi, q in enumerate(queries):
        q = q.strip()
        if not q:
            continue
        if on_progress:
            on_progress("search", f"q{qi + 1}", q[:60])

        one = search_and_collect(
            q,
            platforms,
            cookie,
            limit_per_platform=limit_per_platform,
            min_score=min_score,
            top=top,
            sleep_s=sleep_s,
            strict_relevance=strict_relevance,
            on_progress=on_progress,
        )
        merged.errors.extend(one.errors)
        for s in one.candidates:
            if s.url not in seen_urls:
                seen_urls.add(s.url)
                all_candidates.append(s)
        for s in one.selected:
            if s.url not in {x.url for x in merged.selected}:
                merged.selected.append(s)

    if negative_hints:
        hints = [h.lower() for h in negative_hints if h.strip()]

        def noisy(link: ScoredLink) -> bool:
            blob = f"{link.title} {link.snippet}".lower()
            return any(h in blob for h in hints)

        merged.selected = [s for s in merged.selected if not noisy(s)]

    merged.selected.sort(key=lambda s: (-s.score, s.url))
    merged.selected = merged.selected[:top]
    merged.candidates = all_candidates
    return merged


def collect_topic_ai_led(
    query: str,
    platforms: list[str],
    cookie: str | None,
    **kwargs: object,
) -> tuple[SearchCollectResult, object | None, dict[str, Any]]:
    """
    AI-led topic pipeline: plan → multi-query search → AI gates → structured extract → corpus.
    """
    from ai_planner import plan_crawl_task

    ollama_host = str(kwargs.get("ollama_host") or "http://127.0.0.1:11434")
    ollama_model = str(kwargs.get("ollama_model") or "llama3.2:latest")
    user_need_in = str(kwargs.get("user_need") or "").strip() or None
    use_planner = kwargs.get("use_ai", True) is not False

    plan = plan_crawl_task(
        query,
        user_need=user_need_in,
        platforms=platforms,
        model=ollama_model,
        host=ollama_host,
        use_ai=bool(use_planner),
    )
    eff_platforms = normalize_platforms(plan.suggested_platforms or platforms)
    eff_need = plan.user_need
    eff_query = plan.primary_query or query
    max_fetch = int(kwargs.get("max_fetch") or plan.max_pages or 15)
    min_article = int(kwargs.get("min_article_chars") or 0)
    if min_article <= 0:
        min_article = plan.min_article_chars

    search_result = search_and_collect_multi(
        plan.all_search_queries(),
        eff_platforms,
        cookie,
        limit_per_platform=int(kwargs.get("limit_per_platform") or 40),
        min_score=float(kwargs.get("min_score") or 2.5),
        top=int(kwargs.get("top") or 30),
        sleep_s=float(kwargs.get("sleep_s") or 0.5),
        strict_relevance=kwargs.get("strict_relevance", True) is not False,
        negative_hints=plan.negative_hints,
        on_progress=kwargs.get("on_progress"),  # type: ignore[arg-type]
    )
    search_result.query = eff_query
    search_result.platforms = eff_platforms
    search_result.crawl_plan = plan.to_dict()

    if kwargs.get("ai_filter_serp", True):
        from ai_relevance import filter_serp_candidates

        on_progress = kwargs.get("on_progress")
        if on_progress and search_result.selected:
            on_progress("ai-serp", "filter", f"AI 筛选 {len(search_result.selected)} 条")

        kept, rejected = filter_serp_candidates(
            eff_need,
            search_result.selected,
            top_keep=max_fetch,
            min_score=float(kwargs.get("ai_min_score") or 6.0),
            use_ai=True,
            model=ollama_model,
            host=ollama_host,
            timeout=float(kwargs.get("ollama_timeout") or 45.0),
        )
        search_result.ai_rejected = rejected
        search_result.selected = kept

    urls = [s.url for s in search_result.selected]
    if not urls:
        return search_result, None, plan.to_dict()

    batch = run_batch(
        urls,
        cookie_hdr=cookie,
        web_limit=int(kwargs.get("web_limit") or 50),
        sleep_s=float(kwargs.get("sleep_s") or 0.5),
        max_urls=max_fetch,
        bili_full=bool(kwargs.get("bili_full")),
        content_mode=True,
        rich_content=kwargs.get("quality_mode", True) is not False,
        min_article_chars=min_article,
        strict_content_match=kwargs.get("quality_mode", True) is not False,
        ai_verify_page=kwargs.get("ai_verify_page", True) is not False,
        ai_verify_images=kwargs.get("ai_verify_images", True) is not False,
        user_need=eff_need,
        ai_min_score=float(kwargs.get("ai_min_score") or 6.0),
        ollama_host=ollama_host,
        ollama_model=ollama_model,
        ollama_vision_model=str(kwargs.get("ollama_vision_model") or "llava"),
        ollama_timeout=float(kwargs.get("ollama_timeout") or 45.0),
        fetch_mode=str(kwargs.get("fetch_mode") or "auto"),
        dynamic_fallback=kwargs.get("dynamic_fallback", True) is not False,
        report_format=str(kwargs.get("report_format") or "txt"),
        ai_structured=kwargs.get("ai_structured", True) is not False,
        ai_corpus=kwargs.get("ai_corpus", True) is not False,
        crawl_plan=plan.to_dict(),
        agent_fetch=kwargs.get("agent_fetch", True) is not False,
        review_mode=kwargs.get("review_mode", True) is not False,
    )
    batch.source = f"AI主题:{eff_query}"
    return search_result, batch, plan.to_dict()


def collect_topic(
    query: str,
    platforms: list[str],
    cookie: str | None,
    *,
    top: int = 25,
    min_score: float = 2.5,
    limit_per_platform: int = 40,
    sleep_s: float = 0.5,
    max_fetch: int = 25,
    web_limit: int = 50,
    bili_full: bool = False,
    strict_relevance: bool = True,
    verify_content: bool = True,
    quality_mode: bool = True,
    min_article_chars: int = 0,
    user_need: str | None = None,
    ai_filter_serp: bool = False,
    ai_verify_page: bool = False,
    ai_verify_images: bool = False,
    ai_min_score: float = 6.0,
    ollama_host: str = "http://127.0.0.1:11434",
    ollama_model: str = "llama3.2:latest",
    ollama_vision_model: str = "llava",
    ollama_timeout: float = 45.0,
    fetch_mode: str = "auto",
    dynamic_fallback: bool = True,
    report_format: str = "txt",
    agent_fetch: bool = False,
    review_mode: bool = False,
    on_progress: Callable[[str, str, str], None] | None = None,
) -> tuple[SearchCollectResult, object]:
    """
    Search related URLs across platforms, then open each page and extract content.
    Returns (search_result, batch_result).

    AI gates (optional, needs ``ollama serve``):
      ai_filter_serp — judge title/snippet before fetching pages
      ai_verify_page — judge title/excerpt after fetch (replaces keyword-only verify)
      ai_verify_images — vision model checks sampled article images vs topic

    quality_mode — stricter SERP scores, richer page extract, min body length filter
    """
    need = (user_need or query).strip()
    eff_min_score = min_score
    eff_min_article = min_article_chars
    eff_web_limit = web_limit
    if quality_mode:
        eff_min_score = max(min_score, 3.5)
        if eff_min_article <= 0:
            eff_min_article = 400
        eff_web_limit = max(web_limit, 80)
        if ai_filter_serp or ai_verify_page or ai_verify_images:
            ai_min_score = max(ai_min_score, 6.5)

    search_result = search_and_collect(
        query,
        platforms,
        cookie,
        limit_per_platform=limit_per_platform,
        min_score=eff_min_score,
        top=top,
        sleep_s=sleep_s,
        strict_relevance=strict_relevance,
        on_progress=on_progress,
    )

    if ai_filter_serp and search_result.selected and need:
        from ai_relevance import filter_serp_candidates

        if on_progress:
            on_progress("ai-serp", "filter", f"AI 筛选 {len(search_result.selected)} 条搜索结果")

        def ai_prog(i: int, total: int, url: str) -> None:
            if on_progress:
                on_progress("ai-serp", f"{i}/{total}", url)

        kept, rejected = filter_serp_candidates(
            need,
            search_result.selected,
            top_keep=max_fetch if max_fetch > 0 else top,
            min_score=ai_min_score,
            use_ai=True,
            model=ollama_model,
            host=ollama_host,
            timeout=ollama_timeout,
            on_progress=ai_prog,
        )
        search_result.ai_rejected = rejected
        search_result.selected = kept
        if rejected:
            search_result.errors.append(
                f"AI 阶段一筛掉 {len(rejected)} 条（见报告 ai_rejected）"
            )

    urls = [s.url for s in search_result.selected]
    if not urls:
        return search_result, None

    use_keyword_verify = verify_content and not ai_verify_page
    batch = run_batch(
        urls,
        cookie_hdr=cookie,
        web_limit=eff_web_limit,
        sleep_s=sleep_s,
        max_urls=max_fetch,
        bili_full=bili_full,
        topic_query=query if use_keyword_verify else None,
        content_mode=True,
        rich_content=quality_mode,
        min_article_chars=eff_min_article,
        strict_content_match=quality_mode,
        ai_verify_page=ai_verify_page,
        ai_verify_images=ai_verify_images,
        user_need=need if (ai_verify_page or ai_verify_images) else None,
        ai_min_score=ai_min_score,
        ollama_host=ollama_host,
        ollama_model=ollama_model,
        ollama_vision_model=ollama_vision_model,
        ollama_timeout=ollama_timeout,
        fetch_mode=fetch_mode,
        dynamic_fallback=dynamic_fallback,
        report_format=report_format,
        agent_fetch=agent_fetch,
        review_mode=review_mode,
    )
    batch.source = f"主题:{query}"
    return search_result, batch


def run_topic_pipeline(
    query: str,
    platforms: list[str],
    cookie: str | None,
    **kwargs: object,
) -> tuple[SearchCollectResult, object | None, str]:
    """Full pipeline; returns (search_result, batch_result, merged_report_text)."""
    search_result, batch = collect_topic(query, platforms, cookie, **kwargs)  # type: ignore[arg-type]
    if batch is None:
        preview = format_search_preview_report(query, search_result)
        return search_result, None, preview
    report = format_topic_report(query, search_result, batch)
    return search_result, batch, report


def write_manifest(path: Path, result: SearchCollectResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "query": result.query,
        "platforms": result.platforms,
        "selected": [
            {
                "url": s.url,
                "title": s.title,
                "score": s.score,
                "platform": s.platform,
            }
            for s in result.selected
        ],
        "candidates_count": len(result.candidates),
        "errors": result.errors,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_manifest_urls(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [str(x) for x in data]
    selected = data.get("selected") or data.get("urls") or []
    out: list[str] = []
    for item in selected:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and item.get("url"):
            out.append(str(item["url"]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description="按关键词在各站搜索 → 筛选文章链接 → 可选批量下载正文"
    )
    ap.add_argument("--query", "-q", required=True, help="搜索关键词，如：大模型微调、Transformer")
    ap.add_argument(
        "--platforms",
        default=",".join(DEFAULT_PLATFORMS),
        help=f"逗号分隔平台，默认 {','.join(DEFAULT_PLATFORMS)}；"
        f"可选 {','.join(SEARCH_TEMPLATES)}",
    )
    ap.add_argument("--top", type=int, default=40, help="筛选后保留条数（按相关度）")
    ap.add_argument("--min-score", type=float, default=2.0, help="相关度最低分")
    ap.add_argument("--limit-per-platform", type=int, default=60, help="每个搜索页最多解析链接数")
    ap.add_argument("--sleep", type=float, default=0.45, help="每个搜索页请求间隔")
    ap.add_argument(
        "-o",
        "--out-links",
        type=Path,
        default=None,
        help="输出链接列表（默认 seeds/discovered/search_<slug>_links.txt）",
    )
    ap.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="输出 JSON 清单（含标题、分数，便于人工删改后再 --from-manifest）",
    )
    ap.add_argument(
        "--from-manifest",
        type=Path,
        default=None,
        help="跳过搜索，从已有 manifest/链接 JSON 直接抓取",
    )
    ap.add_argument(
        "--fetch",
        action="store_true",
        help="筛选后立即 batch_links 抓取正文",
    )
    ap.add_argument(
        "--fetch-out",
        type=Path,
        default=None,
        help="--fetch 时合并报告路径",
    )
    ap.add_argument("--max-fetch", type=int, default=30, help="--fetch 时最多抓取条数")
    ap.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="将采集结果整理到文件夹（pages/ 单页 + merged_report + manifest）",
    )
    ap.add_argument(
        "--export-images",
        action="store_true",
        help="导出时下载正文配图到各页 images/",
    )
    ap.add_argument(
        "--user-need",
        default=None,
        help="给 AI 的详细需求描述（默认与 --query 相同）",
    )
    ap.add_argument(
        "--ai-filter",
        action="store_true",
        help="用 Ollama 在阶段一筛 SERP、阶段二筛正文（需 ollama serve）",
    )
    ap.add_argument(
        "--ai-led",
        action="store_true",
        help="AI 主导全流程：规划、多查询搜索、质检、structured.json、语料综述",
    )
    ap.add_argument(
        "--no-agent-fetch",
        action="store_true",
        help="禁用 Agent 自动换引擎重试（仅 --ai-led 时默认开启）",
    )
    ap.add_argument(
        "--no-review",
        action="store_true",
        help="禁用边界页审核队列",
    )
    ap.add_argument("--ai-min-score", type=float, default=6.0, help="AI 相关度最低分 0–10")
    ap.add_argument(
        "--quality-mode",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="高相关+充实正文：更高 SERP 门槛、更长报告、过滤短页（默认开启）",
    )
    ap.add_argument(
        "--min-article-chars",
        type=int,
        default=0,
        help="进页后至少保留的正文字数（0=在 quality-mode 下默认 400）",
    )
    ap.add_argument("--ollama-host", default="http://127.0.0.1:11434")
    ap.add_argument("--ollama-model", default="llama3.2:latest")
    ap.add_argument(
        "--ollama-vision-model",
        default="llava",
        help="图片主题校验用的 Ollama 视觉模型",
    )
    ap.add_argument(
        "--ai-verify-images",
        action="store_true",
        help="进页后用视觉模型校验正文配图是否与主题相关（需 ollama pull llava）",
    )
    ap.add_argument("--cookie", default=None)
    args = ap.parse_args()

    cookie_file = Path(__file__).parent / "cookie.txt"
    cookie_hdr = resolve_cookie_header(
        args.cookie,
        cookie_file if cookie_file.is_file() else None,
    )

    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", args.query.strip())[:40] or "search"
    out_links = args.out_links or (
        Path(__file__).parent / "seeds" / "discovered" / f"search_{slug}_links.txt"
    )
    manifest_path = args.manifest or (
        Path(__file__).parent / "seeds" / "discovered" / f"search_{slug}_manifest.json"
    )

    if args.from_manifest:
        urls = load_manifest_urls(args.from_manifest)
        print(f"从清单加载 {len(urls)} 条链接", file=sys.stderr)
        if not args.fetch:
            print("提示: 加 --fetch 进入各链接抓取正文", file=sys.stderr)
            return 0 if urls else 1
        if not urls:
            print("无链接可抓取", file=sys.stderr)
            return 1
        print(
            f"阶段二: 进入 {min(len(urls), args.max_fetch)} 个链接抓取正文…",
            file=sys.stderr,
        )
        search_result = SearchCollectResult(
            query=args.query,
            platforms=[p.strip() for p in args.platforms.split(",") if p.strip()],
        )
        search_result.selected = [
            ScoredLink(url=u, title=u, score=0.0, platform="manifest", hub_url="")
            for u in urls
        ]
        need = (args.user_need or args.query).strip()
        batch = run_batch(
            urls,
            cookie_hdr=cookie_hdr,
            sleep_s=max(0.0, args.sleep),
            max_urls=max(1, args.max_fetch),
            content_mode=True,
            rich_content=args.quality_mode,
            min_article_chars=args.min_article_chars,
            strict_content_match=args.quality_mode,
            topic_query=args.query if not args.ai_filter else None,
            ai_verify_page=args.ai_filter,
            ai_verify_images=args.ai_verify_images or args.ai_filter,
            user_need=need if args.ai_filter or args.ai_verify_images else None,
            ai_min_score=args.ai_min_score,
            ollama_host=args.ollama_host,
            ollama_model=args.ollama_model,
            ollama_vision_model=args.ollama_vision_model,
        )
        batch.source = f"search:{args.query}"
        report = format_topic_report(args.query, search_result, batch)
        fetch_out = args.fetch_out or (
            Path(__file__).parent / "reports" / f"search_{slug}_report.txt"
        )
        fetch_out.parent.mkdir(parents=True, exist_ok=True)
        fetch_out.write_text(report, encoding="utf-8")
        print(f"合并报告: {fetch_out}", file=sys.stderr)
        if args.export_dir:
            from export_files import export_batch_to_dir, resolve_export_directory

            export_root = resolve_export_directory(args.query, explicit=args.export_dir)
            export_batch_to_dir(
                batch,
                export_root,
                merged_report=report,
                download_images=args.export_images,
                cookie=cookie_hdr,
                search_result=search_result,
                query=args.query,
                label=f"主题:{args.query}",
            )
            print(f"已导出文件夹: {export_root.resolve()}", file=sys.stderr)
        return 0 if batch.ok_count else 1

    else:
        platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]

        def progress(phase: str, plat: str, hub: str) -> None:
            print(f"{phase} {plat}: {hub[:75]}", file=sys.stderr)

        result = search_and_collect(
            args.query,
            platforms,
            cookie_hdr,
            limit_per_platform=max(10, args.limit_per_platform),
            min_score=args.min_score,
            top=max(1, args.top),
            sleep_s=max(0.0, args.sleep),
            on_progress=progress,
        )
        urls = [s.url for s in result.selected]
        write_links_file(
            out_links,
            urls,
            header=f"query={args.query} platforms={','.join(platforms)}",
        )
        write_manifest(manifest_path, result)
        print(
            f"搜索「{args.query}」: 候选 {len(result.candidates)} → 入选 {len(urls)} 条",
            file=sys.stderr,
        )
        print(f"链接列表: {out_links}", file=sys.stderr)
        print(f"清单(可人工编辑): {manifest_path}", file=sys.stderr)
        if result.errors:
            print(f"警告 {len(result.errors)} 项:", file=sys.stderr)
            for e in result.errors[:5]:
                print(f"  {e}", file=sys.stderr)

        if not urls:
            print("未找到足够相关的链接，可降低 --min-score 或换关键词/平台", file=sys.stderr)
            return 1

        if not args.fetch:
            print(
                "\n下一步（阶段二进页抓正文）:\n"
                f"  python search_collect.py -q \"{args.query}\" --platforms {args.platforms} --fetch\n"
                f"或: python batch_links.py {out_links} -o report.txt --max-urls {args.max_fetch}",
                file=sys.stderr,
            )
            return 0

        need = (args.user_need or args.query).strip()
        if args.ai_led:
            print("AI 主导模式: 规划 → 多查询搜索 → 质检 → 结构化 → 语料综述…", file=sys.stderr)
            result, batch, _plan = collect_topic_ai_led(
                args.query,
                platforms,
                cookie_hdr,
                top=max(1, args.top),
                min_score=args.min_score,
                limit_per_platform=max(10, args.limit_per_platform),
                sleep_s=max(0.0, args.sleep),
                max_fetch=max(1, args.max_fetch),
                quality_mode=args.quality_mode,
                min_article_chars=args.min_article_chars,
                user_need=need,
                ollama_host=args.ollama_host,
                ollama_model=args.ollama_model,
                ollama_vision_model=args.ollama_vision_model,
                ai_verify_images=args.ai_verify_images,
                agent_fetch=not args.no_agent_fetch,
                review_mode=not args.no_review,
            )
        elif args.ai_filter:
            print("AI 模式: 阶段一筛 SERP + 阶段二筛正文…", file=sys.stderr)
            result, batch = collect_topic(
                args.query,
                platforms,
                cookie_hdr,
                top=max(1, args.top),
                min_score=args.min_score,
                limit_per_platform=max(10, args.limit_per_platform),
                sleep_s=max(0.0, args.sleep),
                max_fetch=max(1, args.max_fetch),
                quality_mode=args.quality_mode,
                min_article_chars=args.min_article_chars,
                user_need=need,
                ai_filter_serp=args.ai_filter,
                ai_verify_page=args.ai_filter,
                ai_verify_images=args.ai_verify_images or args.ai_filter,
                ai_min_score=args.ai_min_score,
                ollama_host=args.ollama_host,
                ollama_model=args.ollama_model,
                ollama_vision_model=args.ollama_vision_model,
            )
        else:
            print(
                f"阶段二: 进入 {min(len(urls), args.max_fetch)} 个链接抓取正文…",
                file=sys.stderr,
            )
            result, batch = collect_topic(
                args.query,
                platforms,
                cookie_hdr,
                top=max(1, args.top),
                min_score=args.min_score,
                limit_per_platform=max(10, args.limit_per_platform),
                sleep_s=max(0.0, args.sleep),
                max_fetch=max(1, args.max_fetch),
                quality_mode=args.quality_mode,
                min_article_chars=args.min_article_chars,
                user_need=need,
            )
        if batch is None:
            print("搜索/筛选后无可用链接", file=sys.stderr)
            return 1
        report = format_topic_report(args.query, result, batch)
        fetch_out = args.fetch_out or (
            Path(__file__).parent / "reports" / f"search_{slug}_report.txt"
        )
        fetch_out.parent.mkdir(parents=True, exist_ok=True)
        fetch_out.write_text(report, encoding="utf-8")
        print(f"合并报告: {fetch_out}", file=sys.stderr)
        if args.export_dir:
            from export_files import export_batch_to_dir, resolve_export_directory

            export_root = resolve_export_directory(args.query, explicit=args.export_dir)
            export_batch_to_dir(
                batch,
                export_root,
                merged_report=report,
                download_images=args.export_images,
                cookie=cookie_hdr,
                search_result=result,
                query=args.query,
                label=f"主题:{args.query}",
            )
            print(f"已导出文件夹: {export_root.resolve()}", file=sys.stderr)
        return 0 if batch.ok_count else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
