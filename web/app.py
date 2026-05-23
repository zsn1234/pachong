#!/usr/bin/env python3
"""
Local web UI for pachong (Bilibili text + local video analysis).

  cd pachong
  pip install -r requirements-web.txt
  python web/app.py

Opens http://127.0.0.1:8765 — localhost only.
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bilibili_link import (
    is_bilibili_homepage,
    is_blackboard_url,
    is_popular_feed_url,
    resolve_bilibili_url,
)
from bilibili_space import SpaceCollectOptions, collect_space_report, classify_bilibili_target
from bilibili_url import collect_bilibili_from_url
from bilibili_video_copy import (
    BV_RE,
    UA,
    CommentFilters,
    collect_bilibili_at_timestamp,
    collect_bilibili_report,
    extract_bvid,
    fetch_comments_payload,
    fetch_view,
    normalize_avatar_url,
    player_info_from_url,
    resolve_cookie_header,
)
from local_video_understand import collect_at_timestamp, collect_local_video_report

try:
    from flask import Flask, Response, jsonify, render_template, request
except ImportError as e:
    raise SystemExit(
        "Flask is required for the web UI.\n"
        "  pip install -r requirements-web.txt\n"
        f"({e})"
    ) from e

app = Flask(
    __name__,
    template_folder=str(Path(__file__).parent / "templates"),
    static_folder=str(Path(__file__).parent / "static"),
)

_ALLOWED_IMAGE_HOST_SUFFIXES = (
    "hdslb.com",
    "bilibili.com",
    "biliimg.com",
)


def _avatar_proxy_allowed(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return bool(host) and any(host == s or host.endswith("." + s) for s in _ALLOWED_IMAGE_HOST_SUFFIXES)


def _proxy_remote_image(url: str, referer: str) -> Response:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return Response("invalid url", status=400, mimetype="text/plain")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": referer,
            "Accept": "image/*,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            data = resp.read(1_500_000)
            ctype = resp.headers.get_content_type() or "image/jpeg"
    except urllib.error.HTTPError as e:
        return Response(f"upstream {e.code}", status=502, mimetype="text/plain")
    except urllib.error.URLError as e:
        return Response(f"fetch failed: {e.reason}", status=502, mimetype="text/plain")
    return Response(data, mimetype=ctype)


@app.get("/api/proxy-image-web")
def api_proxy_image_web():
    """Proxy arbitrary remote images for the web-extract tab (localhost only)."""
    raw = str(request.args.get("url", "")).strip()
    if not raw:
        return Response("missing url", status=400, mimetype="text/plain")
    ref = str(request.args.get("referer", "")).strip() or raw
    return _proxy_remote_image(raw, ref)


@app.get("/api/proxy-image")
def api_proxy_image():
    """Proxy Bilibili CDN images (avatars) with required Referer — local UI only."""
    raw = str(request.args.get("url", "")).strip()
    if not raw:
        return Response("missing url", status=400, mimetype="text/plain")
    url = normalize_avatar_url(raw)
    if not _avatar_proxy_allowed(url):
        return Response("host not allowed", status=403, mimetype="text/plain")
    return _proxy_remote_image(url, "https://www.bilibili.com/")


ALLOWED_VIDEO_SUFFIXES = {
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".flv",
    ".m4v",
    ".wmv",
}


def _cookie_hdr_from_request(cookie_raw: str | None) -> str | None:
    if cookie_raw and str(cookie_raw).strip():
        return resolve_cookie_header(str(cookie_raw).strip(), None)
    cf = _ROOT / "cookie.txt"
    return resolve_cookie_header(None, cf if cf.is_file() else None)


def _video_url_from_bvid(bvid: str) -> str:
    return f"https://www.bilibili.com/video/{bvid}"


def _is_hub_list_url(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    return is_bilibili_homepage(s) or is_popular_feed_url(s) or is_blackboard_url(s)


def _hub_list_hint() -> str:
    return (
        "这是 B 站主页/排行榜/活动页链接，不能直接当单个视频解析。"
        "请先点「开始分析」拉取列表，再点条目旁的「解析内容」；或粘贴视频链接如 "
        "https://www.bilibili.com/video/BVxxxx"
    )


def _resolve_analyze_video_target(data: dict, cookie_hdr: str | None) -> tuple[str, str]:
    """
    Resolve analyze target to (canonical_video_url, bvid).
    Prefer explicit bvid from list-card clicks; fall back to URL resolve.
    """
    raw_bvid = str(data.get("bvid", "") or "").strip()
    m = BV_RE.search(raw_bvid) if raw_bvid else None
    if m:
        bvid = m.group(0)
        return _video_url_from_bvid(bvid), bvid

    url = str(data.get("url", "")).strip()
    if not url:
        raise ValueError("请填写 B 站链接（视频或主页）")

    if _is_hub_list_url(url):
        raise ValueError(_hub_list_hint())

    m2 = BV_RE.search(url)
    if m2 and "/video/" in url.lower():
        bvid = m2.group(0)
        return _video_url_from_bvid(bvid), bvid

    resolved = resolve_bilibili_url(url, cookie_hdr)
    if _is_hub_list_url(resolved):
        raise ValueError(_hub_list_hint())
    bvid = extract_bvid(resolved)
    return resolved, bvid


def _hub_list_payload(
    url: str,
    cookie_hdr: str | None,
    data: dict,
    *,
    page: int | None = None,
) -> dict:
    """JSON payload for homepage / popular-feed / playlist / activity list pages."""
    space_pages = max(1, int(data.get("space_video_pages") or 2))
    result = collect_bilibili_from_url(
        url,
        cookie_hdr,
        space_video_pages=space_pages,
    )
    payload = result.to_dict()
    payload["ok"] = True
    payload["comments_data"] = None
    payload["frame_jpeg_b64"] = None
    payload["player"] = None
    if result.kind == "video":
        try:
            payload["player"] = player_info_from_url(result.resolved_url, cookie_hdr, page=page)
        except Exception:
            payload["player"] = None
    if result.homepage_items:
        payload["homepage_items"] = result.homepage_items
    return payload


def _parse_at_field(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    return s if s else None


def _request_data() -> dict:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def _form_truthy(val: object, *, default: bool = True) -> bool:
    if val is None or val == "":
        return default
    return str(val).lower() not in ("0", "false", "off", "no")


def _export_opts_from_form(data: dict | None = None) -> dict[str, object]:
    d = data if data is not None else _request_data()
    save = _form_truthy(d.get("save_files"), default=False)
    raw_dir = str(d.get("export_dir") or "").strip()
    return {
        "save_files": save,
        "export_dir": raw_dir or None,
        "export_images": _form_truthy(d.get("export_images"), default=False),
    }


def _maybe_export_batch(
    batch: object,
    *,
    merged_report: str,
    report_format: str,
    cookie_hdr: str | None,
    export_opts: dict[str, object],
    label: str = "",
    query: str = "",
    search_result: object | None = None,
) -> str | None:
    if not export_opts.get("save_files") or batch is None:
        return None
    from export_files import export_batch_to_dir, resolve_export_directory

    explicit = export_opts.get("export_dir")
    root = resolve_export_directory(
        label or query or "export",
        explicit=str(explicit) if explicit else None,
    )
    export_batch_to_dir(
        batch,
        root,
        merged_report=merged_report,
        report_format=report_format,
        download_images=bool(export_opts.get("export_images")),
        cookie=cookie_hdr,
        search_result=search_result,
        query=query,
        label=label,
    )
    return str(root.resolve())


def _fetch_opts_from_form(data: dict | None = None) -> dict[str, object]:
    d = data if data is not None else _request_data()
    mode = str(d.get("fetch_engine") or "auto").strip().lower()
    if mode not in ("auto", "scrapling", "urllib", "dynamic", "stealth"):
        mode = "auto"
    report_format = str(d.get("report_format") or "txt").strip().lower()
    if report_format not in ("txt", "md"):
        report_format = "txt"
    return {
        "fetch_mode": mode,
        "dynamic_fallback": _form_truthy(d.get("dynamic_fallback"), default=True),
        "report_format": report_format,
    }


def _comment_filters_from_request(data: dict | None = None) -> CommentFilters:
    d = data if data is not None else _request_data()
    return CommentFilters.from_mapping(
        {
            "keyword": d.get("comment_keyword"),
            "user_keyword": d.get("comment_user"),
            "mid": d.get("comment_mid"),
            "min_likes": d.get("comment_min_likes"),
            "max_likes": d.get("comment_max_likes"),
            "min_level": d.get("comment_min_level"),
            "vip_only": d.get("comment_vip_only") in ("1", "true", "on", True),
            "official_only": d.get("comment_official_only") in ("1", "true", "on", True),
            "top_only": d.get("comment_top_only") in ("1", "true", "on", True),
        }
    )


def _bili_comment_options(data: dict) -> tuple[int, int, int]:
    sort = int(data.get("comment_sort") or 2)
    if sort not in (0, 2):
        sort = 2
    pages = max(1, int(data.get("comment_pages") or 5))
    ps = max(1, min(20, int(data.get("comment_ps") or 20)))
    return sort, pages, ps


@app.get("/")
def index():
    return render_template("index.html")


def _rebuild_batch_from_snapshot(snapshot: dict) -> object:
    from batch_links import BatchLinkEntry, BatchLinkResult

    batch = BatchLinkResult(
        source=str(snapshot.get("source") or ""),
        urls=list(snapshot.get("urls") or []),
        crawl_plan=snapshot.get("crawl_plan"),
        corpus_report=str(snapshot.get("corpus_report") or ""),
        corpus_meta=dict(snapshot.get("corpus_meta") or {}),
        dedupe_log=list(snapshot.get("dedupe_log") or []),
        review_queue=list(snapshot.get("review_queue") or []),
    )
    for ed in snapshot.get("entries") or []:
        if not isinstance(ed, dict):
            continue
        batch.entries.append(
            BatchLinkEntry(
                index=int(ed.get("index") or 0),
                input_url=str(ed.get("input_url") or ""),
                ok=bool(ed.get("ok")),
                kind=str(ed.get("kind") or "skip"),
                title=str(ed.get("title") or ""),
                report=str(ed.get("report") or ""),
                error=str(ed.get("error") or ""),
                final_url=str(ed.get("final_url") or ""),
                extra=dict(ed.get("extra") or {}),
            )
        )
    return batch


@app.post("/api/review/apply")
def api_review_apply():
    """Apply approve/reject decisions to a batch snapshot; return updated report."""
    try:
        from ai_review import apply_review_decisions, build_review_queue
        from batch_links import batch_to_dict, format_batch_report

        data = request.get_json(silent=True) or {}
        snapshot = data.get("batch_snapshot")
        if not snapshot or not isinstance(snapshot, dict):
            return jsonify({"ok": False, "error": "缺少 batch_snapshot"}), 400

        raw_decisions = data.get("decisions") or {}
        decisions: dict[int, str] = {}
        for k, v in raw_decisions.items():
            try:
                decisions[int(k)] = str(v).strip().lower()
            except (TypeError, ValueError):
                continue

        batch = _rebuild_batch_from_snapshot(snapshot)
        counts = apply_review_decisions(batch.entries, decisions)
        batch.review_queue = build_review_queue(batch.entries)

        label = str(snapshot.get("source") or "审核后报告")
        report = format_batch_report(batch, source_label=label)
        if batch.corpus_report:
            report = report.rstrip() + "\n\n" + batch.corpus_report

        return jsonify(
            {
                "ok": True,
                "report": report,
                "review_queue": batch.review_queue,
                "batch_snapshot": batch_to_dict(batch),
                "ok_count": batch.ok_count,
                "fail_count": batch.fail_count,
                "pending_review": counts.get("pending", 0),
                "approved": counts.get("approved", 0),
                "rejected": counts.get("rejected", 0),
            }
        )
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


@app.get("/api/scrapling/status")
def api_scrapling_status():
    try:
        from scrapling_fetch import (
            scrapling_available,
            scrapling_fetchers_available,
        )

        return jsonify(
            {
                "ok": True,
                "scrapling": scrapling_available(),
                "fetchers": scrapling_fetchers_available(),
                "hint": (
                    "pip install -r requirements-scrapling.txt && scrapling install"
                    if not scrapling_fetchers_available()
                    else "Scrapling 已就绪；dynamic/stealth 需已执行 scrapling install"
                ),
            }
        )
    except ImportError as e:
        return jsonify(
            {
                "ok": True,
                "scrapling": False,
                "fetchers": False,
                "hint": f"未安装: {e}",
            }
        )


def _bili_request_fields() -> tuple[str, str | None, int | None]:
    if request.is_json:
        data = request.get_json(silent=True) or {}
        url = str(data.get("url", "")).strip()
        cookie_raw = data.get("cookie")
        page_raw = data.get("page")
    else:
        url = str(request.form.get("url", "")).strip()
        cookie_raw = request.form.get("cookie")
        page_raw = request.form.get("page")
    page = int(page_raw) if page_raw not in (None, "") else None
    return url, cookie_raw, page


@app.post("/api/player/bilibili")
def api_bilibili_player():
    """Load official embed player only (no full text analysis)."""
    try:
        data = _request_data()
        cookie_hdr = _cookie_hdr_from_request(data.get("cookie"))
        page_raw = data.get("page")
        page = int(page_raw) if page_raw not in (None, "") else None
        url, _bvid = _resolve_analyze_video_target(data, cookie_hdr)
        player = player_info_from_url(url, cookie_hdr, page=page)
        return jsonify({"ok": True, "player": player})
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.post("/api/comments/bilibili")
def api_bilibili_comments():
    """Fetch structured comments with user info and optional server-side filters."""
    try:
        data = _request_data()
        url = str(data.get("url", "")).strip()
        if not url:
            return jsonify({"ok": False, "error": "请填写 B 站链接"}), 400
        cookie_hdr = _cookie_hdr_from_request(data.get("cookie"))
        sort, pages, ps = _bili_comment_options(data)
        filters = _comment_filters_from_request(data)
        view = fetch_view(extract_bvid(url), cookie_hdr)
        aid = int(view["aid"])
        payload = fetch_comments_payload(
            aid,
            cookie_hdr,
            sort=sort,
            max_pages=pages,
            page_size=ps,
            sleep_s=0.35,
            filters=filters,
        )
        return jsonify({"ok": True, "comments_data": payload})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.post("/api/basic/bilibili")
def api_bilibili_basic():
    """URL only → detect type → return available basic metadata (fast)."""
    try:
        data = _request_data()
        url = str(data.get("url", "")).strip()
        if not url:
            return jsonify({"ok": False, "error": "请填写 B 站链接"}), 400
        cookie_hdr = _cookie_hdr_from_request(data.get("cookie"))
        space_pages = max(1, int(data.get("space_video_pages") or 2))
        result = collect_bilibili_from_url(
            url,
            cookie_hdr,
            space_video_pages=space_pages,
        )
        out = result.to_dict()
        out["ok"] = True
        if result.kind == "video":
            try:
                from bilibili_video_copy import player_info_from_url

                out["player"] = player_info_from_url(result.resolved_url, cookie_hdr)
            except Exception:
                out["player"] = None
        else:
            out["player"] = None
        return jsonify(out)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.post("/api/analyze/bilibili")
def api_bilibili():
    try:
        data = _request_data()
        url = str(data.get("url", "")).strip()
        basic_only = data.get("basic_only") in ("1", "true", "on", True)
        if request.is_json and "basic_only" not in data:
            basic_only = False
        if not request.is_json and "basic_only" not in request.form:
            basic_only = False
        comments = data.get("comments") in ("1", "true", "on", True) if request.is_json else data.get("comments") == "1"
        if request.is_json and "comments" not in data:
            comments = True
        if not request.is_json and "comments" not in request.form:
            comments = True
        summarize = data.get("summarize") in ("1", "true", "on", True) if request.is_json else data.get("summarize") == "1"
        if request.is_json and "summarize" not in data:
            summarize = True
        if not request.is_json and "summarize" not in request.form:
            summarize = True
        max_parts = int(data.get("max_parts") or 0)
        at = _parse_at_field(data.get("at"))
        window = float(data.get("window") or 6)
        cookie_raw = data.get("cookie")
        page_raw = data.get("page")
        comment_filters = _comment_filters_from_request(data)
        sort, comment_pages, comment_ps = _bili_comment_options(data)

        if not url and not str(data.get("bvid", "") or "").strip():
            return jsonify({"ok": False, "error": "请填写 B 站链接（视频或主页）"}), 400

        cookie_hdr = _cookie_hdr_from_request(cookie_raw)
        page = int(page_raw) if page_raw not in (None, "") else None

        raw_input_url = url
        try:
            resolved_for_kind = resolve_bilibili_url(url, cookie_hdr) if url else ""
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

        hub_url = resolved_for_kind or raw_input_url
        if basic_only or is_bilibili_homepage(hub_url) or is_popular_feed_url(hub_url):
            return jsonify(_hub_list_payload(hub_url, cookie_hdr, data, page=page))

        try:
            bili_kind = classify_bilibili_target(hub_url, cookie_hdr)
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

        if bili_kind == "homepage":
            return jsonify(_hub_list_payload(hub_url, cookie_hdr, data, page=page))

        if bili_kind in ("live", "article", "bangumi", "cheese", "playlist", "activity", "generic"):
            return jsonify(_hub_list_payload(hub_url, cookie_hdr, data, page=page))

        if bili_kind == "space":
            if at:
                return jsonify(
                    {
                        "ok": False,
                        "error": "用户主页不支持「查询某一时刻」，请使用视频链接。",
                    }
                ), 400
            space_pages = max(1, int(data.get("space_video_pages") or 3))
            report, space_data = collect_space_report(
                url,
                cookie_hdr=cookie_hdr,
                options=SpaceCollectOptions(
                    video_pages=space_pages,
                    fetch_videos=True,
                    sleep_s=0.35,
                ),
            )
            return jsonify(
                {
                    "ok": True,
                    "kind": "space",
                    "report": report,
                    "space_data": space_data,
                    "frame_jpeg_b64": None,
                    "player": None,
                    "comments_data": None,
                }
            )

        try:
            url, _bvid = _resolve_analyze_video_target(data, cookie_hdr)
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

        player: dict | None = None
        try:
            player = player_info_from_url(url, cookie_hdr, page=page)
        except Exception as pe:
            sys.stderr.write(f"Player embed resolve failed: {pe}\n")

        if at:
            report = collect_bilibili_at_timestamp(
                url,
                at,
                cookie_hdr=cookie_hdr,
                window=window,
            )
            return jsonify(
                {
                    "ok": True,
                    "report": report,
                    "frame_jpeg_b64": None,
                    "player": player,
                    "note": "B 站链接不下载视频，无法截屏；仅按字幕时间轴查询该时刻说了什么。",
                }
            )

        ai_analysis = None
        if comments or summarize:
            report, comments_data, ai_analysis = collect_bilibili_report(
                url,
                cookie_hdr=cookie_hdr,
                comments=comments,
                comment_pages=comment_pages,
                comment_ps=comment_ps,
                comment_sort=sort,
                comment_filters=comment_filters,
                summarize=summarize,
                max_parts=max_parts,
                return_comments_payload=True,
            )
        else:
            report = collect_bilibili_report(
                url,
                cookie_hdr=cookie_hdr,
                comments=False,
                summarize=False,
                max_parts=max_parts,
            )
            comments_data = None

        return jsonify(
            {
                "ok": True,
                "kind": "video",
                "report": report,
                "frame_jpeg_b64": None,
                "player": player,
                "comments_data": comments_data,
                "ai_analysis": ai_analysis,
                "space_data": None,
            }
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


@app.post("/api/analyze/web")
def api_analyze_web():
    """Extract metadata + list items from any HTTP(S) page."""
    try:
        data = _request_data()
        url = str(data.get("url", "")).strip()
        if not url:
            return jsonify({"ok": False, "error": "请填写网页 URL"}), 400
        limit = max(5, min(120, int(data.get("limit") or 50)))
        cookie_hdr = _cookie_hdr_from_request(data.get("cookie"))

        from web_page_extract import extract_web_page, is_bilibili_url

        if is_bilibili_url(url):
            return jsonify(
                {
                    "ok": False,
                    "error": "这是 B 站链接，请使用「B 站视频/主页」标签页分析。",
                }
            ), 400

        fetch_opts = _fetch_opts_from_form(data)
        export_opts = _export_opts_from_form(data)
        max_body = 50_000 if _form_truthy(data.get("rich_mode"), default=False) else 12_000
        result = extract_web_page(
            url,
            cookie_hdr,
            limit=limit,
            rich_mode=_form_truthy(data.get("rich_mode"), default=False),
            fetch_mode=str(fetch_opts["fetch_mode"]),
            dynamic_fallback=bool(fetch_opts["dynamic_fallback"]),
        )
        payload = result.to_dict(
            report_format=str(fetch_opts["report_format"]),
            max_body_chars=max_body,
        )
        payload["report_format"] = fetch_opts["report_format"]
        if export_opts.get("save_files"):
            from export_files import export_web_page_to_dir, resolve_export_directory

            root = resolve_export_directory(
                result.title or url,
                explicit=str(export_opts["export_dir"]) if export_opts.get("export_dir") else None,
            )
            export_web_page_to_dir(
                payload,
                root,
                report_text=payload.get("report") or "",
                report_format=str(fetch_opts["report_format"]),
                download_images=bool(export_opts.get("export_images")),
                cookie=cookie_hdr,
            )
            payload["export_dir"] = str(root.resolve())
        payload["media_items"] = _aggregate_media_items(
            images=payload.get("images"),
            videos=payload.get("videos"),
            page_url=result.final_url or url,
            page_title=result.title or url,
            open_graph=result.open_graph,
        )
        payload["ok"] = bool(
            result.final_url
            and (
                result.items
                or result.title
                or result.article_text
                or result.images
                or result.videos
            )
        )
        if not payload["ok"]:
            payload["error"] = "; ".join(result.errors) or "未能提取到有效内容"
            return jsonify(payload), 400
        return jsonify(payload)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


_SEED_PRESETS: dict[str, Path] = {
    "master": _ROOT / "seeds" / "hubs" / "master_hubs.txt",
    "csdn": _ROOT / "seeds" / "hubs" / "platforms" / "csdn.txt",
    "bilibili": _ROOT / "seeds" / "hubs" / "platforms" / "bilibili.txt",
    "juejin": _ROOT / "seeds" / "hubs" / "platforms" / "juejin.txt",
    "zhihu": _ROOT / "seeds" / "hubs" / "platforms" / "zhihu.txt",
    "ai_ml": _ROOT / "seeds" / "hubs" / "domains" / "ai_ml.txt",
    "exam_cs": _ROOT / "seeds" / "hubs" / "domains" / "exam_cs.txt",
    "career": _ROOT / "seeds" / "hubs" / "domains" / "career.txt",
}


def _aggregate_media_items(
    *,
    images: list[dict] | None = None,
    videos: list[dict] | None = None,
    page_url: str = "",
    page_title: str = "",
    open_graph: dict[str, str] | None = None,
) -> list[dict]:
    """Flatten images/videos for the UI media gallery."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(kind: str, url: str, title: str = "", alt: str = "") -> None:
        u = (url or "").strip()
        if not u.startswith("http") or u in seen:
            return
        seen.add(u)
        out.append(
            {
                "kind": kind,
                "url": u,
                "title": title or page_title or u,
                "alt": alt,
                "page_url": page_url,
                "page_title": page_title,
            }
        )

    for m in images or []:
        if isinstance(m, dict):
            add("image", str(m.get("url") or ""), str(m.get("title") or ""), str(m.get("alt") or ""))
    for m in videos or []:
        if isinstance(m, dict):
            add("video", str(m.get("url") or ""), str(m.get("title") or ""), str(m.get("alt") or ""))
    og_img = (open_graph or {}).get("og:image") or (open_graph or {}).get("image")
    if og_img:
        add("image", og_img, page_title, "og:image")
    return out


def _aggregate_media_from_batch(batch: object) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for entry in getattr(batch, "entries", []) or []:
        if not getattr(entry, "ok", False):
            continue
        extra = getattr(entry, "extra", None) or {}
        ref = str(getattr(entry, "final_url", "") or getattr(entry, "input_url", "") or "")
        title = str(getattr(entry, "title", "") or ref)
        chunk = _aggregate_media_items(
            images=extra.get("images"),
            videos=extra.get("videos"),
            page_url=ref,
            page_title=title,
        )
        for m in chunk:
            u = m["url"]
            if u not in seen:
                seen.add(u)
                items.append(m)
    return items


def _homepage_items_from_urls(
    urls: list[str],
    *,
    meta: list[dict] | None = None,
) -> list[dict]:
    items: list[dict] = []
    meta_by_url = {m.get("url"): m for m in (meta or []) if m.get("url")}
    for u in urls:
        m = meta_by_url.get(u) or {}
        items.append(
            {
                "title": m.get("title") or u,
                "url": u,
                "description": m.get("description") or m.get("platform") or "",
                "cover": m.get("cover") or "",
                "source": m.get("platform") or m.get("source") or "link",
                "bvid": "",
                "play": 0,
                "like": 0,
                "owner_name": (
                    f"相关度 {m['score']:.1f}"
                    if m.get("score") is not None
                    else (m.get("platform") or "")
                ),
                "created_label": "",
            }
        )
    return items


def _format_search_preview_report(query: str, result: object) -> str:
    from search_collect import SearchCollectResult

    assert isinstance(result, SearchCollectResult)
    lines = [
        "=== 关键词搜索 · 链接清单 ===",
        f"关键词: {query}",
        f"平台: {', '.join(result.platforms)}",
        f"候选: {len(result.candidates)} · 入选: {len(result.selected)}",
        "",
    ]
    if result.errors:
        lines.append("【警告】")
        for e in result.errors[:10]:
            lines.append(f"  - {e}")
        lines.append("")
    lines.append("【入选链接】")
    for i, s in enumerate(result.selected, 1):
        lines.append(f"[{i:03d}] 分 {s.score:.1f} · {s.platform} · {s.title[:80]}")
        lines.append(f"      {s.url}")
    if not result.selected:
        lines.append("（无）— 可降低相关度或换平台/关键词重试")
    lines.append("")
    lines.append("提示: 点「采集相关内容」进入每个 URL 抓正文，或到「批量/发现」继续。")
    return "\n".join(lines)


@app.post("/api/analyze/search")
def api_analyze_search():
    """Keyword search (multi-platform + web) → relevance filter → fetch page content."""
    try:
        from batch_links import format_batch_report, run_batch
        from search_collect import (
            ALL_SEARCH_PLATFORMS,
            collect_topic,
            collect_topic_ai_led,
            format_topic_report,
            normalize_platforms,
            search_and_collect,
        )

        query = str(request.form.get("query", "") or "").strip()
        if not query:
            return jsonify({"ok": False, "error": "请填写搜索关键词"}), 400

        raw_platforms = request.form.getlist("platforms")
        if str(request.form.get("all_platforms", "")).lower() in ("1", "true", "on", "yes"):
            raw_platforms = list(ALL_SEARCH_PLATFORMS)
        if not raw_platforms:
            single = str(request.form.get("platforms_csv", "") or "").strip()
            raw_platforms = [p.strip() for p in single.split(",") if p.strip()]
        if not raw_platforms:
            raw_platforms = list(ALL_SEARCH_PLATFORMS)
        raw_platforms = normalize_platforms(raw_platforms)

        cookie_hdr = _cookie_hdr_from_request(request.form.get("cookie"))
        top = max(1, min(200, int(request.form.get("top") or 30)))
        min_score = float(request.form.get("min_score") or 2.5)
        limit_per = max(10, min(120, int(request.form.get("limit_per_platform") or 40)))
        sleep_s = max(0.0, min(5.0, float(request.form.get("sleep") or 0.5)))
        do_fetch = str(request.form.get("fetch", "")).lower() in ("1", "true", "on", "yes")
        topic_mode = str(request.form.get("topic_mode", "")).lower() in ("1", "true", "on", "yes")
        if topic_mode:
            do_fetch = True
        strict = str(request.form.get("strict_relevance", "1")).lower() not in (
            "0",
            "false",
            "off",
            "no",
        )
        verify_content = str(request.form.get("verify_content", "1")).lower() not in (
            "0",
            "false",
            "off",
            "no",
        )
        user_need = str(request.form.get("user_need", "") or "").strip() or query
        ai_relevance = str(request.form.get("ai_relevance", "")).lower() in (
            "1",
            "true",
            "on",
            "yes",
        )
        ai_min_score = float(request.form.get("ai_min_score") or 6.0)
        ollama_host = str(request.form.get("ollama_host", "") or "http://127.0.0.1:11434").strip()
        ollama_model = str(request.form.get("ollama_model", "") or "llama3.2:latest").strip()
        ollama_vision_model = str(request.form.get("ollama_vision_model", "") or "llava").strip()
        ai_verify_images = str(request.form.get("ai_verify_images", "")).lower() in (
            "1",
            "true",
            "on",
            "yes",
        )
        ai_led = str(request.form.get("ai_led", "")).lower() in ("1", "true", "on", "yes")
        agent_fetch = _form_truthy(request.form.get("agent_fetch"), default=True) or ai_led
        review_mode = _form_truthy(request.form.get("review_mode"), default=True)
        quality_mode = str(request.form.get("quality_mode", "1")).lower() not in (
            "0",
            "false",
            "off",
            "no",
        )
        min_article_chars = max(0, int(request.form.get("min_article_chars") or 0))
        max_fetch = max(1, min(200, int(request.form.get("max_fetch") or 25)))
        web_limit = max(5, min(120, int(request.form.get("web_limit") or 50)))
        bili_full = str(request.form.get("bili_full", "")).lower() in ("1", "true", "on", "yes")
        fetch_opts = _fetch_opts_from_form()
        export_opts = _export_opts_from_form()

        crawl_plan_dict: dict | None = None
        if do_fetch:
            if ai_led:
                result, batch, crawl_plan_dict = collect_topic_ai_led(
                    query,
                    raw_platforms,
                    cookie_hdr,
                    top=top,
                    min_score=min_score,
                    limit_per_platform=limit_per,
                    sleep_s=sleep_s,
                    max_fetch=max_fetch,
                    web_limit=web_limit,
                    bili_full=bili_full,
                    strict_relevance=strict,
                    quality_mode=quality_mode,
                    min_article_chars=min_article_chars,
                    user_need=user_need,
                    ai_filter_serp=True,
                    ai_verify_page=True,
                    ai_verify_images=ai_verify_images,
                    ai_min_score=ai_min_score,
                    ollama_host=ollama_host,
                    ollama_model=ollama_model,
                    ollama_vision_model=ollama_vision_model,
                    fetch_mode=str(fetch_opts["fetch_mode"]),
                    dynamic_fallback=bool(fetch_opts["dynamic_fallback"]),
                    report_format=str(fetch_opts["report_format"]),
                    ai_structured=True,
                    ai_corpus=True,
                    agent_fetch=agent_fetch,
                    review_mode=review_mode,
                )
            else:
                result, batch = collect_topic(
                    query,
                    raw_platforms,
                    cookie_hdr,
                    top=top,
                    min_score=min_score,
                    limit_per_platform=limit_per,
                    sleep_s=sleep_s,
                    max_fetch=max_fetch,
                    web_limit=web_limit,
                    bili_full=bili_full,
                    strict_relevance=strict,
                    verify_content=verify_content,
                    quality_mode=quality_mode,
                    min_article_chars=min_article_chars,
                    user_need=user_need,
                    ai_filter_serp=ai_relevance,
                    ai_verify_page=ai_relevance,
                    ai_verify_images=ai_verify_images or ai_relevance,
                    ai_min_score=ai_min_score,
                    ollama_host=ollama_host,
                    ollama_model=ollama_model,
                    ollama_vision_model=ollama_vision_model,
                    fetch_mode=str(fetch_opts["fetch_mode"]),
                    dynamic_fallback=bool(fetch_opts["dynamic_fallback"]),
                    report_format=str(fetch_opts["report_format"]),
                )
            if batch is None:
                return jsonify(
                    {
                        "ok": False,
                        "error": "未找到与关键词足够相关的链接，请换词或略降低相关度",
                        "errors": result.errors,
                        "candidates_count": len(result.candidates),
                    }
                ), 400
            meta = [
                {
                    "url": s.url,
                    "title": s.title,
                    "platform": s.platform,
                    "score": s.score,
                    "description": f"{s.platform} · 相关度 {s.score:.1f}",
                }
                for s in result.selected
            ]
            urls = [s.url for s in result.selected]
            homepage_items = _homepage_items_from_urls(urls, meta=meta)
            manifest = {
                "query": query,
                "platforms": result.platforms,
                "selected": [
                    {
                        "url": s.url,
                        "title": s.title,
                        "score": s.score,
                        "platform": s.platform,
                    }
                    for s in result.selected
                ],
                "errors": result.errors,
            }
            report = format_topic_report(query, result, batch)
            media_items = _aggregate_media_from_batch(batch)
            export_path = _maybe_export_batch(
                batch,
                merged_report=report,
                report_format=str(fetch_opts["report_format"]),
                cookie_hdr=cookie_hdr,
                export_opts=export_opts,
                label=f"主题:{query}",
                query=query,
                search_result=result,
            )
            from batch_links import batch_to_dict

            payload: dict[str, object] = {
                "ok": True,
                "report": report,
                "kind": "search",
                "query": query,
                "url_count": len(urls),
                "ok_count": batch.ok_count,
                "fail_count": batch.fail_count,
                "homepage_items": homepage_items,
                "media_items": media_items,
                "media_count": len(media_items),
                "manifest": manifest,
                "fetched": True,
                "topic_mode": True,
                "report_format": fetch_opts["report_format"],
                "fetch_engine": fetch_opts["fetch_mode"],
                "export_dir": export_path,
                "ai_led": ai_led,
                "crawl_plan": crawl_plan_dict or result.crawl_plan,
                "review_queue": list(getattr(batch, "review_queue", None) or []),
                "batch_snapshot": batch_to_dict(batch),
            }
            return jsonify(payload)

        result = search_and_collect(
            query,
            raw_platforms,
            cookie_hdr,
            limit_per_platform=limit_per,
            min_score=min_score,
            top=top,
            sleep_s=sleep_s,
            strict_relevance=strict,
        )

        meta = [
            {
                "url": s.url,
                "title": s.title,
                "platform": s.platform,
                "score": s.score,
                "description": f"{s.platform} · 相关度 {s.score:.1f}",
            }
            for s in result.selected
        ]
        urls = [s.url for s in result.selected]
        homepage_items = _homepage_items_from_urls(urls, meta=meta)

        if not urls and not do_fetch:
            return jsonify(
                {
                    "ok": False,
                    "error": "未找到足够相关的链接，请换关键词、降低相关度或勾选更多平台",
                    "errors": result.errors,
                    "candidates_count": len(result.candidates),
                }
            ), 400

        manifest = {
            "query": query,
            "platforms": result.platforms,
            "selected": [
                {
                    "url": s.url,
                    "title": s.title,
                    "score": s.score,
                    "platform": s.platform,
                }
                for s in result.selected
            ],
            "errors": result.errors,
        }

        preview = _format_search_preview_report(query, result)
        return jsonify(
            {
                "ok": True,
                "report": preview,
                "kind": "search",
                "query": query,
                "url_count": len(urls),
                "candidates_count": len(result.candidates),
                "homepage_items": homepage_items,
                "manifest": manifest,
                "fetched": False,
                "errors": result.errors,
            }
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


@app.post("/api/analyze/discover")
def api_analyze_discover():
    """Expand hub seed pages into content URLs (discover_links)."""
    try:
        from batch_links import parse_urls_from_file, parse_urls_from_text
        from discover_links import discover_from_seed_file

        cookie_hdr = _cookie_hdr_from_request(request.form.get("cookie"))
        preset = str(request.form.get("seed_preset", "master") or "master").strip()
        upload = request.files.get("seeds_file")
        pasted = str(request.form.get("seeds_text", "") or "").strip()
        limit_per_hub = max(10, min(120, int(request.form.get("limit_per_hub") or 60)))
        sleep_s = max(0.0, min(5.0, float(request.form.get("sleep") or 0.4)))
        do_fetch = str(request.form.get("fetch", "")).lower() in ("1", "true", "on", "yes")
        max_fetch = max(1, min(200, int(request.form.get("max_fetch") or 25)))

        seed_path: Path | None = None
        source_label = preset
        temp_seed = False

        if upload and upload.filename:
            suffix = Path(upload.filename).suffix.lower() or ".txt"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                seed_path = Path(tmp.name)
                upload.save(seed_path)
            source_label = upload.filename
            temp_seed = True
        elif pasted:
            urls_hub = parse_urls_from_text(pasted)
            if not urls_hub:
                return jsonify({"ok": False, "error": "种子文本中未解析到 hub URL"}), 400
            with tempfile.NamedTemporaryFile(
                mode="w", delete=False, suffix=".txt", encoding="utf-8"
            ) as tmp:
                seed_path = Path(tmp.name)
                tmp.write("\n".join(urls_hub) + "\n")
            source_label = "粘贴种子"
            temp_seed = True
        else:
            seed_path = _SEED_PRESETS.get(preset)
            if seed_path is None or not seed_path.is_file():
                return jsonify(
                    {"ok": False, "error": f"未知或缺失的种子预设: {preset}"}
                ), 400

        try:
            links, errors = discover_from_seed_file(
                seed_path,
                cookie_hdr,
                limit_per_hub=limit_per_hub,
                sleep_s=sleep_s,
            )
        finally:
            if temp_seed and seed_path:
                try:
                    seed_path.unlink(missing_ok=True)
                except OSError:
                    pass

        if not links:
            return jsonify(
                {
                    "ok": False,
                    "error": "未能从 hub 页发现内容链接",
                    "errors": errors,
                }
            ), 400

        homepage_items = _homepage_items_from_urls(
            links,
            meta=[{"url": u, "title": u, "platform": "discover"} for u in links],
        )

        lines = [
            "=== Hub 发现链接 ===",
            f"种子: {source_label}",
            f"共发现 {len(links)} 条内容链接",
            "",
        ]
        if errors:
            lines.append(f"警告: {len(errors)} 个 hub 失败")
            for e in errors[:8]:
                lines.append(f"  - {e}")
            lines.append("")
        for i, u in enumerate(links[:80], 1):
            lines.append(f"[{i:03d}] {u}")
        if len(links) > 80:
            lines.append(f"… 另有 {len(links) - 80} 条（见列表或抓取报告）")
        preview = "\n".join(lines)

        if do_fetch:
            from batch_links import format_batch_report, run_batch

            fetch_opts = _fetch_opts_from_form(request.form)
            export_opts = _export_opts_from_form(request.form)
            batch = run_batch(
                links,
                cookie_hdr=cookie_hdr,
                sleep_s=sleep_s,
                max_urls=max_fetch,
                content_mode=True,
                fetch_mode=str(fetch_opts["fetch_mode"]),
                dynamic_fallback=bool(fetch_opts["dynamic_fallback"]),
                report_format=str(fetch_opts["report_format"]),
            )
            batch.source = f"discover:{source_label}"
            report = format_batch_report(batch, source_label=f"发现:{source_label}")
            media_items = _aggregate_media_from_batch(batch)
            export_path = _maybe_export_batch(
                batch,
                merged_report=report,
                report_format=str(fetch_opts["report_format"]),
                cookie_hdr=cookie_hdr,
                export_opts=export_opts,
                label=f"发现:{source_label}",
            )
            return jsonify(
                {
                    "ok": True,
                    "report": report,
                    "kind": "discover",
                    "source": source_label,
                    "url_count": len(links),
                    "ok_count": batch.ok_count,
                    "fail_count": batch.fail_count,
                    "homepage_items": homepage_items,
                    "media_items": media_items,
                    "media_count": len(media_items),
                    "fetched": True,
                    "report_format": fetch_opts["report_format"],
                    "fetch_engine": fetch_opts["fetch_mode"],
                    "export_dir": export_path,
                }
            )

        return jsonify(
            {
                "ok": True,
                "report": preview,
                "kind": "discover",
                "source": source_label,
                "url_count": len(links),
                "homepage_items": homepage_items,
                "links": links,
                "fetched": False,
                "errors": errors,
            }
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


@app.post("/api/analyze/batch")
def api_analyze_batch():
    """Read a links file (txt/md/csv/json), fetch each URL, return merged report."""
    try:
        from batch_links import (
            format_batch_report,
            parse_urls_from_file,
            parse_urls_from_text,
            run_batch,
        )

        upload = request.files.get("links_file")
        pasted = str(request.form.get("links_text", "") or "").strip()
        cookie_hdr = _cookie_hdr_from_request(request.form.get("cookie"))

        if upload and upload.filename:
            suffix = Path(upload.filename).suffix.lower() or ".txt"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = Path(tmp.name)
                upload.save(tmp_path)
            try:
                urls = parse_urls_from_file(tmp_path)
                source_label = upload.filename
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        elif pasted:
            urls = parse_urls_from_text(pasted)
            source_label = "粘贴文本"
        else:
            return jsonify({"ok": False, "error": "请上传链接文件或在文本框粘贴链接列表"}), 400

        if not urls:
            return jsonify({"ok": False, "error": "未解析到任何 http(s) 链接"}), 400

        max_urls = max(1, min(200, int(request.form.get("max_urls") or 50)))
        sleep_s = max(0.0, min(5.0, float(request.form.get("sleep") or 0.5)))
        web_limit = max(5, min(120, int(request.form.get("web_limit") or 50)))
        bili_full = str(request.form.get("bili_full", "")).lower() in ("1", "true", "on", "yes")

        content_mode = str(request.form.get("content_mode", "1")).lower() not in (
            "0",
            "false",
            "off",
            "no",
        )
        quality_mode = str(request.form.get("quality_mode", "1")).lower() not in (
            "0",
            "false",
            "off",
            "no",
        )
        min_article_chars = max(0, int(request.form.get("min_article_chars") or 0))
        fetch_opts = _fetch_opts_from_form()
        export_opts = _export_opts_from_form()
        batch = run_batch(
            urls,
            cookie_hdr=cookie_hdr,
            web_limit=web_limit,
            sleep_s=sleep_s,
            max_urls=max_urls,
            bili_full=bili_full,
            content_mode=content_mode,
            rich_content=quality_mode,
            min_article_chars=min_article_chars,
            strict_content_match=quality_mode,
            topic_query=str(request.form.get("topic_query", "") or "").strip() or None,
            fetch_mode=str(fetch_opts["fetch_mode"]),
            dynamic_fallback=bool(fetch_opts["dynamic_fallback"]),
            report_format=str(fetch_opts["report_format"]),
        )
        batch.source = source_label
        report = format_batch_report(batch, source_label=source_label)
        media_items = _aggregate_media_from_batch(batch)
        export_path = _maybe_export_batch(
            batch,
            merged_report=report,
            report_format=str(fetch_opts["report_format"]),
            cookie_hdr=cookie_hdr,
            export_opts=export_opts,
            label=source_label,
        )

        # Flatten list cards for UI (TOC-style)
        homepage_items: list[dict] = []
        for e in batch.entries:
            if e.ok:
                homepage_items.append(
                    {
                        "title": e.title or e.input_url,
                        "url": e.final_url or e.input_url,
                        "description": f"{e.kind} · 见报告 [{e.index:03d}]",
                        "cover": "",
                        "source": e.kind,
                        "bvid": "",
                        "play": 0,
                        "like": 0,
                        "owner_name": "OK" if e.ok else "FAIL",
                        "created_label": "",
                    }
                )

        return jsonify(
            {
                "ok": True,
                "report": report,
                "source": source_label,
                "url_count": len(batch.urls),
                "ok_count": batch.ok_count,
                "fail_count": batch.fail_count,
                "homepage_items": homepage_items,
                "media_items": media_items,
                "media_count": len(media_items),
                "kind": "batch",
                "report_format": fetch_opts["report_format"],
                "fetch_engine": fetch_opts["fetch_mode"],
                "export_dir": export_path,
            }
        )
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


@app.post("/api/analyze/local")
def api_local():
    try:
        upload = request.files.get("video")
        if not upload or not upload.filename:
            return jsonify({"ok": False, "error": "请选择视频文件"}), 400

        suffix = Path(upload.filename).suffix.lower()
        if suffix and suffix not in ALLOWED_VIDEO_SUFFIXES:
            return jsonify(
                {
                    "ok": False,
                    "error": f"不支持的扩展名 {suffix}，请上传常见视频格式",
                }
            ), 400

        at = _parse_at_field(request.form.get("at"))
        window = float(request.form.get("window") or 6)
        mode = str(request.form.get("local_mode", "both"))
        if mode not in ("audio", "vision", "both"):
            mode = "both"

        frames = int(request.form.get("frames") or 6)
        whisper_model = str(request.form.get("whisper_model") or "small")
        vision_model = str(request.form.get("vision_model") or "llava")
        text_model = str(request.form.get("text_model") or "llama3.2:1b")

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix or ".mp4") as tmp:
            tmp_path = Path(tmp.name)
            upload.save(tmp_path)

        try:
            if at:
                report, frame_b64 = collect_at_timestamp(
                    tmp_path,
                    at,
                    window=window,
                    whisper_model=whisper_model,
                    vision_model=vision_model,
                    text_model=text_model,
                    use_vision=True,
                )
            else:
                report = collect_local_video_report(
                    tmp_path,
                    mode=mode,
                    frames=frames,
                    whisper_model=whisper_model,
                    vision_model=vision_model,
                    text_model=text_model,
                )
                frame_b64 = None
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

        return jsonify({"ok": True, "report": report, "frame_jpeg_b64": frame_b64})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "detail": traceback.format_exc()}), 500


def main() -> None:
    host = os.environ.get("PACHONG_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("PACHONG_WEB_PORT", "8765"))
    print(f"Pachong web UI: http://{host}:{port}/")
    print("Press Ctrl+C to stop.")
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
