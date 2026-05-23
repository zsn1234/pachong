#!/usr/bin/env python3
"""
Universal Bilibili link normalization: short links, mobile paths, live, opus, bangumi, etc.

Resolves unknown bilibili.com URLs via redirect follow + HTML/API extraction before failing.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from bilibili_video_copy import BV_RE, UA, extract_bvid, http_json

# Hosts that may redirect to a canonical bilibili page
BILI_HOST_RE = re.compile(
    r"(?:^|//)(?:[\w-]+\.)*"
    r"(?:bilibili\.com|b23\.tv|bili2233\.cn|bili22\.cn|biligame\.com|biliplus\.com|acg\.tv)"
    r"(?:[:/]|$)",
    re.I,
)
SHORT_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?"
    r"(?:b23\.tv|bili2233\.cn|bili22\.cn|t\.bilibili\.com|b23\.me)/",
    re.I,
)
AV_IN_PATH_RE = re.compile(r"/video/av(\d+)", re.I)
AV_TOKEN_RE = re.compile(r"\bav(\d+)\b", re.I)
VIDEO_PATH_RE = re.compile(r"/video/(BV[0-9A-Za-z]{10})", re.I)
LIVE_ROOM_RE = re.compile(
    r"(?:https?://)?(?:www\.)?live\.bilibili\.com/(?:blanc/)?(\d+)|/live/(\d+)",
    re.I,
)
OPUS_RE = re.compile(r"/opus/(\d+)", re.I)
CV_RE = re.compile(r"/read/cv(\d+)", re.I)
EP_RE = re.compile(r"/(?:bangumi|cheese)/play/ep(\d+)", re.I)
SS_RE = re.compile(r"/(?:bangumi|cheese)/play/ss(\d+)", re.I)
MD_RE = re.compile(r"/bangumi/media/md(\d+)", re.I)
LIST_RE = re.compile(r"/(?:lists|list|medialist/play)/([^/?#]+)", re.I)
AUDIO_RE = re.compile(r"/audio/au(\d+)", re.I)
TOPIC_RE = re.compile(r"/topic/detail/\?.*topic_id=(\d+)", re.I)
MEMBER_RE = re.compile(r"/(?:member|space)/(\d+)", re.I)
BILI_HOME_RE = re.compile(
    r"^\s*(?:https?://)?(?:www\.)?bilibili\.com/?(?:[?#].*)?\s*$",
    re.I,
)
BILI_HANDLE_RE = re.compile(r"(?:https?://)?(?:www\.)?bilibili\.com/@([^/?#]+)", re.I)
INITIAL_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.+?\})\s*;?\s*</script>", re.S)
CANONICAL_RE = re.compile(
    r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']',
    re.I,
)
OG_URL_RE = re.compile(
    r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']',
    re.I,
)
POPULAR_FEED_RE = re.compile(r"/v/popular(?:/|$)|bilibili\.com/popular(?:/|$)", re.I)
BLACKBOARD_RE = re.compile(r"/blackboard/", re.I)
ACTIVITY_SLUG_RE = re.compile(r"/blackboard/activity-([A-Za-z0-9]+)(?:\.html)?", re.I)
ACTIVITY_JS_ID_RE = re.compile(r"window\.activity\s*=\s*\{[^}]*\bid\s*:\s*(\d+)", re.I)
NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(\{.+?\})</script>',
    re.S,
)
RENDER_DATA_RE = re.compile(r"window\.__RENDER_DATA__\s*=\s*(\{.+?\})\s*(?:;|</script>)", re.S)
BVID_JSON_RE = re.compile(r'["\']bvid["\']\s*:\s*"(BV[0-9A-Za-z]{10})"', re.I)


@dataclass
class BilibiliResolved:
    """Normalized link after redirect + pattern + optional deep resolve."""

    kind: str  # homepage | video | space | live | article | bangumi | cheese | playlist | activity | generic
    input_url: str
    resolved_url: str
    bvid: str | None = None
    aid: int | None = None
    mid: str | None = None
    ep_id: int | None = None
    ss_id: int | None = None
    room_id: int | None = None
    cv_id: int | None = None
    opus_id: int | None = None
    list_id: str | None = None
    notes: list[str] = field(default_factory=list)

    def primary_video_url(self) -> str | None:
        if self.bvid:
            return f"https://www.bilibili.com/video/{self.bvid}"
        return None


def is_bilibili_host(text: str) -> bool:
    return bool(BILI_HOST_RE.search(text.strip()))


def is_bilibili_homepage(text: str) -> bool:
    return bool(BILI_HOME_RE.match(text.strip()))


def is_popular_feed_url(text: str) -> bool:
    """Ranking / popular hub pages (e.g. /v/popular/rank/all)."""
    return bool(POPULAR_FEED_RE.search(text.strip()))


def is_blackboard_url(text: str) -> bool:
    """Activity / campaign pages under /blackboard/."""
    return bool(BLACKBOARD_RE.search(text.strip()))


# /v/popular/rank/{slug} → API spec (aligned with bilibili.com/v/popular/rank/*)
# PGC types use pgc/season or pgc/web; UGC partitions use ranking/v2?rid=…&type=all
POPULAR_RANK_SPEC: dict[str, dict[str, Any]] = {
    "all": {"kind": "ugc", "rid": 0, "rank_type": "all", "label": "全站"},
    "bangumi": {"kind": "pgc_web", "season_type": 1, "label": "番剧"},
    "guochuang": {"kind": "pgc_season", "season_type": 4, "label": "国创"},
    "documentary": {"kind": "pgc_season", "season_type": 3, "label": "纪录片"},
    "movie": {"kind": "pgc_season", "season_type": 2, "label": "电影"},
    "tv": {"kind": "pgc_season", "season_type": 5, "label": "电视剧"},
    "variety": {"kind": "pgc_season", "season_type": 7, "label": "综艺"},
    "douga": {"kind": "ugc", "rid": 1005, "rank_type": "all", "label": "动画"},
    "game": {"kind": "ugc", "rid": 1008, "rank_type": "all", "label": "游戏"},
    "kichiku": {"kind": "ugc", "rid": 1007, "rank_type": "all", "label": "鬼畜"},
    "music": {"kind": "ugc", "rid": 1003, "rank_type": "all", "label": "音乐"},
    "dance": {"kind": "ugc", "rid": 1004, "rank_type": "all", "label": "舞蹈"},
    "cinephile": {"kind": "ugc", "rid": 1001, "rank_type": "all", "label": "影视"},
    "ent": {"kind": "ugc", "rid": 1002, "rank_type": "all", "label": "娱乐"},
    "knowledge": {"kind": "ugc", "rid": 1010, "rank_type": "all", "label": "知识"},
    "tech": {"kind": "ugc", "rid": 1012, "rank_type": "all", "label": "科技数码"},
    "food": {"kind": "ugc", "rid": 1020, "rank_type": "all", "label": "美食"},
    "car": {"kind": "ugc", "rid": 1013, "rank_type": "all", "label": "汽车"},
    "fashion": {"kind": "ugc", "rid": 1014, "rank_type": "all", "label": "时尚美妆"},
    "sports": {"kind": "ugc", "rid": 1018, "rank_type": "all", "label": "体育运动"},
    "animal": {"kind": "ugc", "rid": 1024, "rank_type": "all", "label": "动物"},
}


def popular_rank_spec_for_slug(slug: str) -> dict[str, Any] | None:
    return POPULAR_RANK_SPEC.get(str(slug or "").strip().lower())


# /v/popular/{zone} → region ranking rid (matches B站分区)
POPULAR_ZONE_RID: dict[str, int] = {
    "all": 0,
    "music": 3,
    "dance": 129,
    "game": 4,
    "guochuang": 168,
    "kichiku": 119,
    "ent": 5,
    "life": 160,
    "knowledge": 36,
    "tech": 188,
    "food": 211,
    "fashion": 155,
    "sports": 234,
    "car": 223,
    "animal": 217,
    "cinephile": 181,
    "vlog": 174,
    "shortplay": 85,
    "film": 181,
}


def parse_popular_feed_url(url: str) -> dict[str, Any]:
    """
    Map popular-hub URL to API fetch mode.
    Returns mode in (ranking, popular, both, region), rank_type, rid, zone.
    """
    low = url.lower().split("?")[0].rstrip("/")
    rid = 0
    m_rid = re.search(r"[\?&]rid=(\d+)", url, re.I)
    if m_rid:
        rid = int(m_rid.group(1))
    rank_type = "all"

    if "/v/popular/rank/" in low:
        tail = low.split("/v/popular/rank/", 1)[-1].strip("/")
        rank_type = "all"
        if tail:
            rank_type = tail.split("/")[0] or "all"
        spec = popular_rank_spec_for_slug(rank_type)
        if spec and str(spec.get("kind", "")).startswith("pgc"):
            return {
                "mode": "pgc",
                "rank_type": rank_type,
                "rank_spec": spec,
                "rid": rid,
                "zone": None,
            }
        if spec:
            return {
                "mode": "ugc_rank",
                "rank_type": rank_type,
                "rank_spec": spec,
                "rid": int(spec.get("rid") or rid),
                "zone": None,
            }
        return {"mode": "ugc_rank", "rank_type": rank_type, "rank_spec": None, "rid": rid, "zone": None}

    m_zone = re.search(r"/v/popular/([a-z0-9]+)$", low, re.I)
    if m_zone:
        zone = m_zone.group(1).lower()
        if zone == "rank":
            return {"mode": "ranking", "rank_type": "all", "rid": rid, "zone": None}
        if zone == "weekly":
            m_num = re.search(r"[\?&]num=(\d+)", url, re.I)
            return {
                "mode": "weekly",
                "rank_type": "weekly",
                "weekly_number": int(m_num.group(1)) if m_num else None,
                "rid": rid,
                "zone": "weekly",
            }
        if zone == "history":
            return {
                "mode": "precious",
                "rank_type": "history",
                "rid": rid,
                "zone": "history",
            }
        if zone == "all":
            return {"mode": "popular", "rank_type": rank_type, "rid": rid, "zone": "all"}
        zone_rid = POPULAR_ZONE_RID.get(zone)
        if zone_rid and zone_rid > 0:
            return {
                "mode": "region",
                "rank_type": rank_type,
                "rid": zone_rid,
                "zone": zone,
            }
        return {
            "mode": "auto",
            "rank_type": rank_type,
            "rid": rid,
            "zone": zone,
        }

    if "/v/popular" in low:
        return {"mode": "auto", "rank_type": rank_type, "rid": rid, "zone": None}
    return {"mode": "auto", "rank_type": rank_type, "rid": rid, "zone": None}


def extract_handle(text: str) -> str | None:
    m = BILI_HANDLE_RE.search(text.strip())
    if not m:
        return None
    return urllib.parse.unquote(m.group(1)).strip()


def looks_like_bilibili_url(text: str) -> bool:
    s = text.strip().lower()
    if BILI_HOST_RE.search(s):
        return True
    if BV_RE.search(text):
        return True
    if s.startswith("bv"):
        return True
    if s.isdigit() and len(s) >= 5:
        return True
    if AV_TOKEN_RE.search(text):
        return True
    return False


def bilibili_target_hint() -> str:
    return (
        "支持：视频 BV/av、UP 主页、首页/排行榜(/v/popular)、活动页(/blackboard)、"
        "直播、专栏、动态、番剧、播单、短链 b23.tv 等；会尝试跳转并抓取页面内视频列表。"
    )


def _normalize_raw(raw: str) -> str:
    s = raw.strip().strip('"').strip("'")
    if not s:
        raise ValueError("链接为空")
    if not re.match(r"^https?://", s, re.I):
        if BV_RE.search(s) or s.lower().startswith("bv") or AV_TOKEN_RE.search(s):
            return s
        if s.isdigit() and len(s) >= 5:
            return s
        s = "https://" + s.lstrip("/")
    return s


def follow_url_redirects(url: str, cookie: str | None, *, max_hops: int = 8) -> str:
    """Follow HTTP redirects; return final URL."""
    current = url
    headers = {
        "User-Agent": UA,
        "Referer": "https://www.bilibili.com/",
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        **({"Cookie": cookie.strip()} if cookie else {}),
    }
    for _ in range(max_hops):
        req = urllib.request.Request(current, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                final = resp.geturl()
                if final and final != current:
                    current = final
                    continue
                # No redirect in urllib chain — peek meta refresh / location in HTML for short pages
                ctype = (resp.headers.get_content_type() or "").lower()
                if "html" in ctype:
                    body = resp.read(120_000).decode("utf-8", errors="replace")
                    jump = _extract_html_redirect(body, current)
                    if jump and jump != current:
                        current = jump
                        continue
                return current
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            if loc and e.code in (301, 302, 303, 307, 308):
                current = urllib.parse.urljoin(current, loc)
                continue
            raise
    return current


def _extract_html_redirect(html: str, base: str) -> str | None:
    m = re.search(
        r'<meta[^>]+http-equiv=["\']refresh["\'][^>]+content=["\'][^"\']*url=([^"\';]+)',
        html,
        re.I,
    )
    if m:
        return urllib.parse.urljoin(base, m.group(1).strip())
    m2 = re.search(r'location\.(?:replace|href)\s*=\s*["\']([^"\']+)["\']', html, re.I)
    if m2:
        return urllib.parse.urljoin(base, m2.group(1).strip())
    return None


def _classify_path(url: str) -> BilibiliResolved | None:
    """Fast path-only classification (no network)."""
    s = url.strip()
    low = s.lower()
    if is_bilibili_homepage(s):
        return BilibiliResolved("homepage", s, s)
    if is_popular_feed_url(s):
        feed = parse_popular_feed_url(s)
        note = f"popular-feed:{feed['mode']}"
        if feed["mode"] == "ranking":
            note += f":{feed['rank_type']}"
        return BilibiliResolved("homepage", s, s, notes=[note])
    if is_blackboard_url(s):
        return BilibiliResolved("activity", s, s, notes=["blackboard"])
    m = BILI_HANDLE_RE.search(s)
    if m:
        return BilibiliResolved("space", s, s, mid=None, notes=["@handle"])
    m = VIDEO_PATH_RE.search(s)
    if m:
        bvid = m.group(1)
        u = f"https://www.bilibili.com/video/{bvid}"
        return BilibiliResolved("video", s, u, bvid=bvid)
    if BV_RE.search(s):
        bvid = extract_bvid(s)
        u = f"https://www.bilibili.com/video/{bvid}"
        return BilibiliResolved("video", s, u, bvid=bvid)
    m = AV_IN_PATH_RE.search(s)
    if m:
        aid = int(m.group(1))
        u = f"https://www.bilibili.com/video/av{aid}"
        return BilibiliResolved("video", s, u, aid=aid)
    m = LIVE_ROOM_RE.search(s)
    if m:
        rid = int(m.group(1) or m.group(2))
        u = f"https://live.bilibili.com/{rid}"
        return BilibiliResolved("live", s, u, room_id=rid)
    m = OPUS_RE.search(s)
    if m:
        oid = int(m.group(1))
        u = f"https://www.bilibili.com/opus/{oid}"
        return BilibiliResolved("article", s, u, opus_id=oid)
    m = CV_RE.search(s)
    if m:
        cv = int(m.group(1))
        u = f"https://www.bilibili.com/read/cv{cv}"
        return BilibiliResolved("article", s, u, cv_id=cv)
    m = EP_RE.search(s)
    if m:
        ep = int(m.group(1))
        kind = "cheese" if "/cheese/" in low else "bangumi"
        u = s.split("?")[0]
        return BilibiliResolved(kind, s, u, ep_id=ep)
    m = SS_RE.search(s)
    if m:
        ss = int(m.group(1))
        kind = "cheese" if "/cheese/" in low else "bangumi"
        return BilibiliResolved(kind, s, u, ss_id=ss)
    m = MD_RE.search(s)
    if m:
        return BilibiliResolved("bangumi", s, s, notes=[f"media md{m.group(1)}"])
    m = LIST_RE.search(s)
    if m:
        lid = m.group(1)
        return BilibiliResolved("playlist", s, s, list_id=lid)
    m = MEMBER_RE.search(s) or re.search(r"space\.bilibili\.com/(\d+)", s, re.I)
    if m:
        mid = m.group(1)
        u = f"https://space.bilibili.com/{mid}"
        return BilibiliResolved("space", s, u, mid=mid)
    if "space.bilibili.com" in low:
        return BilibiliResolved("space", s, s)
    if re.search(r"bilibili\.com/video", low) or low.startswith("bv"):
        try:
            bvid = extract_bvid(s)
            return BilibiliResolved(
                "video",
                s,
                f"https://www.bilibili.com/video/{bvid}",
                bvid=bvid,
            )
        except ValueError:
            pass
    if s.isdigit() and len(s) >= 5:
        mid = s
        return BilibiliResolved("space", s, f"https://space.bilibili.com/{mid}", mid=mid)
    return None


def fetch_page_snippet(url: str, cookie: str | None, *, limit: int = 400_000) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": "https://www.bilibili.com/",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            **({"Cookie": cookie.strip()} if cookie else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=25.0) as resp:
        return resp.read(limit).decode("utf-8", errors="replace")


def extract_all_bvids_from_html(html: str) -> list[str]:
    """Collect BV ids from HTML/embedded JSON (activity pages often have many)."""
    found: list[str] = []
    seen: set[str] = set()

    def add(b: str) -> None:
        b = b.strip()
        if b and b not in seen:
            seen.add(b)
            found.append(b)

    for b in BV_RE.findall(html):
        add(b)
    for b in BVID_JSON_RE.findall(html):
        add(b)
    for pat in (INITIAL_STATE_RE, NEXT_DATA_RE, RENDER_DATA_RE):
        m = pat.search(html)
        if not m:
            continue
        try:
            state = json.loads(m.group(1))
            walk: list[Any] = [state]
            while walk:
                obj = walk.pop()
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        if k in ("bvid", "bv_id") and isinstance(v, str) and v.upper().startswith("BV"):
                            add(v)
                        elif isinstance(v, (dict, list)):
                            walk.append(v)
                elif isinstance(obj, list):
                    walk.extend(obj[:200])
        except json.JSONDecodeError:
            continue
    return found


def extract_from_html(html: str, base_url: str) -> BilibiliResolved | None:
    """Best-effort ID extraction from HTML."""
    notes: list[str] = ["html-parse"]
    if is_blackboard_url(base_url):
        bvids = extract_all_bvids_from_html(html)
        if bvids:
            if len(bvids) == 1:
                bvid = bvids[0]
                return BilibiliResolved(
                    "video",
                    base_url,
                    f"https://www.bilibili.com/video/{bvid}",
                    bvid=bvid,
                    notes=notes + ["activity-single"],
                )
            return BilibiliResolved(
                "activity",
                base_url,
                base_url,
                notes=notes + [f"activity-videos:{len(bvids)}"],
            )
    for pat in (CANONICAL_RE, OG_URL_RE):
        m = pat.search(html)
        if m:
            canon = urllib.parse.urljoin(base_url, m.group(1).strip())
            hit = _classify_path(canon)
            if hit and hit.kind not in ("generic",):
                hit.notes = notes + hit.notes
                return hit
    m = INITIAL_STATE_RE.search(html)
    if m:
        blob = m.group(1)
        try:
            state = json.loads(blob)
            bvid = _dig_bvid(state)
            if bvid:
                return BilibiliResolved(
                    "video",
                    base_url,
                    f"https://www.bilibili.com/video/{bvid}",
                    bvid=bvid,
                    notes=notes + ["__INITIAL_STATE__"],
                )
            mid = _dig_mid(state)
            if mid:
                return BilibiliResolved(
                    "space",
                    base_url,
                    f"https://space.bilibili.com/{mid}",
                    mid=str(mid),
                    notes=notes + ["__INITIAL_STATE__"],
                )
        except json.JSONDecodeError:
            pass
    bvids = extract_all_bvids_from_html(html)
    if bvids:
        bvid = bvids[0]
        if is_blackboard_url(base_url) and len(bvids) > 1:
            return BilibiliResolved(
                "activity",
                base_url,
                base_url,
                notes=notes + [f"activity-videos:{len(bvids)}"],
            )
        return BilibiliResolved(
            "video",
            base_url,
            f"https://www.bilibili.com/video/{bvid}",
            bvid=bvid,
            notes=notes + ["bvid-in-html"],
        )
    aids = list(dict.fromkeys(AV_TOKEN_RE.findall(html)))
    if aids:
        aid = int(aids[0])
        return BilibiliResolved(
            "video",
            base_url,
            f"https://www.bilibili.com/video/av{aid}",
            aid=aid,
            notes=notes + ["aid-in-html"],
        )
    return None


def _dig_bvid(obj: Any, depth: int = 0) -> str | None:
    if depth > 12:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("bvid", "BV", "bv_id") and isinstance(v, str) and v.upper().startswith("BV"):
                return v
            found = _dig_bvid(v, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for it in obj[:80]:
            found = _dig_bvid(it, depth + 1)
            if found:
                return found
    return None


def _dig_mid(obj: Any, depth: int = 0) -> str | int | None:
    if depth > 12:
        return None
    if isinstance(obj, dict):
        if "mid" in obj and obj.get("mid") not in (None, "", 0):
            return obj["mid"]
        for v in obj.values():
            found = _dig_mid(v, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for it in obj[:50]:
            found = _dig_mid(it, depth + 1)
            if found:
                return found
    return None


def bangumi_ss_to_first_bvid(season_id: int, cookie: str | None) -> str | None:
    """First playable episode BV for a bangumi/PGC season (for rank list → 解析内容)."""
    try:
        data = http_json(
            f"https://api.bilibili.com/pgc/view/web/season?season_id={season_id}",
            cookie,
        )
    except Exception:
        return None
    if data.get("code") != 0:
        return None
    block = data.get("result") or data.get("data") or {}
    for ep in block.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        b = str(ep.get("bvid", "")).strip()
        if b:
            return b
    return None


def bangumi_ep_to_bvid(ep_id: int, cookie: str | None) -> str | None:
    try:
        data = http_json(
            f"https://api.bilibili.com/pgc/view/web/season?ep_id={ep_id}",
            cookie,
        )
    except Exception:
        return None
    if data.get("code") != 0:
        return None
    block = data.get("data") or {}
    for ep in block.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        if int(ep.get("id") or 0) == ep_id:
            b = str(ep.get("bvid", "")).strip()
            if b:
                return b
    b = str((block.get("episodes") or [{}])[0].get("bvid", "")).strip() if block.get("episodes") else ""
    return b or None


def cheese_ep_to_bvid(ep_id: int, cookie: str | None) -> str | None:
    try:
        data = http_json(
            f"https://api.bilibili.com/pugv/view/web/season?ep_id={ep_id}",
            cookie,
        )
    except Exception:
        return bangumi_ep_to_bvid(ep_id, cookie)
    if data.get("code") != 0:
        return bangumi_ep_to_bvid(ep_id, cookie)
    eps = (data.get("data") or {}).get("episodes") or []
    for ep in eps:
        if isinstance(ep, dict) and int(ep.get("id") or 0) == ep_id:
            b = str(ep.get("bvid", "")).strip()
            if b:
                return b
    return bangumi_ep_to_bvid(ep_id, cookie)


def opus_to_bvid(opus_id: int, cookie: str | None) -> str | None:
    try:
        data = http_json(
            f"https://api.bilibili.com/x/polymer/web-dynamic/v1/detail?id={opus_id}",
            cookie,
        )
    except Exception:
        return None
    if data.get("code") != 0:
        return None
    item = (data.get("data") or {}).get("item") or {}
    return _dig_bvid(item)


def aid_to_bvid(aid: int, cookie: str | None) -> str | None:
    try:
        data = http_json(
            f"https://api.bilibili.com/x/web-interface/view?aid={aid}",
            cookie,
        )
    except Exception:
        return None
    if data.get("code") != 0:
        return None
    return str((data.get("data") or {}).get("bvid", "")).strip() or None


def try_upgrade_to_video(resolved: BilibiliResolved, cookie: str | None) -> BilibiliResolved:
    """Map bangumi/cheese/article/live/etc. to video when an underlying BV exists."""
    if resolved.bvid:
        resolved.kind = "video"
        resolved.resolved_url = f"https://www.bilibili.com/video/{resolved.bvid}"
        return resolved
    if resolved.aid and not resolved.bvid:
        b = aid_to_bvid(resolved.aid, cookie)
        if b:
            resolved.bvid = b
            resolved.kind = "video"
            resolved.resolved_url = f"https://www.bilibili.com/video/{b}"
            resolved.notes.append("aid→bvid")
            return resolved
    if resolved.ep_id:
        b = cheese_ep_to_bvid(resolved.ep_id, cookie) if resolved.kind == "cheese" else bangumi_ep_to_bvid(
            resolved.ep_id, cookie
        )
        if b:
            resolved.bvid = b
            resolved.kind = "video"
            resolved.resolved_url = f"https://www.bilibili.com/video/{b}"
            resolved.notes.append("ep→bvid")
            return resolved
    if resolved.ss_id and resolved.kind in ("bangumi", "cheese"):
        b = bangumi_ss_to_first_bvid(int(resolved.ss_id), cookie)
        if b:
            resolved.bvid = b
            resolved.kind = "video"
            resolved.resolved_url = f"https://www.bilibili.com/video/{b}"
            resolved.notes.append("ss→bvid")
            return resolved
    if resolved.opus_id:
        b = opus_to_bvid(resolved.opus_id, cookie)
        if b:
            resolved.bvid = b
            resolved.kind = "video"
            resolved.resolved_url = f"https://www.bilibili.com/video/{b}"
            resolved.notes.append("opus→bvid")
            return resolved
    return resolved


def resolve_bilibili_url(raw: str, cookie: str | None = None) -> str:
    """Follow redirects and return a canonical-ish URL string."""
    return resolve_bilibili_link(raw, cookie).resolved_url


def resolve_bilibili_link(raw: str, cookie: str | None = None) -> BilibiliResolved:
    """
    Full link resolution: short-link redirect → path rules → HTML/API upgrade to video.
    """
    input_url = _normalize_raw(raw)
    url = input_url

    if SHORT_LINK_RE.match(url) or SHORT_LINK_RE.match(url.replace("http://", "https://")):
        try:
            url = follow_url_redirects(url, cookie)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            raise ValueError(f"短链跳转失败: {e}") from e

    if is_bilibili_host(url) and not _classify_path(url):
        try:
            url = follow_url_redirects(url, cookie)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            pass

    hit = _classify_path(url)
    if not hit:
        hit = _classify_path(input_url)

    if not hit and is_bilibili_host(url):
        if is_blackboard_url(url):
            hit = BilibiliResolved("activity", input_url, url, notes=["blackboard"])
        elif is_popular_feed_url(url):
            hit = BilibiliResolved("homepage", input_url, url, notes=["popular-feed"])

    if not hit and is_bilibili_host(url):
        try:
            html = fetch_page_snippet(url, cookie, limit=800_000)
            hit = extract_from_html(html, url)
            if not hit and is_blackboard_url(url):
                bvids = extract_all_bvids_from_html(html)
                if bvids:
                    hit = BilibiliResolved(
                        "activity" if len(bvids) > 1 else "video",
                        input_url,
                        url,
                        bvid=bvids[0] if len(bvids) == 1 else None,
                        notes=[f"html-bvids:{len(bvids)}"],
                    )
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            if is_blackboard_url(url) or is_popular_feed_url(url):
                hit = (
                    BilibiliResolved("activity", input_url, url, notes=["blackboard", "fetch-failed"])
                    if is_blackboard_url(url)
                    else BilibiliResolved("homepage", input_url, url, notes=["popular-feed"])
                )
            else:
                raise ValueError(
                    f"无法解析该 B 站页面（已尝试抓取页面）。\n"
                    f"网络/风控: {e}\n"
                    f"{bilibili_target_hint()}"
                ) from e

    if not hit:
        if BV_RE.search(input_url) or BV_RE.search(url):
            bvid = extract_bvid(url if BV_RE.search(url) else input_url)
            hit = BilibiliResolved(
                "video",
                input_url,
                f"https://www.bilibili.com/video/{bvid}",
                bvid=bvid,
            )
        elif input_url.isdigit() and len(input_url) >= 5:
            hit = BilibiliResolved(
                "space",
                input_url,
                f"https://space.bilibili.com/{input_url}",
                mid=input_url,
            )
        elif is_bilibili_host(url) or is_bilibili_host(input_url):
            raise ValueError(
                "无法从该 B 站链接提取视频或主页信息。\n"
                f"最终 URL: {url}\n"
                f"{bilibili_target_hint()}"
            )
        else:
            raise ValueError("无法识别该输入。\n" + bilibili_target_hint())

    hit.input_url = input_url
    hit = try_upgrade_to_video(hit, cookie)

    if hit.kind in ("bangumi", "cheese", "article", "live", "playlist", "generic"):
        # keep kind for specialized collectors; video upgrade already attempted
        pass

    return hit


def classify_bilibili_target(text: str, cookie: str | None = None) -> str:
    """Return content kind string (never raises for known bilibili hosts if resolvable)."""
    return resolve_bilibili_link(text, cookie).kind


def collect_live_report(room_id: int, cookie: str | None, resolved_url: str) -> tuple[str, dict[str, Any]]:
    info: dict[str, Any] = {"type": "live", "room_id": room_id, "url": resolved_url}
    lines = [
        "=== B 站直播（基础信息） ===",
        f"房间号: {room_id}",
        f"链接: {resolved_url}",
        "",
    ]
    try:
        data = http_json(
            f"https://api.live.bilibili.com/room/v1/Room/get_info?room_id={room_id}",
            cookie,
        )
        block = data.get("data") or {}
        info.update(
            {
                "title": str(block.get("title", "")).strip(),
                "uid": block.get("uid"),
                "live_status": block.get("live_status"),
                "area": block.get("area_name", ""),
                "online": block.get("online"),
            }
        )
        lines.extend(
            [
                f"标题: {info.get('title', '')}",
                f"主播 UID: {info.get('uid', '')}",
                f"分区: {info.get('area', '')}",
                f"状态: {'直播中' if info.get('live_status') == 1 else '未开播/轮播'}",
                f"在线: {info.get('online', '')}",
            ]
        )
    except Exception as e:
        lines.append(f"(直播接口失败: {e})")
    lines.append("")
    lines.append("说明: 直播无字幕轨；若需「解析内容」请使用回放视频 BV 链接。")
    return "\n".join(lines).rstrip() + "\n", info


def collect_article_report(
    resolved: BilibiliResolved,
    cookie: str | None,
) -> tuple[str, dict[str, Any]]:
    cv_id = resolved.cv_id
    opus_id = resolved.opus_id
    info: dict[str, Any] = {
        "type": "article",
        "cv_id": cv_id,
        "opus_id": opus_id,
        "url": resolved.resolved_url,
    }
    lines = ["=== B 站专栏/动态（基础信息） ===", f"链接: {resolved.resolved_url}", ""]
    if cv_id:
        try:
            data = http_json(
                f"https://api.bilibili.com/x/article/viewinfo?id={cv_id}&platform=web",
                cookie,
            )
            if data.get("code") == 0:
                d = data.get("data") or {}
                info["title"] = str(d.get("title", "")).strip()
                info["author"] = (d.get("author") or {}).get("name", "")
                info["view"] = d.get("stats", {}).get("view", 0) if isinstance(d.get("stats"), dict) else 0
                lines.extend(
                    [
                        f"专栏 cv{cv_id}",
                        f"标题: {info.get('title', '')}",
                        f"作者: {info.get('author', '')}",
                        f"阅读: {info.get('view', 0)}",
                    ]
                )
                summary = str(d.get("summary", "") or d.get("desc", "")).strip()
                if summary:
                    lines.extend(["", "【摘要】", summary[:2000]])
        except Exception as e:
            lines.append(f"(专栏接口失败: {e})")
    if opus_id:
        try:
            data = http_json(
                f"https://api.bilibili.com/x/polymer/web-dynamic/v1/detail?id={opus_id}",
                cookie,
            )
            if data.get("code") == 0:
                item = (data.get("data") or {}).get("item") or {}
                modules = item.get("modules") or {}
                title = ""
                if isinstance(modules.get("module_dynamic"), dict):
                    major = modules["module_dynamic"].get("major") or {}
                    archive = major.get("archive") or {}
                    title = str(archive.get("title") or item.get("title") or "").strip()
                desc = ""
                if isinstance(modules.get("module_desc"), dict):
                    desc = str(modules["module_desc"].get("text", "")).strip()
                info["opus_title"] = title
                lines.extend(["", f"动态 opus{opus_id}", f"标题: {title}"])
                if desc:
                    lines.extend(["", "【正文摘录】", desc[:3000]])
        except Exception as e:
            lines.append(f"(动态接口失败: {e})")
    if resolved.bvid:
        lines.extend(["", f"关联视频: https://www.bilibili.com/video/{resolved.bvid}"])
    lines.append("")
    lines.append("说明: 专栏/纯图文动态无视频字幕；含视频时会尽量关联 BV。")
    return "\n".join(lines).rstrip() + "\n", info


def collect_bangumi_report(resolved: BilibiliResolved, cookie: str | None) -> tuple[str, dict[str, Any]]:
    ep_id = resolved.ep_id
    ss_id = resolved.ss_id
    info: dict[str, Any] = {
        "type": resolved.kind,
        "ep_id": ep_id,
        "ss_id": ss_id,
        "url": resolved.resolved_url,
        "bvid": resolved.bvid,
    }
    lines = [
        f"=== B 站{'课程' if resolved.kind == 'cheese' else '番剧'}（基础信息） ===",
        f"链接: {resolved.resolved_url}",
        "",
    ]
    if ep_id:
        try:
            api = (
                "https://api.bilibili.com/pugv/view/web/season"
                if resolved.kind == "cheese"
                else "https://api.bilibili.com/pgc/view/web/season"
            )
            data = http_json(f"{api}?ep_id={ep_id}", cookie)
            if data.get("code") == 0:
                d = data.get("data") or {}
                info["season_title"] = str(d.get("title") or d.get("season_title") or "").strip()
                lines.append(f"剧集: {info['season_title']}")
                for ep in d.get("episodes") or []:
                    if int(ep.get("id") or 0) == ep_id:
                        lines.append(f"分集: {ep.get('title', '')} · 时长 {ep.get('duration', '')}s")
                        break
        except Exception as e:
            lines.append(f"(番剧接口失败: {e})")
    if resolved.bvid:
        lines.extend(["", f"已关联视频 BV: {resolved.bvid}", f"https://www.bilibili.com/video/{resolved.bvid}"])
    else:
        lines.append("")
        lines.append("未能解析出 BV；可尝试在浏览器打开后复制视频页链接。")
    return "\n".join(lines).rstrip() + "\n", info


def collect_playlist_report(list_id: str, cookie: str | None, resolved_url: str) -> tuple[str, dict[str, Any], list[dict]]:
    """Best-effort playlist / fav list → video items for UI list."""
    items: list[dict] = []
    info: dict[str, Any] = {"type": "playlist", "list_id": list_id, "url": resolved_url}
    lines = [
        "=== B 站播单/收藏夹（概要） ===",
        f"ID: {list_id}",
        f"链接: {resolved_url}",
        "",
    ]
    media_id = list_id
    if list_id.lower().startswith("ml"):
        media_id = list_id[2:]
    try:
        q = urllib.parse.urlencode(
            {"media_id": media_id, "pn": 1, "ps": 20, "platform": "web", "type": 0}
        )
        data = http_json(f"https://api.bilibili.com/x/v3/fav/resource/list?{q}", cookie)
        if data.get("code") == 0:
            medias = (data.get("data") or {}).get("medias") or []
            info["title"] = (data.get("data") or {}).get("info", {}).get("title", "")
            lines.append(f"名称: {info.get('title', '')}")
            lines.append(f"条目: {len(medias)}（首屏）")
            lines.append("")
            for m in medias:
                if not isinstance(m, dict):
                    continue
                bvid = str(m.get("bvid", "")).strip()
                title = str(m.get("title", "")).strip()
                items.append(
                    {
                        "source": "playlist",
                        "bvid": bvid,
                        "title": title,
                        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
                        "play": int((m.get("cnt_info") or {}).get("play", 0) or 0),
                        "cover": str(m.get("cover", "")),
                    }
                )
                lines.append(f"· {title} | {bvid}")
    except Exception as e:
        lines.append(f"(播单接口失败: {e}；部分播单需登录 Cookie)")
    return "\n".join(lines).rstrip() + "\n", info, items


def extract_activity_slug(url: str) -> str | None:
    m = ACTIVITY_SLUG_RE.search(url)
    return m.group(1) if m else None


def extract_activity_numeric_id(html: str) -> int | None:
    m = ACTIVITY_JS_ID_RE.search(html)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _bvids_from_json_blob(obj: Any, limit: int = 80) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def add(b: str) -> None:
        if b and b not in seen:
            seen.add(b)
            found.append(b)

    def walk(x: Any, depth: int = 0) -> None:
        if depth > 14 or len(found) >= limit:
            return
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("bvid", "bv_id", "BV") and isinstance(v, str) and v.upper().startswith("BV"):
                    add(v)
                else:
                    walk(v, depth + 1)
        elif isinstance(x, list):
            for it in x[:120]:
                walk(it, depth + 1)
        elif isinstance(x, str) and x.upper().startswith("BV") and len(x) >= 12:
            m = BV_RE.search(x)
            if m:
                add(m.group(0))

    walk(obj)
    return found


def fetch_activity_json_bvids(
    *,
    slug: str | None,
    act_id: int | None,
    cookie: str | None,
) -> list[str]:
    """Try activity-platform APIs / H5 shells for embedded BV ids."""
    candidates: list[str] = []
    if slug:
        candidates.extend(
            [
                f"https://www.bilibili.com/blackboard/html5_bili/act.html?id={slug}",
                f"https://www.bilibili.com/blackboard/era/{slug}.html",
            ]
        )
    queries: list[str] = []
    if act_id:
        queries.append(f"pn=1&ps=50&act_id={act_id}&plat=2")
    if slug:
        queries.append(f"pn=1&ps=50&act_id={slug}&plat=2")
    for q in queries:
        try:
            data = http_json(
                f"https://api.bilibili.com/x/activity/page/list?{q}",
                cookie,
            )
            if data.get("code") == 0:
                return _bvids_from_json_blob(data.get("data"))
        except Exception:
            pass
    for url in candidates:
        try:
            html = fetch_page_snippet(url, cookie, limit=600_000)
            bv = extract_all_bvids_from_html(html)
            if bv:
                return bv
        except Exception:
            continue
    return []


def collect_activity_report(
    resolved: BilibiliResolved,
    cookie: str | None,
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """Activity/blackboard page → list embedded videos + report."""
    url = resolved.resolved_url
    info: dict[str, Any] = {"type": "activity", "url": url}
    items: list[dict[str, Any]] = []
    lines = [
        "=== B 站活动/专题页 ===",
        f"链接: {url}",
        "",
    ]
    title = ""
    bvids: list[str] = []
    slug = extract_activity_slug(url)
    act_num_id: int | None = None
    try:
        html = fetch_page_snippet(url, cookie, limit=800_000)
        m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.I)
        if m:
            title = re.sub(r"\s*[_\-|]\s*哔哩哔哩.*$", "", m.group(1)).strip()
            info["title"] = title
            lines.append(f"页面标题: {title}")
        act_num_id = extract_activity_numeric_id(html)
        if act_num_id:
            info["activity_id"] = act_num_id
            lines.append(f"活动 ID: {act_num_id}")
        if slug:
            info["activity_slug"] = slug
            lines.append(f"活动标识: {slug}")
        bvids = extract_all_bvids_from_html(html)
        if not bvids:
            bvids = fetch_activity_json_bvids(slug=slug, act_id=act_num_id, cookie=cookie)
            if bvids:
                lines.append(f"(通过活动接口/子页面解析到 {len(bvids)} 个 BV)")
    except Exception as e:
        lines.append(f"(页面抓取失败: {e})")

    if not bvids and resolved.bvid:
        bvids = [resolved.bvid]

    lines.append(f"页面内视频: {len(bvids)} 个（已去重）")
    lines.append("")
    for i, bvid in enumerate(bvids[:80], 1):
        vurl = f"https://www.bilibili.com/video/{bvid}"
        label = bvid
        try:
            data = http_json(
                f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}",
                cookie,
            )
            if data.get("code") == 0:
                d = data.get("data") or {}
                label = str(d.get("title", bvid)).strip()
                stat = d.get("stat") if isinstance(d.get("stat"), dict) else {}
                items.append(
                    {
                        "source": "activity",
                        "bvid": bvid,
                        "title": label,
                        "url": vurl,
                        "play": int(stat.get("view", 0) or 0),
                        "like": int(stat.get("like", 0) or 0),
                        "owner_name": str((d.get("owner") or {}).get("name", "")),
                        "cover": str(d.get("pic", "")),
                    }
                )
            else:
                items.append(
                    {
                        "source": "activity",
                        "bvid": bvid,
                        "title": bvid,
                        "url": vurl,
                    }
                )
        except Exception:
            items.append(
                {
                    "source": "activity",
                    "bvid": bvid,
                    "title": bvid,
                    "url": vurl,
                }
            )
        lines.append(f"[{i}] {label}")
        lines.append(f"    {vurl}")

    if not bvids:
        lines.append(
            "(未在活动页中发现可解析的视频 BV；页面多为前端渲染或活动已结束。"
            "请在浏览器打开活动页，复制其中某个视频的 bilibili.com/video/BV… 链接再分析。)"
        )
    lines.append("")
    lines.append("说明: 请对列表中具体视频点「解析内容」做字幕/评论/AI 分析。")
    return "\n".join(lines).rstrip() + "\n", info, items


def collect_generic_report(resolved: BilibiliResolved, cookie: str | None) -> tuple[str, dict[str, Any]]:
    info: dict[str, Any] = {"type": "generic", "url": resolved.resolved_url, "notes": resolved.notes}
    lines = [
        "=== B 站页面（概要） ===",
        f"链接: {resolved.resolved_url}",
        f"识别: {resolved.kind}",
        "",
    ]
    if resolved.notes:
        lines.append("解析: " + ", ".join(resolved.notes))
    if is_blackboard_url(resolved.resolved_url):
        report, act_info, _items = collect_activity_report(resolved, cookie)
        info.update(act_info)
        return report, info

    try:
        html = fetch_page_snippet(resolved.resolved_url, cookie, limit=400_000)
        m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.I)
        if m:
            title = re.sub(r"\s*[_\-|]\s*哔哩哔哩.*$", "", m.group(1)).strip()
            info["title"] = title
            lines.append(f"页面标题: {title}")
        hit = extract_from_html(html, resolved.resolved_url)
        if hit and hit.bvid:
            lines.append(f"页面内视频: https://www.bilibili.com/video/{hit.bvid}")
            info["bvid"] = hit.bvid
        elif hit and hit.kind == "activity":
            bvids = extract_all_bvids_from_html(html)
            lines.append(f"页面内视频数: {len(bvids)}")
    except Exception as e:
        lines.append(f"(页面抓取失败: {e})")
    lines.append("")
    lines.append("说明: 活动/专题页会尽量提取内嵌 BV；完整分析请使用解析出的视频链接。")
    return "\n".join(lines).rstrip() + "\n", info
