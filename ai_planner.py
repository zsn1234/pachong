#!/usr/bin/env python3
"""
AI crawl planner: decompose user goal into search queries, platforms, and filters.
"""

from __future__ import annotations

import urllib.error
from dataclasses import dataclass, field
from typing import Any

from ai_common import DEFAULT_OLLAMA_HOST, DEFAULT_OLLAMA_MODEL, ollama_generate_json

_VALID_PLATFORMS = frozenset(
    {"web", "bilibili", "csdn", "juejin", "zhihu", "github", "segmentfault", "bing"}
)


@dataclass
class CrawlPlan:
    goal: str
    primary_query: str
    user_need: str
    sub_queries: list[str] = field(default_factory=list)
    suggested_platforms: list[str] = field(default_factory=list)
    negative_hints: list[str] = field(default_factory=list)
    min_article_chars: int = 400
    max_pages: int = 15
    notes: str = ""
    source: str = "ollama"  # ollama | fallback

    def all_search_queries(self) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for q in [self.primary_query, *self.sub_queries]:
            q = (q or "").strip()
            if q and q not in seen:
                seen.add(q)
                out.append(q)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "primary_query": self.primary_query,
            "user_need": self.user_need,
            "sub_queries": self.sub_queries,
            "suggested_platforms": self.suggested_platforms,
            "negative_hints": self.negative_hints,
            "min_article_chars": self.min_article_chars,
            "max_pages": self.max_pages,
            "notes": self.notes,
            "source": self.source,
        }


def _fallback_plan(goal: str, platforms: list[str] | None) -> CrawlPlan:
    g = goal.strip()
    plats = [p for p in (platforms or []) if p in _VALID_PLATFORMS]
    if not plats:
        plats = ["bing", "csdn", "web"]
    return CrawlPlan(
        goal=g,
        primary_query=g,
        user_need=g,
        sub_queries=[],
        suggested_platforms=plats,
        negative_hints=[],
        min_article_chars=400,
        max_pages=15,
        notes="规则回退（AI 未启用或不可用）",
        source="fallback",
    )


def plan_crawl_task(
    goal: str,
    *,
    user_need: str | None = None,
    platforms: list[str] | None = None,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 75.0,
    use_ai: bool = True,
) -> CrawlPlan:
    """
  根据用户目标生成采集计划（子查询、平台、详细需求、噪声提示）。
    """
    g = (goal or "").strip()
    if not g:
        return _fallback_plan("主题", platforms)

    if not use_ai:
        plan = _fallback_plan(g, platforms)
        if user_need:
            plan.user_need = user_need.strip()
        return plan

    plat_hint = ", ".join(platforms) if platforms else "bing, csdn, web, bilibili"
    prompt = (
        "你是 AI 爬虫任务规划器。根据用户目标，输出采集计划 JSON，不要其它文字。\n"
        f"用户目标: {g}\n"
        f"用户补充需求: {(user_need or g).strip()}\n"
        f"可选平台 id: web, bilibili, csdn, juejin, zhihu, github, segmentfault, bing\n"
        f"用户已选平台（可调整）: {plat_hint}\n\n"
        "要求:\n"
        "- primary_query: 主搜索词（简短）\n"
        "- sub_queries: 2~4 个补充搜索词，覆盖不同角度\n"
        "- user_need: 给后续 AI 质检用的详细中文说明（包含要/不要什么）\n"
        "- suggested_platforms: 3~6 个平台 id\n"
        "- negative_hints: 标题/内容应排除的噪声词（如电影、球队名）\n"
        "- min_article_chars: 建议最少正文字数 200~800\n"
        "- max_pages: 建议最多抓取页数 8~25\n"
        "- notes: 一句话策略\n\n"
        "严格 JSON 示例:\n"
        '{"primary_query":"东北虎","sub_queries":["东北虎 野生 种群","东北虎 栖息地 保护"],'
        '"user_need":"只要野生东北虎保护与种群科普，不要电影、球队、游戏昵称",'
        '"suggested_platforms":["bing","csdn","web"],'
        '"negative_hints":["电影","麻将","球队"],'
        '"min_article_chars":400,"max_pages":15,"notes":"科普与新闻优先"}'
    )
    try:
        obj = ollama_generate_json(prompt, model=model, host=host, timeout=timeout)
        primary = str(obj.get("primary_query") or g).strip() or g
        sub = [str(x).strip() for x in (obj.get("sub_queries") or []) if str(x).strip()]
        need = str(obj.get("user_need") or user_need or g).strip()
        sug = [
            str(x).strip().lower()
            for x in (obj.get("suggested_platforms") or [])
            if str(x).strip().lower() in _VALID_PLATFORMS
        ]
        if platforms:
            for p in platforms:
                pk = p.strip().lower()
                if pk in _VALID_PLATFORMS and pk not in sug:
                    sug.append(pk)
        if not sug:
            sug = ["bing", "csdn", "web"]
        neg = [str(x).strip() for x in (obj.get("negative_hints") or []) if str(x).strip()]
        try:
            mac = int(obj.get("min_article_chars") or 400)
        except (TypeError, ValueError):
            mac = 400
        try:
            mp = int(obj.get("max_pages") or 15)
        except (TypeError, ValueError):
            mp = 15
        return CrawlPlan(
            goal=g,
            primary_query=primary,
            user_need=need,
            sub_queries=sub[:5],
            suggested_platforms=sug[:8],
            negative_hints=neg[:12],
            min_article_chars=max(100, min(2000, mac)),
            max_pages=max(5, min(50, mp)),
            notes=str(obj.get("notes") or "").strip(),
            source="ollama",
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError, ValueError):
        plan = _fallback_plan(g, platforms)
        if user_need:
            plan.user_need = user_need.strip()
        plan.notes = "规划失败，使用回退计划"
        return plan
