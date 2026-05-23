#!/usr/bin/env python3
"""
AI-assisted relevance gating for the search-then-crawl pipeline.

Uses local Ollama (same stack as bilibili_video_copy / local_video_understand).
Falls back to keyword heuristics when Ollama is unavailable.

Gates:
  1) SERP — title + snippet only (cheap, before fetching pages)
  2) Page — title + excerpt after extract (before keeping in report)
  3) Images — sampled article images via Ollama vision (llava, etc.)
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2:latest"
DEFAULT_VISION_MODEL = "llava"
DEFAULT_MIN_SCORE = 6.0
DEFAULT_MAX_IMAGES = 4
_IMAGE_MAX_BYTES = 900_000
_SKIP_IMG_URL_RE = re.compile(
    r"(avatar|icon|logo|emoji|spacer|pixel|1x1|blank\.|loading\.|lazy|favicon|qr\.|qrcode)",
    re.I,
)


@dataclass
class RelevanceVerdict:
    relevant: bool
    score: float  # 0–10
    reason: str
    source: str  # ollama | keyword | error


def _ollama_generate(
    prompt: str,
    *,
    model: str,
    host: str,
    timeout: float,
) -> str:
    host = host.rstrip("/")
    url = f"{host}/api/generate"
    payload = {"model": model, "prompt": prompt, "stream": False}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    text = str(raw.get("response", "")).strip()
    if not text:
        raise RuntimeError("Ollama returned empty response")
    return text


def _parse_verdict_text(text: str, *, fallback_relevant: bool = False) -> RelevanceVerdict:
    """Parse model output: JSON block or SCORE/RELEVANT/REASON lines."""
    t = text.strip()
    m_json = re.search(r"\{[^{}]*\"score\"[^{}]*\}", t, re.I | re.S)
    if m_json:
        try:
            obj = json.loads(m_json.group(0))
            score = float(obj.get("score", 0))
            rel = obj.get("relevant")
            if isinstance(rel, str):
                relevant = rel.strip().lower() in ("yes", "true", "1", "y", "是", "相关")
            else:
                relevant = bool(rel)
            reason = str(obj.get("reason") or obj.get("explanation") or "").strip()
            if score >= DEFAULT_MIN_SCORE:
                relevant = True
            return RelevanceVerdict(
                relevant=relevant,
                score=max(0.0, min(10.0, score)),
                reason=reason or t[:120],
                source="ollama",
            )
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    score_m = re.search(r"score\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", t, re.I)
    rel_m = re.search(
        r"relevant\s*[:=]\s*(yes|no|true|false|是|否|相关|不相关)",
        t,
        re.I,
    )
    reason_m = re.search(r"reason\s*[:=]\s*(.+)", t, re.I)
    score = float(score_m.group(1)) if score_m else (7.0 if fallback_relevant else 3.0)
    if rel_m:
        token = rel_m.group(1).lower()
        relevant = token in ("yes", "true", "是", "相关")
    else:
        relevant = score >= DEFAULT_MIN_SCORE
    reason = (reason_m.group(1).strip() if reason_m else t[:160]).strip()
    return RelevanceVerdict(
        relevant=relevant,
        score=max(0.0, min(10.0, score)),
        reason=reason,
        source="ollama",
    )


def _keyword_verdict(user_need: str, title: str, snippet: str, url: str = "") -> RelevanceVerdict:
    try:
        from search_collect import title_matches_query

        blob = f"{title} {snippet} {url}"
        if title_matches_query(user_need, title, url) or title_matches_query(
            user_need, snippet, url
        ):
            return RelevanceVerdict(
                relevant=True,
                score=7.0,
                reason="关键词匹配（AI 未启用或不可用）",
                source="keyword",
            )
    except ImportError:
        q = user_need.strip().lower()
        blob = f"{title} {snippet} {url}".lower()
        if q and q in blob:
            return RelevanceVerdict(
                relevant=True,
                score=7.0,
                reason="关键词匹配",
                source="keyword",
            )
    return RelevanceVerdict(
        relevant=False,
        score=2.0,
        reason="未匹配关键词",
        source="keyword",
    )


def judge_relevance(
    user_need: str,
    *,
    title: str = "",
    snippet: str = "",
    url: str = "",
    excerpt: str = "",
    stage: str = "serp",
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 45.0,
    min_score: float = DEFAULT_MIN_SCORE,
    use_ai: bool = True,
) -> RelevanceVerdict:
    """
    Decide if a link/page fits the user's need.

    stage: serp (title+snippet) | page (title+excerpt after fetch)
    """
    need = (user_need or "").strip()
    if not need:
        return RelevanceVerdict(
            relevant=True,
            score=10.0,
            reason="未指定需求，默认保留",
            source="keyword",
        )

    if not use_ai:
        return _keyword_verdict(need, title, snippet, url)

    if stage == "page":
        excerpt_blob = (excerpt or snippet)[:6000]
        material = (
            f"标题: {title}\n"
            f"URL: {url}\n"
            f"正文摘要（约 {len(excerpt_blob)} 字）:\n{excerpt_blob}"
        )
        task = (
            "判断该网页正文是否满足用户需求（用于决定是否保留进知识库）。"
            "优先保留信息密度高、与需求直接相关的长文；"
            "剔除只有标题/一两句话、跑题、或仅为导航/列表壳的页面。"
        )
    else:
        material = (
            f"标题: {title}\n"
            f"摘要: {snippet[:500]}\n"
            f"URL: {url}"
        )
        task = "判断该搜索结果是否值得打开并抓取全文（用于过滤无关链接）。"

    prompt = (
        "你是爬虫质量审核助手。只根据给定信息判断相关性，不要编造未出现的事实。\n"
        f"用户需求: {need}\n\n"
        f"{task}\n\n"
        f"{material}\n\n"
        "严格输出以下 JSON（不要其它文字）：\n"
        '{"relevant": true或false, "score": 0到10的整数, "reason": "一句话中文理由"}'
    )
    try:
        raw = _ollama_generate(prompt, model=model, host=host, timeout=timeout)
        verdict = _parse_verdict_text(raw)
        if verdict.score < min_score:
            verdict.relevant = False
        elif verdict.score >= min_score:
            verdict.relevant = True
        return verdict
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError) as e:
        fb = _keyword_verdict(need, title, snippet, url)
        fb.reason = f"AI 不可用({e})，{fb.reason}"
        fb.source = "error"
        return fb


def filter_serp_candidates(
    user_need: str,
    candidates: list[Any],
    *,
    title_attr: str = "title",
    url_attr: str = "url",
    snippet_attr: str = "snippet",
    top_keep: int = 30,
    min_score: float = DEFAULT_MIN_SCORE,
    use_ai: bool = True,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 35.0,
    on_progress: Any = None,
) -> tuple[list[Any], list[dict]]:
    """
    Score each candidate; return (kept_sorted, rejected_log).
    Candidates can be ScoredLink or dict-like.
    """
    scored: list[tuple[float, Any, RelevanceVerdict]] = []
    rejected: list[dict] = []

    for i, item in enumerate(candidates):
        if hasattr(item, title_attr):
            title = str(getattr(item, title_attr, "") or "")
            url = str(getattr(item, url_attr, "") or "")
            snippet = str(getattr(item, snippet_attr, "") or "")
        elif isinstance(item, dict):
            title = str(item.get(title_attr) or item.get("title") or "")
            url = str(item.get(url_attr) or item.get("url") or "")
            snippet = str(item.get(snippet_attr) or item.get("description") or "")
        else:
            continue

        if on_progress:
            on_progress(i + 1, len(candidates), url[:80])

        v = judge_relevance(
            user_need,
            title=title,
            snippet=snippet,
            url=url,
            stage="serp",
            model=model,
            host=host,
            timeout=timeout,
            min_score=min_score,
            use_ai=use_ai,
        )
        if v.relevant:
            scored.append((v.score, item, v))
        else:
            rejected.append(
                {"url": url, "title": title, "score": v.score, "reason": v.reason}
            )

    scored.sort(key=lambda x: (-x[0], str(getattr(x[1], url_attr, ""))))
    kept = [x[1] for x in scored[:top_keep]]
    return kept, rejected


def _image_url_ok(url: str) -> bool:
    u = (url or "").strip()
    if not u or not re.match(r"^https?://", u, re.I):
        return False
    if u.lower().startswith("data:"):
        return False
    if _SKIP_IMG_URL_RE.search(u):
        return False
    path = urllib.parse.urlparse(u).path.lower()
    if path.endswith((".svg", ".gif")) and "chart" not in path:
        return False
    return True


def download_image_base64(
    url: str,
    *,
    referer: str = "",
    cookie: str | None = None,
    timeout: float = 20.0,
    max_bytes: int = _IMAGE_MAX_BYTES,
) -> str | None:
    """Download remote image and return base64 for Ollama vision."""
    if not _image_url_ok(url):
        return None
    try:
        from scrapling_fetch import DEFAULT_UA
    except ImportError:
        DEFAULT_UA = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raw = raw[:max_bytes]
            if len(raw) < 200:
                return None
            ct = str(resp.headers.get("Content-Type", "")).lower()
            if ct and "image" not in ct and "octet-stream" not in ct:
                return None
            return base64.b64encode(raw).decode("ascii")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
        return None


def judge_image_relevance(
    user_need: str,
    *,
    image_b64: str,
    alt: str = "",
    page_title: str = "",
    page_url: str = "",
    vision_model: str = DEFAULT_VISION_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 55.0,
    min_score: float = DEFAULT_MIN_SCORE,
) -> RelevanceVerdict:
    """Vision model: does this crawled image support the search topic / user need?"""
    need = (user_need or "").strip()
    if not need or not image_b64:
        return RelevanceVerdict(
            relevant=True,
            score=10.0,
            reason="未指定需求或无图片数据",
            source="keyword",
        )

    from local_video_understand import ollama_chat

    prompt = (
        "你是爬虫图片审核助手。根据画面判断是否与用户需求相关。\n"
        f"用户需求/搜索主题: {need}\n"
        f"网页标题: {page_title[:200]}\n"
        f"网页 URL: {page_url[:300]}\n"
        f"图片 alt/说明: {alt[:200]}\n\n"
        "规则:\n"
        "- 保留：与主题直接相关的示意图、照片、截图、图表、教程步骤图。\n"
        "- 剔除：站点 logo、广告、无关表情包、纯装饰、二维码、头像、无关产品图。\n"
        "- 不要编造画面里没有的内容。\n\n"
        "严格输出 JSON（不要其它文字）：\n"
        '{"relevant": true或false, "score": 0到10的整数, "reason": "一句话中文"}'
    )
    try:
        raw = ollama_chat(host, vision_model, prompt, [image_b64], timeout)
        verdict = _parse_verdict_text(raw)
        verdict.source = "ollama-vision"
        if verdict.score < min_score:
            verdict.relevant = False
        elif verdict.score >= min_score:
            verdict.relevant = True
        return verdict
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError) as e:
        return RelevanceVerdict(
            relevant=True,
            score=5.0,
            reason=f"视觉模型不可用({e})，跳过图片校验",
            source="error",
        )


@dataclass
class ImageVerifySummary:
    relevant: bool
    score: float
    reason: str
    source: str
    checked: int = 0
    per_image: list[dict[str, Any]] = field(default_factory=list)


def verify_crawled_images(
    user_need: str,
    images: list[dict[str, Any]],
    *,
    page_title: str = "",
    page_url: str = "",
    referer: str = "",
    cookie: str | None = None,
    max_images: int = DEFAULT_MAX_IMAGES,
    vision_model: str = DEFAULT_VISION_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 55.0,
    min_score: float = DEFAULT_MIN_SCORE,
    require_match: bool = True,
) -> ImageVerifySummary:
    """
    Sample up to ``max_images`` article images; use vision to match search topic.

    If ``require_match`` and at least one image was checked: page passes when
    any image scores >= min_score. If none checked (download/vision all failed),
    returns pass (does not block pipeline).
    """
    need = (user_need or "").strip()
    if not need:
        return ImageVerifySummary(
            relevant=True,
            score=10.0,
            reason="未指定需求",
            source="keyword",
        )

    candidates: list[dict[str, str]] = []
    for m in images:
        if not isinstance(m, dict):
            continue
        u = str(m.get("url") or "").strip()
        if _image_url_ok(u):
            candidates.append(
                {
                    "url": u,
                    "alt": str(m.get("alt") or m.get("title") or ""),
                }
            )
            if len(candidates) >= max(1, max_images):
                break

    if not candidates:
        return ImageVerifySummary(
            relevant=True,
            score=10.0,
            reason="页面无可校验图片",
            source="keyword",
            checked=0,
        )

    ref = referer or page_url
    per: list[dict[str, Any]] = []
    best_score = 0.0
    any_relevant = False
    checked = 0

    for item in candidates[: max(1, max_images)]:
        b64 = download_image_base64(
            item["url"],
            referer=ref,
            cookie=cookie,
            timeout=min(25.0, timeout * 0.4),
        )
        if not b64:
            per.append(
                {
                    "url": item["url"],
                    "alt": item["alt"],
                    "skipped": True,
                    "reason": "图片下载失败",
                }
            )
            continue
        checked += 1
        v = judge_image_relevance(
            need,
            image_b64=b64,
            alt=item["alt"],
            page_title=page_title,
            page_url=page_url,
            vision_model=vision_model,
            host=host,
            timeout=timeout,
            min_score=min_score,
        )
        best_score = max(best_score, v.score)
        if v.relevant:
            any_relevant = True
        per.append(
            {
                "url": item["url"],
                "alt": item["alt"],
                "relevant": v.relevant,
                "score": v.score,
                "reason": v.reason,
                "source": v.source,
            }
        )

    if checked == 0:
        return ImageVerifySummary(
            relevant=True,
            score=5.0,
            reason="图片均未能下载，跳过视觉校验",
            source="error",
            checked=0,
            per_image=per,
        )

    if not require_match:
        return ImageVerifySummary(
            relevant=True,
            score=best_score,
            reason="仅记录图片相关度，未强制过滤",
            source="ollama-vision",
            checked=checked,
            per_image=per,
        )

    if any_relevant:
        hit = next((p for p in per if p.get("relevant")), per[0])
        return ImageVerifySummary(
            relevant=True,
            score=best_score,
            reason=str(hit.get("reason") or "至少一张图片与主题相关"),
            source="ollama-vision",
            checked=checked,
            per_image=per,
        )

    worst = per[-1] if per else {}
    return ImageVerifySummary(
        relevant=False,
        score=best_score,
        reason=str(worst.get("reason") or "已检图片均与搜索主题不符"),
        source="ollama-vision",
        checked=checked,
        per_image=per,
    )
