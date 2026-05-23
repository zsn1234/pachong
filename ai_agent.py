#!/usr/bin/env python3
"""
Agent-style fetch escalation: retry with stronger engines on failure / short body.
"""

from __future__ import annotations

import re
from typing import Any

_ESCALATION: dict[str, list[str]] = {
    "urllib": ["urllib", "scrapling", "dynamic", "stealth"],
    "auto": ["auto", "scrapling", "dynamic", "stealth"],
    "scrapling": ["scrapling", "dynamic", "stealth"],
    "dynamic": ["dynamic", "stealth"],
    "stealth": ["stealth"],
}

_CF_RE = re.compile(r"cloudflare|cf-browser|challenge|captcha|403|429|forbidden", re.I)
_JS_RE = re.compile(r"javascript|需要启用|please enable js|react|spa", re.I)


def fetch_mode_chain(initial: str) -> list[str]:
    mode = (initial or "auto").strip().lower()
    chain = list(_ESCALATION.get(mode, _ESCALATION["auto"]))
    out: list[str] = []
    seen: set[str] = set()
    for m in chain:
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


def suggest_next_fetch_mode(
    *,
    errors: list[str],
    body_chars: int,
    min_body: int,
    tried_modes: list[str],
    title: str = "",
) -> str | None:
    """Rule-based next engine; returns mode id or None if stop."""
    blob = " ".join(errors) + " " + title
    tried = {m.lower() for m in tried_modes}

    if _CF_RE.search(blob) and "stealth" not in tried:
        return "stealth"
    if body_chars < min_body:
        if "dynamic" not in tried:
            return "dynamic"
        if "stealth" not in tried:
            return "stealth"
    if any("页面抓取失败" in e or "HTTP Error" in e for e in errors):
        if "scrapling" not in tried and "auto" in tried:
            return "scrapling"
        if "dynamic" not in tried:
            return "dynamic"
    if _JS_RE.search(blob) and body_chars < min_body and "dynamic" not in tried:
        return "dynamic"

    for mode in fetch_mode_chain(tried_modes[-1] if tried_modes else "auto"):
        if mode not in tried:
            return mode
    return None


def extract_web_page_with_agent(
    url: str,
    cookie: str | None = None,
    *,
    limit: int = 50,
    fetch_feed: bool = True,
    rich_mode: bool = False,
    fetch_mode: str = "auto",
    dynamic_fallback: bool = True,
    agent_fetch: bool = True,
    min_body: int | None = None,
) -> Any:
    """
    Fetch + extract with automatic engine escalation (agent loop).
    """
    from web_page_extract import WebExtractResult, extract_web_page

    if not agent_fetch:
        return extract_web_page(
            url,
            cookie,
            limit=limit,
            fetch_feed=fetch_feed,
            rich_mode=rich_mode,
            fetch_mode=fetch_mode,
            dynamic_fallback=dynamic_fallback,
        )

    min_fb = min_body if min_body is not None else (200 if rich_mode else 120)
    chain = fetch_mode_chain(fetch_mode)
    tried: list[str] = []
    best: WebExtractResult | None = None
    best_len = 0
    notes: list[str] = []

    for mode in chain:
        tried.append(mode)
        result = extract_web_page(
            url,
            cookie,
            limit=limit,
            fetch_feed=fetch_feed and mode == chain[0],
            rich_mode=rich_mode,
            fetch_mode=mode,
            dynamic_fallback=False,
        )
        body_len = len((result.article_text or "").strip())
        if body_len > best_len:
            best = result
            best_len = body_len

        ok_fetch = not any("页面抓取失败" in e for e in result.errors)
        if ok_fetch and body_len >= min_fb:
            if len(tried) > 1:
                result.errors.append(
                    f"Agent: 经 {len(tried)} 次尝试，最终引擎 {result.fetch_engine}"
                )
            return result

        nxt = suggest_next_fetch_mode(
            errors=result.errors,
            body_chars=body_len,
            min_body=min_fb,
            tried_modes=tried,
            title=result.title,
        )
        if nxt and nxt not in tried:
            notes.append(f"{mode} 不足({body_len}字)→尝试 {nxt}")
            if nxt in chain:
                continue
            chain.append(nxt)

    if best is None:
        best = extract_web_page(url, cookie, limit=limit, rich_mode=rich_mode, fetch_mode=fetch_mode)

    for n in notes:
        if n not in best.errors:
            best.errors.append(n)
    if len(tried) > 1:
        best.errors.append(f"Agent 已尝试: {', '.join(tried)}（正文 {best_len} 字）")
    best.fetch_engine = (best.fetch_engine or "") + "+agent"
    return best
