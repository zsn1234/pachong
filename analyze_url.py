#!/usr/bin/env python3
"""
Unified entry: analyze a Bilibili URL or a local video file with AI.

  Bilibili  → title / desc / subtitles / comments + optional text summary (Ollama)
  Local file → Whisper (speech) + Ollama vision (frames) + summary

Does not download Bilibili video streams. For B站 you only get what public APIs expose
plus optional login cookie; for full watch+listen use a local file you have rights to.

Examples:
  python analyze_url.py "https://www.bilibili.com/video/BVxxxx"
  python analyze_url.py "D:\\videos\\a.mp4"
  python analyze_url.py "BVxxxx" --cookie-file cookie.txt -o report.txt
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from pathlib import Path

from bilibili_space import (
    SpaceCollectOptions,
    classify_bilibili_target,
    collect_space_report,
    is_bilibili_homepage,
)
from bilibili_link import looks_like_bilibili_url, resolve_bilibili_url
from web_page_extract import extract_web_page, format_web_report, is_bilibili_url, is_http_url
from bilibili_url import collect_bilibili_from_url
from bilibili_video_copy import (
    BV_RE,
    collect_bilibili_at_timestamp,
    collect_bilibili_report,
    resolve_cookie_header,
)
from local_video_understand import collect_at_timestamp, collect_local_video_report

VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".m4v", ".wmv", ".mpeg", ".mpg"}


def classify_target(raw: str) -> tuple[str, str | Path]:
    s = raw.strip().strip('"').strip("'")
    if not s:
        raise ValueError("Empty target")

    if is_http_url(s) and not is_bilibili_url(s) and not looks_like_bilibili_url(s):
        if not re.match(r"^https?://", s, re.I):
            s = "https://" + s.lstrip("/")
        return "web", s

    if looks_like_bilibili_url(s):
        try:
            resolved = resolve_bilibili_url(s)
        except ValueError:
            resolved = s
        try:
            kind = classify_bilibili_target(resolved)
            if kind == "homepage":
                return "bilibili_homepage", resolved
            if kind == "space":
                return "bilibili_space", resolved
            if kind in ("live", "article", "bangumi", "cheese", "playlist", "activity", "generic"):
                return f"bilibili_{kind}", resolved
        except ValueError:
            raise
        return "bilibili", resolved

    if s.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        path_str = urllib.parse.unquote(parsed.path or "")
        if path_str.startswith("/") and len(path_str) > 2 and path_str[2] == ":":
            path_str = path_str[1:]
        p = Path(path_str)
    else:
        p = Path(s)

    if p.is_file():
        return "local", p.resolve()

    raise ValueError(
        "Unrecognized target. Use a Bilibili URL/BV id, http(s) web page URL, or local video path.\n"
        f"Got: {raw[:120]}{'…' if len(raw) > 120 else ''}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Analyze Bilibili URL (text) or local video (audio+vision) with AI."
    )
    ap.add_argument(
        "target",
        help="Bilibili video URL/BV, space URL/UID, or local video path",
    )
    ap.add_argument("-o", "--out", type=Path, default=None, help="Write report UTF-8 file")

    ap.add_argument("--cookie", default=None, help="Bilibili Cookie header (optional)")
    ap.add_argument(
        "--cookie-file",
        type=Path,
        default=None,
        help="Cookie file (default: ./cookie.txt if present, Bilibili only)",
    )

    ap.add_argument(
        "--no-comments",
        action="store_true",
        help="Bilibili: skip comments",
    )
    ap.add_argument("--max-parts", type=int, default=0, help="Bilibili: max 分P (0=all)")
    ap.add_argument("--first-p-only", action="store_true", help="Bilibili: only first part")
    ap.add_argument(
        "--no-bili-summary",
        action="store_true",
        help="Bilibili: skip Ollama text summary",
    )

    ap.add_argument(
        "--local-mode",
        choices=["audio", "vision", "both"],
        default="both",
        help="Local video: speech / frames / both",
    )
    ap.add_argument("--frames", type=int, default=6, help="Local: frame samples")
    ap.add_argument("--whisper-model", default="small", help="Local: Whisper model")
    ap.add_argument("--vision-model", default="llava", help="Local: Ollama vision model")

    ap.add_argument("--ollama-host", default="http://127.0.0.1:11434")
    ap.add_argument("--text-model", default="llama3.2:1b", help="Ollama text model")
    ap.add_argument("--no-ollama", action="store_true", help="Bilibili summary: rule-based only")
    ap.add_argument("--sleep", type=float, default=0.35, help="Bilibili API delay (seconds)")
    ap.add_argument("--timeout", type=float, default=300.0, help="Ollama / local pipeline timeout")
    ap.add_argument(
        "--at",
        metavar="TIME",
        default=None,
        help="Query one moment only, e.g. 1:45 (B站=字幕时间轴; 本地=截帧+Whisper)",
    )
    ap.add_argument("--window", type=float, default=6.0, help="Seconds ± around --at")

    ap.add_argument(
        "--space-video-pages",
        type=int,
        default=3,
        help="Space homepage: max pages of uploaded videos (WBI API)",
    )
    ap.add_argument(
        "--no-space-videos",
        action="store_true",
        help="Space homepage: profile only, skip video list",
    )
    ap.add_argument(
        "--basic",
        action="store_true",
        help="Bilibili: URL only, fetch basic metadata (no subtitles/comments/summary)",
    )

    args = ap.parse_args()

    try:
        kind, resolved = classify_target(args.target)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2

    try:
        if kind == "web":
            sys.stderr.write(f"Mode: web page extract ({resolved})\n")
            cookie_hdr = resolve_cookie_header(args.cookie, args.cookie_file)
            result = extract_web_page(str(resolved), cookie_hdr, limit=50)
            report = format_web_report(result)
        elif kind.startswith("bilibili"):
            cookie_file = args.cookie_file
            if cookie_file is None:
                default_cf = Path(__file__).resolve().parent / "cookie.txt"
                if default_cf.is_file():
                    cookie_file = default_cf
            cookie_hdr = resolve_cookie_header(args.cookie, cookie_file)
            basic_kinds = {
                "bilibili_homepage",
                "bilibili_live",
                "bilibili_article",
                "bilibili_bangumi",
                "bilibili_cheese",
                "bilibili_playlist",
                "bilibili_activity",
                "bilibili_generic",
            }
            if args.basic or kind in basic_kinds:
                sys.stderr.write(f"Mode: Bilibili basic ({kind})\n")
                result = collect_bilibili_from_url(
                    str(resolved),
                    cookie_hdr,
                    sleep=args.sleep,
                    space_video_pages=max(1, args.space_video_pages),
                )
                report = result.report
            elif kind == "bilibili_space":
                if args.at:
                    print("--at is for videos only; ignored for space homepage.", file=sys.stderr)
                sys.stderr.write("Mode: Bilibili space (user profile + uploads list)\n")
                report, _payload = collect_space_report(
                    str(resolved),
                    cookie_hdr=cookie_hdr,
                    options=SpaceCollectOptions(
                        video_pages=max(1, args.space_video_pages),
                        fetch_videos=not args.no_space_videos,
                        sleep_s=args.sleep,
                    ),
                )
            elif args.at:
                sys.stderr.write(f"Mode: Bilibili @ {args.at}\n")
                report = collect_bilibili_at_timestamp(
                    str(resolved),
                    args.at,
                    cookie_hdr=cookie_hdr,
                    window=args.window,
                    sleep=args.sleep,
                    ollama_host=args.ollama_host,
                    ollama_model=args.text_model,
                    ollama_timeout=args.timeout,
                    no_ollama=args.no_ollama,
                )
            else:
                sys.stderr.write("Mode: Bilibili (text APIs, no video download)\n")
                report = collect_bilibili_report(
                    str(resolved),
                    cookie_hdr=cookie_hdr,
                    sleep=args.sleep,
                    first_p_only=args.first_p_only,
                    max_parts=args.max_parts,
                    comments=not args.no_comments,
                    summarize=not args.no_bili_summary,
                    no_ollama=args.no_ollama,
                    ollama_host=args.ollama_host,
                    ollama_model=args.text_model,
                    ollama_timeout=args.timeout,
                )
        else:
            video = Path(resolved)
            if video.suffix.lower() not in VIDEO_SUFFIXES:
                sys.stderr.write(
                    f"Warning: unusual extension {video.suffix!r}; trying anyway.\n"
                )
            if args.at:
                sys.stderr.write(f"Mode: local video @ {args.at} ({video.name})\n")
                report, _frame_b64 = collect_at_timestamp(
                    video,
                    args.at,
                    window=args.window,
                    whisper_model=args.whisper_model,
                    vision_model=args.vision_model,
                    text_model=args.text_model,
                    ollama_host=args.ollama_host,
                    timeout=args.timeout,
                )
            else:
                sys.stderr.write(f"Mode: local video ({video.name})\n")
                report = collect_local_video_report(
                    video,
                    mode=args.local_mode,
                    frames=args.frames,
                    whisper_model=args.whisper_model,
                    vision_model=args.vision_model,
                    text_model=args.text_model,
                    ollama_host=args.ollama_host,
                    timeout=args.timeout,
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
