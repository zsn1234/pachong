#!/usr/bin/env python3
"""
Organize crawl results into a folder tree (per-page files + merged report + manifest).

Typical layout::

  exports/my_topic_20260522_153045/
    README.txt
    manifest.json
    merged_report.txt
    search_links.txt          # optional
    search_manifest.json      # optional
    pages/
      001_article-title/
        meta.json
        page.txt              # full per-page report
        article.txt           # plain body when available
        images/
          01.jpg
          images_index.json
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_EXPORT_ROOT = Path(__file__).resolve().parent / "exports"
_SAFE_CHARS = re.compile(r"[^\w\u4e00-\u9fff\-]+", re.UNICODE)
_IMG_EXT_RE = re.compile(r"\.(jpe?g|png|gif|webp|avif|bmp)(\?|$)", re.I)


def safe_slug(text: str, *, max_len: int = 50) -> str:
    s = (text or "").strip()
    if not s:
        return "item"
    s = _SAFE_CHARS.sub("-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s or "item"


def resolve_export_directory(
    label: str,
    *,
    root: Path | None = None,
    explicit: str | Path | None = None,
) -> Path:
    """Pick output folder; ``explicit`` may be a directory or a file path (uses parent/name)."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.suffix.lower() in (".txt", ".md", ".json", ".html"):
            return p.parent / p.stem
        return p
    base = root or _DEFAULT_EXPORT_ROOT
    ts = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
    return base / f"{safe_slug(label)}_{ts}"


def download_image_bytes(
    url: str,
    *,
    referer: str = "",
    cookie: str | None = None,
    timeout: float = 25.0,
    max_bytes: int = 2_000_000,
) -> tuple[bytes, str] | None:
    """Return (raw_bytes, suggested_extension) or None."""
    try:
        from ai_relevance import download_image_base64

        b64 = download_image_base64(
            url, referer=referer, cookie=cookie, timeout=timeout, max_bytes=max_bytes
        )
        if not b64:
            return None
        import base64

        raw = base64.b64decode(b64)
    except ImportError:
        try:
            from scrapling_fetch import DEFAULT_UA
        except ImportError:
            DEFAULT_UA = "Mozilla/5.0 (compatible; Pachong/1.0)"
        headers = {"User-Agent": DEFAULT_UA, "Accept": "image/*,*/*;q=0.8"}
        if referer:
            headers["Referer"] = referer
        if cookie and cookie.strip():
            headers["Cookie"] = cookie.strip()
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raw = raw[:max_bytes]
    if len(raw) < 80:
        return None
    ext = _guess_image_ext(url, raw)
    return raw, ext


def _guess_image_ext(url: str, raw: bytes) -> str:
    m = _IMG_EXT_RE.search(urllib.parse.urlparse(url).path)
    if m:
        e = m.group(1).lower()
        return ".jpg" if e == "jpeg" else f".{e}"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if raw[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if raw[:4] == b"RIFF" and len(raw) > 12 and raw[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _search_result_dict(result: Any) -> dict[str, Any]:
    if result is None:
        return {}
    return {
        "query": getattr(result, "query", ""),
        "platforms": getattr(result, "platforms", []),
        "selected": [
            {
                "url": s.url,
                "title": s.title,
                "score": s.score,
                "platform": s.platform,
                "snippet": getattr(s, "snippet", ""),
            }
            for s in getattr(result, "selected", []) or []
        ],
        "errors": list(getattr(result, "errors", []) or []),
        "ai_rejected": list(getattr(result, "ai_rejected", []) or []),
    }


def export_batch_to_dir(
    batch: Any,
    out_dir: Path,
    *,
    merged_report: str | None = None,
    report_format: str = "txt",
    download_images: bool = False,
    max_images_per_page: int = 20,
    cookie: str | None = None,
    search_result: Any = None,
    query: str = "",
    label: str = "",
) -> Path:
    """
    Write ``batch`` (BatchLinkResult) into ``out_dir``. Creates directories as needed.
    Returns the resolved ``out_dir``.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = out_dir / "pages"
    pages_dir.mkdir(exist_ok=True)

    fmt = (report_format or "txt").strip().lower()
    merged_name = "merged_report.md" if fmt == "md" else "merged_report.txt"
    page_ext = ".md" if fmt == "md" else ".txt"

    if merged_report:
        (out_dir / merged_name).write_text(merged_report, encoding="utf-8")

    crawl_plan = getattr(batch, "crawl_plan", None)
    if crawl_plan:
        _write_json(out_dir / "crawl_plan.json", crawl_plan)

    corpus_report = str(getattr(batch, "corpus_report", "") or "")
    if corpus_report.strip():
        corp_name = "corpus_synthesis.md" if fmt == "md" else "corpus_synthesis.txt"
        (out_dir / corp_name).write_text(corpus_report.strip() + "\n", encoding="utf-8")

    dedupe_log = list(getattr(batch, "dedupe_log", None) or [])
    if dedupe_log:
        _write_json(out_dir / "dedupe_log.json", dedupe_log)

    review_queue = list(getattr(batch, "review_queue", None) or [])
    if review_queue:
        _write_json(out_dir / "review_queue.json", review_queue)

    entries_meta: list[dict[str, Any]] = []
    for e in batch.entries:
        idx = int(getattr(e, "index", 0) or 0)
        title = str(getattr(e, "title", "") or "")
        slug = safe_slug(title or getattr(e, "input_url", "page"))
        page_dir = pages_dir / f"{idx:03d}_{slug}"
        page_dir.mkdir(exist_ok=True)

        extra = dict(getattr(e, "extra", None) or {})
        report_text = str(getattr(e, "report", "") or "")
        article = str(extra.get("article_text") or "")
        final_url = str(getattr(e, "final_url", "") or getattr(e, "input_url", ""))

        (page_dir / f"page{page_ext}").write_text(
            report_text or "（无内容）\n", encoding="utf-8"
        )
        if article.strip():
            (page_dir / "article.txt").write_text(article.strip() + "\n", encoding="utf-8")

        images_saved: list[dict[str, Any]] = []
        imgs = list(extra.get("images") or [])
        if imgs:
            img_dir = page_dir / "images"
            img_dir.mkdir(exist_ok=True)
            for ii, im in enumerate(imgs[: max(1, max_images_per_page)], 1):
                if not isinstance(im, dict):
                    continue
                iurl = str(im.get("url") or "").strip()
                if not iurl:
                    continue
                rec: dict[str, Any] = {
                    "index": ii,
                    "url": iurl,
                    "alt": im.get("alt") or im.get("title") or "",
                    "local_file": "",
                }
                if download_images:
                    got = download_image_bytes(
                        iurl,
                        referer=final_url,
                        cookie=cookie,
                    )
                    if got:
                        raw, ext = got
                        fname = f"{ii:02d}{ext}"
                        (img_dir / fname).write_bytes(raw)
                        rec["local_file"] = f"images/{fname}"
                images_saved.append(rec)
            if images_saved:
                _write_json(img_dir / "images_index.json", images_saved)

        structured = extra.get("structured")
        if isinstance(structured, dict) and structured:
            _write_json(page_dir / "structured.json", structured)

        meta = {
            "index": idx,
            "ok": bool(getattr(e, "ok", False)),
            "kind": getattr(e, "kind", ""),
            "title": title,
            "input_url": getattr(e, "input_url", ""),
            "final_url": final_url,
            "error": getattr(e, "error", ""),
            "folder": page_dir.name,
            "image_count": len(imgs),
            "images_saved": len([x for x in images_saved if x.get("local_file")]),
            "ai_verdict": extra.get("ai_verdict"),
            "ai_image_verdict": extra.get("ai_image_verdict"),
            "has_structured": bool(structured),
        }
        _write_json(page_dir / "meta.json", meta)
        entries_meta.append(meta)

    manifest: dict[str, Any] = {
        "label": label or getattr(batch, "source", ""),
        "source": getattr(batch, "source", ""),
        "query": query,
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "url_count": len(getattr(batch, "urls", []) or []),
        "ok_count": getattr(batch, "ok_count", 0),
        "fail_count": getattr(batch, "fail_count", 0),
        "report_format": fmt,
        "download_images": download_images,
        "entries": entries_meta,
    }

    if search_result is not None:
        sm = _search_result_dict(search_result)
        _write_json(out_dir / "search_manifest.json", sm)
        links = [s["url"] for s in sm.get("selected", []) if s.get("url")]
        if links:
            lines = [f"# query={sm.get('query', '')}", ""]
            for i, u in enumerate(links, 1):
                t = next(
                    (x.get("title", "") for x in sm["selected"] if x.get("url") == u),
                    "",
                )
                lines.append(f"[{i:03d}] {t}")
                lines.append(u)
                lines.append("")
            (out_dir / "search_links.txt").write_text("\n".join(lines), encoding="utf-8")
        manifest["search"] = sm

    _write_json(out_dir / "manifest.json", manifest)

    readme = [
        "Pachong 导出目录",
        "=" * 40,
        f"标签: {manifest.get('label') or manifest.get('source')}",
        f"查询: {query or '—'}",
        f"成功/失败: {manifest['ok_count']} / {manifest['fail_count']}",
        f"生成时间: {manifest['generated_at']}",
        "",
        "文件说明:",
        f"  {merged_name}       合并长报告",
        "  crawl_plan.json      AI 采集计划（若有）",
        "  corpus_synthesis.*   AI 语料综述（若有）",
        "  review_queue.json    待人工审核条目（若有）",
        "  manifest.json      总清单（机器可读）",
        "  search_links.txt   阶段一入选链接（若有）",
        "  search_manifest.json",
        "  pages/NNN_标题/",
        f"    page{page_ext}       单页完整报告",
        "    article.txt        纯正文（若有）",
        "    meta.json          元数据",
        "    images/            配图与 images_index.json",
        "",
    ]
    (out_dir / "README.txt").write_text("\n".join(readme), encoding="utf-8")
    return out_dir


def export_web_page_to_dir(
    payload: dict[str, Any],
    out_dir: Path,
    *,
    report_text: str = "",
    report_format: str = "txt",
    download_images: bool = False,
    cookie: str | None = None,
) -> Path:
    """Export a single web extract (API ``to_dict`` shape) into one folder."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fmt = (report_format or "txt").strip().lower()
    page_name = "page.md" if fmt == "md" else "page.txt"
    text = report_text or str(payload.get("report") or "")
    (out_dir / page_name).write_text(text, encoding="utf-8")
    article = str(payload.get("article_text") or "")
    if article.strip():
        (out_dir / "article.txt").write_text(article.strip() + "\n", encoding="utf-8")
    final_url = str(payload.get("final_url") or payload.get("input_url") or "")
    imgs = list(payload.get("images") or [])
    if imgs:
        img_dir = out_dir / "images"
        img_dir.mkdir(exist_ok=True)
        index: list[dict[str, Any]] = []
        for ii, im in enumerate(imgs[:20], 1):
            if not isinstance(im, dict):
                continue
            iurl = str(im.get("url") or "")
            rec = {"index": ii, "url": iurl, "alt": im.get("alt", ""), "local_file": ""}
            if download_images and iurl:
                got = download_image_bytes(iurl, referer=final_url, cookie=cookie)
                if got:
                    raw, ext = got
                    fname = f"{ii:02d}{ext}"
                    (img_dir / fname).write_bytes(raw)
                    rec["local_file"] = f"images/{fname}"
            index.append(rec)
        _write_json(img_dir / "images_index.json", index)
    meta = {k: payload.get(k) for k in ("input_url", "final_url", "title", "fetch_engine", "methods")}
    meta["image_count"] = len(imgs)
    _write_json(out_dir / "meta.json", meta)
    (out_dir / "README.txt").write_text(
        f"单页导出\nURL: {final_url}\n标题: {payload.get('title', '')}\n",
        encoding="utf-8",
    )
    return out_dir
