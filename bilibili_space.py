#!/usr/bin/env python3
"""
Bilibili user space (homepage) metadata via public HTTP APIs.

Fetches profile (nickname, sign, fans, stats), optional video list (WBI, may need Cookie).
Does not download videos. Respects rate limits — use cookie.txt when APIs return -101 / 412.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import reduce
from pathlib import Path
from typing import Any

from bilibili_video_copy import (
    UA,
    normalize_avatar_url,
    resolve_cookie_header,
)

MID_RE = re.compile(r"(?:space\.bilibili\.com/|/member/)(\d+)", re.I)
SPACE_ONLY_RE = re.compile(r"^\s*(?:https?://)?(?:www\.)?space\.bilibili\.com/(\d+)", re.I)
BILI_HOME_RE = re.compile(
    r"^\s*(?:https?://)?(?:www\.)?bilibili\.com/?(?:[?#].*)?\s*$",
    re.I,
)
BILI_HANDLE_RE = re.compile(r"(?:https?://)?(?:www\.)?bilibili\.com/@([^/?#]+)", re.I)
BILI_OPUS_USER_RE = re.compile(r"(?:https?://)?(?:www\.)?bilibili\.com/opus/(\d+)", re.I)

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 22, 12,
    61, 28, 57, 55, 54, 14, 24, 59, 40, 20, 42, 36, 33, 38, 39, 30, 41, 13, 37,
    48, 7, 16, 49, 19, 29, 5, 52, 26, 51, 6, 44, 9, 17, 56, 25, 21, 4, 1, 34, 11,
    0, 62, 63,
]

_wbi_cache: tuple[float, str, str] | None = None
_WBI_TTL_S = 3600.0


def is_bilibili_homepage(text: str) -> bool:
    """True for https://www.bilibili.com/ (site root only)."""
    return bool(BILI_HOME_RE.match(text.strip()))


def extract_handle(text: str) -> str | None:
    m = BILI_HANDLE_RE.search(text.strip())
    if not m:
        return None
    return urllib.parse.unquote(m.group(1)).strip()


def is_space_url(text: str) -> bool:
    t = text.strip().lower()
    if is_bilibili_homepage(text):
        return False
    if "space.bilibili.com" in t:
        return True
    if bool(SPACE_ONLY_RE.match(text.strip())):
        return True
    if extract_handle(text):
        return True
    return False


def is_video_url(text: str) -> bool:
    from bilibili_video_copy import BV_RE

    t = text.strip().lower()
    return bool(BV_RE.search(text)) or ("bilibili.com/video" in t) or t.startswith("bv")


def bilibili_target_hint() -> str:
    return (
        "请使用具体链接，例如：\n"
        "  视频: https://www.bilibili.com/video/BVxxxxxxxx\n"
        "  主页: https://space.bilibili.com/123456\n"
        "  或: https://www.bilibili.com/@昵称"
    )


def classify_bilibili_target(text: str, cookie: str | None = None) -> str:
    """Return content kind via universal link resolver (live, article, bangumi, …)."""
    from bilibili_link import classify_bilibili_target as _classify_link

    return _classify_link(text, cookie)


def resolve_handle_to_mid(handle: str, cookie: str | None) -> str:
    """Resolve @nickname to numeric mid (needs login cookie in practice)."""
    name = handle.lstrip("@").strip()
    if not name:
        raise ValueError("昵称为空")
    q = urllib.parse.urlencode({"names": name})
    data = http_json(
        f"https://api.bilibili.com/x/polymer/web-dynamic/v1/name-to-uid?{q}",
        cookie,
        referer="https://www.bilibili.com",
    )
    code = data.get("code")
    if code != 0:
        raise RuntimeError(
            f"无法根据 @昵称 查询 UID (code={code})。"
            f"请改用 https://space.bilibili.com/数字UID ，或在 cookie.txt 填入登录 Cookie。"
        )
    for item in (data.get("data") or {}).get("uid_list") or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("uid", "")).strip()
        if uid:
            return uid
    raise RuntimeError(f"未找到用户 @{name}，请检查昵称或改用 space.bilibili.com/UID 链接。")


def extract_mid(text: str, cookie: str | None = None) -> str:
    text = text.strip()
    handle = extract_handle(text)
    if handle:
        return resolve_handle_to_mid(handle, cookie)
    m = MID_RE.search(text)
    if m:
        return m.group(1)
    m2 = SPACE_ONLY_RE.match(text)
    if m2:
        return m2.group(1)
    if text.isdigit():
        return text
    if is_bilibili_homepage(text):
        raise ValueError(
            "这是 B 站首页，请填写 UP 主主页或视频链接。\n" + bilibili_target_hint()
        )
    raise ValueError(
        "未找到用户 UID。请使用 https://space.bilibili.com/123456 、纯数字 UID，"
        "或 https://www.bilibili.com/@昵称（@ 昵称需 Cookie）。\n" + bilibili_target_hint()
    )


def _space_referer(mid: str) -> str:
    return f"https://space.bilibili.com/{mid}/"


def http_json(url: str, cookie: str | None = None, *, referer: str | None = None) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": referer or "https://www.bilibili.com",
            "Accept": "application/json,text/plain,*/*",
            **({"Cookie": cookie.strip()} if cookie else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def http_json_space(url: str, cookie: str | None, mid: str) -> dict:
    return http_json(url, cookie, referer=_space_referer(mid))


def _wbi_keys_from_nav_payload(data: dict) -> tuple[str, str]:
    wbi = (data.get("data") or {}).get("wbi_img") or {}
    img = str(wbi.get("img_url", "")).rsplit("/", 1)[-1].split(".")[0]
    sub = str(wbi.get("sub_url", "")).rsplit("/", 1)[-1].split(".")[0]
    if not img or not sub:
        raise RuntimeError("empty wbi_img keys")
    return img, sub


def _get_wbi_keys(cookie: str | None) -> tuple[str, str]:
    global _wbi_cache
    now = time.time()
    if _wbi_cache and now - _wbi_cache[0] < _WBI_TTL_S:
        return _wbi_cache[1], _wbi_cache[2]
    last_err: str | None = None
    for ck in (cookie, None):
        if ck is None and cookie is not None:
            continue
        try:
            data = http_json("https://api.bilibili.com/x/web-interface/nav", ck)
            if data.get("code") == 0:
                img, sub = _wbi_keys_from_nav_payload(data)
                _wbi_cache = (now, img, sub)
                return img, sub
            last_err = f"code={data.get('code')} message={data.get('message')}"
        except (urllib.error.HTTPError, urllib.error.URLError, RuntimeError, json.JSONDecodeError) as e:
            last_err = f"{type(e).__name__}: {e}"
    raise RuntimeError(f"nav/WBI keys unavailable ({last_err})")


def _mixin_key(orig: str) -> str:
    return reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, "")[:32]


def wbi_sign_params(params: dict[str, Any], cookie: str | None) -> dict[str, str]:
    img, sub = _get_wbi_keys(cookie)
    mixin = _mixin_key(img + sub)
    signed = {str(k): str(v) for k, v in params.items()}
    signed["wts"] = str(round(time.time()))
    filtered = {
        k: "".join(c for c in str(v) if c not in "!'()*")
        for k, v in sorted(signed.items())
    }
    query = urllib.parse.urlencode(filtered)
    signed["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
    return signed


def fetch_space_card(mid: str, cookie: str | None) -> dict:
    q = urllib.parse.urlencode({"mid": mid})
    last_err: str | None = None
    for ck in (cookie, None):
        if ck is None and cookie is not None:
            continue
        data = http_json_space(f"https://api.bilibili.com/x/web-interface/card?{q}", ck, mid)
        code = data.get("code")
        if code == 0:
            return data.get("data") or {}
        last_err = f"code={code} message={data.get('message')}"
        if code not in (-352, -799, -101):
            break
    raise RuntimeError(f"card API error: {last_err}")


def fetch_space_acc_info_wbi(mid: str, cookie: str | None) -> dict:
    params = wbi_sign_params({"mid": mid}, cookie)
    q = urllib.parse.urlencode(params)
    data = http_json_space(f"https://api.bilibili.com/x/space/wbi/acc/info?{q}", cookie, mid)
    if data.get("code") != 0:
        raise RuntimeError(f"acc/info API error: code={data.get('code')} message={data.get('message')}")
    return data.get("data") or {}


def parse_acc_info_profile(data: dict, mid: str) -> dict:
    level_info = data.get("level") if isinstance(data.get("level"), dict) else {}
    vip = data.get("vip") if isinstance(data.get("vip"), dict) else {}
    official = data.get("official") if isinstance(data.get("official"), dict) else {}
    otype = int(official.get("type", -1))
    return {
        "mid": str(data.get("mid", mid)).strip() or mid,
        "name": str(data.get("name", "")).strip() or f"UID {mid}",
        "sex": str(data.get("sex", "")).strip(),
        "sign": str(data.get("sign", "")).strip(),
        "avatar": normalize_avatar_url(str(data.get("face", ""))),
        "level": int(level_info.get("level", 0) or 0),
        "vip": int(vip.get("status", 0) or 0) == 1,
        "official_type": otype,
        "official_desc": str(official.get("desc", "")).strip(),
        "space_url": f"https://space.bilibili.com/{mid}",
        "fans": int(data.get("follower", 0) or 0),
        "following": 0,
        "likes": 0,
        "archive_count": 0,
        "article_count": 0,
    }


def minimal_space_profile(mid: str, relation: dict) -> dict:
    return {
        "mid": mid,
        "name": f"UID {mid}",
        "sex": "",
        "sign": "",
        "avatar": "",
        "level": 0,
        "vip": False,
        "official_type": -1,
        "official_desc": "",
        "space_url": f"https://space.bilibili.com/{mid}",
        "fans": int(relation.get("follower", 0) or 0),
        "following": int(relation.get("following", 0) or 0),
        "likes": 0,
        "archive_count": 0,
        "article_count": 0,
    }


def resolve_space_profile(
    mid: str,
    cookie: str | None,
    relation: dict,
) -> tuple[dict, list[str]]:
    """Best-effort profile; returns (profile, warnings)."""
    warnings: list[str] = []
    try:
        return parse_card_profile(fetch_space_card(mid, cookie)), warnings
    except Exception as e:
        warnings.append(f"card: {e}")
    try:
        return parse_acc_info_profile(fetch_space_acc_info_wbi(mid, cookie), mid), warnings
    except Exception as e:
        warnings.append(f"acc/info: {e}")
    profile = minimal_space_profile(mid, relation)
    warnings.append("仅拉取到粉丝/关注等基础统计；昵称签名需稍后重试或配置有效 Cookie")
    return profile, warnings


def fetch_relation_stat(mid: str, cookie: str | None) -> dict:
    q = urllib.parse.urlencode({"vmid": mid})
    data = http_json_space(f"https://api.bilibili.com/x/relation/stat?{q}", cookie, mid)
    if data.get("code") != 0:
        return {}
    return data.get("data") or {}


def fetch_space_upstat(mid: str, cookie: str | None) -> dict:
    q = urllib.parse.urlencode({"mid": mid})
    data = http_json_space(f"https://api.bilibili.com/x/space/upstat?{q}", cookie, mid)
    if data.get("code") != 0:
        return {}
    return data.get("data") or {}


def fetch_space_navnum(mid: str, cookie: str | None) -> dict:
    q = urllib.parse.urlencode({"mid": mid})
    data = http_json_space(f"https://api.bilibili.com/x/space/navnum?{q}", cookie, mid)
    if data.get("code") != 0:
        return {}
    return data.get("data") or {}


def parse_card_profile(card_data: dict) -> dict:
    card = card_data.get("card") if isinstance(card_data.get("card"), dict) else {}
    official = card.get("Official") if isinstance(card.get("Official"), dict) else {}
    level_info = card.get("level_info") if isinstance(card.get("level_info"), dict) else {}
    vip = card.get("vip") if isinstance(card.get("vip"), dict) else {}
    mid = str(card.get("mid", "")).strip()
    otype = int(official.get("type", -1))
    official_desc = str(official.get("desc", "")).strip()
    return {
        "mid": mid,
        "name": str(card.get("name", "")).strip() or "?",
        "sex": str(card.get("sex", "")).strip(),
        "sign": str(card.get("sign", "")).strip(),
        "avatar": normalize_avatar_url(str(card.get("face", ""))),
        "level": int(level_info.get("current_level", 0) or 0),
        "vip": int(vip.get("status", 0) or 0) == 1,
        "official_type": otype,
        "official_desc": official_desc,
        "space_url": f"https://space.bilibili.com/{mid}" if mid else "",
        "fans": int(card_data.get("follower", card.get("fans", 0)) or 0),
        "following": int(card_data.get("following", card.get("attention", 0)) or 0),
        "likes": int(card_data.get("like_num", 0) or 0),
        "archive_count": int(card_data.get("archive_count", 0) or 0),
        "article_count": int(card_data.get("article_count", 0) or 0),
    }


def video_item_from_arc(v: dict) -> dict:
    created = int(v.get("created", 0) or 0)
    t = ""
    if created:
        try:
            t = datetime.fromtimestamp(created, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            t = ""
    bvid = str(v.get("bvid", "")).strip()
    return {
        "bvid": bvid,
        "aid": int(v.get("aid", 0) or 0),
        "title": str(v.get("title", "")).strip(),
        "description": str(v.get("description", "")).strip(),
        "play": int(v.get("play", 0) or 0),
        "comment": int(v.get("comment", 0) or 0),
        "length": str(v.get("length", "")).strip(),
        "created": created,
        "created_label": t,
        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
        "cover": normalize_avatar_url(str(v.get("pic", "") or v.get("cover", ""))),
    }


def fetch_space_videos(
    mid: str,
    cookie: str | None,
    *,
    pn: int = 1,
    ps: int = 30,
    order: str = "pubdate",
    max_pages: int = 3,
    sleep_s: float = 0.35,
) -> tuple[list[dict], str | None]:
    """WBI arc search; returns (videos, error_message)."""
    out: list[dict] = []
    err: str | None = None
    ps = max(1, min(30, ps))
    try:
        for page in range(1, max_pages + 1):
            time.sleep(max(0.0, sleep_s))
            params = wbi_sign_params(
                {"mid": mid, "pn": page, "ps": ps, "order": order},
                cookie,
            )
            q = urllib.parse.urlencode(params)
            url = f"https://api.bilibili.com/x/space/wbi/arc/search?{q}"
            data = http_json_space(url, cookie, mid)
            code = data.get("code")
            if code != 0:
                err = f"code={code} message={data.get('message')}"
                break
            block = data.get("data") or {}
            vlist = (block.get("list") or {}).get("vlist")
            if not isinstance(vlist, list) or not vlist:
                break
            for v in vlist:
                if isinstance(v, dict):
                    out.append(video_item_from_arc(v))
            page_info = block.get("page") if isinstance(block.get("page"), dict) else {}
            total = int(page_info.get("count", 0) or 0)
            if len(vlist) < ps or (total and page * ps >= total):
                break
    except (urllib.error.HTTPError, urllib.error.URLError, RuntimeError, json.JSONDecodeError) as e:
        err = f"{type(e).__name__}: {e}"
    return out, err


def build_space_report_text(
    profile: dict,
    navnum: dict,
    upstat: dict,
    videos: list[dict],
    *,
    video_err: str | None,
    max_videos_shown: int,
    profile_warnings: list[str] | None = None,
) -> str:
    lines = [
        f"=== B 站用户主页 mid={profile.get('mid', '')} ===",
        f"昵称: {profile.get('name', '?')}",
        f"UID: {profile.get('mid', '')}",
        f"主页: {profile.get('space_url', '')}",
    ]
    if profile_warnings:
        lines.append("(部分资料接口受限: " + "; ".join(profile_warnings) + ")")
    if profile.get("sex"):
        lines.append(f"性别: {profile['sex']}")
    lines.append(f"等级: Lv{profile.get('level', 0)}")
    if profile.get("vip"):
        lines.append("大会员: 是")
    if int(profile.get("official_type", -1)) >= 0 and profile.get("official_desc"):
        lines.append(f"认证: {profile['official_desc']}")
    if profile.get("sign"):
        lines.extend(["", "【个性签名】", profile["sign"]])
    lines.extend(
        [
            "",
            "【数据概览】",
            f"粉丝: {profile.get('fans', 0)}",
            f"关注: {profile.get('following', 0)}",
            f"获赞: {profile.get('likes', 0)}",
            f"投稿视频数(卡片): {profile.get('archive_count', 0)}",
        ]
    )
    if navnum:
        lines.append(
            f"专栏: {navnum.get('article', 0)} · 音频: {navnum.get('audio', 0)} · "
            f"合集: {navnum.get('season_num', 0)}"
        )
    if upstat:
        likes = upstat.get("likes") if isinstance(upstat.get("likes"), dict) else {}
        archive = upstat.get("archive") if isinstance(upstat.get("archive"), dict) else {}
        if likes:
            lines.append(f"点赞统计: {likes}")
        if archive:
            lines.append(f"播放统计: {archive}")

    lines.extend(["", "=== 近期投稿（视频） ===", ""])
    if video_err and not videos:
        lines.append(f"(获取投稿列表失败: {video_err})")
        lines.append("提示: 在 cookie.txt 填入完整登录 Cookie（含 SESSDATA、buvid3）后重试。")
    elif not videos:
        lines.append("(无投稿或列表为空)")
    else:
        for i, v in enumerate(videos[:max_videos_shown], 1):
            lines.append(
                f"[{i}] {v.get('title', '')} | 播放{v.get('play', 0)} "
                f"评论{v.get('comment', 0)} | {v.get('created_label', '')} | {v.get('length', '')}"
            )
            if v.get("url"):
                lines.append(f"    {v['url']}")
            desc = str(v.get("description", "")).strip()
            if desc:
                lines.append(f"    简介: {desc[:200]}{'…' if len(desc) > 200 else ''}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


@dataclass
class SpaceCollectOptions:
    video_pages: int = 3
    video_ps: int = 30
    video_order: str = "pubdate"
    fetch_videos: bool = True
    sleep_s: float = 0.35


def collect_space_report(
    url_or_mid: str,
    *,
    cookie_hdr: str | None,
    options: SpaceCollectOptions | None = None,
) -> tuple[str, dict]:
    """Returns (text_report, structured_payload for web)."""
    opt = options or SpaceCollectOptions()
    mid = extract_mid(url_or_mid, cookie_hdr)
    time.sleep(max(0.0, opt.sleep_s))

    relation = fetch_relation_stat(mid, cookie_hdr)
    profile, profile_warnings = resolve_space_profile(mid, cookie_hdr, relation)
    if relation:
        profile["fans"] = int(relation.get("follower", profile.get("fans", 0)) or 0)
        profile["following"] = int(relation.get("following", profile.get("following", 0)) or 0)

    navnum = fetch_space_navnum(mid, cookie_hdr)
    upstat = fetch_space_upstat(mid, cookie_hdr)

    videos: list[dict] = []
    video_err: str | None = None
    if opt.fetch_videos:
        videos, video_err = fetch_space_videos(
            mid,
            cookie_hdr,
            ps=opt.video_ps,
            order=opt.video_order,
            max_pages=max(1, opt.video_pages),
            sleep_s=opt.sleep_s,
        )

    report = build_space_report_text(
        profile,
        navnum,
        upstat,
        videos,
        video_err=video_err,
        max_videos_shown=opt.video_pages * opt.video_ps,
        profile_warnings=profile_warnings,
    )
    payload = {
        "mid": mid,
        "profile": profile,
        "navnum": navnum,
        "upstat": upstat,
        "videos": videos,
        "video_error": video_err,
        "profile_warnings": profile_warnings,
        "space_url": profile.get("space_url", ""),
    }
    return report, payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch Bilibili user space (homepage) metadata.")
    ap.add_argument("url_or_mid", help="https://space.bilibili.com/UID or numeric mid")
    ap.add_argument("-o", "--out", type=Path, default=None)
    ap.add_argument("--cookie", default=None)
    ap.add_argument("--cookie-file", type=Path, default=None)
    ap.add_argument("--video-pages", type=int, default=3)
    ap.add_argument("--no-videos", action="store_true", help="Profile only, skip uploads list")
    ap.add_argument("--sleep", type=float, default=0.35)
    args = ap.parse_args()
    try:
        cookie_hdr = resolve_cookie_header(args.cookie, args.cookie_file)
        report, _ = collect_space_report(
            args.url_or_mid,
            cookie_hdr=cookie_hdr,
            options=SpaceCollectOptions(
                video_pages=max(1, args.video_pages),
                fetch_videos=not args.no_videos,
                sleep_s=args.sleep,
            ),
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
