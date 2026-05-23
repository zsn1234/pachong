#!/usr/bin/env python3
"""
Automatic discovery for unfamiliar Bilibili hub / list pages.

Pipeline (no Playwright required):
  1. Fetch page HTML (Referer + optional Cookie)
  2. Parse embedded SPA JSON (__INITIAL_STATE__, __NEXT_DATA__, …)
  3. Collect API URL candidates (HTML scripts + JSON strings + URL heuristics)
  4. Probe each candidate JSON API; score responses by video-like rows
  5. Normalize best list to standard feed cards (bvid, title, cover, …)

Explicit URL→API mappings in bilibili_link.py remain preferred (faster, stable).
Use this module for unmapped /v/popular/* paths and as fallback when mapped fetch is empty.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from bilibili_video_copy import BV_RE, UA, http_json, normalize_avatar_url

_BILI_API_RE = re.compile(
    r"https://(?:api|app)\.bilibili\.com/[a-zA-Z0-9_/?=&.%:-]+",
    re.I,
)
_EMBED_MARKERS = (
    ("__INITIAL_STATE__", re.compile(r"__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;", re.S)),
    ("__NEXT_DATA__", re.compile(r"__NEXT_DATA__\s*=\s*(\{.*?\})\s*<", re.S)),
    ("__pinia", re.compile(r"window\.__pinia\s*=\s*(\{.*?\})\s*;", re.S)),
)
_PATH_ZONE_RE = re.compile(r"/v/popular/([a-z0-9]+)", re.I)
_SKIP_API_PARTS = re.compile(
    r"/(user|member|nav|search|reply|danmaku|tag|coin|like|share|report|gaia|garb|vip|pay)",
    re.I,
)


@dataclass
class AutoDiscoverResult:
    items: list[dict[str, Any]] = field(default_factory=list)
    api_url: str | None = None
    method: str = "none"  # embedded | api | none
    tried_apis: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    hints: dict[str, Any] = field(default_factory=dict)


def fetch_page_html(url: str, cookie: str | None = None, *, timeout: float = 20.0) -> str:
    headers = {
        "User-Agent": UA,
        "Referer": url if "bilibili.com" in url else "https://www.bilibili.com/",
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    }
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_embedded_json(html: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, pat in _EMBED_MARKERS:
        m = pat.search(html)
        if not m:
            continue
        try:
            found[name] = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
    return found


def discover_api_urls(html: str, *, limit: int = 40) -> list[str]:
    return sorted(set(_BILI_API_RE.findall(html)))[:limit]


def discover_page_hints(url: str, cookie: str | None = None) -> dict[str, Any]:
    hints: dict[str, Any] = {"url": url, "embedded_keys": [], "api_urls": [], "error": None}
    try:
        html = fetch_page_html(url, cookie)
        embedded = extract_embedded_json(html)
        hints["embedded_keys"] = list(embedded.keys())
        hints["api_urls"] = discover_api_urls(html)
        if embedded:
            hints["embedded_sample_keys"] = {
                k: list(v.keys())[:12] if isinstance(v, dict) else type(v).__name__
                for k, v in embedded.items()
            }
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        hints["error"] = str(e)
    return hints


def _looks_like_video_row(d: dict[str, Any]) -> bool:
    if not d.get("title"):
        return False
    if str(d.get("bvid", "")).strip():
        return True
    if d.get("aid") or d.get("param"):
        return True
    if str(d.get("goto", "")).lower() in ("av", "bangumi", "pgc"):
        return True
    if d.get("season_id") and (d.get("cover") or d.get("pic")):
        return True
    return False


def _bvid_from_dict(d: dict[str, Any]) -> str:
    b = str(d.get("bvid", "")).strip()
    if b:
        return b
    for key in ("short_link_v2", "short_link", "uri", "link"):
        m = BV_RE.search(str(d.get(key, "")))
        if m:
            return m.group(0)
    return ""


def normalize_discovered_row(d: dict[str, Any], *, source: str = "auto") -> dict[str, Any] | None:
    """Map assorted API / embedded rows to feed card shape."""
    if not _looks_like_video_row(d):
        return None

    if str(d.get("goto", "")).lower() == "av" or d.get("card_goto") == "av":
        bvid = _bvid_from_dict(d)
        param = str(d.get("param", "")).strip()
        title = str(d.get("title", "")).strip()
        cover = str(d.get("cover", "") or d.get("pic", "")).strip()
        video_url = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
        if not video_url and param.isdigit():
            video_url = f"https://www.bilibili.com/video/av{param}"
        return {
            "source": source,
            "bvid": bvid,
            "aid": int(param) if param.isdigit() else int(d.get("aid", 0) or 0),
            "title": title,
            "description": str(d.get("rcmd_reason", "") or d.get("desc", "")).strip(),
            "partition": "",
            "play": 0,
            "like": 0,
            "reply": 0,
            "created_label": str(d.get("right_desc_2", "") or "").strip(),
            "length": str(d.get("cover_right_text_1", "") or "").strip(),
            "url": video_url,
            "owner_name": str(d.get("right_desc_1", "") or (d.get("owner") or {}).get("name", "")).strip(),
            "owner_mid": str(d.get("author_id", "") or (d.get("owner") or {}).get("mid", "")).strip(),
            "cover": normalize_avatar_url(cover),
        }

    owner = d.get("owner") if isinstance(d.get("owner"), dict) else {}
    stat = d.get("stat") if isinstance(d.get("stat"), dict) else {}
    bvid = _bvid_from_dict(d)
    ss = int(d.get("season_id") or 0)
    pgc_url = str(d.get("url", "")).strip()
    if not pgc_url and ss:
        pgc_url = f"https://www.bilibili.com/bangumi/play/ss{ss}"
    video_url = f"https://www.bilibili.com/video/{bvid}" if bvid else pgc_url
    created = int(d.get("pubdate", 0) or d.get("ctime", 0) or 0)
    t = ""
    if created:
        try:
            from datetime import datetime, timezone

            t = datetime.fromtimestamp(created, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            t = ""
    return {
        "source": source,
        "bvid": bvid,
        "season_id": ss or None,
        "aid": int(d.get("aid", 0) or 0),
        "title": str(d.get("title", "")).strip(),
        "description": str(d.get("desc", "") or d.get("description", "")).strip()[:500],
        "partition": str(d.get("tname", "") or d.get("typename", "")).strip(),
        "play": int(stat.get("view", 0) or d.get("play", 0) or 0),
        "like": int(stat.get("like", 0) or 0),
        "reply": int(stat.get("reply", 0) or d.get("video_review", 0) or 0),
        "created_label": t or str(d.get("create", "")).strip(),
        "length": str(d.get("duration", "")).strip(),
        "url": video_url,
        "pgc_url": pgc_url if ss else "",
        "owner_name": str(owner.get("name", "") or d.get("author", "")).strip(),
        "owner_mid": str(owner.get("mid", "") or d.get("mid", "")).strip(),
        "cover": normalize_avatar_url(str(d.get("pic", "") or d.get("cover", ""))),
    }


def _find_video_lists_in_json(obj: Any, *, max_lists: int = 12) -> list[list[dict[str, Any]]]:
    found: list[list[dict[str, Any]]] = []

    def walk(node: Any) -> None:
        if len(found) >= max_lists:
            return
        if isinstance(node, list) and len(node) >= 2:
            dicts = [x for x in node if isinstance(x, dict)]
            if len(dicts) >= 2:
                hits = sum(1 for x in dicts if _looks_like_video_row(x))
                if hits >= max(2, len(dicts) // 2):
                    found.append(dicts)
                    return
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(obj)
    return found


def _items_from_json_blob(obj: Any, *, limit: int, source: str) -> list[dict[str, Any]]:
    lists = _find_video_lists_in_json(obj)
    lists.sort(key=len, reverse=True)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lst in lists:
        for row in lst:
            if not isinstance(row, dict):
                continue
            card = normalize_discovered_row(row, source=source)
            if not card or not card.get("title"):
                continue
            key = str(card.get("bvid") or "") or f"{card.get('aid')}:{card.get('title')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(card)
            if len(out) >= limit:
                return out
    return out


def _score_api_payload(data: dict[str, Any]) -> int:
    if data.get("code") not in (0, None) and data.get("code") != "0":
        if int(data.get("code") or -1) != 0:
            return 0
    items = _items_from_json_blob(data, limit=100, source="auto")
    score = 0
    for it in items:
        score += 10
        if it.get("bvid"):
            score += 5
        if it.get("cover"):
            score += 1
    return score


def _api_priority(url: str, page_url: str) -> int:
    """Lower = try earlier."""
    low = url.lower()
    if _SKIP_API_PARTS.search(low):
        return 900
    p = 100
    if "popular" in low or "ranking" in low or "rank" in low:
        p = 10
    if "pgc" in low and "rank" in low:
        p = 15
    if "web-interface" in low or "app.bilibili.com/x/v2/show/popular" in low:
        p = min(p, 20)
    if page_url.split("?")[0].rstrip("/") in url.rstrip("/"):
        p -= 5
    m = _PATH_ZONE_RE.search(page_url)
    if m and m.group(1).lower() in low:
        p -= 10
    if "wbi" in low or "sign" in low:
        p += 50
    return p


def build_api_candidates(page_url: str, html: str, embedded: dict[str, Any]) -> list[str]:
    seen: set[str] = set()
    ordered: list[tuple[int, str]] = []

    def add(url: str, prio: int) -> None:
        u = url.split('"')[0].split("'")[0].rstrip("\\")
        if not u.startswith("http") or u in seen:
            return
        if "bilibili.com" not in u:
            return
        seen.add(u)
        ordered.append((prio, u))

    for u in discover_api_urls(html, limit=50):
        add(u, _api_priority(u, page_url))

    for blob in embedded.values():
        try:
            text = json.dumps(blob, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        for u in _BILI_API_RE.findall(text):
            add(u, _api_priority(u, page_url) + 5)

    low_path = page_url.lower().split("?")[0]
    m = _PATH_ZONE_RE.search(low_path)
    zone = m.group(1) if m else ""
    m_num = re.search(r"[\?&]num=(\d+)", page_url, re.I)

    add("https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1", 30)
    add("https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all", 35)

    if zone == "weekly" or "weekly" in low_path:
        num = m_num.group(1) if m_num else "373"
        add(
            f"https://app.bilibili.com/x/v2/show/popular/selected?type=weekly_selected&number={num}",
            5,
        )
        add(f"https://api.bilibili.com/x/web-interface/popular/series/one?number={num}", 8)
    if zone == "history":
        add("https://api.bilibili.com/x/web-interface/popular/precious", 5)

    if zone and zone not in ("all", "rank", "weekly", "history"):
        try:
            from bilibili_link import POPULAR_ZONE_RID, popular_rank_spec_for_slug

            zr = POPULAR_ZONE_RID.get(zone)
            if zr:
                add(f"https://api.bilibili.com/x/web-interface/ranking/region?rid={zr}&day=3", 12)
            spec = popular_rank_spec_for_slug(zone)
            if spec and str(spec.get("kind", "")).startswith("pgc"):
                st = int(spec.get("season_type") or 0)
                base = (
                    "https://api.bilibili.com/pgc/web/rank/list"
                    if spec.get("kind") == "pgc_web"
                    else "https://api.bilibili.com/pgc/season/rank/web/list"
                )
                add(f"{base}?day=3&season_type={st}", 12)
            elif spec and spec.get("rid"):
                add(
                    f"https://api.bilibili.com/x/web-interface/ranking/v2?rid={spec['rid']}&type=all",
                    12,
                )
        except ImportError:
            pass

    ordered.sort(key=lambda x: x[0])
    return [u for _, u in ordered]


def _fetch_api_json(api_url: str, page_url: str, cookie: str | None) -> dict[str, Any] | None:
    headers = {
        "User-Agent": UA,
        "Referer": page_url,
        "Accept": "application/json",
    }
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()
    host = urllib.parse.urlparse(api_url).netloc
    if host == "app.bilibili.com":
        req = urllib.request.Request(api_url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError):
            return None
    try:
        return http_json(api_url, cookie)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, RuntimeError, json.JSONDecodeError):
        return None


def auto_discover_popular_feed(
    page_url: str,
    cookie: str | None = None,
    *,
    limit: int = 30,
    max_api_probes: int = 10,
) -> AutoDiscoverResult:
    """
    Automatically discover and extract a video list for an unfamiliar Bilibili hub URL.
    """
    result = AutoDiscoverResult()
    page_url = page_url.strip()
    if not page_url:
        result.errors.append("链接为空")
        return result

    try:
        html = fetch_page_html(page_url, cookie)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        result.errors.append(f"页面抓取失败: {e}")
        return result

    embedded = extract_embedded_json(html)
    result.hints = {
        "embedded_keys": list(embedded.keys()),
        "api_urls_in_html": len(discover_api_urls(html)),
    }

    for _name, blob in embedded.items():
        batch = _items_from_json_blob(blob, limit=limit, source="embedded")
        if len(batch) >= 3:
            result.items = batch[:limit]
            result.method = "embedded"
            result.api_url = f"html:{_name}"
            return result

    candidates = build_api_candidates(page_url, html, embedded)
    best_score = 0
    best_items: list[dict[str, Any]] = []
    best_url: str | None = None

    for api_url in candidates[:max_api_probes]:
        result.tried_apis.append(api_url)
        payload = _fetch_api_json(api_url, page_url, cookie)
        if not payload:
            time.sleep(0.06)
            continue
        score = _score_api_payload(payload)
        items = _items_from_json_blob(payload, limit=limit, source="auto")
        if score > best_score and items:
            best_score = score
            best_items = items
            best_url = api_url
        time.sleep(0.08)

    if best_items:
        result.items = best_items[:limit]
        result.api_url = best_url
        result.method = "api"
        return result

    result.errors.append(
        "自动发现未找到足够视频数据。"
        "该页可能需登录 Cookie、WBI 签名，或需浏览器渲染（可配置 cookie.txt 后重试）。"
    )
    if candidates:
        result.errors.append(f"已尝试 {len(result.tried_apis)} 个接口，示例: {candidates[0][:80]}…")
    return result
