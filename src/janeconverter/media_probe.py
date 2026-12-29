"""
Media probing and validation subsystem for JaneConverter.
Provides stream analysis, duration extraction, and format integrity verification.
"""

from __future__ import annotations

import json
import os
import subprocess
import unicodedata
from typing import Any, Dict, Optional

from .binaries import get_ffprobe_binary
from .constants import (
    SAFE_FFMPEG_PROTOCOLS,
    SUPPORTED_AUDIO_FORMATS,
    SUPPORTED_IMAGE_FORMATS,
    SUPPORTED_SUBTITLE_FORMATS,
    SUPPORTED_VIDEO_FORMATS,
    parse_time_offset_seconds,
)
from .recovery import OutputIntent

import threading

_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE: Dict[tuple, Dict[str, Any]] = {}
_DURATION_CACHE: Dict[tuple, float] = {}
_MAX_PROBE_CACHE_ENTRIES = 64

def probe_media_duration(input_path: str) -> Optional[float]:
    """
    Returns the duration of the media in seconds via ffprobe, or None if it cannot be determined.
    """
    if not input_path or not os.path.exists(input_path):
        return None
    try:
        st = os.stat(input_path)
        cache_key = (os.path.abspath(input_path), st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _PROBE_CACHE_LOCK:
            if cache_key in _DURATION_CACHE:
                return _DURATION_CACHE[cache_key]
            cached = _PROBE_CACHE.get(cache_key)
            if cached:
                dur_str = cached.get("format", {}).get("duration")
                if not dur_str:
                    dur_str = next((s.get("duration") for s in cached.get("streams", []) if s.get("duration")), None)
                if dur_str:
                    try:
                        val = float(dur_str)
                        _DURATION_CACHE[cache_key] = val
                        return val
                    except (ValueError, TypeError):
                        pass
    try:
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        probe_cmd = [get_ffprobe_binary(), "-v", "error"]
        if input_path.startswith(("http://", "https://")):
            probe_cmd.extend(["-protocol_whitelist", "http,https,tcp,tls,crypto"])
        else:
            probe_cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
        probe_cmd.extend(["-show_entries", "format=duration:stream=duration", "-of", "default=noprint_wrappers=1:nokey=1", input_path])
        res = subprocess.run(
            probe_cmd,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=15.0, creationflags=no_window
        )
        if res.returncode == 0 and res.stdout.strip():
            for line in res.stdout.strip().splitlines():
                line = line.strip()
                if not line or line.upper() == "N/A":
                    continue
                try:
                    val = float(line)
                    if val > 0:
                        if cache_key is not None:
                            with _PROBE_CACHE_LOCK:
                                if len(_DURATION_CACHE) >= _MAX_PROBE_CACHE_ENTRIES:
                                    _DURATION_CACHE.pop(next(iter(_DURATION_CACHE)))
                                _DURATION_CACHE[cache_key] = val
                        return val
                except (ValueError, TypeError):
                    continue
    except (subprocess.SubprocessError, ValueError, OSError):
        pass
    return None

def is_html_document(file_path: str) -> bool:
    """Detect whether a file is an HTML document or web challenge payload rather than media."""
    if not file_path or not os.path.isfile(file_path):
        return False
    try:
        with open(file_path, "rb") as f:
            header = f.read(2048).lower()
        if b"<!doctype html" in header or b"<html" in header:
            return True
        if b"<head" in header and b"</html>" in header:
            return True
        if b"cloudflare" in header and (
            b"attention required" in header
            or b"just a moment" in header
            or b"access denied" in header
        ):
            return True
    except OSError:
        pass
    return False


def probe_media_streams(input_path: str) -> Optional[Dict[str, Any]]:
    """
    Returns media information (format and streams) via ffprobe as a parsed dict,
    or None if probing fails or the input is invalid.
    """
    if not input_path or not os.path.exists(input_path):
        return None
    try:
        st = os.stat(input_path)
        cache_key = (os.path.abspath(input_path), st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _PROBE_CACHE_LOCK:
            if cache_key in _PROBE_CACHE:
                return _PROBE_CACHE[cache_key]
    if is_html_document(input_path):
        return None

    try:
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        info_cmd = [
            get_ffprobe_binary(),
            "-v", "error",
        ]
        info_cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
        info_cmd.extend([
            "-show_format",
            "-show_streams",
            "-of", "json",
            input_path,
        ])
        res = subprocess.run(
            info_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            creationflags=no_window,
        )
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            if cache_key is not None:
                with _PROBE_CACHE_LOCK:
                    if len(_PROBE_CACHE) >= _MAX_PROBE_CACHE_ENTRIES:
                        _PROBE_CACHE.pop(next(iter(_PROBE_CACHE)))
                    _PROBE_CACHE[cache_key] = parsed
            return parsed
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        pass
    return None

_DETAILED_STREAM_FIELDS = (
    "index",
    "codec_type",
    "codec_name",
    "codec_long_name",
    "profile",
    "width",
    "height",
    "pix_fmt",
    "sample_rate",
    "channels",
    "channel_layout",
    "sample_fmt",
    "bit_rate",
    "r_frame_rate",
    "avg_frame_rate",
    "duration",
    "nb_frames",
    "disposition",
    "tags",
)


def _summarize_probe_stream(stream: Dict[str, Any]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        key: stream[key] for key in _DETAILED_STREAM_FIELDS if key in stream
    }
    tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
    disposition = stream.get("disposition") if isinstance(stream.get("disposition"), dict) else {}
    summary.update({
        "codecType": stream.get("codec_type", ""),
        "codecName": stream.get("codec_name", ""),
        "codecLongName": stream.get("codec_long_name", ""),
        "language": str(tags.get("language") or tags.get("LANGUAGE") or ""),
        "title": str(tags.get("title") or tags.get("TITLE") or ""),
        "channels": stream.get("channels"),
        "channelLayout": stream.get("channel_layout") or "",
        "sampleRate": stream.get("sample_rate"),
        "width": stream.get("width"),
        "height": stream.get("height"),
        "bitRate": stream.get("bit_rate"),
        "attachedPic": bool(disposition.get("attached_pic")),
        "disposition": disposition,
        "tags": tags,
    })
    return summary


def probe_media_streams_detailed(input_path: str) -> Dict[str, Any]:
    """Probe format, stream families and chapters for ``--probe-streams``.

    Returns a structured payload with ``format``, ``videoStreams``,
    ``audioStreams``, ``subtitleStreams`` and ``chapters`` keys. Missing or
    unreadable inputs return the same shape with empty collections.
    """
    empty: Dict[str, Any] = {
        "format": {},
        "videoStreams": [],
        "audioStreams": [],
        "subtitleStreams": [],
        "chapters": [],
    }
    if not input_path or not os.path.exists(input_path):
        return empty
    if is_html_document(input_path):
        return empty

    try:
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            get_ffprobe_binary(),
            "-v",
            "error",
            "-protocol_whitelist",
            SAFE_FFMPEG_PROTOCOLS,
            "-show_format",
            "-show_streams",
            "-show_chapters",
            "-of",
            "json",
            input_path,
        ]
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            creationflags=no_window,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return empty
        parsed = json.loads(res.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError, ValueError):
        return empty

    streams = parsed.get("streams") if isinstance(parsed.get("streams"), list) else []
    result: Dict[str, Any] = {
        "format": parsed.get("format") if isinstance(parsed.get("format"), dict) else {},
        "videoStreams": [],
        "audioStreams": [],
        "subtitleStreams": [],
        "chapters": parsed.get("chapters") if isinstance(parsed.get("chapters"), list) else [],
    }
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        summary = _summarize_probe_stream(stream)
        codec_type = str(stream.get("codec_type") or "").lower()
        if codec_type == "video":
            result["videoStreams"].append(summary)
        elif codec_type == "audio":
            result["audioStreams"].append(summary)
        elif codec_type == "subtitle":
            result["subtitleStreams"].append(summary)
    return result


_TEN_BIT_PIX_FMT_TOKENS = (
    "10le", "10be", "p010", "yuv420p10", "yuv422p10", "yuv444p10", "gbrp10",
)
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


def inspect_video_color(probe_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Inspect the primary video stream for bit depth and HDR metadata."""
    result: Dict[str, Any] = {
        "pix_fmt": "",
        "is_10bit": False,
        "is_hdr": False,
        "color_primaries": "",
        "color_transfer": "",
        "color_space": "",
        "has_mastering_display": False,
    }
    if not isinstance(probe_data, dict):
        return result
    stream = None
    for candidate in probe_data.get("streams", []) or []:
        if not isinstance(candidate, dict) or candidate.get("codec_type") != "video":
            continue
        if candidate.get("disposition", {}).get("attached_pic"):
            continue
        stream = candidate
        break
    if stream is None:
        return result

    pix_fmt = str(stream.get("pix_fmt") or "").strip().lower()
    color_primaries = str(stream.get("color_primaries") or "").strip().lower()
    color_transfer = str(stream.get("color_transfer") or "").strip().lower()
    color_space = str(stream.get("color_space") or "").strip().lower()

    side_data_list = stream.get("side_data_list") or []
    has_mastering_display = any(
        isinstance(entry, dict)
        and (
            "mastering display" in str(entry.get("side_data_type", "")).lower()
            or "mastering_display" in entry
        )
        for entry in side_data_list
    )
    if not has_mastering_display:
        has_mastering_display = any(
            key in stream for key in ("mastering_display_metadata", "mastering_display")
        )

    is_10bit = any(token in pix_fmt for token in _TEN_BIT_PIX_FMT_TOKENS)
    bits_per_raw_sample = stream.get("bits_per_raw_sample")
    if bits_per_raw_sample is not None:
        try:
            if int(str(bits_per_raw_sample)) >= 10:
                is_10bit = True
        except (TypeError, ValueError):
            pass

    transfer_is_hdr = color_transfer in _HDR_TRANSFERS
    is_hdr = transfer_is_hdr or (
        color_primaries == "bt2020" and (transfer_is_hdr or has_mastering_display)
    )

    result.update({
        "pix_fmt": pix_fmt,
        "is_10bit": is_10bit,
        "is_hdr": is_hdr,
        "color_primaries": color_primaries,
        "color_transfer": color_transfer,
        "color_space": color_space,
        "has_mastering_display": has_mastering_display,
    })
    return result


def format_video_dimensions(probe: Optional[Dict[str, Any]]) -> str:
    """Format the primary video stream resolution in consumer-facing text."""
    if not probe or not probe.get("streams"):
        return "unknown size"
    for stream in probe.get("streams", []):
        if stream.get("codec_type") != "video":
            continue
        width = stream.get("width")
        height = stream.get("height")
        if not width or not height:
            continue
        try:
            width_int, height_int = int(width), int(height)
        except (TypeError, ValueError):
            continue
        if width_int >= 3840 and height_int >= 2160:
            return f"{width_int}×{height_int} (4K Ultra HD)"
        if width_int >= 2560 and height_int >= 1440:
            return f"{width_int}×{height_int} (1440p)"
        if width_int >= 1920 and height_int >= 1080:
            return f"{width_int}×{height_int} (Full HD)"
        if width_int >= 1280 and height_int >= 720:
            return f"{width_int}×{height_int} (HD)"
        return f"{width_int}×{height_int}"
    return "unknown size"


def _active_probe_media_streams(input_path: str) -> Optional[Dict[str, Any]]:
    import sys
    conv = sys.modules.get("janeconverter.converter")
    if conv and "probe_media_streams" in conv.__dict__:
        fn = conv.__dict__["probe_media_streams"]
        if fn is not _active_probe_media_streams and fn is not probe_media_streams:
            return fn(input_path)
    return probe_media_streams(input_path)

def _image_header_matches(output_path: str, target_format: str) -> bool:
    """Best-effort magic-byte check for formats Pillow may not decode."""
    try:
        with open(output_path, "rb") as handle:
            header = handle.read(64)
    except OSError:
        return False
    fmt = target_format.lower().strip(".")
    if fmt == "pdf":
        return header.startswith(b"%PDF-")
    if fmt == "jxl":
        return header.startswith(b"\xff\x0a") or header[4:12].startswith(b"JXL ")
    if fmt in {"avif", "heic", "heif"}:
        if len(header) >= 12 and header[4:8] == b"ftyp":
            brand = header[8:12].lower()
            return brand in {
                b"avif", b"avis", b"heic", b"heix", b"hevc", b"hevx",
                b"mif1", b"msf1", b"mif2", b"miaf",
            }
        return False
    return False


def validate_output_file(
    output_path: str,
    target_format: str,
    min_size_bytes: int = 1,
    require_video: Optional[bool] = None,
) -> None:
    """
    Validates that a converted file exists, is non-empty, and passes ffprobe structure checks.
    Raises RuntimeError with 'ValidationFailed:' prefix if validation fails.
    """
    if not os.path.isfile(output_path):
        raise RuntimeError(
            f"ValidationFailed: destination file '{output_path}' was not created."
        )

    size = os.path.getsize(output_path)
    if size < min_size_bytes:
        raise RuntimeError(
            f"ValidationFailed: destination file '{output_path}' is corrupted or empty ({size} bytes)."
        )

    target_format = target_format.lower().strip(".")
    if target_format in SUPPORTED_SUBTITLE_FORMATS:
        return
    if target_format in SUPPORTED_IMAGE_FORMATS:
        if target_format == "pdf":
            if not _image_header_matches(output_path, target_format):
                raise RuntimeError(
                    f"ValidationFailed: output file '{output_path}' is not a readable PDF document."
                )
            return
        try:
            from PIL import Image

            with Image.open(output_path) as image:
                image.verify()
            return
        except Exception as exc:
            if target_format in {"avif", "heic", "heif", "jxl"} and _image_header_matches(
                output_path, target_format
            ):
                return
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' is not a readable {target_format.upper()} image."
            ) from exc

    probe = _active_probe_media_streams(output_path)
    if not probe or not probe.get("streams"):
        raise RuntimeError(
            f"ValidationFailed: destination file '{output_path}' has invalid or unreadable media headers."
        )

    streams = probe.get("streams", [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    has_video = any(s.get("codec_type") == "video" for s in streams)

    if require_video is True:
        if not has_video:
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' does not contain a video stream."
            )
    elif require_video is False:
        if not has_audio:
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' does not contain an audio stream."
            )
    elif target_format in SUPPORTED_AUDIO_FORMATS:
        if not has_audio:
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' does not contain an audio stream."
            )
    elif target_format in SUPPORTED_VIDEO_FORMATS:
        # Flexible multi-track container formats like WebM and MKV can legitimately contain audio-only streams
        if target_format in {"webm", "mkv", "weba", "mka"} and has_audio and not has_video:
            return
        if not has_video:
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' does not contain a video stream."
            )
    elif target_format in {"source", "original", ""}:
        if not has_audio and not has_video:
            raise RuntimeError(
                f"ValidationFailed: output file '{output_path}' does not contain any audio or video streams."
            )


def _validate_duration(
    source_duration: float,
    output_duration: float,
    start_time: Optional[str],
    end_time: Optional[str],
    kind_label: str,
) -> None:
    if start_time or end_time:
        if output_duration <= 0:
            raise RuntimeError(f"ValidationFailed: the trimmed output {kind_label}has zero or invalid duration.")
        s_sec = parse_time_offset_seconds(start_time) or 0.0
        e_sec = parse_time_offset_seconds(end_time)
        if e_sec is not None and e_sec > s_sec:
            effective_end = min(e_sec, source_duration) if source_duration > 0 else e_sec
            expected_trim_duration = (effective_end - s_sec) if effective_end > s_sec else None
        elif source_duration > s_sec:
            expected_trim_duration = source_duration - s_sec
        else:
            expected_trim_duration = None
        if expected_trim_duration is not None and expected_trim_duration > 0:
            max_diff = max(2.5, expected_trim_duration * 0.15)
            if abs(expected_trim_duration - output_duration) > max_diff:
                raise RuntimeError(f"ValidationFailed: the output {kind_label}duration changed unexpectedly.")
    elif source_duration > 0 and output_duration > 0:
        if abs(source_duration - output_duration) > max(0.5, source_duration * 0.02):
            raise RuntimeError(f"ValidationFailed: the output {kind_label}duration changed unexpectedly.")


def _allowed_sample_rates(target: str, requested_rate: int) -> set[str]:
    if target == "opus":
        opus_rates = (8000, 12000, 16000, 24000, 48000)
        if requested_rate in opus_rates:
            return {str(requested_rate)}
        higher = [r for r in opus_rates if r >= requested_rate]
        return {str(higher[0] if higher else 48000)}
    if target in {"mp3", "ac3", "mp2", "wma"} and requested_rate > 48000:
        return {str(requested_rate), "48000"}
    return {str(requested_rate)}


def validate_output_intent(
    input_path: str,
    output_path: str,
    intent: OutputIntent,
) -> None:
    """Check requested media properties and required streams before publication."""
    target = intent.target_format
    if target not in SUPPORTED_AUDIO_FORMATS | SUPPORTED_VIDEO_FORMATS:
        return
    source = _active_probe_media_streams(input_path) or {}
    output = _active_probe_media_streams(output_path) or {}
    source_streams = source.get("streams", [])
    output_streams = output.get("streams", [])
    if intent.metadata:
        non_cover_streams = [
            stream for stream in output_streams
            if not stream.get("disposition", {}).get("attached_pic")
        ]
        output_tags = {
            str(key).lower(): str(value)
            for tags in [
                *(stream.get("tags", {}) for stream in non_cover_streams),
                output.get("format", {}).get("tags", {}),
            ]
            if isinstance(tags, dict)
            for key, value in tags.items()
        }
        for key, value in intent.metadata:
            actual = unicodedata.normalize("NFC", output_tags.get(key.lower(), "")).strip()
            expected = unicodedata.normalize("NFC", str(value)).strip()
            if actual != expected:
                raise RuntimeError("ValidationFailed: requested media metadata was not retained.")
    audio = next((stream for stream in output_streams if stream.get("codec_type") == "audio"), None)
    video = next((stream for stream in output_streams if stream.get("codec_type") == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    if target in SUPPORTED_AUDIO_FORMATS:
        if not audio:
            raise RuntimeError("ValidationFailed: the requested audio stream is missing.")
        source_audio = next((stream for stream in source_streams if stream.get("codec_type") == "audio"), None)
        if source_audio and source_audio.get("channels"):
            try:
                src_ch = int(source_audio.get("channels"))
                out_ch = int(audio.get("channels") or 0)
            except (TypeError, ValueError):
                src_ch = out_ch = 0
            # Multi-channel sources (>2 ch) are intentionally phase-safe downmixed to stereo in converter.py
            expected_min_ch = 2 if src_ch > 2 else src_ch
            if src_ch > 0 and (out_ch < expected_min_ch or (src_ch <= 2 and out_ch != src_ch)):
                raise RuntimeError("ValidationFailed: the output audio channel count changed.")
        try:
            source_duration = float(source.get("format", {}).get("duration") or 0)
            output_duration = float(output.get("format", {}).get("duration") or 0)
        except (TypeError, ValueError):
            source_duration = output_duration = 0
        _validate_duration(source_duration, output_duration, intent.start_time, intent.end_time, "audio ")
        if intent.sample_rate and str(audio.get("sample_rate")) not in _allowed_sample_rates(target, int(intent.sample_rate)):
            raise RuntimeError("ValidationFailed: the output audio sample rate changed.")
        quality = intent.quality.lower().strip()
        if target == "wav":
            expected_codec = {
                "16-bit": "pcm_s16le", "16": "pcm_s16le",
                "24-bit": "pcm_s24le", "24": "pcm_s24le",
                "32-bit": "pcm_f32le", "32": "pcm_f32le",
                "32-bit float": "pcm_f32le", "float": "pcm_f32le",
            }.get(quality)
            if expected_codec and audio.get("codec_name") != expected_codec:
                raise RuntimeError("ValidationFailed: the requested WAV bit depth was not produced.")
        if target == "flac" and quality in {"16-bit", "16", "24-bit", "24"}:
            expected_depth = 24 if quality.startswith("24") else 16
            actual_depth = audio.get("bits_per_raw_sample") or audio.get("bits_per_sample")
            if str(actual_depth) != str(expected_depth):
                raise RuntimeError("ValidationFailed: the requested FLAC bit depth was not produced.")
        if intent.cover_required and target in {"mp3", "flac", "m4a"}:
            if not any(stream.get("disposition", {}).get("attached_pic") for stream in output_streams):
                raise RuntimeError("ValidationFailed: requested cover art was not embedded.")
    elif target != "gif":
        if not video:
            raise RuntimeError("ValidationFailed: the requested video stream is missing.")
        if any(stream.get("codec_type") == "audio" for stream in source_streams) and not audio:
            raise RuntimeError("ValidationFailed: the source audio stream was lost.")
        source_video = next(
            (
                stream
                for stream in source_streams
                if stream.get("codec_type") == "video"
                and not stream.get("disposition", {}).get("attached_pic")
            ),
            None,
        )
        if source_video:
            from fractions import Fraction

            def _parse_rate(raw: object) -> float:
                text = str(raw or "0").strip()
                try:
                    return float(Fraction(text))
                except (ValueError, ZeroDivisionError, TypeError):
                    if "/" in text:
                        try:
                            num, den = text.split("/", 1)
                            d = float(den)
                            return float(num) / d if d else 0.0
                        except (ValueError, ZeroDivisionError, TypeError):
                            return 0.0
                    return 0.0

            output_rate = _parse_rate(video.get("avg_frame_rate"))
            if intent.fps:
                if output_rate > 0 and abs(output_rate - intent.fps) > max(0.5, intent.fps * 0.02):
                    raise RuntimeError("ValidationFailed: the output video frame rate changed.")
            else:
                source_avg = _parse_rate(source_video.get("avg_frame_rate"))
                source_r = _parse_rate(source_video.get("r_frame_rate"))
                expected_rates = []
                if source_avg > 0:
                    expected_rates.append(source_avg)
                if 0 < source_r <= 240.0 and source_r != source_avg:
                    expected_rates.append(source_r)
                if expected_rates and output_rate > 0 and not any(
                    abs(rate - output_rate) <= max(0.5, rate * 0.02) for rate in expected_rates
                ):
                    raise RuntimeError("ValidationFailed: the output video frame rate changed.")
        if intent.resolution == "original" and source_video:
            for dimension in ("width", "height"):
                src_dim = source_video.get(dimension)
                out_dim = video.get(dimension)
                if src_dim and src_dim != out_dim:
                    if src_dim % 2 != 0 and out_dim == src_dim + 1:
                        continue
                    raise RuntimeError("ValidationFailed: the output video dimensions changed.")
        elif intent.resolution in {"4k", "1440p", "1080p", "720p", "480p"}:
            expected_height = {"4k": 2160, "1440p": 1440, "1080p": 1080,
                               "720p": 720, "480p": 480}[intent.resolution]
            if video.get("height") != expected_height:
                raise RuntimeError("ValidationFailed: the requested video height was not produced.")
        try:
            source_duration = float(source.get("format", {}).get("duration") or 0)
            output_duration = float(output.get("format", {}).get("duration") or 0)
        except (TypeError, ValueError):
            source_duration = output_duration = 0
        _validate_duration(source_duration, output_duration, intent.start_time, intent.end_time, "video ")
    elif intent.fps:
        if not video:
            raise RuntimeError("ValidationFailed: the requested GIF frames are missing.")
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0"
        try:
            from fractions import Fraction
            actual_fps = float(Fraction(rate))
        except (ValueError, ZeroDivisionError, TypeError):
            actual_fps = 0
        if abs(actual_fps - intent.fps) > max(0.5, intent.fps * 0.02):
            raise RuntimeError("ValidationFailed: the requested GIF frame rate changed.")


def validate_image_intent(
    input_path: str,
    output_path: str,
    target_format: str,
    allow_resize: bool = False,
    max_frames: Optional[int] = None,
) -> None:
    """Reject a staged image that loses frames, dimensions, or supported alpha."""
    if target_format not in SUPPORTED_IMAGE_FORMATS:
        return
    if target_format == "pdf":
        if not _image_header_matches(output_path, "pdf"):
            raise RuntimeError("ValidationFailed: the output PDF document is unreadable.")
        return
    from PIL import Image

    try:
        source = Image.open(input_path)
    except (OSError, ValueError):
        return  # A video-to-image export has an explicitly selected first frame.
    with source:
        try:
            output = Image.open(output_path)
        except (OSError, ValueError) as exc:
            if target_format in {"avif", "heic", "heif", "jxl"} and _image_header_matches(
                output_path, target_format
            ):
                return
            raise RuntimeError(
                f"ValidationFailed: the output {target_format.upper()} image is unreadable."
            ) from exc
        with output:
            source_frames = getattr(source, "n_frames", 1)
            output_frames = getattr(output, "n_frames", 1)
            if source_frames > output_frames:
                truncated_by_limit = (
                    max_frames is not None
                    and source_frames > max_frames
                    and output_frames <= max_frames
                )
                if not truncated_by_limit:
                    raise RuntimeError("ValidationFailed: the requested image format would discard animation frames.")
            expected_size = source.size
            try:
                if source.getexif().get(274) in (5, 6, 7, 8):
                    expected_size = (source.height, source.width)
            except Exception:
                pass
            if not allow_resize and target_format != "ico" and expected_size != output.size:
                raise RuntimeError("ValidationFailed: the output image dimensions changed.")
            has_source_alpha = "A" in source.getbands() or "transparency" in source.info
            target_supports_alpha = target_format in {
                "png", "webp", "tif", "tiff", "gif", "ico", "avif", "heic", "heif", "jxl",
            }
            has_output_alpha = "A" in output.getbands() or "transparency" in output.info
            if has_source_alpha and target_supports_alpha and not has_output_alpha:
                raise RuntimeError("ValidationFailed: the output image lost transparency.")
            if source.info.get("icc_profile") and target_format in {"jpg", "jpeg", "jfif", "png", "webp", "tif", "tiff"}:
                if output.info.get("icc_profile") != source.info["icc_profile"]:
                    raise RuntimeError("ValidationFailed: the output image lost its color profile.")


def validated_output_properties(output_path: str, target_format: str) -> str:
    """Return a short media summary without source paths or metadata values."""
    if target_format in SUPPORTED_IMAGE_FORMATS:
        if target_format == "pdf":
            return "PDF document"
        try:
            from PIL import Image
            with Image.open(output_path) as image:
                return f"{image.width}×{image.height}, {getattr(image, 'n_frames', 1)} frame(s)"
        except Exception:
            return f"{target_format.upper()} image"
    probe = _active_probe_media_streams(output_path) or {}
    streams = probe.get("streams", [])
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    video = next((stream for stream in streams if stream.get("codec_type") == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    if video:
        dimensions = f"{video.get('width', '?')}×{video.get('height', '?')}"
        return f"{dimensions}, {'with' if audio else 'without'} audio"
    if audio:
        return f"{audio.get('sample_rate', '?')} Hz, {audio.get('channels', '?')} channel(s)"
    return "validated media"

