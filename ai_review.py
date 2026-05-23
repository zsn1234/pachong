#!/usr/bin/env python3
"""
Human-in-the-loop review queue for borderline AI verdicts.
"""

from __future__ import annotations

from typing import Any

REVIEW_SCORE_LOW = 5.0


def _verdict_score(extra: dict[str, Any]) -> float | None:
    v = extra.get("ai_verdict")
    if isinstance(v, dict) and v.get("score") is not None:
        try:
            return float(v["score"])
        except (TypeError, ValueError):
            pass
    return None


def mark_pending_review(
    entry: Any,
    *,
    kind: str,
    score: float,
    reason: str,
    ai_min_score: float,
) -> None:
    extra = entry.extra if getattr(entry, "extra", None) is not None else {}
    if not isinstance(extra, dict):
        extra = {}
        entry.extra = extra
    extra["review"] = {
        "status": "pending",
        "kind": kind,
        "score": score,
        "reason": reason,
        "ai_min_score": ai_min_score,
    }
    entry.ok = False
    entry.error = f"待审核 · {kind} · {score:.1f} 分: {reason[:120]}"


def should_offer_review(score: float, ai_min_score: float) -> bool:
    return REVIEW_SCORE_LOW <= score < ai_min_score


def apply_text_ai_verdict(
    entry: Any,
    verdict: Any,
    *,
    ai_min_score: float,
    review_mode: bool,
) -> None:
    """Apply page text AI result; borderline → pending review instead of hard drop."""
    extra = entry.extra or {}
    if not isinstance(extra, dict):
        extra = {}
    extra["ai_verdict"] = verdict.__dict__
    entry.extra = extra

    if verdict.relevant:
        return

    score = float(verdict.score)
    if review_mode and should_offer_review(score, ai_min_score):
        mark_pending_review(
            entry,
            kind="text",
            score=score,
            reason=verdict.reason,
            ai_min_score=ai_min_score,
        )
        return

    entry.ok = False
    entry.error = f"AI 判定不相关（{score:.0f} 分）: {verdict.reason}"


def apply_image_ai_verdict(
    entry: Any,
    img_sum: Any,
    *,
    ai_min_score: float,
    review_mode: bool,
    text_was_relevant: bool = True,
) -> None:
    extra = entry.extra or {}
    if not isinstance(extra, dict):
        extra = {}
    extra["ai_image_verdict"] = {
        "relevant": img_sum.relevant,
        "score": img_sum.score,
        "reason": img_sum.reason,
        "checked": img_sum.checked,
        "per_image": img_sum.per_image,
    }
    entry.extra = extra

    if img_sum.relevant:
        return

    score = float(img_sum.score)
    if review_mode and text_was_relevant and should_offer_review(score, ai_min_score):
        mark_pending_review(
            entry,
            kind="image",
            score=score,
            reason=img_sum.reason,
            ai_min_score=ai_min_score,
        )
        return

    entry.ok = False
    entry.error = (
        f"AI 图片与主题不符（{score:.0f} 分，已检 {img_sum.checked} 张）: {img_sum.reason}"
    )


def build_review_queue(entries: list[Any]) -> list[dict[str, Any]]:
    """Items needing human review."""
    out: list[dict[str, Any]] = []
    for e in entries:
        extra = getattr(e, "extra", None) or {}
        rev = extra.get("review") if isinstance(extra, dict) else None
        if not isinstance(rev, dict) or rev.get("status") != "pending":
            continue
        excerpt = str(extra.get("article_text") or "")[:2500]
        if not excerpt:
            excerpt = (getattr(e, "report", "") or "")[:2500]
        out.append(
            {
                "index": getattr(e, "index", 0),
                "input_url": getattr(e, "input_url", ""),
                "final_url": getattr(e, "final_url", "") or getattr(e, "input_url", ""),
                "title": getattr(e, "title", ""),
                "kind": rev.get("kind", "text"),
                "score": rev.get("score"),
                "reason": rev.get("reason", ""),
                "error": getattr(e, "error", ""),
                "report_excerpt": excerpt,
                "ai_verdict": extra.get("ai_verdict"),
                "ai_image_verdict": extra.get("ai_image_verdict"),
            }
        )
    return out


def apply_review_decisions(
    entries: list[Any],
    decisions: dict[int, str],
) -> dict[str, int]:
    """
    decisions: {entry_index: "approve" | "reject"}
  Returns counts.
    """
    approved = rejected = 0
    for e in entries:
        idx = int(getattr(e, "index", 0))
        action = (decisions.get(idx) or "").strip().lower()
        extra = getattr(e, "extra", None) or {}
        rev = extra.get("review") if isinstance(extra, dict) else None
        if not isinstance(rev, dict) or rev.get("status") != "pending":
            continue
        if action == "approve":
            rev["status"] = "approved"
            e.ok = True
            e.error = ""
            approved += 1
        elif action == "reject":
            rev["status"] = "rejected"
            e.ok = False
            if not e.error:
                e.error = "审核拒绝"
            rejected += 1
    return {"approved": approved, "rejected": rejected, "pending": len(build_review_queue(entries))}


def format_review_report_section(queue: list[dict[str, Any]]) -> str:
    if not queue:
        return ""
    lines = [
        "",
        "=" * 72,
        f"【待人工审核】共 {len(queue)} 条（请在 Web 结果区操作 采纳/拒绝）",
        "",
    ]
    for item in queue:
        lines.append(
            f"[{item.get('index', 0):03d}] {item.get('kind')} · 分 {item.get('score')} · "
            f"{(item.get('title') or '')[:60]}"
        )
        lines.append(f"      {item.get('final_url') or item.get('input_url')}")
        lines.append(f"      {item.get('reason', '')[:100]}")
    return "\n".join(lines)
