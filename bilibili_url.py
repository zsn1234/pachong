#!/usr/bin/env python3
"""
Unified Bilibili URL resolver: paste a link → detect type → fetch available basic metadata.

Supports (best-effort):
  - Video: BV / av / b23.tv short links
  - User space: space.bilibili.com/UID, numeric UID, @nickname (cookie)
  - Site homepage: popular / ranking feed (not a single UP or video)
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from bilibili_link import (
    bangumi_ss_to_first_bvid,
    collect_activity_report,
    collect_article_report,
    collect_bangumi_report,
    collect_generic_report,
    collect_live_report,
    collect_playlist_report,
    is_bilibili_homepage,
    is_popular_feed_url,
    looks_like_bilibili_url,
    parse_popular_feed_url,
    popular_rank_spec_for_slug,
    resolve_bilibili_link,
    resolve_bilibili_url,
)
from bilibili_space import (
    SpaceCollectOptions,
    classify_bilibili_target,
    collect_space_report,
    extract_mid,
)
from bilibili_video_copy import (
    BV_RE,
    UA,
    extract_bvid,
    fetch_view,
    http_json,
    normalize_avatar_url,
    resolve_cookie_header,
)

AV_RE = re.compile(r"\bav(\d+)\b", re.I)


@dataclass
class BilibiliUrlResult:
    """Result of URL-only basic fetch."""

    kind: str  # video | space | homepage | live | article | bangumi | cheese | playlist | generic
    input_url: str
    resolved_url: str
    basic: dict[str, Any]
    report: str
    space_data: dict | None = None
    video_view: dict | None = None
    homepage_items: list[dict] | None = None

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "input_url": self.input_url,
            "resolved_url": self.resolved_url,
            "basic": self.basic,
            "report": self.report,
            "space_data": self.space_data,
            "video_view": self.video_view,
            "homepage_items": self.homepage_items,
        }


def extract_video_ref(text: str) -> tuple[str, str | int]:
    """Return ('bvid', id) or ('aid', int)."""
    m = BV_RE.search(text)
    if m:
        return "bvid", m.group(0)
    m = AV_RE.search(text)
    if m:
        return "aid", int(m.group(1))
    raise ValueError("未找到 BV 号或 av 号")


def fetch_view_ref(ref_type: str, ref: str | int, cookie: str | None) -> dict:
    if ref_type == "bvid":
        return fetch_view(str(ref), cookie)
    q = urllib.parse.urlencode({"aid": str(ref)})
    data = http_json(f"https://api.bilibili.com/x/web-interface/view?{q}", cookie=cookie)
    if data.get("code") != 0:
        raise RuntimeError(f"view API error: code={data.get('code')} message={data.get('message')}")
    return data["data"]


def _format_ts(ts: int) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def video_basic_from_view(view: dict, resolved_url: str) -> dict[str, Any]:
    owner = view.get("owner") if isinstance(view.get("owner"), dict) else {}
    stat = view.get("stat") if isinstance(view.get("stat"), dict) else {}
    bvid = str(view.get("bvid", ""))
    mid = str(owner.get("mid", ""))
    return {
        "type": "video",
        "bvid": bvid,
        "aid": int(view.get("aid", 0) or 0),
        "title": str(view.get("title", "")).strip(),
        "description": str(view.get("desc", "")).strip(),
        "partition": str(view.get("tname", "")).strip(),
        "pub_time": _format_ts(int(view.get("pubdate", 0) or 0)),
        "duration_sec": int(view.get("duration", 0) or 0),
        "url": resolved_url if "/video/" in resolved_url else f"https://www.bilibili.com/video/{bvid}",
        "owner": {
            "mid": mid,
            "name": str(owner.get("name", "")).strip(),
            "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
        },
        "stats": {
            "view": int(stat.get("view", 0) or 0),
            "danmaku": int(stat.get("danmaku", 0) or 0),
            "reply": int(stat.get("reply", 0) or 0),
            "favorite": int(stat.get("favorite", 0) or 0),
            "coin": int(stat.get("coin", 0) or 0),
            "share": int(stat.get("share", 0) or 0),
            "like": int(stat.get("like", 0) or 0),
        },
    }


def video_item_from_feed(v: dict, *, source: str) -> dict[str, Any]:
    owner = v.get("owner") if isinstance(v.get("owner"), dict) else {}
    stat = v.get("stat") if isinstance(v.get("stat"), dict) else {}
    bvid = str(v.get("bvid", "")).strip()
    aid = int(v.get("aid", 0) or 0)
    created = int(v.get("pubdate", 0) or v.get("ctime", 0) or 0)
    t = ""
    if created:
        try:
            t = datetime.fromtimestamp(created, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            t = ""
    duration = int(v.get("duration", 0) or 0)
    length = ""
    if duration:
        m, s = divmod(duration, 60)
        h, m = divmod(m, 60)
        length = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    return {
        "source": source,
        "bvid": bvid,
        "aid": aid,
        "title": str(v.get("title", "")).strip(),
        "description": str(v.get("desc", "")).strip(),
        "partition": str(v.get("tname", "") or v.get("tnamev2", "")).strip(),
        "play": int(stat.get("view", 0) or v.get("play", 0) or 0),
        "like": int(stat.get("like", 0) or 0),
        "reply": int(stat.get("reply", 0) or v.get("video_review", 0) or 0),
        "created_label": t,
        "length": length,
        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else str(v.get("short_link_v2", "")),
        "owner_name": str(owner.get("name", "")).strip(),
        "owner_mid": str(owner.get("mid", "")).strip(),
        "cover": normalize_avatar_url(str(v.get("pic", "") or v.get("cover", ""))),
    }


def _http_json_app(url: str, cookie: str | None, *, referer: str) -> dict:
    """app.bilibili.com JSON (weekly 每周必看等)."""
    headers = {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": "application/json",
    }
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def resolve_weekly_number(url: str, cookie: str | None) -> int:
    m = re.search(r"[\?&]num=(\d+)", url, re.I)
    if m:
        return int(m.group(1))
    data = _http_json_app(
        "https://app.bilibili.com/x/v2/show/popular/selected/series?type=weekly_selected",
        cookie,
        referer="https://www.bilibili.com/v/popular/weekly",
    )
    if data.get("code") != 0:
        raise RuntimeError(f"weekly series: code={data.get('code')}")
    series = data.get("data")
    if not isinstance(series, list) or not series:
        raise RuntimeError("weekly series list empty")
    first = series[0]
    if isinstance(first, dict) and first.get("number"):
        return int(first["number"])
    raise RuntimeError("weekly series: no number")


def video_item_from_weekly(item: dict, *, source: str = "weekly") -> dict[str, Any]:
    bvid = str(item.get("bvid", "")).strip()
    param = str(item.get("param", "")).strip()
    title = str(item.get("title", "")).strip()
    cover = str(item.get("cover", "")).strip()
    url = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
    if not url and param.isdigit():
        url = f"https://www.bilibili.com/video/av{param}"
    reason = str(item.get("rcmd_reason", "") or "").strip()
    owner = str(item.get("right_desc_1", "") or "").strip()
    play_txt = str(item.get("right_desc_2", "") or "").strip()
    return {
        "source": source,
        "bvid": bvid,
        "aid": int(param) if param.isdigit() else 0,
        "title": title,
        "description": reason,
        "partition": "每周必看",
        "play": 0,
        "like": 0,
        "reply": 0,
        "created_label": play_txt,
        "length": str(item.get("cover_right_text_1", "") or "").strip(),
        "url": url,
        "owner_name": owner,
        "owner_mid": str(item.get("author_id", "") or ""),
        "cover": normalize_avatar_url(cover),
        "rcmd_reason": reason,
    }


def fetch_weekly_videos(
    cookie: str | None,
    *,
    number: int,
    limit: int = 50,
) -> tuple[list[dict], dict[str, Any]]:
    """Weekly must-watch list for /v/popular/weekly?num=…"""
    referer = f"https://www.bilibili.com/v/popular/weekly?num={number}"
    meta: dict[str, Any] = {"number": number, "api": "app.bilibili.com/weekly_selected"}
    try:
        q = urllib.parse.urlencode(
            {"type": "weekly_selected", "number": str(number)},
        )
        data = _http_json_app(
            f"https://app.bilibili.com/x/v2/show/popular/selected?{q}",
            cookie,
            referer=referer,
        )
        if data.get("code") == 0:
            block = data.get("data") or {}
            raw = block.get("list") if isinstance(block, dict) else None
            if isinstance(raw, list) and raw:
                items = [
                    video_item_from_weekly(v, source="weekly")
                    for v in raw[:limit]
                    if isinstance(v, dict)
                ]
                cfg = block.get("config") if isinstance(block.get("config"), dict) else {}
                meta["subject"] = cfg.get("subject") or block.get("subject")
                meta["name"] = cfg.get("name")
                return items, meta
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError) as e:
        meta["app_error"] = str(e)

    # web API (may need cookie when -352)
    q2 = urllib.parse.urlencode({"number": str(number)})
    data2 = http_json(
        f"https://api.bilibili.com/x/web-interface/popular/series/one?{q2}",
        cookie,
    )
    if data2.get("code") != 0:
        raise RuntimeError(
            f"weekly #{number}: app+web failed (web code={data2.get('code')} {data2.get('message')})"
        )
    block2 = data2.get("data") or {}
    raw2 = block2.get("list")
    if not isinstance(raw2, list):
        raise RuntimeError(f"weekly #{number}: empty list")
    meta["api"] = "api.bilibili.com/popular/series/one"
    cfg2 = block2.get("config") if isinstance(block2.get("config"), dict) else {}
    meta["subject"] = cfg2.get("subject")
    meta["name"] = cfg2.get("name")
    return [video_item_from_feed(v, source="weekly") for v in raw2[:limit] if isinstance(v, dict)], meta


def fetch_precious_videos(cookie: str | None, *, limit: int = 98) -> tuple[list[dict], dict[str, Any]]:
    """入站必刷 — /v/popular/history"""
    data = http_json("https://api.bilibili.com/x/web-interface/popular/precious", cookie)
    if data.get("code") != 0:
        raise RuntimeError(f"precious API: code={data.get('code')} {data.get('message')}")
    block = data.get("data") or {}
    raw = block.get("list")
    if not isinstance(raw, list):
        raise RuntimeError("precious API: empty list")
    meta = {
        "title": block.get("title"),
        "explain": block.get("explain"),
        "api": "api.bilibili.com/popular/precious",
    }
    items = [video_item_from_feed(v, source="precious") for v in raw[:limit] if isinstance(v, dict)]
    return items, meta


def fetch_popular_videos(cookie: str | None, *, ps: int = 20, pn: int = 1) -> list[dict]:
    q = urllib.parse.urlencode({"ps": max(1, min(50, ps)), "pn": max(1, pn)})
    data = http_json(
        f"https://api.bilibili.com/x/web-interface/popular?{q}",
        cookie,
    )
    if data.get("code") != 0:
        raise RuntimeError(f"popular API: code={data.get('code')} {data.get('message')}")
    block = data.get("data") or {}
    raw = block.get("list")
    if not isinstance(raw, list):
        return []
    return [video_item_from_feed(v, source="popular") for v in raw if isinstance(v, dict)]


def video_item_from_region_rank(v: dict, *, source: str) -> dict[str, Any]:
    """Map ranking/region list item to feed card."""
    bvid = str(v.get("bvid", "")).strip()
    return {
        "source": source,
        "bvid": bvid,
        "aid": int(v.get("aid", 0) or 0) if str(v.get("aid", "")).isdigit() else 0,
        "title": str(v.get("title", "")).strip(),
        "description": str(v.get("description", "") or v.get("subtitle", "")).strip(),
        "partition": str(v.get("typename", "")).strip(),
        "play": int(v.get("play", 0) or 0),
        "like": 0,
        "reply": int(v.get("video_review", 0) or 0),
        "created_label": str(v.get("create", "")).strip(),
        "length": str(v.get("duration", "")).strip(),
        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
        "owner_name": str(v.get("author", "")).strip(),
        "owner_mid": str(v.get("mid", "")).strip(),
        "cover": normalize_avatar_url(str(v.get("pic", "") or v.get("cover", ""))),
    }


def fetch_region_ranking_videos(
    cookie: str | None,
    *,
    rid: int,
    day: int = 3,
    limit: int = 30,
) -> list[dict]:
    """Partition trending (e.g. music rid=3) — matches /v/popular/music."""
    q = urllib.parse.urlencode({"rid": str(rid), "day": str(day)})
    data = http_json(
        f"https://api.bilibili.com/x/web-interface/ranking/region?{q}",
        cookie,
    )
    if data.get("code") != 0:
        raise RuntimeError(f"region ranking API: code={data.get('code')} {data.get('message')}")
    raw = data.get("data")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for v in raw[:limit]:
        if isinstance(v, dict):
            out.append(video_item_from_region_rank(v, source="region"))
    return out


def video_item_from_pgc_rank(
    v: dict,
    cookie: str | None,
    *,
    source: str = "pgc",
    resolve_bvid: bool = True,
) -> dict[str, Any]:
    """Map PGC season rank row to list card (resolves first-ep BV for 解析内容)."""
    ss = int(v.get("season_id") or 0)
    stat = v.get("stat") if isinstance(v.get("stat"), dict) else {}
    pgc_url = str(v.get("url") or "").strip()
    if not pgc_url and ss:
        pgc_url = f"https://www.bilibili.com/bangumi/play/ss{ss}"
    new_ep = v.get("new_ep") if isinstance(v.get("new_ep"), dict) else {}
    cover = str(v.get("cover") or v.get("ss_horizontal_cover") or new_ep.get("cover") or "").strip()
    bvid = ""
    if resolve_bvid and ss:
        bvid = bangumi_ss_to_first_bvid(ss, cookie) or ""
        if bvid:
            time.sleep(0.08)
    video_url = f"https://www.bilibili.com/video/{bvid}" if bvid else pgc_url
    rating = v.get("rating") if isinstance(v.get("rating"), dict) else {}
    score = rating.get("score") if isinstance(rating, dict) else None
    return {
        "source": source,
        "bvid": bvid,
        "season_id": ss,
        "title": str(v.get("title", "")).strip(),
        "description": str(v.get("desc", "")).strip()[:500],
        "partition": str((v.get("badge") or "") or "").strip(),
        "play": int(stat.get("view", 0) or 0),
        "like": 0,
        "reply": int(stat.get("danmaku", 0) or 0),
        "created_label": str(v.get("index_show", "") or new_ep.get("index_show", "") or "").strip(),
        "length": "",
        "url": video_url,
        "pgc_url": pgc_url,
        "owner_name": "PGC",
        "owner_mid": "",
        "cover": normalize_avatar_url(cover),
        "rank": int(v.get("rank", 0) or 0),
        "rating_score": score,
    }


def fetch_pgc_ranking_videos(
    cookie: str | None,
    *,
    season_type: int,
    pgc_kind: str = "pgc_season",
    limit: int = 30,
    resolve_bvid: bool = True,
) -> list[dict]:
    """PGC rank list (documentary / movie / tv / variety / guochuang / bangumi)."""
    if pgc_kind == "pgc_web":
        api = "https://api.bilibili.com/pgc/web/rank/list"
    else:
        api = "https://api.bilibili.com/pgc/season/rank/web/list"
    q = urllib.parse.urlencode({"day": "3", "season_type": str(season_type)})
    data = http_json(f"{api}?{q}", cookie)
    if data.get("code") != 0:
        raise RuntimeError(f"PGC ranking API: code={data.get('code')} {data.get('message')}")
    block = data.get("data") or data.get("result") or {}
    raw = block.get("list") if isinstance(block, dict) else block
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for v in raw[:limit]:
        if isinstance(v, dict):
            out.append(
                video_item_from_pgc_rank(
                    v,
                    cookie,
                    source="pgc",
                    resolve_bvid=resolve_bvid,
                )
            )
    return out


def fetch_ranking_videos(
    cookie: str | None,
    *,
    rid: int = 0,
    rank_type: str = "all",
    limit: int = 20,
) -> list[dict]:
    q = urllib.parse.urlencode({"rid": str(rid), "type": rank_type})
    data = http_json(
        f"https://api.bilibili.com/x/web-interface/ranking/v2?{q}",
        cookie,
    )
    if data.get("code") != 0:
        raise RuntimeError(f"ranking API: code={data.get('code')} {data.get('message')}")
    block = data.get("data") or {}
    raw = block.get("list")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for v in raw[:limit]:
        if isinstance(v, dict):
            out.append(video_item_from_feed(v, source="ranking"))
    return out


def collect_popular_feed_page(
    url: str,
    cookie_hdr: str | None,
    *,
    limit: int = 30,
) -> tuple[list[dict], str, dict[str, Any]]:
    """Fetch videos for /v/popular/* ranking or popular hub URLs."""
    feed = parse_popular_feed_url(url)
    errors: list[str] = []
    items: list[dict] = []
    seen_bvid: set[str] = set()

    def add_batch(batch: list[dict], source: str) -> None:
        for it in batch:
            b = str(it.get("bvid", "")).strip()
            if b and b in seen_bvid:
                continue
            if b:
                seen_bvid.add(b)
            it = dict(it)
            it["source"] = source
            items.append(it)

    mode = feed.get("mode", "both")
    zone = feed.get("zone")
    rank_spec = feed.get("rank_spec") if isinstance(feed.get("rank_spec"), dict) else None
    rank_slug = str(feed.get("rank_type") or "all")
    if not rank_spec:
        rank_spec = popular_rank_spec_for_slug(rank_slug)

    basic_api: str | None = None
    precious_explain: str | None = None

    if mode == "auto":
        auto_tried = True
        try:
            from bilibili_page_discover import auto_discover_popular_feed

            discovered = auto_discover_popular_feed(url, cookie_hdr, limit=limit)
            if discovered.items:
                add_batch(discovered.items, "auto")
                basic_api = discovered.api_url
                rank_spec = {"label": f"自动发现({discovered.method})"}
                if discovered.errors:
                    errors.extend(discovered.errors[:2])
            else:
                errors.extend(discovered.errors or ["自动发现: 无结果"])
                if discovered.tried_apis:
                    errors.append(f"已探测接口数: {len(discovered.tried_apis)}")
        except Exception as e:
            errors.append(f"自动发现: {e}")

    if mode == "weekly":
        try:
            num = feed.get("weekly_number")
            if num is None:
                num = resolve_weekly_number(url, cookie_hdr)
            batch, wmeta = fetch_weekly_videos(cookie_hdr, number=int(num), limit=limit)
            add_batch(batch, "weekly")
            if wmeta.get("name"):
                rank_spec = {"label": f"每周必看·{wmeta.get('name')}"}
            else:
                rank_spec = {"label": f"每周必看·第{num}期"}
            basic_api = wmeta.get("api")
        except Exception as e:
            errors.append(f"每周必看: {e}")

    if mode == "precious":
        try:
            batch, pmeta = fetch_precious_videos(cookie_hdr, limit=min(98, limit * 3))
            add_batch(batch, "precious")
            rank_spec = {"label": str(pmeta.get("title") or "入站必刷")}
            basic_api = pmeta.get("api")
            precious_explain = str(pmeta.get("explain") or "").strip() or None
        except Exception as e:
            errors.append(f"入站必刷: {e}")

    if mode == "region":
        try:
            add_batch(
                fetch_region_ranking_videos(
                    cookie_hdr,
                    rid=int(feed.get("rid") or 0),
                    limit=limit,
                ),
                "region",
            )
            basic_api = f"api.bilibili.com/ranking/region?rid={feed.get('rid')}"
        except Exception as e:
            errors.append(f"分区榜({zone or feed.get('rid')}): {e}")
    if mode == "pgc" and rank_spec:
        label = str(rank_spec.get("label") or rank_slug)
        try:
            add_batch(
                fetch_pgc_ranking_videos(
                    cookie_hdr,
                    season_type=int(rank_spec.get("season_type") or 0),
                    pgc_kind=str(rank_spec.get("kind") or "pgc_season"),
                    limit=limit,
                ),
                "pgc",
            )
        except Exception as e:
            errors.append(f"{label}榜(PGC): {e}")
    if mode == "ugc_rank":
        spec = rank_spec or {}
        rid = int(feed.get("rid") if feed.get("rid") is not None else spec.get("rid") or 0)
        rtype = str(spec.get("rank_type") or "all")
        label = str(spec.get("label") or rank_slug)
        try:
            add_batch(
                fetch_ranking_videos(
                    cookie_hdr,
                    rid=rid,
                    rank_type=rtype,
                    limit=limit,
                ),
                "ranking",
            )
        except Exception as e:
            errors.append(f"{label}榜: {e}")
            if not items:
                try:
                    add_batch(fetch_popular_videos(cookie_hdr, ps=min(50, limit)), "popular")
                    errors.append("排行榜接口受限，已改用全站热门")
                except Exception as e2:
                    errors.append(f"热门回退: {e2}")
    if mode in ("ranking", "both"):
        try:
            add_batch(
                fetch_ranking_videos(
                    cookie_hdr,
                    rid=int(feed.get("rid") or 0),
                    rank_type=str(feed.get("rank_type") or "all"),
                    limit=limit,
                ),
                "ranking",
            )
        except Exception as e:
            errors.append(f"排行榜: {e}")
            if not items:
                try:
                    add_batch(fetch_popular_videos(cookie_hdr, ps=min(50, limit)), "popular")
                    errors.append("排行榜接口受限，已改用全站热门")
                except Exception as e2:
                    errors.append(f"热门回退: {e2}")
    if mode == "popular":
        try:
            add_batch(fetch_popular_videos(cookie_hdr, ps=min(50, limit)), "popular")
            basic_api = "api.bilibili.com/x/web-interface/popular"
        except Exception as e:
            errors.append(f"热门: {e}")
    if mode == "both":
        try:
            add_batch(fetch_popular_videos(cookie_hdr, ps=min(50, limit)), "popular")
        except Exception as e:
            errors.append(f"热门: {e}")

    label = "排行榜"
    if rank_spec and rank_spec.get("label"):
        label = str(rank_spec["label"]) + "榜"
    elif mode == "region" and zone:
        label = f"{zone}分区"
    elif mode == "pgc":
        label = f"{rank_slug}榜(PGC)"
    elif mode == "popular":
        label = "全站热门"
    elif mode == "weekly":
        label = (rank_spec or {}).get("label") or "每周必看"
    elif mode == "precious":
        label = (rank_spec or {}).get("label") or "入站必刷"
    elif mode == "auto":
        label = (rank_spec or {}).get("label") or "自动发现"
    elif mode == "both":
        label = "热门+排行榜"
    if mode == "weekly" and not basic_api:
        basic_api = "app.bilibili.com/weekly_selected"
    if mode == "precious" and not basic_api:
        basic_api = "api.bilibili.com/popular/precious"

    basic = {
        "type": "homepage",
        "feed_url": url,
        "feed_mode": mode,
        "feed_api": basic_api,
        "rank_type": feed.get("rank_type"),
        "rank_label": label,
        "item_count": len(items),
        "errors": errors,
    }

    if not items and mode != "auto":
        try:
            from bilibili_page_discover import auto_discover_popular_feed

            discovered = auto_discover_popular_feed(url, cookie_hdr, limit=limit)
            if discovered.items:
                add_batch(discovered.items, "auto")
                basic_api = discovered.api_url
                rank_spec = {"label": "自动发现(回退)"}
                errors.append(f"映射接口无数据，已自动发现({discovered.method})")
            elif discovered.tried_apis:
                errors.append("自动回退失败; 已探测: " + discovered.tried_apis[0][:70])
        except Exception as e:
            errors.append(f"自动回退: {e}")

    if not items and mode == "auto":
        try:
            add_batch(fetch_popular_videos(cookie_hdr, ps=min(50, limit)), "popular")
            basic_api = "api.bilibili.com/x/web-interface/popular (回退)"
            errors.append("自动发现无结果，已改用全站热门")
        except Exception as e:
            errors.append(f"热门回退: {e}")
    lines = [
        f"=== B 站{label}（概要） ===",
        f"来源链接: {url}",
        f"共 {len(items)} 条视频。",
        "",
    ]
    if basic_api:
        lines.append(f"数据接口: {basic_api}")
        lines.append("")
    if precious_explain:
        lines.append(precious_explain)
        lines.append("")
    if errors:
        lines.append("部分接口: " + "; ".join(errors))
        lines.append("")
    if not items:
        lines.append("(暂无数据，请稍后重试或配置 cookie.txt)")
    else:
        for i, v in enumerate(items, 1):
            src_map = {
                "popular": "热门",
                "ranking": "排行",
                "region": "分区",
                "pgc": "PGC",
                "weekly": "每周必看",
                "precious": "入站必刷",
                "auto": "自动",
                "embedded": "嵌入",
            }
            src = src_map.get(v.get("source", ""), v.get("source", ""))
            lines.append(
                f"[{i}] [{src}] {v.get('title', '')} | 播放{v.get('play', 0)} "
                f"赞{v.get('like', 0)} | {v.get('owner_name', '')}"
            )
            if v.get("url"):
                lines.append(f"    {v['url']}")
            lines.append("")
    report = "\n".join(lines).rstrip() + "\n"
    return items, report, basic


def collect_bilibili_homepage(
    cookie_hdr: str | None,
    *,
    popular_ps: int = 15,
    ranking_limit: int = 15,
) -> tuple[list[dict], str, dict[str, Any]]:
    """Fetch site-wide popular + ranking lists for bilibili.com homepage URL."""
    errors: list[str] = []
    items: list[dict] = []
    seen_bvid: set[str] = set()

    def add_batch(batch: list[dict]) -> None:
        for it in batch:
            b = str(it.get("bvid", "")).strip()
            if b and b in seen_bvid:
                continue
            if b:
                seen_bvid.add(b)
            items.append(it)

    try:
        add_batch(fetch_popular_videos(cookie_hdr, ps=popular_ps))
    except Exception as e:
        errors.append(f"热门: {e}")
    try:
        add_batch(fetch_ranking_videos(cookie_hdr, limit=ranking_limit))
    except Exception as e:
        errors.append(f"排行榜: {e}")

    basic = {
        "type": "homepage",
        "item_count": len(items),
        "sources": ["popular", "ranking"],
        "errors": errors,
    }
    report = format_homepage_report(items, errors)
    return items, report, basic


def format_homepage_report(items: list[dict], errors: list[str]) -> str:
    lines = [
        "=== B 站首页 · 全站热门/排行榜（概要） ===",
        "",
        "说明: 首页链接对应的是全站推荐内容，不是某一个 UP 主或单条视频。",
        f"共抓取 {len(items)} 条视频条目（热门 + 排行榜，已去重）。",
        "",
    ]
    if errors:
        lines.append("部分接口: " + "; ".join(errors))
        lines.append("")
    if not items:
        lines.append("(暂无数据，请稍后重试)")
        return "\n".join(lines).rstrip() + "\n"
    for i, v in enumerate(items, 1):
        src = "热门" if v.get("source") == "popular" else "排行"
        lines.append(
            f"[{i}] [{src}] {v.get('title', '')} | 播放{v.get('play', 0)} "
            f"赞{v.get('like', 0)} | {v.get('owner_name', '')} | {v.get('created_label', '')}"
        )
        if v.get("url"):
            lines.append(f"    {v['url']}")
        desc = str(v.get("description", "")).strip()
        if desc:
            lines.append(f"    {desc[:120]}{'…' if len(desc) > 120 else ''}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_video_basic_report(basic: dict[str, Any]) -> str:
    o = basic.get("owner") or {}
    st = basic.get("stats") or {}
    lines = [
        "=== B 站视频（基础信息） ===",
        f"标题: {basic.get('title', '')}",
        f"BV: {basic.get('bvid', '')}  aid: {basic.get('aid', '')}",
        f"链接: {basic.get('url', '')}",
        f"分区: {basic.get('partition', '')}",
        f"发布时间: {basic.get('pub_time', '')}",
        f"时长(秒): {basic.get('duration_sec', '')}",
        "",
        f"UP主: {o.get('name', '')} (UID: {o.get('mid', '')})",
        f"主页: {o.get('space_url', '')}",
        "",
        "【数据】",
        f"播放 {st.get('view', 0)} · 弹幕 {st.get('danmaku', 0)} · 评论 {st.get('reply', 0)} · "
        f"点赞 {st.get('like', 0)} · 投币 {st.get('coin', 0)} · 收藏 {st.get('favorite', 0)}",
    ]
    desc = str(basic.get("description", "")).strip()
    if desc:
        lines.extend(["", "【简介】", desc])
    return "\n".join(lines).rstrip() + "\n"


def collect_bilibili_from_url(
    raw_url: str,
    cookie_hdr: str | None,
    *,
    sleep_s: float = 0.35,
    space_video_pages: int = 3,
) -> BilibiliUrlResult:
    """
    URL-only entry: resolve link type and return whatever basic metadata APIs allow.
    Does not download video files.
    """
    input_url = raw_url.strip()
    link = resolve_bilibili_link(input_url, cookie_hdr)
    resolved = link.resolved_url
    kind = link.kind
    time.sleep(max(0.0, sleep_s))

    if (
        kind == "homepage"
        or is_bilibili_homepage(resolved)
        or is_bilibili_homepage(input_url)
        or is_popular_feed_url(resolved)
        or is_popular_feed_url(input_url)
    ):
        if is_popular_feed_url(resolved) or is_popular_feed_url(input_url):
            feed_url = resolved if is_popular_feed_url(resolved) else input_url
            items, report, basic = collect_popular_feed_page(feed_url, cookie_hdr)
        else:
            items, report, basic = collect_bilibili_homepage(cookie_hdr)
        return BilibiliUrlResult(
            kind="homepage",
            input_url=input_url,
            resolved_url=resolved,
            basic=basic,
            report=report,
            homepage_items=items,
        )

    if kind == "activity":
        report, basic, act_items = collect_activity_report(link, cookie_hdr)
        if len(act_items) == 1 and act_items[0].get("bvid"):
            link.bvid = str(act_items[0]["bvid"])
            kind = "video"
        else:
            return BilibiliUrlResult(
                kind="activity",
                input_url=input_url,
                resolved_url=resolved,
                basic=basic,
                report=report,
                homepage_items=act_items or None,
            )

    if kind == "live" and link.room_id:
        report, basic = collect_live_report(link.room_id, cookie_hdr, resolved)
        return BilibiliUrlResult(
            kind="live",
            input_url=input_url,
            resolved_url=resolved,
            basic=basic,
            report=report,
        )

    if kind == "article":
        report, basic = collect_article_report(link, cookie_hdr)
        return BilibiliUrlResult(
            kind="article",
            input_url=input_url,
            resolved_url=resolved,
            basic=basic,
            report=report,
        )

    if kind in ("bangumi", "cheese"):
        if link.bvid:
            kind = "video"
        else:
            report, basic = collect_bangumi_report(link, cookie_hdr)
            return BilibiliUrlResult(
                kind=kind,
                input_url=input_url,
                resolved_url=resolved,
                basic=basic,
                report=report,
            )

    if kind == "playlist" and link.list_id:
        report, basic, plist_items = collect_playlist_report(link.list_id, cookie_hdr, resolved)
        return BilibiliUrlResult(
            kind="playlist",
            input_url=input_url,
            resolved_url=resolved,
            basic=basic,
            report=report,
            homepage_items=plist_items or None,
        )

    if kind == "generic":
        report, basic = collect_generic_report(link, cookie_hdr)
        if basic.get("bvid"):
            link.bvid = str(basic["bvid"])
            kind = "video"
        else:
            return BilibiliUrlResult(
                kind="generic",
                input_url=input_url,
                resolved_url=resolved,
                basic=basic,
                report=report,
            )

    if kind == "space":
        report, space_data = collect_space_report(
            resolved,
            cookie_hdr=cookie_hdr,
            options=SpaceCollectOptions(
                video_pages=max(1, space_video_pages),
                fetch_videos=True,
                sleep_s=sleep_s,
            ),
        )
        profile = space_data.get("profile") or {}
        basic = {
            "type": "space",
            "mid": space_data.get("mid", profile.get("mid", "")),
            "name": profile.get("name", ""),
            "sign": profile.get("sign", ""),
            "fans": profile.get("fans", 0),
            "following": profile.get("following", 0),
            "likes": profile.get("likes", 0),
            "archive_count": profile.get("archive_count", 0),
            "space_url": profile.get("space_url", space_data.get("space_url", "")),
            "avatar": profile.get("avatar", ""),
            "video_count_fetched": len(space_data.get("videos") or []),
        }
        return BilibiliUrlResult(
            kind="space",
            input_url=input_url,
            resolved_url=resolved,
            basic=basic,
            report=report,
            space_data=space_data,
        )

    if link.bvid:
        view = fetch_view(link.bvid, cookie_hdr)
    else:
        ref_type, ref = extract_video_ref(
            resolved if BV_RE.search(resolved) or AV_RE.search(resolved) else input_url
        )
        view = fetch_view_ref(ref_type, ref, cookie_hdr)
    basic = video_basic_from_view(view, resolved)
    report = format_video_basic_report(basic)
    return BilibiliUrlResult(
        kind="video",
        input_url=input_url,
        resolved_url=resolved,
        basic=basic,
        report=report,
        video_view=view,
    )


def main() -> int:
    import argparse
    import sys
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Fetch basic Bilibili info from URL only.")
    ap.add_argument("url", help="Any supported Bilibili link")
    ap.add_argument("-o", "--out", type=Path, default=None)
    ap.add_argument("--cookie", default=None)
    ap.add_argument("--cookie-file", type=Path, default=None)
    ap.add_argument("--space-video-pages", type=int, default=2)
    args = ap.parse_args()
    try:
        cookie_hdr = resolve_cookie_header(args.cookie, args.cookie_file)
        result = collect_bilibili_from_url(
            args.url,
            cookie_hdr,
            space_video_pages=max(1, args.space_video_pages),
        )
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    text = result.report
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote {args.out} (kind={result.kind})", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
