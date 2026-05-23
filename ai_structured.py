#!/usr/bin/env python3
"""
LLM structured extraction from page title + article body.
"""

from __future__ import annotations

from typing import Any

from ai_common import DEFAULT_OLLAMA_HOST, DEFAULT_OLLAMA_MODEL, ollama_generate_json


def _fallback_structured(
    title: str,
    article: str,
    url: str,
    user_need: str,
) -> dict[str, Any]:
    body = (article or "").strip()
    return {
        "title": title or "",
        "url": url or "",
        "summary": body[:500] if body else "",
        "key_points": [],
        "entities": [],
        "steps": [],
        "quotes": [],
        "relevance_to_goal": user_need[:200],
        "language": "zh",
        "source": "fallback",
    }


def extract_structured_page(
    article_text: str,
    *,
    title: str = "",
    url: str = "",
    user_need: str = "",
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 75.0,
    max_chars: int = 12_000,
    use_ai: bool = True,
) -> dict[str, Any]:
    """
    Extract structured fields from page body for export / RAG.

    Returns dict with keys: title, url, summary, key_points, entities, steps,
    quotes, relevance_to_goal, language, source.
    """
    body = (article_text or "").strip()
    if not body or len(body) < 40:
        return _fallback_structured(title, body, url, user_need)

    if not use_ai:
        return _fallback_structured(title, body, url, user_need)

    excerpt = body[:max_chars]
    prompt = (
        "你是网页内容结构化抽取器。根据正文提取信息，不要编造正文中没有的内容。\n"
        f"用户目标/主题: {(user_need or '').strip() or '（未指定）'}\n"
        f"页面标题: {title[:200]}\n"
        f"URL: {url[:300]}\n\n"
        f"正文:\n{excerpt}\n\n"
        "严格输出 JSON（不要其它文字）:\n"
        '{"title":"", "summary":"2-4句中文摘要", "key_points":["要点1","要点2"], '
        '"entities":["实体名"], "steps":["步骤（教程类才有，否则空数组）"], '
        '"quotes":["可引用原句，最多3条"], "relevance_to_goal":"与目标关系一句话", '
        '"language":"zh或en"}'
    )
    try:
        obj = ollama_generate_json(prompt, model=model, host=host, timeout=timeout)
        out: dict[str, Any] = {
            "title": str(obj.get("title") or title or "").strip(),
            "url": url,
            "summary": str(obj.get("summary") or "").strip(),
            "key_points": _str_list(obj.get("key_points")),
            "entities": _str_list(obj.get("entities")),
            "steps": _str_list(obj.get("steps")),
            "quotes": _str_list(obj.get("quotes"))[:5],
            "relevance_to_goal": str(obj.get("relevance_to_goal") or "").strip(),
            "language": str(obj.get("language") or "zh").strip(),
            "source": "ollama",
        }
        if not out["summary"] and body:
            out["summary"] = body[:400]
        return out
    except Exception:
        fb = _fallback_structured(title, body, url, user_need)
        fb["summary"] = body[:600]
        return fb


def _str_list(val: Any) -> list[str]:
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if str(val).strip() else ""
