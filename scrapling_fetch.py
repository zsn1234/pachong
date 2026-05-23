#!/usr/bin/env python3
"""
Scrapling-backed HTTP fetch for pachong (optional dependency).

Modes:
  auto      — scrapling Fetcher (curl_cffi) → urllib fallback
  scrapling — static Fetcher only
  urllib    — legacy stdlib
  dynamic   — Playwright DynamicFetcher (SPA)
  stealth   — StealthyFetcher (anti-bot / Cloudflare)
"""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def _encode_request_url(url: str) -> str:
    import urllib.parse

    p = urllib.parse.urlsplit(url.strip())
    path = urllib.parse.quote(p.path, safe="/%")
    if p.query:
        pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        query = urllib.parse.urlencode(pairs, encoding="utf-8", errors="strict")
    else:
        query = ""
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, query, p.fragment))

FETCH_MODES = ("auto", "scrapling", "urllib", "dynamic", "stealth")


@dataclass
class FetchConfig:
    mode: str = "auto"
    timeout: float = 25.0
    max_bytes: int = 2_500_000
    dynamic_fallback: bool = False
    min_body_for_fallback: int = 200


@dataclass
class FetchResult:
    final_url: str
    html: str
    engine: str = "urllib"
    notes: list[str] = field(default_factory=list)


def scrapling_available() -> bool:
    try:
        import scrapling  # noqa: F401

        return True
    except ImportError:
        return False


def scrapling_fetchers_available() -> bool:
    try:
        from scrapling.fetchers import Fetcher  # noqa: F401

        return True
    except ImportError:
        return False


def _cookie_dict(cookie: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not cookie or not cookie.strip():
        return out
    for part in cookie.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        out[k.strip()] = v.strip()
    return out


def _urllib_fetch(
    url: str,
    cookie: str | None,
    *,
    timeout: float,
    max_bytes: int,
) -> FetchResult:
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()
    safe_url = _encode_request_url(url)
    req = urllib.request.Request(safe_url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final = resp.geturl()
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        charset = "utf-8"
        if "charset=" in str(resp.headers.get("Content-Type", "")):
            m = re.search(
                r"charset=([^\s;]+)",
                str(resp.headers.get("Content-Type", "")),
                re.I,
            )
            if m:
                charset = m.group(1).strip('"')
        try:
            html = raw.decode(charset, errors="replace")
        except LookupError:
            html = raw.decode("utf-8", errors="replace")
        return FetchResult(final_url=final, html=html, engine="urllib")


def _scrapling_static_fetch(
    url: str,
    cookie: str | None,
    *,
    timeout: float,
    max_bytes: int,
) -> FetchResult:
    from scrapling.fetchers import Fetcher

    cookies = _cookie_dict(cookie)
    headers = {
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    timeout_ms = max(5000, int(timeout * 1000))
    resp = Fetcher.get(
        url,
        timeout=timeout_ms,
        headers=headers,
        cookies=cookies or None,
    )
    if resp.status >= 400:
        raise urllib.error.HTTPError(
            url, resp.status, resp.reason or "", resp.headers, None, None
        )
    html = str(resp.html_content)
    if len(html.encode("utf-8", errors="ignore")) > max_bytes:
        html = html.encode("utf-8", errors="ignore")[:max_bytes].decode(
            "utf-8", errors="replace"
        )
    final = getattr(resp, "url", None) or url
    return FetchResult(final_url=str(final), html=html, engine="scrapling-static")


def _scrapling_browser_fetch(
    url: str,
    cookie: str | None,
    *,
    timeout: float,
    max_bytes: int,
    stealth: bool = False,
) -> FetchResult:
    cookies = _cookie_dict(cookie)
    timeout_ms = max(15000, int(timeout * 1000))
    kwargs: dict = {
        "headless": True,
        "network_idle": True,
        "timeout": timeout_ms,
        "load_dom": True,
    }
    if cookies:
        kwargs["cookies"] = cookies
    if stealth:
        from scrapling.fetchers import StealthyFetcher

        kwargs["solve_cloudflare"] = True
        resp = StealthyFetcher.fetch(url, **kwargs)
        engine = "scrapling-stealth"
    else:
        from scrapling.fetchers import DynamicFetcher

        resp = DynamicFetcher.fetch(url, **kwargs)
        engine = "scrapling-dynamic"

    if resp.status >= 400:
        raise urllib.error.HTTPError(
            url, resp.status, resp.reason or "", resp.headers, None, None
        )
    html = str(resp.html_content)
    if len(html.encode("utf-8", errors="ignore")) > max_bytes:
        html = html.encode("utf-8", errors="ignore")[:max_bytes].decode(
            "utf-8", errors="replace"
        )
    final = getattr(resp, "url", None) or url
    return FetchResult(final_url=str(final), html=html, engine=engine)


def fetch_page_html(
    url: str,
    cookie: str | None = None,
    config: FetchConfig | None = None,
) -> FetchResult:
    """Fetch page HTML with configured engine chain."""
    cfg = config or FetchConfig()
    mode = (cfg.mode or "auto").strip().lower()
    if mode not in FETCH_MODES:
        mode = "auto"

    notes: list[str] = []
    last_err: Exception | None = None

    if mode in ("auto", "scrapling"):
        if scrapling_fetchers_available():
            try:
                r = _scrapling_static_fetch(
                    url, cookie, timeout=cfg.timeout, max_bytes=cfg.max_bytes
                )
                r.notes = notes
                return r
            except Exception as e:
                last_err = e
                notes.append(f"scrapling-static: {e}")
        elif mode == "scrapling":
            last_err = ImportError(
                "未安装 scrapling[fetchers]，请: pip install scrapling[fetchers]"
            )

    if mode in ("auto", "urllib", "scrapling"):
        try:
            r = _urllib_fetch(url, cookie, timeout=cfg.timeout, max_bytes=cfg.max_bytes)
            r.engine = "urllib" if mode == "auto" and notes else r.engine
            r.notes = notes + ([f"fallback: {last_err}"] if notes and last_err else [])
            return r
        except Exception as e:
            last_err = e

    if mode == "dynamic":
        if not scrapling_fetchers_available():
            raise ImportError("需要 pip install scrapling[fetchers] 与 scrapling install")
        r = _scrapling_browser_fetch(
            url, cookie, timeout=cfg.timeout, max_bytes=cfg.max_bytes, stealth=False
        )
        r.notes = notes
        return r

    if mode == "stealth":
        if not scrapling_fetchers_available():
            raise ImportError("需要 pip install scrapling[fetchers] 与 scrapling install")
        r = _scrapling_browser_fetch(
            url, cookie, timeout=cfg.timeout, max_bytes=cfg.max_bytes, stealth=True
        )
        r.notes = notes
        return r

    raise RuntimeError(f"页面抓取失败: {last_err or 'unknown'}")
