#!/usr/bin/env python3
"""
Fetch Bilibili video "copy" text: title, description (简介), and subtitle lines when API exposes them.
Multi-part (分P) videos: iterates each page's cid and fetches subtitles per part when available.
Optional: top-level comments via x/v2/reply (--comments), paginated; includes a few inline sub-replies when API returns them.
Optional: --summarize uses collected text (title/desc/subtitles/comments) + local Ollama to produce a short summary (no video download).

Uses public HTTP APIs (not headless browser). Some videos return no subtitles without a logged-in
cookie; pass --cookie "SESSDATA=..." from an exported browser cookie string if needed.

Only use on content you have rights to access; respect https://www.bilibili.com/blackboard/rules.html
and robots / rate limits. For bulk or commercial use, prefer official data products.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BV_RE = re.compile(r"BV[0-9A-Za-z]{10}", re.I)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def extract_bvid(text: str) -> str:
    text = text.strip()
    m = BV_RE.search(text)
    if not m:
        raise ValueError("No BV id found. Paste a link like https://www.bilibili.com/video/BVxxxx")
    return m.group(0)


def parse_page_from_url(text: str) -> int:
    """Bilibili multi-part page from URL query ?p=2 (1-based)."""
    m = re.search(r"[?&]p=(\d+)", text, re.I)
    if m:
        return max(1, int(m.group(1)))
    return 1


def build_player_embed(view: dict, bvid: str, page: int = 1) -> dict:
    """
    Official Bilibili HTML5 embed (iframe). Does not download video; playback via bilibili.com CDN.
    """
    page_list = list_pages(view)
    idx = min(max(page, 1), len(page_list)) - 1
    pinfo = page_list[idx]
    aid = int(view["aid"])
    cid = int(pinfo["cid"])
    pageno = int(pinfo.get("page", idx + 1))
    part = str(pinfo.get("part", "")).strip()
    q = urllib.parse.urlencode(
        {
            "isOutside": "true",
            "aid": str(aid),
            "bvid": bvid,
            "cid": str(cid),
            "page": str(pageno),
            "high_quality": "1",
            "autoplay": "0",
        }
    )
    embed_url = f"https://player.bilibili.com/player.html?{q}"
    watch_url = f"https://www.bilibili.com/video/{bvid}"
    if pageno > 1:
        watch_url += f"?p={pageno}"
    return {
        "bvid": bvid,
        "aid": aid,
        "cid": cid,
        "page": pageno,
        "part_title": part,
        "embed_url": embed_url,
        "watch_url": watch_url,
    }


def player_info_from_url(url_or_bvid: str, cookie_hdr: str | None, *, page: int | None = None) -> dict:
    """Resolve embed player info for web preview (public view API + official player URL)."""
    bvid = extract_bvid(url_or_bvid)
    p = page if page is not None else parse_page_from_url(url_or_bvid)
    view = fetch_view(bvid, cookie_hdr)
    return build_player_embed(view, bvid, p)


def normalize_bilibili_cookie(raw: str) -> str:
    """
    Accept full Cookie header or SESSDATA=value, or only the SESSDATA value (common paste mistake).
    """
    s = raw.strip().strip('"').strip("'")
    if not s:
        return s
    low = s.lower()
    if "sessdata=" in low or "buvid3=" in low or "bili_jct=" in low:
        return s
    return f"SESSDATA={s}"


def resolve_cookie_header(cookie: str | None, cookie_file: Path | None) -> str | None:
    """Prefer --cookie; else read --cookie-file (UTF-8, one Cookie header line, e.g. SESSDATA=...)."""
    if cookie and str(cookie).strip():
        return normalize_bilibili_cookie(str(cookie))
    if cookie_file is not None:
        p = Path(cookie_file)
        if not p.is_file():
            raise RuntimeError(f"Cookie file not found: {p}")
        raw = p.read_text(encoding="utf-8").strip()
        if not raw:
            raise RuntimeError(f"Cookie file is empty: {p}")
        return normalize_bilibili_cookie(raw)
    return None


def http_json(url: str, cookie: str | None = None, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, headers=_headers(cookie))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _headers(cookie: str | None) -> dict[str, str]:
    h: dict[str, str] = {
        "User-Agent": UA,
        "Referer": "https://www.bilibili.com",
        "Accept": "application/json,text/plain,*/*",
    }
    if cookie:
        h["Cookie"] = cookie.strip()
    return h


def fetch_view(bvid: str, cookie: str | None) -> dict:
    q = urllib.parse.urlencode({"bvid": bvid})
    url = f"https://api.bilibili.com/x/web-interface/view?{q}"
    data = http_json(url, cookie=cookie)
    if data.get("code") != 0:
        raise RuntimeError(f"view API error: code={data.get('code')} message={data.get('message')}")
    return data["data"]


def _parse_subtitle_list_from_player_data(data: dict) -> list[dict]:
    sub = data.get("data", {}).get("subtitle") or {}
    return list(sub.get("subtitles") or [])


def fetch_player_subtitle_meta(bvid: str, aid: int, cid: int, cookie: str | None) -> list[dict]:
    """Try player APIs; many videos need login cookie for AI/CC subtitles."""
    q_base = {"bvid": bvid, "aid": str(aid), "cid": str(cid)}
    endpoints = (
        "https://api.bilibili.com/x/player/v2",
        "https://api.bilibili.com/x/player/wbi/v2",
    )
    merged: list[dict] = []
    seen_urls: set[str] = set()
    last_err: str | None = None
    for base in endpoints:
        q = urllib.parse.urlencode(q_base)
        url = f"{base}?{q}"
        try:
            data = http_json(url, cookie=cookie)
            if data.get("code") != 0:
                last_err = f"{base}: code={data.get('code')} {data.get('message')}"
                continue
            for item in _parse_subtitle_list_from_player_data(data):
                if not isinstance(item, dict):
                    continue
                u = str(item.get("subtitle_url") or "")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    merged.append(item)
        except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError) as e:
            last_err = f"{base}: {type(e).__name__}"
    if not merged and last_err:
        sys.stderr.write(f"Subtitle APIs returned no tracks ({last_err})\n")
    return merged


def fetch_subtitle_meta_from_video_page(bvid: str, cookie: str | None) -> list[dict]:
    """Fallback: parse subtitle URLs embedded in the video HTML (when player API is empty)."""
    page_url = f"https://www.bilibili.com/video/{bvid}"
    req = urllib.request.Request(page_url, headers=_headers(cookie))
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, urllib.error.URLError):
        return []
    # Common embed patterns for AI/CC subtitle JSON URLs
    out: list[dict] = []
    for m in re.finditer(r'((?:https?:)?//aisubtitle\.hdslb\.com/[^"\\]+)', html):
        u = m.group(1).replace("\\u002F", "/").replace("\\/", "/")
        if u.startswith("//"):
            u = "https:" + u
        if u and not any(x.get("subtitle_url") == u for x in out):
            out.append({"subtitle_url": u, "lan": "ai-zh", "lan_doc": "page-embed"})
    return out


def absolutize_subtitle_url(u: str) -> str:
    u = u.strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http"):
        return u
    return urllib.parse.urljoin("https://api.bilibili.com", u)


def fetch_subtitle_body(sub_url: str, cookie: str | None, *, referer: str | None = None) -> list[dict]:
    url = absolutize_subtitle_url(sub_url)
    h = _headers(cookie)
    if referer:
        h["Referer"] = referer
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    # B站字幕 JSON: top-level may be dict with "body" or raw list depending on endpoint
    if isinstance(data, dict) and "body" in data:
        body = data["body"]
    elif isinstance(data, list):
        body = data
    else:
        body = []
    return [x for x in body if isinstance(x, dict)]


def body_to_plaintext(lines: list[dict]) -> str:
    parts: list[str] = []
    for row in lines:
        t = str(row.get("content", "")).strip()
        if t:
            parts.append(t)
    return "\n".join(parts)


def parse_timestamp(text: str) -> float:
    s = text.strip()
    if not s:
        raise ValueError("empty timestamp")
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"cannot parse timestamp: {text!r}")


def format_timestamp(seconds: float) -> str:
    s = max(0.0, seconds)
    h = int(s // 3600)
    mi = int((s % 3600) // 60)
    sec = s % 60
    if h:
        return f"{h}:{mi:02d}:{sec:05.2f}".rstrip("0").rstrip(".")
    return f"{mi}:{int(sec):02d}" if sec == int(sec) else f"{mi}:{sec:05.2f}".rstrip("0").rstrip(".")


def subtitle_lines_near_time(body: list[dict], t_sec: float, window: float) -> list[str]:
    lines: list[str] = []
    for row in body:
        start = float(row.get("from", 0))
        end = float(row.get("to", start))
        if end < t_sec - window or start > t_sec + window:
            continue
        content = str(row.get("content", "")).strip()
        if content:
            lines.append(f"[{format_timestamp(start)} → {format_timestamp(end)}] {content}")
    return lines


def fetch_subtitle_body_for_cid(
    bvid: str,
    aid: int,
    cid: int,
    cookie: str | None,
    sleep_s: float,
) -> tuple[list[dict], str | None, str | None]:
    """Returns (subtitle body rows with from/to/content, lan_doc, hint_if_empty)."""
    referer = f"https://www.bilibili.com/video/{bvid}"
    time.sleep(max(0.0, sleep_s))
    metas: list[dict] = []
    try:
        metas = fetch_player_subtitle_meta(bvid, aid, cid, cookie)
    except (urllib.error.HTTPError, urllib.error.URLError, RuntimeError, json.JSONDecodeError):
        pass
    if not metas:
        time.sleep(max(0.0, sleep_s))
        metas = fetch_subtitle_meta_from_video_page(bvid, cookie)
    pick = pick_best_subtitle_track(metas)
    if not pick:
        hint = "无字幕轨，无法按时间点查询。"
        return [], None, hint
    lan = str(pick.get("lan_doc") or pick.get("lan") or "")
    time.sleep(max(0.0, sleep_s))
    try:
        body = fetch_subtitle_body(str(pick["subtitle_url"]), cookie, referer=referer)
        if body:
            return body, lan, None
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        pass
    return [], lan, "字幕下载/解析失败。"


def clean_comment_message(msg: str) -> str:
    if not msg:
        return ""
    s = msg.replace("<br/>", "\n").replace("<br>", "\n")
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def fetch_reply_page(
    aid: int,
    pn: int,
    ps: int,
    sort: int,
    cookie: str | None,
) -> tuple[list[dict], dict]:
    """Returns (replies list, page info dict). Raises on fatal API code."""
    q = urllib.parse.urlencode(
        {"type": "1", "oid": str(aid), "pn": str(pn), "ps": str(ps), "sort": str(sort)}
    )
    url = f"https://api.bilibili.com/x/v2/reply?{q}"
    data = http_json(url, cookie=cookie)
    code = data.get("code")
    if code != 0:
        raise RuntimeError(f"reply API error: code={code} message={data.get('message')}")
    block = data.get("data") or {}
    return list(block.get("replies") or []), dict(block.get("page") or {})


@dataclass
class CommentFilters:
    """Server-side comment filters (also re-applied in web UI on full list)."""

    keyword: str = ""
    user_keyword: str = ""
    mid: str = ""
    min_likes: int = 0
    max_likes: int = 0
    min_level: int = 0
    vip_only: bool = False
    official_only: bool = False
    top_only: bool = False

    @classmethod
    def from_mapping(cls, data: dict | None) -> CommentFilters:
        d = data or {}
        return cls(
            keyword=str(d.get("keyword") or "").strip(),
            user_keyword=str(d.get("user_keyword") or d.get("user") or "").strip(),
            mid=str(d.get("mid") or "").strip(),
            min_likes=max(0, int(d.get("min_likes") or 0)),
            max_likes=max(0, int(d.get("max_likes") or 0)),
            min_level=max(0, int(d.get("min_level") or 0)),
            vip_only=bool(d.get("vip_only")),
            official_only=bool(d.get("official_only")),
            top_only=bool(d.get("top_only")),
        )

    def active(self) -> bool:
        return bool(
            self.keyword
            or self.user_keyword
            or self.mid
            or self.min_likes
            or self.max_likes
            or self.min_level
            or self.vip_only
            or self.official_only
            or self.top_only
        )


def normalize_avatar_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[len("http://") :]
    return u


def parse_comment_member(member: dict | None) -> dict:
    m = member if isinstance(member, dict) else {}
    level_info = m.get("level_info") if isinstance(m.get("level_info"), dict) else {}
    vip = m.get("vip") if isinstance(m.get("vip"), dict) else {}
    official = m.get("official_verify") if isinstance(m.get("official_verify"), dict) else {}
    mid = str(m.get("mid", "")).strip()
    otype = int(official.get("type", -1))
    return {
        "mid": mid,
        "uname": str(m.get("uname", "")).strip() or "?",
        "sex": str(m.get("sex", "")).strip(),
        "sign": str(m.get("sign", "")).strip(),
        "avatar": normalize_avatar_url(str(m.get("avatar", ""))),
        "level": int(level_info.get("current_level", 0) or 0),
        "vip": int(vip.get("vipStatus", 0) or 0) == 1,
        "vip_type": int(vip.get("vipType", 0) or 0),
        "official_type": otype,
        "official_desc": str(official.get("desc", "")).strip(),
        "official_label": _official_label(otype, str(official.get("desc", "")).strip()),
        "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
    }


def _official_label(otype: int, desc: str) -> str:
    if otype == 0:
        return "个人认证" + (f": {desc}" if desc else "")
    if otype == 1:
        return "机构认证" + (f": {desc}" if desc else "")
    return ""


def _format_comment_time(ctime: int) -> str:
    if not ctime:
        return ""
    try:
        return datetime.fromtimestamp(int(ctime), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def reply_to_comment_dict(
    reply: dict,
    index: int,
    *,
    is_sub: bool = False,
    parent_index: int | None = None,
) -> dict:
    member = parse_comment_member(reply.get("member") if isinstance(reply.get("member"), dict) else None)
    msg = clean_comment_message(str((reply.get("content") or {}).get("message", "")))
    subs_out: list[dict] = []
    subs = reply.get("replies")
    if isinstance(subs, list):
        for sub in subs[:20]:
            if not isinstance(sub, dict):
                continue
            subs_out.append(
                reply_to_comment_dict(
                    sub,
                    index,
                    is_sub=True,
                    parent_index=index,
                )
            )
    return {
        "index": index,
        "rpid": str(reply.get("rpid", "")),
        "like": int(reply.get("like") or 0),
        "ctime": int(reply.get("ctime") or 0),
        "time": _format_comment_time(int(reply.get("ctime") or 0)),
        "message": msg,
        "is_sub": is_sub,
        "parent_index": parent_index,
        "user": member,
        "replies": subs_out,
    }


def flatten_comments(comments: list[dict]) -> list[dict]:
    """Top-level rows plus nested sub-replies as separate filterable rows."""
    flat: list[dict] = []
    for c in comments:
        if not isinstance(c, dict):
            continue
        top = {**c, "replies": []}
        flat.append(top)
        for sub in c.get("replies") or []:
            if isinstance(sub, dict):
                flat.append(sub)
    return flat


def comment_matches_filter(comment: dict, filters: CommentFilters) -> bool:
    if filters.top_only and comment.get("is_sub"):
        return False
    like = int(comment.get("like") or 0)
    if filters.min_likes and like < filters.min_likes:
        return False
    if filters.max_likes and like > filters.max_likes:
        return False
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    mid = str(user.get("mid", "")).strip()
    if filters.mid and mid != filters.mid:
        return False
    level = int(user.get("level") or 0)
    if filters.min_level and level < filters.min_level:
        return False
    if filters.vip_only and not user.get("vip"):
        return False
    if filters.official_only and int(user.get("official_type") or -1) < 0:
        return False
    if filters.keyword:
        kw = filters.keyword.lower()
        if kw not in str(comment.get("message", "")).lower():
            return False
    if filters.user_keyword:
        uk = filters.user_keyword.lower()
        blob = " ".join(
            [
                str(user.get("uname", "")),
                str(user.get("sign", "")),
                mid,
            ]
        ).lower()
        if uk not in blob:
            return False
    return True


def filter_comments(comments: list[dict], filters: CommentFilters | None) -> list[dict]:
    f = filters or CommentFilters()
    if not f.active():
        return list(comments)
    return [c for c in comments if comment_matches_filter(c, f)]


def format_comment_user_block(user: dict) -> list[str]:
    tags: list[str] = [f"Lv{int(user.get('level') or 0)}"]
    if user.get("vip"):
        tags.append("大会员")
    ol = str(user.get("official_label", "")).strip()
    if ol:
        tags.append(ol)
    sex = str(user.get("sex", "")).strip()
    if sex and sex not in ("保密", "未知"):
        tags.append(sex)
    lines = [
        f"  用户: {user.get('uname', '?')} (UID: {user.get('mid', '')}) [{' | '.join(tags)}]",
        f"  主页: {user.get('space_url', '')}",
    ]
    sign = str(user.get("sign", "")).strip()
    if sign:
        lines.append(f"  签名: {sign}")
    return lines


def format_comment_lines(comment: dict) -> list[str]:
    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    prefix = "    └ " if comment.get("is_sub") else ""
    idx = comment.get("index")
    like = int(comment.get("like") or 0)
    t = str(comment.get("time", "")).strip()
    head = f"{prefix}[#{idx}] 赞{like}"
    if t:
        head += f" · {t}"
    lines = [head]
    if not comment.get("is_sub"):
        lines.extend(format_comment_user_block(user))
    else:
        lines.append(f"{prefix}  用户: {user.get('uname', '?')} (UID: {user.get('mid', '')})")
    msg = str(comment.get("message", "")).strip()
    if msg:
        lines.append(f"{prefix}  内容: {msg}")
    return lines


def format_reply_lines(reply: dict, index: int) -> list[str]:
    """Legacy plain formatter; delegates to structured comment lines."""
    c = reply_to_comment_dict(reply, index)
    lines = format_comment_lines(c)
    for sub in c.get("replies") or []:
        lines.extend(format_comment_lines(sub))
    return lines


def fetch_comments_list(
    aid: int,
    cookie: str | None,
    *,
    sort: int,
    max_pages: int,
    page_size: int,
    sleep_s: float,
) -> tuple[list[dict], str | None]:
    """Fetch structured top-level comments (with nested sub-replies). Returns (list, error)."""
    ps = max(1, min(20, page_size))
    out: list[dict] = []
    idx = 0
    err: str | None = None
    try:
        for pn in range(1, max_pages + 1):
            time.sleep(max(0.0, sleep_s))
            replies, page = fetch_reply_page(aid, pn, ps, sort, cookie)
            if not replies:
                break
            for rep in replies:
                if not isinstance(rep, dict):
                    continue
                idx += 1
                out.append(reply_to_comment_dict(rep, idx))
            if len(replies) < ps:
                break
            acount = int(page.get("acount") or page.get("count") or 0)
            if acount and pn * ps >= acount:
                break
    except (urllib.error.HTTPError, urllib.error.URLError, RuntimeError, json.JSONDecodeError) as e:
        err = f"{type(e).__name__}: {e}"
    return out, err


def format_comments_block(
    aid: int,
    comments: list[dict],
    *,
    sort: int,
    max_pages: int,
    page_size: int,
    filters: CommentFilters | None,
    err: str | None,
) -> str:
    ps = max(1, min(20, page_size))
    flat = flatten_comments(comments)
    filtered = filter_comments(flat, filters)
    f = filters or CommentFilters()
    sort_label = "热度" if sort == 2 else "时间"
    lines_out: list[str] = [
        f"=== 评论 (oid=aid={aid}, sort={sort_label}, 抓取最多 {max_pages} 页 × {ps} 条) ===",
        f"共 {len(flat)} 条（含楼中楼）",
    ]
    if f.active():
        lines_out.append(f"筛选后 {len(filtered)} 条")
    lines_out.append("")
    if err:
        lines_out.append(f"(获取评论失败: {err})")
        lines_out.append("")
    elif not filtered:
        if not flat:
            lines_out.append("(本稿无评论、评论关闭或需登录 — 可试 --cookie)")
        else:
            lines_out.append("(无评论符合当前筛选条件)")
        lines_out.append("")
    else:
        for c in filtered:
            lines_out.extend(format_comment_lines(c))
            lines_out.append("")
    return "\n".join(lines_out).rstrip() + "\n"


def fetch_comments_block(
    aid: int,
    cookie: str | None,
    *,
    sort: int,
    max_pages: int,
    page_size: int,
    sleep_s: float,
    filters: CommentFilters | None = None,
) -> str:
    """Plain-text section for comments with user info and optional filters."""
    comments, err = fetch_comments_list(
        aid,
        cookie,
        sort=sort,
        max_pages=max_pages,
        page_size=page_size,
        sleep_s=sleep_s,
    )
    return format_comments_block(
        aid,
        comments,
        sort=sort,
        max_pages=max_pages,
        page_size=page_size,
        filters=filters,
        err=err,
    )


def fetch_comments_payload(
    aid: int,
    cookie: str | None,
    *,
    sort: int,
    max_pages: int,
    page_size: int,
    sleep_s: float,
    filters: CommentFilters | None = None,
) -> dict:
    """Structured comments for web/API: full tree + flat list + filtered flat."""
    comments, err = fetch_comments_list(
        aid,
        cookie,
        sort=sort,
        max_pages=max_pages,
        page_size=page_size,
        sleep_s=sleep_s,
    )
    flat = flatten_comments(comments)
    filtered = filter_comments(flat, filters)
    return {
        "aid": aid,
        "sort": sort,
        "sort_label": "hot" if sort == 2 else "time",
        "total_flat": len(flat),
        "filtered_count": len(filtered),
        "filters_active": (filters or CommentFilters()).active(),
        "error": err,
        "comments": comments,
        "flat": flat,
        "filtered": filtered,
        "text_block": format_comments_block(
            aid,
            comments,
            sort=sort,
            max_pages=max_pages,
            page_size=page_size,
            filters=filters,
            err=err,
        ),
    }


def list_pages(view: dict) -> list[dict]:
    """Each item: page (1-based index), part (P title), cid, optional desc."""
    pages = view.get("pages")
    if isinstance(pages, list) and pages:
        out: list[dict] = []
        for p in pages:
            if not isinstance(p, dict) or p.get("cid") is None:
                continue
            pd = p.get("desc")
            part_desc = str(pd).strip() if isinstance(pd, str) else ""
            out.append(
                {
                    "page": int(p.get("page", len(out) + 1)),
                    "part": str(p.get("part", "")).strip(),
                    "cid": int(p["cid"]),
                    "part_desc": part_desc,
                }
            )
        if out:
            return out
    cid = view.get("cid")
    if cid is not None:
        return [
            {
                "page": 1,
                "part": str(view.get("title", "")).strip(),
                "cid": int(cid),
                "part_desc": "",
            }
        ]
    raise RuntimeError("No pages or cid in view response")


def pick_best_subtitle_track(metas: list[dict]) -> dict | None:
    preferred = None
    for m in metas:
        lan = str(m.get("lan", "")).lower()
        if lan in ("zh-cn", "zh-hans", "zh", "ai-zh"):
            preferred = m
            break
    pick = preferred or (metas[0] if metas else None)
    return pick if pick and pick.get("subtitle_url") else None


def fetch_subtitle_text_for_cid(
    bvid: str,
    aid: int,
    cid: int,
    cookie: str | None,
    sleep_s: float,
) -> tuple[str | None, str | None, str | None]:
    """Returns (plain_text, lan_doc, hint_if_empty)."""
    body, lan, hint = fetch_subtitle_body_for_cid(bvid, aid, cid, cookie, sleep_s)
    if body:
        return body_to_plaintext(body), lan, None
    if not hint:
        hint = (
            "接口未返回字幕轨：① 网页播放器里是否真有「CC/AI字幕」；"
            "② cookie.txt 是否含有效 SESSDATA；③ 部分稿件仅 UP 上传字幕或根本没有。"
        )
    return None, lan, hint


def build_report_single_p(
    bvid: str,
    view: dict,
    subtitle_plain: str | None,
    subtitle_lan: str | None,
    subtitle_hint: str | None = None,
) -> str:
    title = str(view.get("title", "")).strip()
    desc = str(view.get("desc", "")).strip()
    owner = (view.get("owner") or {}).get("name", "")
    lines = [
        f"bvid: {bvid}",
        f"title: {title}",
        f"author: {owner}",
        "",
        "=== 简介 (description) ===",
        desc or "(empty)",
        "",
    ]
    if subtitle_plain:
        lines.extend(
            [
                f"=== 字幕 / 口播稿 ({subtitle_lan or 'unknown'}) ===",
                subtitle_plain,
            ]
        )
    else:
        lines.append("=== 字幕 / 口播稿 ===")
        lines.append(subtitle_hint or "(接口未返回字幕)")
    return "\n".join(lines) + "\n"


def build_report_multi_p(
    bvid: str,
    view: dict,
    per_part: list[tuple[dict, str | None, str | None, str | None]],
) -> str:
    title = str(view.get("title", "")).strip()
    desc = str(view.get("desc", "")).strip()
    owner = (view.get("owner") or {}).get("name", "")
    lines = [
        f"bvid: {bvid}",
        f"title: {title}",
        f"author: {owner}",
        "",
        "=== 简介 (全局 description) ===",
        desc or "(empty)",
        "",
        f"=== 分P 共 {len(per_part)} 个 ===",
        "",
    ]
    for info, sub_plain, sub_lan, sub_hint in per_part:
        pno = info["page"]
        part = info["part"] or f"P{pno}"
        cid = info["cid"]
        pdesc = info.get("part_desc") or ""
        lines.append(f"--- P{pno} | {part} | cid={cid} ---")
        if pdesc:
            lines.extend(["(本P简介)", pdesc, ""])
        if sub_plain:
            lines.append(f"字幕 / 口播稿 ({sub_lan or 'unknown'}):")
            lines.append(sub_plain)
        else:
            lines.append(sub_hint or "(本P无字幕)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def truncate_for_model(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[: max_chars - 80] + "\n\n…(下文已截断，仅保留前段供摘要)…"


def build_video_summary_source(
    view: dict,
    bvid: str,
    per_part: list[tuple[dict, str | None, str | None, str | None]],
    max_chars: int,
) -> str:
    """Plain text bundle for video-content summarization (no comments)."""
    title = str(view.get("title", "")).strip()
    desc = str(view.get("desc", "")).strip()
    owner = (view.get("owner") or {}).get("name", "")
    chunks = [
        f"BV: {bvid}",
        f"标题: {title}",
        f"UP主: {owner}",
        f"简介: {desc or '(无)'}",
        "",
    ]
    for info, sub_plain, _sub_lan, _hint in per_part:
        pno = info["page"]
        part = info.get("part") or f"P{pno}"
        pdesc = info.get("part_desc") or ""
        chunks.append(f"【分P{pno}】{part}")
        if pdesc:
            chunks.append(f"分P简介: {pdesc}")
        if sub_plain:
            chunks.append("字幕/口播:")
            chunks.append(sub_plain)
        else:
            chunks.append("(本分P无字幕文本)")
        chunks.append("")
    return truncate_for_model("\n".join(chunks).strip(), max_chars)


def build_summary_source(
    view: dict,
    bvid: str,
    per_part: list[tuple[dict, str | None, str | None, str | None]],
    comments_excerpt: str | None,
    max_chars: int,
) -> str:
    """Legacy combined source; prefer build_video_summary_source + build_comments_summary_source."""
    src = build_video_summary_source(view, bvid, per_part, max_chars)
    if comments_excerpt and comments_excerpt.strip():
        extra = truncate_for_model(
            "\n\n【部分热门评论，仅供参考，不代表视频正文】\n" + comments_excerpt.strip(),
            max(500, max_chars // 4),
        )
        return truncate_for_model(src + "\n\n" + extra, max_chars)
    return src


def build_comments_summary_source(
    view: dict,
    bvid: str,
    comments_payload: dict | None,
    comment_excerpt: str | None,
    max_chars: int,
) -> str | None:
    """Plain text bundle for comment-reaction summarization only."""
    if comments_payload:
        flat = comments_payload.get("filtered")
        if not isinstance(flat, list) or not flat:
            flat = comments_payload.get("flat")
        if not isinstance(flat, list) or not flat:
            flat = []
        total = int(comments_payload.get("total_flat") or len(flat))
        if total <= 0 and comments_payload.get("error"):
            return None
        if not flat:
            return None
        title = str(view.get("title", "")).strip()
        owner = (view.get("owner") or {}).get("name", "")
        chunks = [
            f"BV: {bvid}",
            f"视频标题: {title}",
            f"UP主: {owner}",
            f"共采集 {total} 条评论（含楼中楼）",
            f"用于分析: {len(flat)} 条"
            + (
                "（已应用筛选）"
                if comments_payload.get("filters_active")
                else ""
            ),
            "",
            "以下按点赞从高到低排列：",
            "",
        ]
        ranked = sorted(flat, key=lambda c: int(c.get("like") or 0), reverse=True)
        for c in ranked[:80]:
            user = c.get("user") if isinstance(c.get("user"), dict) else {}
            uname = str(user.get("uname", "?")).strip()
            like = int(c.get("like") or 0)
            msg = str(c.get("message", "")).strip().replace("\n", " ")
            if len(msg) > 240:
                msg = msg[:240] + "…"
            sub = " [楼中楼]" if c.get("is_sub") else ""
            chunks.append(f"- [{like}赞]{sub} {uname}: {msg or '(无文字)'}")
        return truncate_for_model("\n".join(chunks).strip(), max_chars)
    if comment_excerpt and comment_excerpt.strip():
        title = str(view.get("title", "")).strip()
        head = f"BV: {bvid}\n视频标题: {title}\n\n评论摘录:\n"
        return truncate_for_model(head + comment_excerpt.strip(), max_chars)
    return None


def rule_based_comments_summary(source: str) -> str:
    """Fallback comment-reaction summary when Ollama is off or fails."""
    lines = [ln.strip() for ln in source.splitlines() if ln.strip()]
    title = next((ln[6:].strip() for ln in lines if ln.startswith("视频标题:")), "")
    samples: list[str] = []
    for ln in lines:
        if ln.startswith("- [") and ": " in ln:
            samples.append(ln.split(": ", 1)[-1][:120])
    out = ["（未调用大模型，仅规则归纳评论区）", ""]
    if title:
        out.append(f"· 针对视频《{title}》下的评论")
    if not samples:
        out.append("· 未获取到可用评论文本，无法归纳观众反应。")
        return "\n".join(out)
    out.append(f"· 共摘录 {len(samples)} 条高赞/可见评论用于粗判")
    out.append("· 高频片段示例：")
    for s in samples[:5]:
        out.append(f"  - {s}")
    return "\n".join(out)


def rule_based_summary(source: str) -> str:
    """Fallback when Ollama is off or fails."""
    lines = [ln.strip() for ln in source.splitlines() if ln.strip()]
    title = next((ln[3:].strip() for ln in lines if ln.startswith("标题:")), "")
    desc = next((ln[3:].strip() for ln in lines if ln.startswith("简介:")), "")
    sub_lines = []
    in_sub = False
    for ln in lines:
        if ln == "字幕/口播:":
            in_sub = True
            continue
        if ln.startswith("【") or ln.startswith("BV:") or ln.startswith("标题:"):
            in_sub = False
        if in_sub and not ln.startswith("("):
            sub_lines.append(ln)
    body = " ".join(sub_lines[:40])
    if len(body) > 400:
        body = body[:400] + "…"
    out = ["（未调用大模型，仅规则摘要）", ""]
    if title:
        out.append(f"· 标题指向主题：{title}")
    if desc and desc not in ("(无)", "(empty)"):
        out.append(f"· 简介：{desc[:300]}{'…' if len(desc) > 300 else ''}")
    if body:
        out.append(f"· 字幕开头片段：{body}")
    else:
        out.append(
            "· 未获取到字幕/口播文本，无法概括视频具体讲了什么；可尝试 --cookie 登录后重试，或该稿无开放字幕。"
        )
    return "\n".join(out)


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


def ollama_summarize(
    source: str,
    *,
    model: str,
    host: str,
    timeout: float,
) -> str:
    """Summarize video content (title, description, subtitles)."""
    return ollama_summarize_video(source, model=model, host=host, timeout=timeout)


def ollama_summarize_video(
    source: str,
    *,
    model: str,
    host: str,
    timeout: float,
) -> str:
    prompt = (
        "你是视频内容分析助手。根据下面从 B 站采集的素材（标题、简介、字幕/口播文本），"
        "用中文写「视频内容」分析。\n"
        "要求：\n"
        "1. 只写视频本身讲了什么、主题与结构（3-6 条要点）\n"
        "2. 不要写评论区、观众情绪或弹幕梗（那些另有单独分析）\n"
        "3. 素材不足时明确说明「仅能根据标题/简介推测」；不要编造素材里没有的内容\n\n"
        "---视频素材---\n"
        f"{source}\n"
        "---结束---\n\n"
        "视频内容分析："
    )
    return _ollama_generate(prompt, model=model, host=host, timeout=timeout)


def ollama_summarize_comments(
    source: str,
    *,
    model: str,
    host: str,
    timeout: float,
) -> str:
    prompt = (
        "你是社区舆情分析助手。下面是从 B 站某视频下采集的评论列表（含点赞数）。\n"
        "请用中文单独写「评论区反应」分析，不要复述视频字幕/正文讲了什么。\n"
        "要求：\n"
        "1. 观众整体情绪与态度（如支持、吐槽、玩梗、争议等）\n"
        "2. 被高频讨论的话题、梗或质疑点（3-6 条要点）\n"
        "3. 若有明显分歧或对立观点，单独说明\n"
        "4. 评论过少或素材不足时说明「无法判断」；不要编造未出现的观点\n\n"
        "---评论素材---\n"
        f"{source}\n"
        "---结束---\n\n"
        "评论区反应分析："
    )
    return _ollama_generate(prompt, model=model, host=host, timeout=timeout)


def _summarize_with_fallback(
    source: str,
    *,
    ollama_fn,
    rule_fn,
    no_ollama: bool,
    ollama_model: str,
    ollama_host: str,
    ollama_timeout: float,
    label: str,
) -> str:
    if no_ollama:
        return rule_fn(source)
    try:
        return ollama_fn(
            source,
            model=ollama_model,
            host=ollama_host,
            timeout=ollama_timeout,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError, json.JSONDecodeError) as e:
        sys.stderr.write(f"Ollama {label} failed ({type(e).__name__}: {e}); using rule-based fallback.\n")
        return (
            f"（Ollama 未连接或调用失败: {type(e).__name__}: {e}。"
            f"请先运行 ollama serve，并确认模型 {ollama_model!r}）\n\n"
            + rule_fn(source)
        )


def run_dual_ai_summary(
    view: dict,
    bvid: str,
    per_part: list[tuple[dict, str | None, str | None, str | None]],
    *,
    comments_payload: dict | None,
    comment_excerpt: str | None,
    comments_enabled: bool,
    summary_max_chars: int,
    no_ollama: bool,
    ollama_host: str,
    ollama_model: str,
    ollama_timeout: float,
) -> dict[str, str]:
    """Return separate AI summaries for video content and comment reactions."""
    video_src = build_video_summary_source(view, bvid, per_part, summary_max_chars)
    video_text = _summarize_with_fallback(
        video_src,
        ollama_fn=ollama_summarize_video,
        rule_fn=rule_based_summary,
        no_ollama=no_ollama,
        ollama_model=ollama_model,
        ollama_host=ollama_host,
        ollama_timeout=ollama_timeout,
        label="video",
    ).strip()

    comments_text = ""
    if not comments_enabled:
        comments_text = "（未勾选「拉取评论」，未生成评论区反应分析。请勾选后重新分析。）"
    else:
        comment_src = build_comments_summary_source(
            view,
            bvid,
            comments_payload,
            comment_excerpt,
            max(4000, summary_max_chars // 2),
        )
        if not comment_src:
            err = ""
            if comments_payload and comments_payload.get("error"):
                err = str(comments_payload.get("error"))
            comments_text = (
                "（未获取到可用评论：评论为空、被关闭、需登录，或不符合筛选条件。"
                + (f" 错误: {err}" if err else "")
                + "）"
            )
        else:
            comments_text = _summarize_with_fallback(
                comment_src,
                ollama_fn=ollama_summarize_comments,
                rule_fn=rule_based_comments_summary,
                no_ollama=no_ollama,
                ollama_model=ollama_model,
                ollama_host=ollama_host,
                ollama_timeout=ollama_timeout,
                label="comments",
            ).strip()

    return {"video": video_text, "comments": comments_text}


def append_ai_analysis_sections(report: str, ai: dict[str, str]) -> str:
    out = report.rstrip()
    video = (ai.get("video") or "").strip()
    comments = (ai.get("comments") or "").strip()
    if video:
        out += "\n\n=== AI 分析 · 视频内容 ===\n" + video + "\n"
    if comments:
        out += "\n\n=== AI 分析 · 评论区反应 ===\n" + comments + "\n"
    return out


def extract_comments_excerpt(comment_block: str, max_chars: int = 2500) -> str:
    """Pull comment lines from fetch_comments_block output for weak context."""
    lines: list[str] = []
    for ln in comment_block.splitlines():
        s = ln.strip()
        if s.startswith("[#") or (s.startswith("└") and "[#" in s):
            lines.append(s)
        elif s.startswith("内容:") or s.startswith("内容："):
            lines.append(s)
    joined = "\n".join(lines[:40])
    return truncate_for_model(joined, max_chars)


def collect_bilibili_at_timestamp(
    url_or_bvid: str,
    at: str,
    *,
    cookie_hdr: str | None,
    window: float = 6.0,
    sleep: float = 0.35,
    ollama_host: str = "http://127.0.0.1:11434",
    ollama_model: str = "llama3.2:1b",
    ollama_timeout: float = 180.0,
    no_ollama: bool = False,
) -> str:
    """Query what is said near a timestamp using Bilibili subtitle from/to fields."""
    t_sec = parse_timestamp(at)
    label = format_timestamp(t_sec)
    bvid = extract_bvid(url_or_bvid)
    view = fetch_view(bvid, cookie_hdr)
    aid = int(view["aid"])
    cid = int(list_pages(view)[0]["cid"])
    title = str(view.get("title", "")).strip()

    body, lan, hint = fetch_subtitle_body_for_cid(bvid, aid, cid, cookie_hdr, sleep)
    lines = subtitle_lines_near_time(body, t_sec, window) if body else []

    sections = [
        "=== B 站时间点查询（字幕轨，不看画面）===",
        f"bvid: {bvid}",
        f"title: {title}",
        f"时刻: {label} ({t_sec:.2f}s)",
        f"字幕轨: {lan or '(无)'}",
        f"上下文: ±{window}s",
        "",
    ]
    if lines:
        sections.extend(["=== 该时刻附近字幕 ===", *lines, ""])
    else:
        sections.extend(
            [
                "=== 该时刻附近字幕 ===",
                hint or "(该时间点附近无字幕句，或字幕无时间轴)",
                "",
            ]
        )

    sections.append(
        "说明：只能根据字幕时间轴判断「说了什么」，无法看到画面。"
        "要看画面请用本地视频：python local_video_understand.py 文件.mp4 --at 1:45"
    )

    if lines and not no_ollama:
        ctx = "\n".join(lines)
        try:
            ans = ollama_summarize(
                f"标题: {title}\n时刻: {label}\n附近字幕:\n{ctx}",
                model=ollama_model,
                host=ollama_host,
                timeout=ollama_timeout,
            )
            sections.extend(["", "=== 综合回答 ===", ans, ""])
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError, json.JSONDecodeError) as e:
            sections.extend(["", "=== 综合回答 ===", f"（Ollama 失败: {e}）", ""])

    return "\n".join(sections).rstrip() + "\n"


def collect_bilibili_report(
    url_or_bvid: str,
    *,
    cookie_hdr: str | None,
    sleep: float = 0.35,
    first_p_only: bool = False,
    max_parts: int = 0,
    comments: bool = False,
    comment_pages: int = 5,
    comment_ps: int = 20,
    comment_sort: int = 2,
    comment_filters: CommentFilters | None = None,
    summarize: bool = False,
    return_comments_payload: bool = False,
    no_ollama: bool = False,
    ollama_host: str = "http://127.0.0.1:11434",
    ollama_model: str = "llama3.2:1b",
    ollama_timeout: float = 180.0,
    summary_max_chars: int = 14000,
) -> str | tuple[str, dict | None, dict[str, str] | None]:
    """Fetch Bilibili text report (optional comments + dual Ollama summaries).

    When ``return_comments_payload`` is True, returns
    ``(report, comments_payload, ai_analysis_or_none)``.
    """
    bvid = extract_bvid(url_or_bvid)
    view = fetch_view(bvid, cookie_hdr)
    aid = int(view["aid"])
    time.sleep(max(0.0, sleep))

    page_list = list_pages(view)
    if first_p_only:
        page_list = page_list[:1]
    elif max_parts and max_parts > 0:
        page_list = page_list[:max_parts]

    per_part: list[tuple[dict, str | None, str | None, str | None]] = []
    for i, pinfo in enumerate(page_list):
        sub_plain, sub_lan, sub_hint = fetch_subtitle_text_for_cid(
            bvid, aid, int(pinfo["cid"]), cookie_hdr, sleep
        )
        per_part.append((pinfo, sub_plain, sub_lan, sub_hint))
        if len(page_list) > 1 and i and (i + 1) % 10 == 0:
            sys.stderr.write(f"Progress: {i + 1}/{len(page_list)} parts\n")

    if len(per_part) <= 1:
        _p0, sp, sl, sh = per_part[0]
        report = build_report_single_p(bvid, view, sp, sl, sh)
    else:
        report = build_report_multi_p(bvid, view, per_part)

    comment_excerpt: str | None = None
    comments_payload: dict | None = None
    if comments:
        cp = fetch_comments_payload(
            aid,
            cookie_hdr,
            sort=comment_sort,
            max_pages=max(1, comment_pages),
            page_size=comment_ps,
            sleep_s=sleep,
            filters=comment_filters,
        )
        comments_payload = cp
        cblock = cp["text_block"]
        report = report.rstrip() + "\n\n" + cblock
        comment_excerpt = extract_comments_excerpt(cblock)

    ai_analysis: dict[str, str] | None = None
    if summarize:
        ai_analysis = run_dual_ai_summary(
            view,
            bvid,
            per_part,
            comments_payload=comments_payload,
            comment_excerpt=comment_excerpt,
            comments_enabled=comments,
            summary_max_chars=summary_max_chars,
            no_ollama=no_ollama,
            ollama_host=ollama_host,
            ollama_model=ollama_model,
            ollama_timeout=ollama_timeout,
        )
        report = append_ai_analysis_sections(report, ai_analysis)

    if return_comments_payload:
        return report, comments_payload, ai_analysis
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Bilibili: title + description + subtitles (when exposed).")
    ap.add_argument("url_or_bvid", help="Video URL or BV id")
    ap.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="Write UTF-8 text to this file (default: print to stdout)",
    )
    ap.add_argument(
        "--cookie",
        default=None,
        help='Optional Cookie header value, e.g. SESSDATA=xxxx (do not commit real cookies)',
    )
    ap.add_argument(
        "--cookie-file",
        type=Path,
        default=None,
        help="UTF-8 file: paste Cookie header (e.g. SESSDATA=...) — avoids PowerShell quoting issues",
    )
    ap.add_argument(
        "--sleep",
        type=float,
        default=0.35,
        help="Seconds to sleep between HTTP calls (be polite to the server)",
    )
    ap.add_argument(
        "--first-p-only",
        action="store_true",
        help="Only fetch the first 分P (legacy behavior)",
    )
    ap.add_argument(
        "--max-parts",
        type=int,
        default=0,
        help="Max number of parts to fetch (0 = all). Use e.g. 10 when testing long collections.",
    )
    ap.add_argument(
        "--comments",
        action="store_true",
        help="Also fetch video comments (x/v2/reply, top-level + short inline sub-replies)",
    )
    ap.add_argument(
        "--comment-pages",
        type=int,
        default=5,
        help="Max pages of comments when --comments (each page up to --comment-ps items)",
    )
    ap.add_argument(
        "--comment-ps",
        type=int,
        default=20,
        help="Page size for comments API (1–20)",
    )
    ap.add_argument(
        "--comment-sort",
        type=int,
        choices=[0, 2],
        default=2,
        help="Comment sort: 0=time, 2=hot",
    )
    ap.add_argument("--comment-keyword", default="", help="Filter: comment text contains (case-insensitive)")
    ap.add_argument("--comment-user", default="", help="Filter: nickname/sign/mid contains")
    ap.add_argument("--comment-mid", default="", help="Filter: exact commenter UID")
    ap.add_argument("--comment-min-likes", type=int, default=0, help="Filter: minimum likes")
    ap.add_argument("--comment-max-likes", type=int, default=0, help="Filter: maximum likes (0=no cap)")
    ap.add_argument("--comment-min-level", type=int, default=0, help="Filter: minimum user level")
    ap.add_argument("--comment-vip-only", action="store_true", help="Filter: 大会员 only")
    ap.add_argument("--comment-official-only", action="store_true", help="Filter: verified accounts only")
    ap.add_argument("--comment-top-only", action="store_true", help="Filter: exclude sub-replies (楼中楼)")
    ap.add_argument(
        "--summarize",
        action="store_true",
        help="Append a short content summary from title/desc/subtitles (uses Ollama if reachable)",
    )
    ap.add_argument(
        "--no-ollama",
        action="store_true",
        help="With --summarize: skip Ollama, use rule-based fallback only",
    )
    ap.add_argument(
        "--ollama-host",
        default="http://127.0.0.1:11434",
        help="Ollama API base URL for --summarize",
    )
    ap.add_argument(
        "--ollama-model",
        default="llama3.2:1b",
        help="Ollama model name for --summarize",
    )
    ap.add_argument(
        "--ollama-timeout",
        type=float,
        default=180.0,
        help="Seconds to wait for Ollama generate",
    )
    ap.add_argument(
        "--summary-max-chars",
        type=int,
        default=14000,
        help="Max characters of source text fed into summarizer",
    )
    ap.add_argument(
        "--at",
        metavar="TIME",
        default=None,
        help="Query one timestamp only (e.g. 1:45), uses subtitle from/to when available",
    )
    ap.add_argument(
        "--window",
        type=float,
        default=6.0,
        help="Seconds before/after --at for subtitle/speech context",
    )
    args = ap.parse_args()

    try:
        cookie_hdr = resolve_cookie_header(args.cookie, args.cookie_file)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 2

    try:
        bvid = extract_bvid(args.url_or_bvid)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2

    try:
        if args.at:
            report = collect_bilibili_at_timestamp(
                args.url_or_bvid,
                args.at,
                cookie_hdr=cookie_hdr,
                window=args.window,
                sleep=args.sleep,
                ollama_host=args.ollama_host,
                ollama_model=args.ollama_model,
                ollama_timeout=args.ollama_timeout,
                no_ollama=args.no_ollama,
            )
        else:
            cfilters = CommentFilters(
                keyword=args.comment_keyword,
                user_keyword=args.comment_user,
                mid=args.comment_mid,
                min_likes=max(0, args.comment_min_likes),
                max_likes=max(0, args.comment_max_likes),
                min_level=max(0, args.comment_min_level),
                vip_only=args.comment_vip_only,
                official_only=args.comment_official_only,
                top_only=args.comment_top_only,
            )
            report = collect_bilibili_report(
                args.url_or_bvid,
                cookie_hdr=cookie_hdr,
                sleep=args.sleep,
                first_p_only=args.first_p_only,
                max_parts=args.max_parts,
                comments=args.comments,
                comment_pages=args.comment_pages,
                comment_ps=args.comment_ps,
                comment_sort=args.comment_sort,
                comment_filters=cfilters,
                summarize=args.summarize,
                no_ollama=args.no_ollama,
                ollama_host=args.ollama_host,
                ollama_model=args.ollama_model,
                ollama_timeout=args.ollama_timeout,
                summary_max_chars=args.summary_max_chars,
            )
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
