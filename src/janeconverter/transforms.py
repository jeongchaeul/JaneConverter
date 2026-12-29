"""Transform filter builders, subtitle escaping, validation, and concatenation helpers.

This module keeps FFmpeg filtergraph construction and the strict custom-filter
allowlist in one place so the converter can wire user transforms without
opening filtergraph injection, SSRF, or arbitrary file-read holes.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from typing import Iterable, Optional

from .constants import (
    SAFE_FFMPEG_PROTOCOLS,
    SUPPORTED_AUDIO_FORMATS,
    SUPPORTED_DEINTERLACE_MODES,
    SUPPORTED_ROTATIONS,
    SUPPORTED_WATERMARK_POSITIONS,
)

# Filters that can read arbitrary files, speak to network/socket endpoints, or
# execute external commands. Rejected before the regex pass so the error is
# explicit and works regardless of how the expression is punctuated.
_FORBIDDEN_FILTER_TOKENS = (
    "movie=",
    "amovie=",
    "http://",
    "https://",
    "ftp://",
    "file://",
    "pipe:",
    "subtitles=",
    "ass=",
    "sendcmd",
    "zmq",
)
_FORBIDDEN_FILTER_NAMES = {"movie", "amovie", "subtitles", "ass", "sendcmd", "zmq"}
_FORBIDDEN_FILTER_CHARS = (";", "|", "&", "`", "$", "\n", "\r", "\x00")
_FILTER_PART_RE = re.compile(r"^[a-zA-Z0-9_]+(?:=[^;|$`]+)?$")
_CROP_RE = re.compile(r"^(\d+):(\d+):(\d+):(\d+)$")


def escape_ffmpeg_subtitle_path(path: str) -> str:
    """Escape a filesystem path for FFmpeg's ``subtitles=`` filter.

    Windows drive-letter colons become ``C\\:/...`` because the filtergraph
    parser treats a bare colon as an option separator. Backslashes are
    normalised to forward slashes, and characters that delimit filter options
    or quoted strings are backslash-escaped.
    """
    if not path:
        return ""
    normalized = str(path).replace("\\", "/")
    escaped = []
    for char in normalized:
        if char in (":", "'", "[", "]", ",", ";", "="):
            escaped.append("\\" + char)
        else:
            escaped.append(char)
    return "".join(escaped)


def validate_custom_filter(expr: str, kind: str = "vf") -> str:
    """Validate a user supplied ``-vf``/``-af`` chain against a strict allowlist.

    Rejects filtergraph separators, shell metacharacters, newlines, and any
    protocol or file-reading filter URI. Each comma-separated filter segment
    must be a simple ``name`` or ``name=arguments`` token.
    """
    if expr is None:
        return ""
    text = str(expr).strip()
    if not text:
        return ""

    lowered = text.lower()
    for char in _FORBIDDEN_FILTER_CHARS:
        if char in text:
            display = "newline" if char in ("\n", "\r") else repr(char)
            raise ValueError(
                f"Invalid custom {kind} filter: forbidden character {display} is not allowed."
            )
    for token in _FORBIDDEN_FILTER_TOKENS:
        if token in lowered:
            raise ValueError(
                f"Invalid custom {kind} filter: '{token}' is not allowed (file and protocol access is blocked)."
            )

    parts = [part.strip() for part in text.split(",")]
    if any(not part for part in parts):
        raise ValueError(f"Invalid custom {kind} filter: empty filter segment is not allowed.")
    for part in parts:
        if not _FILTER_PART_RE.match(part):
            raise ValueError(
                f"Invalid custom {kind} filter segment '{part}'. Expected name or name=arguments."
            )
        name = part.split("=", 1)[0].lower()
        if name in _FORBIDDEN_FILTER_NAMES:
            raise ValueError(
                f"Invalid custom {kind} filter: filter '{name}' is not allowed."
            )
    return text


def detect_crop_box(input_path: str) -> Optional[str]:
    """Run FFmpeg's cropdetect on a sample of frames and return ``W:H:X:Y``.

    Returns ``None`` when the crop cannot be detected or FFmpeg is unavailable.
    """
    if not input_path or not os.path.isfile(input_path):
        return None
    try:
        from .binaries import get_ffmpeg_binary

        ffmpeg_bin = get_ffmpeg_binary()
    except Exception:
        return None
    if not ffmpeg_bin:
        return None
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "info",
        "-protocol_whitelist",
        SAFE_FFMPEG_PROTOCOLS,
        "-i",
        input_path,
        "-vf",
        "cropdetect=24:16:0",
        "-frames:v",
        "120",
        "-f",
        "null",
        "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    stderr = res.stderr.decode("utf-8", errors="replace") if res.stderr else ""
    matches = re.findall(r"crop=(\d+:\d+:\d+:\d+)", stderr)
    return matches[-1] if matches else None


def _validate_crop_value(crop: str) -> str:
    text = str(crop).strip()
    match = _CROP_RE.match(text)
    if not match:
        raise ValueError(
            f"Invalid crop '{crop}'. Expected W:H:X:Y with positive integers, for example 1920:1080:0:0."
        )
    width, height, x_pos, y_pos = (int(value) for value in match.groups())
    if width <= 0 or height <= 0 or x_pos < 0 or y_pos < 0:
        raise ValueError(
            f"Invalid crop '{crop}'. Width and height must be positive and X/Y must be non-negative."
        )
    return f"{width}:{height}:{x_pos}:{y_pos}"


def build_video_transform_filters(
    crop: Optional[str] = None,
    rotate: Optional[str] = None,
    deinterlace: Optional[str] = None,
    subtitle_burn_path: Optional[str] = None,
    custom_vf: Optional[str] = None,
    input_path: Optional[str] = None,
) -> list[str]:
    """Build the ordered video filter chain for user requested transforms."""
    filters: list[str] = []

    deint = str(deinterlace or "off").strip().lower()
    if deint not in SUPPORTED_DEINTERLACE_MODES:
        raise ValueError(
            f"Unsupported deinterlace mode '{deinterlace}'. Choose from: {', '.join(sorted(SUPPORTED_DEINTERLACE_MODES))}."
        )
    if deint == "yadif":
        filters.append("yadif=mode=0:parity=-1:deint=0")
    elif deint == "bwdif":
        filters.append("bwdif=mode=0:parity=-1:deint=0")

    if crop is not None and str(crop).strip() and str(crop).strip().lower() != "none":
        crop_text = str(crop).strip()
        if crop_text.lower() == "auto":
            detected = detect_crop_box(input_path) if input_path else None
            if detected:
                filters.append(f"crop={_validate_crop_value(detected)}")
        else:
            filters.append(f"crop={_validate_crop_value(crop_text)}")

    rotation = str(rotate or "none").strip().lower()
    if rotation not in SUPPORTED_ROTATIONS:
        raise ValueError(
            f"Unsupported rotation '{rotate}'. Choose from: {', '.join(sorted(SUPPORTED_ROTATIONS))}."
        )
    if rotation == "90":
        filters.append("transpose=1")
    elif rotation == "180":
        filters.append("transpose=1,transpose=1")
    elif rotation == "270":
        filters.append("transpose=2")
    elif rotation == "hflip":
        filters.append("hflip")
    elif rotation == "vflip":
        filters.append("vflip")

    if subtitle_burn_path:
        filters.append(f"subtitles='{escape_ffmpeg_subtitle_path(subtitle_burn_path)}'")

    if custom_vf is not None and str(custom_vf).strip():
        validated = validate_custom_filter(str(custom_vf), "vf")
        if validated:
            filters.append(validated)

    return filters


def watermark_overlay_expr(position: str) -> str:
    """Return an FFmpeg ``overlay=`` expression for a watermark position."""
    pos = str(position or "bottom-right").strip().lower()
    if pos not in SUPPORTED_WATERMARK_POSITIONS:
        raise ValueError(
            f"Unsupported watermark position '{position}'. Choose from: {', '.join(sorted(SUPPORTED_WATERMARK_POSITIONS))}."
        )
    if pos == "top-left":
        return "overlay=16:16"
    if pos == "top-right":
        return "overlay=W-w-16:16"
    if pos == "bottom-left":
        return "overlay=16:H-h-16"
    if pos == "center":
        return "overlay=(W-w)/2:(H-h)/2"
    return "overlay=W-w-16:H-h-16"


def _escape_concat_path(path: str) -> str:
    """Escape a path for the FFmpeg concat demuxer list syntax."""
    normalized = os.path.abspath(path).replace("\\", "/")
    return normalized.replace("'", "'\\''")


def _concat_filter_args(input_paths: list[str], output_path: str, target_format: str) -> list[str]:
    from .binaries import get_ffmpeg_binary

    count = len(input_paths)
    is_audio_target = target_format in SUPPORTED_AUDIO_FORMATS
    cmd = [get_ffmpeg_binary(), "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
    for path in input_paths:
        cmd.extend(["-i", path])
    if is_audio_target:
        inputs = "".join(f"[{index}:a:0]" for index in range(count))
        cmd.extend([
            "-filter_complex",
            f"{inputs}concat=n={count}:v=0:a=1[aout]",
            "-map", "[aout]",
            "-vn",
        ])
        if target_format == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
        elif target_format == "wav":
            cmd.extend(["-c:a", "pcm_s24le"])
        elif target_format == "flac":
            cmd.extend(["-c:a", "flac"])
        elif target_format in ("aac", "m4a"):
            cmd.extend(["-c:a", "aac", "-b:a", "256k"])
        elif target_format == "ogg":
            cmd.extend(["-c:a", "libvorbis", "-q:a", "7"])
        elif target_format == "opus":
            cmd.extend(["-c:a", "libopus", "-b:a", "256k"])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "256k"])
    else:
        inputs = "".join(f"[{index}:v:0][{index}:a:0]" for index in range(count))
        cmd.extend([
            "-filter_complex",
            f"{inputs}concat=n={count}:v=1:a=1[vout][aout]",
            "-map", "[vout]",
            "-map", "[aout]",
        ])
        if target_format == "webm":
            cmd.extend(["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-c:a", "libopus"])
        else:
            cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac"])
    cmd.extend(["-threads", "0", output_path])
    return cmd


def concat_media_files(
    input_paths: Iterable[str],
    output_path: str,
    target_format: Optional[str] = None,
    timeout: float = 1800.0,
) -> str:
    """Concatenate media files, trying lossless demuxer copy before re-encoding."""
    paths = [str(path) for path in (input_paths or [])]
    if len(paths) < 2:
        raise ValueError("At least two input files are required for concatenation.")
    missing = [path for path in paths if not path or not os.path.isfile(path)]
    if missing:
        raise ValueError(f"Concat input file not found: {missing[0]}")
    if not output_path:
        raise ValueError("An output path is required for concatenation.")

    output_dir = os.path.dirname(os.path.abspath(output_path))
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    resolved_target = str(target_format or "").strip().lower().lstrip(".")
    if not resolved_target:
        resolved_target = os.path.splitext(output_path)[1].lower().lstrip(".")
    if not os.path.splitext(output_path)[1] and resolved_target:
        output_path = f"{output_path}.{resolved_target}"

    from .binaries import get_ffmpeg_binary

    ffmpeg_bin = get_ffmpeg_binary()
    list_fd, list_path = tempfile.mkstemp(prefix=".janeconverter-concat-", suffix=".txt", dir=output_dir or None)
    try:
        with os.fdopen(list_fd, "w", encoding="utf-8") as handle:
            for path in paths:
                handle.write(f"file '{_escape_concat_path(path)}'\n")
        copy_cmd = [
            ffmpeg_bin,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            list_path,
            "-c",
            "copy",
            output_path,
        ]
        copy_res = subprocess.run(
            copy_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if copy_res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
            return os.path.abspath(output_path)

        filter_cmd = _concat_filter_args(paths, output_path, resolved_target)
        filter_res = subprocess.run(
            filter_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if filter_res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
            return os.path.abspath(output_path)
        detail = (filter_res.stderr or copy_res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg concat failed: {detail or 'unknown error'}")
    finally:
        try:
            os.remove(list_path)
        except OSError:
            pass
