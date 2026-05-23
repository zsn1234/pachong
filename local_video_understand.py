#!/usr/bin/env python3
"""
Understand a *local* video file with models (no Bilibili download).

Pipeline (pick modes):
  audio  — ffmpeg extracts audio → Whisper speech-to-text (if `whisper` CLI installed)
  vision — ffmpeg samples frames → Ollama vision model (e.g. llava, moondream)
  both   — run audio + vision, then Ollama text model merges into one summary

You must supply a video file you have rights to use. Obtain B站 videos only via official means;
this script does not fetch from the web.

Requirements (external):
  - ffmpeg on PATH: https://ffmpeg.org
  - Ollama running for vision/summary: ollama serve
  - Optional for audio: pip install openai-whisper  →  `whisper` on PATH
  - Vision: ollama pull llava  (or another vision model you pass with --vision-model)
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_OLLAMA = "http://127.0.0.1:11434"
DEFAULT_TEXT_MODEL = "llama3.2:1b"
DEFAULT_VISION_MODEL = "llava"


def parse_timestamp(text: str) -> float:
    """
    Parse 1:45, 01:02:03, or 105 / 105.5 (seconds).
    """
    s = text.strip()
    if not s:
        raise ValueError("empty timestamp")
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if len(parts) == 2:
        mi, sec = parts
        return int(mi) * 60 + float(sec)
    if len(parts) == 3:
        h, mi, sec = parts
        return int(h) * 3600 + int(mi) * 60 + float(sec)
    raise ValueError(f"cannot parse timestamp: {text!r}")


def format_timestamp(seconds: float) -> str:
    s = max(0.0, seconds)
    h = int(s // 3600)
    mi = int((s % 3600) // 60)
    sec = s % 60
    if h:
        return f"{h}:{mi:02d}:{sec:05.2f}".rstrip("0").rstrip(".")
    return f"{mi}:{int(sec):02d}" if sec == int(sec) else f"{mi}:{sec:05.2f}".rstrip("0").rstrip(".")


def require_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH. Install ffmpeg and retry.")
    return path


def run(cmd: list[str], *, cwd: Path | None = None) -> None:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr or p.stdout}")


def video_duration_seconds(video: Path, ffmpeg: str) -> float:
    cmd = [
        ffmpeg,
        "-i",
        str(video),
        "-hide_banner",
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    # Duration: 00:12:34.56 in stderr
    import re

    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or "")
    if not m:
        return 600.0
    h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mi * 60 + s


def extract_frame_at(video: Path, t_sec: float, out_path: Path, ffmpeg: str) -> Path:
    """Single frame at exact timestamp (seconds)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            ffmpeg,
            "-y",
            "-ss",
            f"{max(0.0, t_sec):.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_path),
        ]
    )
    if not out_path.is_file():
        raise RuntimeError(f"ffmpeg did not write frame at {t_sec}s")
    return out_path


def extract_frames(video: Path, out_dir: Path, count: int, ffmpeg: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = max(1.0, video_duration_seconds(video, ffmpeg))
    # Evenly spaced timestamps (skip first/last second)
    step = dur / (count + 1)
    paths: list[Path] = []
    for i in range(count):
        t = step * (i + 1)
        out = out_dir / f"frame_{i:02d}.jpg"
        run(
            [
                ffmpeg,
                "-y",
                "-ss",
                f"{t:.2f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out),
            ]
        )
        if out.is_file():
            paths.append(out)
    return paths


def extract_audio_wav(video: Path, wav: Path, ffmpeg: str) -> None:
    run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(video),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav),
        ]
    )


def _run_whisper(wav: Path, *, model: str, language: str, output_format: str) -> Path:
    whisper = shutil.which("whisper")
    if not whisper:
        raise RuntimeError(
            "Whisper CLI not found. Install: pip install openai-whisper  (then `whisper` on PATH)"
        )
    out_dir = wav.parent
    run(
        [
            whisper,
            str(wav),
            "--model",
            model,
            "--language",
            language,
            "--output_format",
            output_format,
            "--output_dir",
            str(out_dir),
        ]
    )
    out = out_dir / f"{wav.stem}.{output_format}"
    if not out.is_file():
        raise RuntimeError(f"Whisper did not produce {out}")
    return out


def whisper_transcribe(wav: Path, *, model: str, language: str) -> str:
    txt_path = _run_whisper(wav, model=model, language=language, output_format="txt")
    return txt_path.read_text(encoding="utf-8").strip()


def whisper_transcribe_segments(wav: Path, *, model: str, language: str) -> list[dict]:
    """Whisper JSON segments: start, end, text (seconds)."""
    json_path = _run_whisper(wav, model=model, language=language, output_format="json")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    segs = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(segs, list):
        return []
    return [x for x in segs if isinstance(x, dict)]


def segments_near_time(segments: list[dict], t_sec: float, window: float) -> list[str]:
    lines: list[str] = []
    for seg in segments:
        start = float(seg.get("start", 0))
        end = float(seg.get("end", start))
        if end < t_sec - window or start > t_sec + window:
            continue
        text = str(seg.get("text", "")).strip()
        if text:
            lines.append(f"[{format_timestamp(start)} → {format_timestamp(end)}] {text}")
    return lines


def ollama_chat(
    host: str,
    model: str,
    user_text: str,
    images_b64: list[str] | None,
    timeout: float,
) -> str:
    host = host.rstrip("/")
    url = f"{host}/api/chat"
    msg: dict = {"role": "user", "content": user_text}
    if images_b64:
        msg["images"] = images_b64
    payload = {"model": model, "messages": [msg], "stream": False}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    message = raw.get("message") or {}
    text = str(message.get("content", "")).strip()
    if not text:
        raise RuntimeError("Ollama chat returned empty content")
    return text


def ollama_generate(host: str, model: str, prompt: str, timeout: float) -> str:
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
        raise RuntimeError("Ollama generate returned empty response")
    return text


def b64_file(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def vision_describe_frames(
    frames: list[Path],
    *,
    host: str,
    vision_model: str,
    timeout: float,
    time_hint: str | None = None,
) -> str:
    if not frames:
        return ""
    images = [b64_file(p) for p in frames]
    when = f"（时刻约 {time_hint}）" if time_hint else ""
    prompt = (
        f"这是视频在某一时刻截取的画面{when}。请用中文描述：场景、人物、文字、动作、"
        "正在发生什么。不要编造画面里没有的内容。"
    )
    return ollama_chat(host, vision_model, prompt, images, timeout)


def merge_summary(
    *,
    host: str,
    text_model: str,
    title_hint: str,
    transcript: str | None,
    vision_notes: str | None,
    timeout: float,
) -> str:
    parts = [f"视频文件名/标题提示: {title_hint or '(无)'}", ""]
    if transcript:
        parts.extend(["【语音转写】", transcript, ""])
    if vision_notes:
        parts.extend(["【画面描述】", vision_notes, ""])
    if not transcript and not vision_notes:
        return "（无语音转写与画面描述，无法生成可靠摘要。请安装 Whisper 并/或拉取 Ollama 视觉模型。）"
    source = "\n".join(parts)
    prompt = (
        "根据下面的语音转写和/或画面描述，用中文写一段视频内容摘要：\n"
        "3-8 条要点 + 一两句总括；素材不足处请说明；不要编造。\n\n"
        f"{source}\n\n摘要："
    )
    return ollama_generate(host, text_model, prompt, timeout)


def collect_at_timestamp(
    video: Path,
    at: str,
    *,
    window: float = 6.0,
    whisper_model: str = "small",
    whisper_language: str = "Chinese",
    vision_model: str = DEFAULT_VISION_MODEL,
    text_model: str = DEFAULT_TEXT_MODEL,
    ollama_host: str = DEFAULT_OLLAMA,
    timeout: float = 300.0,
    use_vision: bool = True,
) -> tuple[str, str | None]:
    """What happened at one timestamp: frame at t + Whisper lines near t + short LLM answer.

    Returns (report_text, optional_jpeg_base64_for_web_preview).
    """
    video = video.resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")

    t_sec = parse_timestamp(at)
    ffmpeg = require_ffmpeg()
    dur = video_duration_seconds(video, ffmpeg)
    if t_sec > dur + 1:
        raise ValueError(f"timestamp {format_timestamp(t_sec)} exceeds video duration ~{format_timestamp(dur)}")

    label = format_timestamp(t_sec)
    frame_b64: str | None = None
    sections: list[str] = [
        "=== 时间点查询（本地视频）===",
        f"文件: {video.name}",
        f"时刻: {label} ({t_sec:.2f}s)",
        f"上下文窗口: ±{window}s",
        "",
    ]

    with tempfile.TemporaryDirectory(prefix="pachong_at_") as tmp:
        tmp_path = Path(tmp)
        speech_lines: list[str] = []
        try:
            wav = tmp_path / "audio.wav"
            sys.stderr.write("Extracting audio…\n")
            extract_audio_wav(video, wav, ffmpeg)
            sys.stderr.write("Whisper (JSON segments)…\n")
            segs = whisper_transcribe_segments(wav, model=whisper_model, language=whisper_language)
            speech_lines = segments_near_time(segs, t_sec, window)
        except Exception as e:
            sections.extend([f"=== 该时刻附近语音（失败）===", f"{type(e).__name__}: {e}", ""])

        if speech_lines:
            sections.extend(["=== 该时刻附近在说什么（Whisper）===", *speech_lines, ""])
        else:
            sections.extend(["=== 该时刻附近在说什么 ===", "(无匹配语音，可能静音或转写失败)", ""])

        vision_text = ""
        if use_vision:
            try:
                frame = tmp_path / "frame_at.jpg"
                sys.stderr.write(f"Frame at {label}…\n")
                extract_frame_at(video, t_sec, frame, ffmpeg)
                frame_b64 = b64_file(frame)
                vision_text = vision_describe_frames(
                    [frame],
                    host=ollama_host,
                    vision_model=vision_model,
                    timeout=timeout,
                    time_hint=label,
                )
                sections.extend(["=== 该时刻画面（视觉模型）===", vision_text, ""])
            except Exception as e:
                sections.extend([f"=== 该时刻画面（失败）===", f"{type(e).__name__}: {e}", ""])

        try:
            ctx = "\n".join(
                [
                    f"视频时刻: {label}",
                    "",
                    "附近语音:",
                    "\n".join(speech_lines) if speech_lines else "(无)",
                    "",
                    "该时刻画面:",
                    vision_text or "(无)",
                ]
            )
            prompt = (
                f"用户问：视频在 {label} 发生了什么？\n"
                "请仅根据下面材料用中文回答 3-5 句，不要编造。\n\n"
                f"{ctx}\n\n回答："
            )
            answer = ollama_generate(ollama_host, text_model, prompt, timeout)
            sections.extend(["=== 综合回答 ===", answer, ""])
        except Exception as e:
            sections.extend([f"=== 综合回答（Ollama 失败）===", f"{type(e).__name__}: {e}", ""])

    return "\n".join(sections).rstrip() + "\n", frame_b64


def collect_local_video_report(
    video: Path,
    *,
    mode: str = "both",
    frames: int = 6,
    whisper_model: str = "small",
    whisper_language: str = "Chinese",
    vision_model: str = DEFAULT_VISION_MODEL,
    text_model: str = DEFAULT_TEXT_MODEL,
    ollama_host: str = DEFAULT_OLLAMA,
    timeout: float = 300.0,
) -> str:
    """Analyze local video: Whisper + optional Ollama vision + text summary."""
    video = video.resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")

    ffmpeg = require_ffmpeg()
    transcript: str | None = None
    vision_notes: str | None = None
    sections: list[str] = [
        "=== 本地视频理解 ===",
        f"文件: {video.name}",
        f"模式: {mode}",
        "",
    ]

    with tempfile.TemporaryDirectory(prefix="pachong_vid_") as tmp:
        tmp_path = Path(tmp)
        if mode in ("audio", "both"):
            wav = tmp_path / "audio.wav"
            try:
                sys.stderr.write("Extracting audio (ffmpeg)…\n")
                extract_audio_wav(video, wav, ffmpeg)
                sys.stderr.write("Transcribing (Whisper)…\n")
                transcript = whisper_transcribe(
                    wav, model=whisper_model, language=whisper_language
                )
                sections.extend(["=== 语音转写 (Whisper) ===", transcript, ""])
            except Exception as e:
                sections.extend([f"=== 语音转写失败 ===", f"{type(e).__name__}: {e}", ""])

        if mode in ("vision", "both"):
            frame_dir = tmp_path / "frames"
            try:
                sys.stderr.write("Sampling frames (ffmpeg)…\n")
                frame_paths = extract_frames(video, frame_dir, max(1, frames), ffmpeg)
                sys.stderr.write(f"Vision model ({vision_model})…\n")
                vision_notes = vision_describe_frames(
                    frame_paths,
                    host=ollama_host,
                    vision_model=vision_model,
                    timeout=timeout,
                )
                sections.extend(["=== 画面描述 (Ollama vision) ===", vision_notes, ""])
            except Exception as e:
                sections.extend([f"=== 画面描述失败 ===", f"{type(e).__name__}: {e}", ""])

        try:
            sys.stderr.write("Final summary…\n")
            summary = merge_summary(
                host=ollama_host,
                text_model=text_model,
                title_hint=video.stem,
                transcript=transcript,
                vision_notes=vision_notes,
                timeout=timeout,
            )
            sections.extend(["=== 内容摘要 ===", summary, ""])
        except Exception as e:
            sections.extend(["=== 内容摘要失败 ===", f"{type(e).__name__}: {e}", ""])

    return "\n".join(sections).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Understand local video via Whisper (audio) and/or Ollama vision (frames)."
    )
    ap.add_argument("video", type=Path, help="Path to local .mp4 / .mkv / …")
    ap.add_argument(
        "--mode",
        choices=["audio", "vision", "both"],
        default="both",
        help="audio=Whisper only; vision=frame captions; both=merge",
    )
    ap.add_argument("--frames", type=int, default=6, help="Number of frames to sample")
    ap.add_argument("--whisper-model", default="small", help="Whisper model size (tiny/base/small/…)")
    ap.add_argument("--whisper-language", default="Chinese", help="Whisper language")
    ap.add_argument("--vision-model", default=DEFAULT_VISION_MODEL, help="Ollama vision model")
    ap.add_argument("--text-model", default=DEFAULT_TEXT_MODEL, help="Ollama text model for final summary")
    ap.add_argument("--ollama-host", default=DEFAULT_OLLAMA)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("-o", "--out", type=Path, default=None, help="Write report to file")
    ap.add_argument(
        "--at",
        metavar="TIME",
        default=None,
        help="Query one moment only, e.g. 1:45 or 105 (seconds). Uses frame at t + Whisper near t.",
    )
    ap.add_argument(
        "--window",
        type=float,
        default=6.0,
        help="Seconds before/after --at to include speech (default 6)",
    )
    ap.add_argument(
        "--no-vision-at",
        action="store_true",
        help="With --at: skip single-frame vision (speech only)",
    )
    args = ap.parse_args()

    video = args.video.resolve()
    if not video.is_file():
        print(f"Video not found: {video}", file=sys.stderr)
        return 2

    try:
        if args.at:
            report, _frame_b64 = collect_at_timestamp(
                video,
                args.at,
                window=args.window,
                whisper_model=args.whisper_model,
                whisper_language=args.whisper_language,
                vision_model=args.vision_model,
                text_model=args.text_model,
                ollama_host=args.ollama_host,
                timeout=args.timeout,
                use_vision=not args.no_vision_at,
            )
        else:
            report = collect_local_video_report(
                video,
                mode=args.mode,
                frames=args.frames,
                whisper_model=args.whisper_model,
                whisper_language=args.whisper_language,
                vision_model=args.vision_model,
                text_model=args.text_model,
                ollama_host=args.ollama_host,
                timeout=args.timeout,
            )
    except (RuntimeError, FileNotFoundError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
