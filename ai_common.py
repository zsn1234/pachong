#!/usr/bin/env python3
"""Shared Ollama helpers for AI-led crawl modules."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2:latest"


def ollama_generate_json(
    prompt: str,
    *,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Call Ollama generate and parse a JSON object from the response."""
    raw = ollama_generate_text(prompt, model=model, host=host, timeout=timeout)
    obj = parse_json_object(raw)
    if not obj:
        raise ValueError(f"模型未返回有效 JSON: {raw[:200]}")
    return obj


def ollama_generate_text(
    prompt: str,
    *,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    timeout: float = 90.0,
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


def parse_json_object(text: str) -> dict[str, Any]:
    t = (text or "").strip()
    if not t:
        return {}
    # fenced ```json ... ```
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S | re.I)
    if fence:
        try:
            obj = json.loads(fence.group(1))
            return obj if isinstance(obj, dict) else {}
        except json.JSONDecodeError:
            pass
    # first {...} block
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else {}
        except json.JSONDecodeError:
            pass
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}
