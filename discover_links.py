#!/usr/bin/env python3
"""
Step 1: expand seed *hub* URLs into article/video links for batch_links.py.

Reads hub/list/tag pages from seeds/hubs/*.txt, fetches HTML, extracts in-site
content links, writes seeds/discovered/*.txt.

  python discover_links.py seeds/hubs/master_hubs.txt -o seeds/discovered/all_links.txt
  python discover_links.py seeds/hubs/platforms/csdn.txt --limit-per-hub 80
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from batch_links import parse_urls_from_file, parse_urls_from_text
from web_page_extract import fetch_url

try:
    from bs4 import BeautifulSoup

    _HAS_BS4 = True
except ImportError:
    BeautifulSoup = None  # type: ignore
    _HAS_BS4 = False

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.I)

# Fallback: URLs embedded in JSON/scripts when <a> tags are missing (search / SPA)
_EMBEDDED_URL_RES: list[tuple[str, re.Pattern[str]]] = [
    (
        "csdn_article",
        re.compile(
            r"https://blog\.csdn\.net/[\w-]+/article/details/\d+",
            re.I,
        ),
    ),
    ("juejin_post", re.compile(r"https://juejin\.cn/post/\d+", re.I)),
    (
        "bilibili_video",
        re.compile(r"https://www\.bilibili\.com/video/BV[0-9A-Za-z]{10}", re.I),
    ),
    ("bilibili_read", re.compile(r"https://www\.bilibili\.com/read/cv\d+", re.I)),
    (
        "zhihu_zhuanlan",
        re.compile(r"https://zhuanlan\.zhihu\.com/p/\d+", re.I),
    ),
]


@dataclass(frozen=True)
class LinkProfile:
    """Which URLs count as extractable content on a host."""

    id: str
    host_suffixes: tuple[str, ...]
    path_pattern: re.Pattern[str]

    def matches(self, url: str) -> bool:
        try:
            p = urllib.parse.urlparse(url)
        except ValueError:
            return False
        host = (p.hostname or "").lower()
        if not host:
            return False
        if not any(host == s or host.endswith("." + s) for s in self.host_suffixes):
            return False
        path = p.path or "/"
        return bool(self.path_pattern.search(path))


# Content-link patterns per platform (extend as needed)
PROFILES: list[LinkProfile] = [
    LinkProfile("csdn_article", ("blog.csdn.net",), re.compile(r"/article/details/\d+", re.I)),
    LinkProfile("juejin_post", ("juejin.cn",), re.compile(r"/post/\d+", re.I)),
    LinkProfile(
        "segmentfault_post",
        ("segmentfault.com",),
        re.compile(r"/a/\d+|/article/", re.I),
    ),
    LinkProfile("oschina_blog", ("my.oschina.net",), re.compile(r"/u/\d+/blog/", re.I)),
    LinkProfile(
        "zhihu_zhuanlan",
        ("zhuanlan.zhihu.com",),
        re.compile(r"/p/\d+", re.I),
    ),
    LinkProfile(
        "zhihu_question",
        ("www.zhihu.com",),
        re.compile(r"/question/\d+", re.I),
    ),
    LinkProfile(
        "bilibili_video",
        ("www.bilibili.com", "bilibili.com"),
        re.compile(r"/video/(BV|av)", re.I),
    ),
    LinkProfile(
        "bilibili_read",
        ("www.bilibili.com", "bilibili.com"),
        re.compile(r"/read/cv\d+", re.I),
    ),
    LinkProfile(
        "github_repo",
        ("github.com",),
        re.compile(r"^/[^/]+/[^/]+/?$", re.I),
    ),
    LinkProfile(
        "github_wiki",
        ("github.com",),
        re.compile(r"^/[^/]+/[^/]+/wiki", re.I),
    ),
    LinkProfile("leetcode_problem", ("leetcode.cn",), re.compile(r"/problems/", re.I)),
    LinkProfile("nowcoder_discuss", ("www.nowcoder.com",), re.compile(r"/discuss/", re.I)),
    LinkProfile(
        "ruanyifeng_blog",
        ("www.ruanyifeng.com",),
        re.compile(r"/blog/", re.I),
    ),
    LinkProfile(
        "runoob_tutorial",
        ("www.runoob.com",),
        re.compile(r"/(python|java|javascript|go|sql|c|cpp)/", re.I),
    ),
]

# Hub host → only emit links matching these profile ids (empty = any profile)
HUB_FILTER: dict[str, tuple[str, ...]] = {
    "blog.csdn.net": ("csdn_article",),
    "www.csdn.net": ("csdn_article",),
    "juejin.cn": ("juejin_post",),
    "segmentfault.com": ("segmentfault_post",),
    "zhihu.com": ("zhihu_zhuanlan", "zhihu_question"),
    "zhuanlan.zhihu.com": ("zhihu_zhuanlan",),
    "www.bilibili.com": ("bilibili_video", "bilibili_read"),
    "bilibili.com": ("bilibili_video", "bilibili_read"),
    "github.com": ("github_repo", "github_wiki"),
    "leetcode.cn": ("leetcode_problem",),
    "www.nowcoder.com": ("nowcoder_discuss",),
}


def _profile_ids_for_hub(hub_url: str) -> tuple[str, ...] | None:
    host = (urllib.parse.urlparse(hub_url).hostname or "").lower()
    for suffix, ids in HUB_FILTER.items():
        if host == suffix or host.endswith("." + suffix):
            return ids
    return None


def _abs_url(base: str, href: str) -> str:
    h = (href or "").strip()
    if not h or h.startswith("#") or h.lower().startswith(("javascript:", "mailto:")):
        return ""
    return urllib.parse.urljoin(base, h)


def _normalize_content_url(url: str) -> str:
    """Strip tracking query; keep canonical path."""
    try:
        p = urllib.parse.urlparse(url)
    except ValueError:
        return url
    scheme = p.scheme or "https"
    netloc = p.netloc
    path = p.path or "/"
    # drop fragment
    return urllib.parse.urlunparse((scheme, netloc, path, "", "", ""))


def extract_links_from_html(html: str, base_url: str) -> list[str]:
    return [u for u, _ in extract_labeled_links_from_html(html, base_url)]


def extract_labeled_links_from_html(html: str, base_url: str) -> list[tuple[str, str]]:
    """Return (absolute_url, anchor_text) pairs."""
    found: list[tuple[str, str]] = []
    if _HAS_BS4 and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            u = _abs_url(base_url, a.get("href") or "")
            if not u:
                continue
            label = a.get_text(" ", strip=True) or ""
            found.append((u, label))
    else:
        for m in _HREF_RE.finditer(html):
            u = _abs_url(base_url, m.group(1))
            if u:
                found.append((u, ""))
    return found


def filter_labeled_content_links(
    pairs: list[tuple[str, str]],
    *,
    hub_url: str,
    allowed_profile_ids: tuple[str, ...] | None = None,
) -> list[tuple[str, str]]:
    """Keep content URLs; merge duplicate URLs keeping longest anchor label."""
    hub_ids = allowed_profile_ids if allowed_profile_ids is not None else _profile_ids_for_hub(hub_url)
    profile_by_id = {p.id: p for p in PROFILES}
    allowed = (
        [profile_by_id[i] for i in hub_ids if i in profile_by_id]
        if hub_ids
        else list(PROFILES)
    )
    best: dict[str, str] = {}
    for raw, label in pairs:
        u = _normalize_content_url(raw)
        if not u.startswith("http"):
            continue
        if not any(p.matches(u) for p in allowed):
            continue
        prev = best.get(u, "")
        if len(label) > len(prev):
            best[u] = label
    return [(u, best[u]) for u in best]


def filter_content_links(
    urls: list[str],
    *,
    hub_url: str,
    allowed_profile_ids: tuple[str, ...] | None = None,
) -> list[str]:
    hub_ids = allowed_profile_ids if allowed_profile_ids is not None else _profile_ids_for_hub(hub_url)
    profile_by_id = {p.id: p for p in PROFILES}
    allowed = (
        [profile_by_id[i] for i in hub_ids if i in profile_by_id]
        if hub_ids
        else list(PROFILES)
    )
    out: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        u = _normalize_content_url(raw)
        if not u.startswith("http"):
            continue
        if not any(p.matches(u) for p in allowed):
            continue
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out


def discover_from_hub(
    hub_url: str,
    cookie: str | None,
    *,
    limit: int = 100,
    sleep_s: float = 0.3,
) -> tuple[list[str], str | None]:
    labeled, err = discover_labeled_from_hub(
        hub_url, cookie, limit=limit, sleep_s=sleep_s
    )
    if err:
        return [], err
    return [u for u, _ in labeled], None


def _embedded_content_pairs(html: str, hub_url: str) -> list[tuple[str, str]]:
    hub_ids = _profile_ids_for_hub(hub_url)
    profile_by_id = {p.id: p for p in PROFILES}
    allowed_ids = set(hub_ids) if hub_ids else {p.id for p in PROFILES}
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pid, pattern in _EMBEDDED_URL_RES:
        if pid not in allowed_ids:
            continue
        for m in pattern.finditer(html):
            u = _normalize_content_url(m.group(0))
            if u and u not in seen:
                seen.add(u)
                out.append((u, ""))
    return out


def discover_labeled_from_hub(
    hub_url: str,
    cookie: str | None,
    *,
    limit: int = 100,
    sleep_s: float = 0.3,
) -> tuple[list[tuple[str, str]], str | None]:
    try:
        final, html = fetch_url(hub_url, cookie)
    except Exception as e:
        return [], str(e)
    raw = extract_labeled_links_from_html(html, final)
    raw.extend(_embedded_content_pairs(html, hub_url))
    content = filter_labeled_content_links(raw, hub_url=hub_url)
    if sleep_s > 0:
        time.sleep(sleep_s)
    return content[:limit], None


def discover_from_seed_file(
    seed_path: Path,
    cookie: str | None,
    *,
    limit_per_hub: int = 80,
    sleep_s: float = 0.4,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[str], list[str]]:
    hubs = parse_urls_from_file(seed_path)
    all_links: list[str] = []
    seen: set[str] = set()
    errors: list[str] = []

    for i, hub in enumerate(hubs, 1):
        if on_progress:
            on_progress(i, len(hubs), hub)
        links, err = discover_from_hub(
            hub,
            cookie,
            limit=limit_per_hub,
            sleep_s=sleep_s,
        )
        if err:
            errors.append(f"{hub} → {err}")
        for u in links:
            if u not in seen:
                seen.add(u)
                all_links.append(u)

    return all_links, errors


def write_links_file(path: Path, links: list[str], *, header: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if header:
        lines.append(f"# {header}")
    lines.append(f"# 共 {len(links)} 条内容链接，供 batch_links.py 使用")
    lines.append("")
    lines.extend(links)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="从种子 hub 页发现内容链接，输出到 discovered/")
    ap.add_argument(
        "seeds",
        type=Path,
        nargs="?",
        default=Path(__file__).parent / "seeds" / "hubs" / "master_hubs.txt",
        help="种子 hub 列表（默认 seeds/hubs/master_hubs.txt）",
    )
    ap.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="输出链接文件（默认 seeds/discovered/<种子名>_links.txt）",
    )
    ap.add_argument("--limit-per-hub", type=int, default=80, help="每个 hub 最多保留链接数")
    ap.add_argument("--sleep", type=float, default=0.4, help="每个 hub 请求后休眠秒数")
    ap.add_argument("--cookie", default=None, help="Cookie（可选）")
    args = ap.parse_args()

    if not args.seeds.is_file():
        print(f"种子文件不存在: {args.seeds}", file=sys.stderr)
        return 2

    if not _HAS_BS4:
        print("建议安装 beautifulsoup4: pip install beautifulsoup4", file=sys.stderr)

    from bilibili_video_copy import resolve_cookie_header

    cookie_file = Path(__file__).parent / "cookie.txt"
    cookie_hdr = resolve_cookie_header(
        args.cookie,
        cookie_file if cookie_file.is_file() else None,
    )

    def progress(i: int, total: int, url: str) -> None:
        print(f"[{i}/{total}] hub {url[:70]}", file=sys.stderr)

    links, errors = discover_from_seed_file(
        args.seeds,
        cookie_hdr,
        limit_per_hub=max(10, args.limit_per_hub),
        sleep_s=max(0.0, args.sleep),
        on_progress=progress,
    )

    out = args.out
    if out is None:
        out = (
            Path(__file__).parent
            / "seeds"
            / "discovered"
            / f"{args.seeds.stem}_links.txt"
        )

    write_links_file(
        out,
        links,
        header=f"discovered from {args.seeds.name}",
    )
    print(f"发现 {len(links)} 条内容链接 → {out}", file=sys.stderr)
    if errors:
        print(f"警告: {len(errors)} 个 hub 抓取失败", file=sys.stderr)
        for e in errors[:10]:
            print(f"  {e}", file=sys.stderr)
    return 0 if links else 1


if __name__ == "__main__":
    raise SystemExit(main())
