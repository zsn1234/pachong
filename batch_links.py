#!/usr/bin/env python3
"""
Read URLs from a text/list file and extract content from each link, then merge one report.

Supports .txt / .md / .csv / .json (and any UTF-8 text with http(s) links).
Bilibili links use basic metadata APIs; other http(s) pages use web_page_extract.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from bilibili_link import looks_like_bilibili_url, resolve_bilibili_url
from bilibili_url import collect_bilibili_from_url
from bilibili_video_copy import resolve_cookie_header
from web_page_extract import (
    WebExtractResult,
    extract_web_page,
    format_web_report,
    is_bilibili_url,
    is_http_url,
)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.I)
_BV_LINE_RE = re.compile(r"^\s*(BV[0-9A-Za-z]{10})\s*(?:#.*)?$", re.I)
_AV_LINE_RE = re.compile(r"^\s*av(\d+)\s*(?:#.*)?$", re.I)


@dataclass
class BatchLinkEntry:
    index: int
    input_url: str
    ok: bool
    kind: str  # web | bilibili | skip
    title: str = ""
    report: str = ""
    error: str = ""
    final_url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class BatchLinkResult:
    source: str
    urls: list[str]
    entries: list[BatchLinkEntry] = field(default_factory=list)
    crawl_plan: dict[str, Any] | None = None
    corpus_report: str = ""
    corpus_meta: dict[str, Any] = field(default_factory=dict)
    dedupe_log: list[dict[str, Any]] = field(default_factory=list)
    review_queue: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(1 for e in self.entries if e.ok)

    @property
    def fail_count(self) -> int:
        return sum(1 for e in self.entries if not e.ok)


def _normalize_url(raw: str) -> str:
    s = raw.strip().strip('"').strip("'").rstrip(".,;:)\"'")
    if not s:
        return ""
    if _BV_LINE_RE.match(s):
        return f"https://www.bilibili.com/video/{_BV_LINE_RE.match(s).group(1)}"
    m_av = _AV_LINE_RE.match(s)
    if m_av:
        return f"https://www.bilibili.com/video/av{m_av.group(1)}"
    if is_http_url(s):
        if not re.match(r"^https?://", s, re.I):
            return "https://" + s.lstrip("/")
        return s
    if looks_like_bilibili_url(s):
        try:
            return resolve_bilibili_url(s)
        except ValueError:
            return s
    return ""


def parse_urls_from_text(text: str) -> list[str]:
    """Extract unique URLs in file order."""
    seen: set[str] = set()
    out: list[str] = []

    def add(raw: str) -> None:
        u = _normalize_url(raw)
        if not u or u in seen:
            return
        seen.add(u)
        out.append(u)

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("//"):
            continue
        # CSV: first column may be URL
        if "," in line and "http" in line.split(",")[0]:
            add(line.split(",")[0])
            for m in _URL_RE.finditer(line):
                add(m.group(0))
            continue
        if _BV_LINE_RE.match(line) or _AV_LINE_RE.match(line):
            add(line.split("#")[0].strip())
            continue
        found = list(_URL_RE.finditer(line))
        if found:
            for m in found:
                add(m.group(0))
        elif "http" in line.lower() or "www." in line.lower():
            add(line)

    return out


def parse_urls_from_json(text: str) -> list[str]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    urls: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, str):
            u = _normalize_url(obj)
            if u:
                urls.append(u)
        elif isinstance(obj, dict):
            for key in ("url", "link", "href", "uri"):
                if key in obj and isinstance(obj[key], str):
                    u = _normalize_url(obj[key])
                    if u:
                        urls.append(u)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(data)
    # preserve order, dedupe
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def parse_urls_from_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".json":
        urls = parse_urls_from_json(text)
        if urls:
            return urls
    return parse_urls_from_text(text)


def _short_web_section(result: WebExtractResult, *, max_body_chars: int = 6000) -> str:
    lines = [
        f"标题: {result.title or '（无）'}",
        f"最终: {result.final_url or result.input_url}",
    ]
    if result.description:
        lines.append(f"摘要: {result.description[:400]}")
    if result.methods:
        lines.append(f"提取: {', '.join(result.methods)}")
    if result.article_text:
        body = result.article_text
        cap = max_body_chars
        if len(body) > cap:
            lines.extend(["", "【正文】", body[:cap], f"…（截断，共 {len(body)} 字）"])
        else:
            lines.extend(["", "【正文】", body])
    if result.images:
        lines.append("")
        lines.append(f"【图片】{len(result.images)} 张")
        for i, img in enumerate(result.images[:15], 1):
            lines.append(f"  [{i}] {img.url}")
    if result.videos:
        lines.append("")
        lines.append(f"【视频/嵌入】{len(result.videos)} 个")
        for i, vid in enumerate(result.videos[:10], 1):
            lines.append(f"  [{i}] {vid.url}")
    if result.items:
        lines.append("")
        lines.append(f"【条目】{len(result.items)} 条")
        for i, it in enumerate(result.items[:20], 1):
            lines.append(f"  [{i}] {it.title[:80]}")
            if it.url:
                lines.append(f"      {it.url}")
    if result.errors:
        lines.append("")
        lines.append("【说明】")
        for e in result.errors:
            lines.append(f"  - {e}")
    return "\n".join(lines)


def _content_matches_query(
    query: str,
    title: str,
    report: str,
    *,
    strict: bool = False,
) -> bool:
    try:
        from search_collect import content_matches_query, title_matches_query

        if strict:
            return content_matches_query(query, title, report)
        if title_matches_query(query, title):
            return True
        return content_matches_query(query, title, report, min_term_ratio=0.34)
    except ImportError:
        pass
    q = query.strip().lower()
    if not q:
        return True
    blob = f"{title} {report}".lower()
    return q in blob


def _article_char_count(entry: BatchLinkEntry) -> int:
    extra = entry.extra or {}
    body = str(extra.get("article_text") or "")
    if body:
        return len(body.strip())
    return len(entry.report or "")


def process_one_url(
    url: str,
    *,
    cookie_hdr: str | None,
    web_limit: int = 50,
    bili_sleep: float = 0.35,
    bili_full: bool = False,
    content_mode: bool = False,
    rich_content: bool = False,
    min_article_chars: int = 0,
    strict_content_match: bool = False,
    topic_query: str | None = None,
    ai_verify_page: bool = False,
    ai_verify_images: bool = False,
    user_need: str | None = None,
    ai_min_score: float = 6.0,
    ollama_host: str = "http://127.0.0.1:11434",
    ollama_model: str = "llama3.2:latest",
    ollama_vision_model: str = "llava",
    ollama_timeout: float = 45.0,
    fetch_mode: str = "auto",
    dynamic_fallback: bool = False,
    report_format: str = "txt",
    ai_structured: bool = False,
    agent_fetch: bool = False,
    review_mode: bool = False,
) -> BatchLinkEntry:
    entry = BatchLinkEntry(index=0, input_url=url, ok=False, kind="skip")

    try:
        if is_bilibili_url(url) or looks_like_bilibili_url(url):
            entry.kind = "bilibili"
            if bili_full:
                from bilibili_video_copy import collect_bilibili_report

                report = collect_bilibili_report(
                    url,
                    cookie_hdr=cookie_hdr,
                    sleep=bili_sleep,
                    comments=False,
                    summarize=False,
                )
                entry.title = url
                entry.report = report
                entry.ok = bool(report.strip())
            else:
                result = collect_bilibili_from_url(
                    url,
                    cookie_hdr,
                    sleep_s=bili_sleep,
                )
                entry.title = (
                    str(result.basic.get("title") or result.basic.get("name") or "")
                    or result.kind
                )
                entry.final_url = result.resolved_url
                entry.report = result.report
                entry.extra = {
                    "kind": result.kind,
                    "homepage_items": result.homepage_items or [],
                }
                entry.ok = bool(result.report.strip())
        else:
            entry.kind = "web"
            if agent_fetch:
                from ai_agent import extract_web_page_with_agent

                result = extract_web_page_with_agent(
                    url,
                    cookie_hdr,
                    limit=web_limit,
                    rich_mode=rich_content or content_mode,
                    fetch_mode=fetch_mode,
                    dynamic_fallback=dynamic_fallback,
                    agent_fetch=True,
                )
            else:
                result = extract_web_page(
                    url,
                    cookie_hdr,
                    limit=web_limit,
                    rich_mode=rich_content or content_mode,
                    fetch_mode=fetch_mode,
                    dynamic_fallback=dynamic_fallback,
                )
            entry.final_url = result.final_url or url
            entry.title = result.title or url
            max_body = 50_000 if rich_content or content_mode else 12_000
            entry.report = (
                format_web_report(
                    result,
                    max_body_chars=max_body,
                    report_format=report_format,
                )
                if content_mode
                else _short_web_section(result, max_body_chars=max_body)
            )
            entry.extra = {
                "images": [m.to_dict() for m in result.images],
                "videos": [m.to_dict() for m in result.videos],
                "article_text": result.article_text,
                "fetch_engine": result.fetch_engine or "",
                "agent_fetch": agent_fetch,
                "homepage_items": result.to_dict(report_format=report_format).get(
                    "homepage_items"
                )
                or [],
            }
            entry.ok = bool(
                result.title
                or result.article_text
                or result.items
                or result.images
                or result.videos
            )
            if not entry.ok and result.errors:
                entry.error = "; ".join(result.errors)

            if entry.ok and ai_structured and entry.extra.get("article_text"):
                from ai_structured import extract_structured_page

                need = (user_need or topic_query or "").strip()
                entry.extra["structured"] = extract_structured_page(
                    str(entry.extra.get("article_text") or ""),
                    title=entry.title,
                    url=entry.final_url or url,
                    user_need=need,
                    model=ollama_model,
                    host=ollama_host,
                    timeout=min(ollama_timeout, 90.0),
                    use_ai=True,
                )
    except Exception as e:
        entry.error = str(e)
        entry.ok = False

    if entry.ok and topic_query and not _content_matches_query(
        topic_query,
        entry.title,
        entry.report,
        strict=strict_content_match,
    ):
        entry.ok = False
        entry.error = f"页面内容与关键词「{topic_query}」相关性不足，已跳过"

    if entry.ok and min_article_chars > 0 and entry.kind == "web":
        chars = _article_char_count(entry)
        if chars < min_article_chars:
            entry.ok = False
            entry.error = (
                f"正文过短（{chars} 字 < {min_article_chars}），"
                "可能仅为列表/登录页，已跳过"
            )

    if entry.ok and ai_verify_page and user_need:
        excerpt = ""
        if entry.extra:
            excerpt = str(entry.extra.get("article_text") or "")
        if not excerpt:
            excerpt = entry.report[:8000]
        from ai_relevance import judge_relevance

        verdict = judge_relevance(
            user_need,
            title=entry.title,
            snippet="",
            url=entry.final_url or url,
            excerpt=excerpt,
            stage="page",
            model=ollama_model,
            host=ollama_host,
            timeout=ollama_timeout,
            min_score=ai_min_score,
            use_ai=True,
        )
        from ai_review import apply_image_ai_verdict, apply_text_ai_verdict

        apply_text_ai_verdict(
            entry,
            verdict,
            ai_min_score=ai_min_score,
            review_mode=review_mode,
        )

    rev = (entry.extra or {}).get("review") if isinstance(entry.extra, dict) else None
    pending_review = isinstance(rev, dict) and rev.get("status") == "pending"

    if (entry.ok or pending_review) and ai_verify_images and user_need and entry.kind == "web":
        imgs = list((entry.extra or {}).get("images") or [])
        if imgs:
            from ai_relevance import verify_crawled_images
            from ai_review import apply_image_ai_verdict

            was_text_ok = entry.ok
            img_sum = verify_crawled_images(
                user_need,
                imgs,
                page_title=entry.title,
                page_url=entry.final_url or url,
                referer=entry.final_url or url,
                cookie=cookie_hdr,
                vision_model=ollama_vision_model,
                host=ollama_host,
                timeout=max(ollama_timeout, 55.0),
                min_score=ai_min_score,
            )
            apply_image_ai_verdict(
                entry,
                img_sum,
                ai_min_score=ai_min_score,
                review_mode=review_mode,
                text_was_relevant=was_text_ok,
            )

    if not entry.ok and not entry.error:
        entry.error = "未能提取到有效内容"
    return entry


def run_batch(
    urls: list[str],
    *,
    cookie_hdr: str | None = None,
    web_limit: int = 50,
    sleep_s: float = 0.5,
    max_urls: int = 0,
    bili_full: bool = False,
    content_mode: bool = False,
    rich_content: bool = False,
    min_article_chars: int = 0,
    strict_content_match: bool = False,
    topic_query: str | None = None,
    ai_verify_page: bool = False,
    ai_verify_images: bool = False,
    user_need: str | None = None,
    ai_min_score: float = 6.0,
    ollama_host: str = "http://127.0.0.1:11434",
    ollama_model: str = "llama3.2:latest",
    ollama_vision_model: str = "llava",
    ollama_timeout: float = 45.0,
    fetch_mode: str = "auto",
    dynamic_fallback: bool = False,
    report_format: str = "txt",
    ai_structured: bool = False,
    ai_corpus: bool = False,
    crawl_plan: dict[str, Any] | None = None,
    agent_fetch: bool = False,
    review_mode: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> BatchLinkResult:
    if max_urls > 0:
        urls = urls[:max_urls]
    batch = BatchLinkResult(source="", urls=urls)
    total = len(urls)

    for i, url in enumerate(urls, 1):
        if on_progress:
            on_progress(i, total, url)
        entry = process_one_url(
            url,
            cookie_hdr=cookie_hdr,
            web_limit=web_limit,
            bili_sleep=sleep_s,
            bili_full=bili_full,
            content_mode=content_mode,
            rich_content=rich_content,
            min_article_chars=min_article_chars,
            strict_content_match=strict_content_match,
            topic_query=topic_query,
            ai_verify_page=ai_verify_page,
            ai_verify_images=ai_verify_images,
            user_need=user_need,
            ai_min_score=ai_min_score,
            ollama_host=ollama_host,
            ollama_model=ollama_model,
            ollama_vision_model=ollama_vision_model,
            ollama_timeout=ollama_timeout,
            fetch_mode=fetch_mode,
            dynamic_fallback=dynamic_fallback,
            report_format=report_format,
            ai_structured=ai_structured,
            agent_fetch=agent_fetch,
            review_mode=review_mode,
        )
        entry.index = i
        batch.entries.append(entry)
        if i < total and sleep_s > 0:
            time.sleep(sleep_s)

    from ai_review import build_review_queue

    batch.review_queue = build_review_queue(batch.entries)

    if crawl_plan is not None:
        batch.crawl_plan = crawl_plan

    if ai_corpus and batch.entries:
        from ai_corpus import dedupe_batch_entries, synthesize_corpus_report

        batch.entries, batch.dedupe_log = dedupe_batch_entries(batch.entries)
        goal = str((crawl_plan or {}).get("goal") or batch.source or "")
        need = str((crawl_plan or {}).get("user_need") or user_need or goal)
        batch.corpus_report, batch.corpus_meta = synthesize_corpus_report(
            goal or "主题采集",
            batch.entries,
            user_need=need,
            model=ollama_model,
            host=ollama_host,
            timeout=max(ollama_timeout, 90.0),
            use_ai=True,
        )

    return batch


def format_batch_report(batch: BatchLinkResult, *, source_label: str = "") -> str:
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    lines = [
        "=== 批量链接提取报告 ===",
        f"源: {source_label or batch.source or '（粘贴/上传）'}",
        f"链接数: {len(batch.urls)} · 成功 {batch.ok_count} · 失败 {batch.fail_count}",
        f"生成: {now}",
        "",
        "【目录】",
    ]
    for e in batch.entries:
        flag = "OK" if e.ok else "FAIL"
        title = (e.title or e.error or "—")[:70]
        lines.append(f"[{e.index:03d}] {flag} · {e.kind} · {title}")
        lines.append(f"      {e.input_url}")
    lines.append("")
    lines.append("=" * 72)

    for e in batch.entries:
        lines.append("")
        lines.append(f"{'=' * 72}")
        lines.append(f"[{e.index}/{len(batch.entries)}] {e.input_url}")
        lines.append(f"类型: {e.kind} · 状态: {'成功' if e.ok else '失败'}")
        if e.final_url and e.final_url != e.input_url:
            lines.append(f"跳转: {e.final_url}")
        if e.title:
            lines.append(f"标题: {e.title}")
        if e.error and not e.ok:
            lines.append(f"错误: {e.error}")
        lines.append("-" * 72)
        if e.report:
            lines.append(e.report.rstrip())
        else:
            lines.append("（无内容）")

    if batch.crawl_plan:
        lines.append("")
        lines.append("=" * 72)
        lines.append("【AI 采集计划】")
        cp = batch.crawl_plan
        lines.append(f"主查询: {cp.get('primary_query', '')}")
        if cp.get("sub_queries"):
            lines.append(f"子查询: {', '.join(cp.get('sub_queries') or [])}")
        lines.append(f"需求: {(cp.get('user_need') or '')[:300]}")
        if cp.get("notes"):
            lines.append(f"策略: {cp.get('notes')}")
    if batch.dedupe_log:
        lines.append("")
        lines.append(f"【语料去重】剔除 {len(batch.dedupe_log)} 条相似页")
    if batch.corpus_report:
        lines.append("")
        lines.append("=" * 72)
        lines.append("【AI 语料综述】")
        lines.append(batch.corpus_report.rstrip())

    if batch.review_queue:
        from ai_review import format_review_report_section

        lines.append(format_review_report_section(batch.review_queue))

    lines.append("")
    lines.append("=" * 72)
    lines.append("=== 报告结束 ===")
    return "\n".join(lines).rstrip() + "\n"


def batch_to_dict(batch: BatchLinkResult) -> dict[str, Any]:
    return {
        "source": batch.source,
        "url_count": len(batch.urls),
        "ok_count": batch.ok_count,
        "fail_count": batch.fail_count,
        "review_queue": batch.review_queue,
        "entries": [
            {
                "index": e.index,
                "input_url": e.input_url,
                "final_url": e.final_url,
                "ok": e.ok,
                "kind": e.kind,
                "title": e.title,
                "error": e.error,
                "report": e.report,
                "extra": e.extra,
            }
            for e in batch.entries
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="从 txt/csv/json 等文件读取链接列表，逐个抓取并合并为一份报告。"
    )
    ap.add_argument(
        "links_file",
        type=Path,
        help="链接列表文件（每行一个 URL，或行内多个 http 链接；支持 # 注释）",
    )
    ap.add_argument("-o", "--out", type=Path, default=None, help="合并报告输出路径")
    ap.add_argument("--cookie", default=None, help="Cookie（B 站 / 需登录网页）")
    ap.add_argument(
        "--cookie-file",
        type=Path,
        default=None,
        help="Cookie 文件（默认 pachong/cookie.txt 若存在）",
    )
    ap.add_argument(
        "--max-urls",
        type=int,
        default=0,
        help="最多处理条数（0=全部）",
    )
    ap.add_argument(
        "--sleep",
        type=float,
        default=0.5,
        help="每条链接之间的间隔秒数（默认 0.5）",
    )
    ap.add_argument(
        "--web-limit",
        type=int,
        default=50,
        help="单个网页最多提取条目数",
    )
    ap.add_argument(
        "--bili-full",
        action="store_true",
        help="B 站链接走完整分析（字幕等，较慢；默认仅基础信息）",
    )
    ap.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="另存结构化 JSON",
    )
    ap.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="将每条结果整理到文件夹（pages/ 单页 + merged_report + manifest）",
    )
    ap.add_argument(
        "--export-images",
        action="store_true",
        help="导出时下载正文配图到各页 images/ 目录",
    )
    ap.add_argument(
        "--content-mode",
        action="store_true",
        help="网页走完整正文模式（更长报告）",
    )
    args = ap.parse_args()

    path = args.links_file
    if not path.is_file():
        print(f"文件不存在: {path}", file=sys.stderr)
        return 2

    urls = parse_urls_from_file(path)
    if not urls:
        print(f"未在 {path} 中解析到任何 URL", file=sys.stderr)
        return 2

    cookie_file = args.cookie_file
    if cookie_file is None:
        default_cf = Path(__file__).resolve().parent / "cookie.txt"
        if default_cf.is_file():
            cookie_file = default_cf
    cookie_hdr = resolve_cookie_header(args.cookie, cookie_file)

    def progress(i: int, total: int, url: str) -> None:
        print(f"[{i}/{total}] {url[:80]}", file=sys.stderr)

    print(f"共 {len(urls)} 条链接，开始处理…", file=sys.stderr)
    batch = run_batch(
        urls,
        cookie_hdr=cookie_hdr,
        web_limit=max(5, min(120, args.web_limit)),
        sleep_s=max(0.0, args.sleep),
        max_urls=max(0, args.max_urls),
        bili_full=args.bili_full,
        content_mode=args.content_mode,
        on_progress=progress,
    )
    batch.source = str(path)

    report = format_batch_report(batch, source_label=str(path))
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"已写入 {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(report)

    if args.export_dir:
        from export_files import export_batch_to_dir, resolve_export_directory

        export_root = resolve_export_directory(path.stem, explicit=args.export_dir)
        export_batch_to_dir(
            batch,
            export_root,
            merged_report=report,
            download_images=args.export_images,
            cookie=cookie_hdr,
            label=str(path),
        )
        print(f"已导出文件夹: {export_root.resolve()}", file=sys.stderr)

    if args.json_out:
        payload = batch_to_dict(batch)
        payload["report"] = report
        args.json_out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"已写入 JSON {args.json_out}", file=sys.stderr)

    return 0 if batch.fail_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
