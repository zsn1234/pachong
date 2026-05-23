#!/usr/bin/env python3
"""
Corpus-level dedup and AI synthesis after multi-page crawl.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from ai_common import DEFAULT_OLLAMA_HOST, DEFAULT_OLLAMA_MODEL, ollama_generate_text

_WS = re.compile(r"\s+")


def _norm_title(t: str) -> str:
    return _WS.sub("", (t or "").lower())[:80]


def _title_similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.88


def dedupe_batch_entries(entries: list[Any]) -> tuple[list[Any], list[dict[str, Any]]]:
    """
    Remove near-duplicate OK pages (same final_url or very similar title).
    Returns (kept_entries, duplicate_log).
    """
    kept: list[Any] = []
    dup_log: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_titles: list[str] = []

    for e in entries:
        if not getattr(e, "ok", False):
            kept.append(e)
            continue
        url = str(getattr(e, "final_url", "") or getattr(e, "input_url", "")).strip().rstrip("/")
        title_n = _norm_title(str(getattr(e, "title", "") or ""))
        if url and url in seen_urls:
            dup_log.append({"url": url, "title": getattr(e, "title", ""), "reason": "重复 URL"})
            e.ok = False
            e.error = "语料去重：重复 URL"
            kept.append(e)
            continue
        if title_n:
            for prev in seen_titles:
                if _title_similar(title_n, prev):
                    dup_log.append(
                        {
                            "url": url,
                            "title": getattr(e, "title", ""),
                            "reason": "标题高度相似",
                        }
                    )
                    e.ok = False
                    e.error = "语料去重：标题相似"
                    kept.append(e)
                    break
            else:
                if url:
                    seen_urls.add(url)
                if title_n:
                    seen_titles.append(title_n)
                kept.append(e)
            continue
        if url:
            seen_urls.add(url)
        kept.append(e)
    return kept, dup_log


def _collect_snippets(entries: list[Any], *, max_pages: int = 12) -> list[dict[str, str]]:
    snippets: list[dict[str, str]] = []
    for e in entries:
        if not getattr(e, "ok", False):
            continue
        extra = getattr(e, "extra", None) or {}
        st = extra.get("structured") if isinstance(extra, dict) else None
        if isinstance(st, dict) and st.get("summary"):
            summary = str(st["summary"])
        else:
            summary = str(extra.get("article_text") or "")[:1200]
        if not summary.strip():
            continue
        snippets.append(
            {
                "title": str(getattr(e, "title", "") or "")[:120],
                "url": str(getattr(e, "final_url", "") or getattr(e, "input_url", "")),
                "summary": summary.strip(),
            }
        )
        if len(snippets) >= max_pages:
            break
    return snippets


def synthesize_corpus_report(
    goal: str,
    entries: list[Any],
    *,
    user_need: str = "",
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 120.0,
    use_ai: bool = True,
    max_pages: int = 12,
) -> tuple[str, dict[str, Any]]:
    """
    Build corpus-level synthesis markdown/text and metadata.
    Returns (report_text, meta_dict).
    """
    snippets = _collect_snippets(entries, max_pages=max_pages)
    meta: dict[str, Any] = {
        "goal": goal,
        "user_need": user_need or goal,
        "page_count": len(snippets),
        "source": "fallback",
    }
    if not snippets:
        return "（无足够页面生成语料综述）\n", meta

    if not use_ai:
        lines = [
            "=== 语料综述（规则拼接）===",
            f"主题: {goal}",
            "",
        ]
        for i, s in enumerate(snippets, 1):
            lines.append(f"## {i}. {s['title']}")
            lines.append(f"来源: {s['url']}")
            lines.append(s["summary"][:800])
            lines.append("")
        return "\n".join(lines), meta

    block = []
    for i, s in enumerate(snippets, 1):
        block.append(f"[{i}] {s['title']}\nURL: {s['url']}\n{s['summary'][:1500]}\n")
    material = "\n---\n".join(block)
    prompt = (
        "你是研究综述撰写助手。根据以下来自多篇网页的摘要，写一份中文语料综述。\n"
        f"用户目标: {goal}\n"
        f"详细需求: {(user_need or goal).strip()}\n\n"
        "要求:\n"
        "1) 先写「核心结论」3~6 条 bullet\n"
        "2) 再写「主题展开」2~4 段（合并重复观点）\n"
        "3) 最后「来源索引」列出用到的 [编号] 与标题\n"
        "4) 不要编造材料里没有的事实\n"
        "5) 不要输出 JSON，用 Markdown\n\n"
        f"材料:\n{material[:28000]}"
    )
    try:
        text = ollama_generate_text(prompt, model=model, host=host, timeout=timeout)
        meta["source"] = "ollama"
        header = f"# 语料综述\n\n**主题**: {goal}\n\n"
        return header + text.strip() + "\n", meta
    except Exception as e:
        meta["error"] = str(e)
        lines = [
            "=== 语料综述（AI 不可用，规则拼接）===",
            f"主题: {goal}",
            "",
        ]
        for i, s in enumerate(snippets, 1):
            lines.append(f"### {i}. {s['title']}")
            lines.append(s["summary"][:600])
            lines.append("")
        return "\n".join(lines), meta
