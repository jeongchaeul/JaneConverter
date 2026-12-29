"""
Media Converter Engine for JaneConverter
Transcodes media to high-fidelity audio (MP3, WAV, FLAC, AAC, OGG) and video (MP4, MKV, WEBM, MOV, GIF).
Supports NVIDIA NVENC acceleration, EBU R128 loudness normalization, sample rate control,
and metadata tagging.
"""

import os
import time
import shutil
import errno
import threading
import subprocess
import re
import tempfile
from collections import deque
from dataclasses import replace
from typing import Optional, Dict, Any, Callable

from .paths import ensure_extended_length_path, sanitize_filename
from .recovery import (
    Attempt,
    FailureCategory,
    FailureEvidence,
    OutputIntent,
    RecoveryCoordinator,
    STRATEGIES,
    record_local_success,
    record_local_failure,
    quarantine_failure,
)


from .constants import (
    SAFE_FFMPEG_PROTOCOLS,
    SUPPORTED_AUDIO_FORMATS,
    SUPPORTED_VIDEO_FORMATS,
    SUPPORTED_IMAGE_FORMATS,
    SUPPORTED_SUBTITLE_FORMATS,
    SUPPORTED_AUDIO_CHANNELS,
    SUPPORTED_SUBTITLE_MODES,
    OUTPUT_FILE_EXTENSIONS,
    IMAGE_FFMPEG_ENCODERS,
    HARDWARE_VIDEO_FORMATS,
    VIDEO_ENCODER_PROFILES,
    KNOWN_MEDIA_EXTENSIONS,
    WAV_BIT_DEPTH_CODECS,
    FLAC_BIT_DEPTHS,
    FLAC_DEFAULT_DEPTH,
    WAV_DEFAULT_CODEC,
    CONTAINER_AUDIO_CODECS,
    VAAPI_ENCODER_ARGS,
    LOUDNORM_FILTER,
    VIDEO_QUALITY_SETTINGS,
    SUPPORTED_VIDEO_CODECS,
    SUPPORTED_COLOR_DEPTHS,
    SUPPORTED_HDR_MODES,
    VIDEO_CODEC_CONTAINERS,
    sanitize_time_offset,
    parse_time_offset_seconds,
)
from .transforms import (
    build_video_transform_filters,
    validate_custom_filter,
    watermark_overlay_expr,
)
from .binaries import (
    ENGINE_DIR,
    PROJECT_ROOT,
    get_ffmpeg_binary,
    get_ffprobe_binary,
    get_node_binary,
    get_js_runtimes_config,
)
from .audio_dsp import (
    build_loudnorm_filter,
    measure_audio_loudness,
    has_soxr_support,
)
from .media_probe import (
    is_html_document,
    probe_media_duration,
    probe_media_streams,
    probe_media_streams_detailed,
    inspect_video_color,
    format_video_dimensions,
    validate_output_file,
    validate_output_intent,
    validate_image_intent,
    validated_output_properties,
)
from .hardware import (
    get_host_gpus,
    probe_hardware_encoder,
    get_best_hardware_encoder,
    has_zscale_support,
    has_ffmpeg_encoder,
    has_ffmpeg_filter,
    _detect_best_hardware_encoder,
    _apply_video_quality_to_encoder_args,
    _encoder_cache,
    _encoder_cache_lock,
)

__all__ = [
    "SUPPORTED_AUDIO_FORMATS",
    "SUPPORTED_VIDEO_FORMATS",
    "SUPPORTED_IMAGE_FORMATS",
    "OUTPUT_FILE_EXTENSIONS",
    "IMAGE_FFMPEG_ENCODERS",
    "HARDWARE_VIDEO_FORMATS",
    "VIDEO_ENCODER_PROFILES",
    "KNOWN_MEDIA_EXTENSIONS",
    "WAV_BIT_DEPTH_CODECS",
    "FLAC_BIT_DEPTHS",
    "FLAC_DEFAULT_DEPTH",
    "WAV_DEFAULT_CODEC",
    "VAAPI_ENCODER_ARGS",
    "LOUDNORM_FILTER",
    "VIDEO_QUALITY_SETTINGS",
    "SUPPORTED_VIDEO_CODECS",
    "SUPPORTED_COLOR_DEPTHS",
    "SUPPORTED_HDR_MODES",
    "VIDEO_CODEC_CONTAINERS",
    "sanitize_time_offset",
    "parse_time_offset_seconds",
    "ENGINE_DIR",
    "PROJECT_ROOT",
    "get_ffmpeg_binary",
    "get_ffprobe_binary",
    "get_node_binary",
    "get_js_runtimes_config",
    "build_loudnorm_filter",
    "measure_audio_loudness",
    "has_soxr_support",
    "probe_media_duration",
    "probe_media_streams",
    "probe_media_streams_detailed",
    "inspect_video_color",
    "format_video_dimensions",
    "validate_output_file",
    "validate_output_intent",
    "validate_image_intent",
    "validated_output_properties",
    "get_host_gpus",
    "probe_hardware_encoder",
    "get_best_hardware_encoder",
    "has_zscale_support",
    "validate_ffmpeg_capabilities",
    "_detect_best_hardware_encoder",
    "_apply_video_quality_to_encoder_args",
    "_encoder_cache",
    "_encoder_cache_lock",
]
_TEN_BIT_CAPABLE_CODECS = {"hevc", "av1", "vp9", "prores", "dnxhr", "ffv1"}
_LOSSLESS_AUDIO_CODECS = {
    "pcm_s16le", "pcm_s24le", "pcm_f32le", "pcm_s16be", "pcm_bluray",
    "flac", "alac",
}
_HDR_TONEMAP_SDR_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,"
    "zscale=t=bt709:m=bt709:p=bt709:r=tv,format=yuv420p"
)


def is_audio_codec_compatible_with_container(audio_codec: Optional[str], container_format: str) -> bool:
    if not audio_codec:
        return True
    c = audio_codec.lower().strip()
    fmt = container_format.lower().strip(".")
    return c in CONTAINER_AUDIO_CODECS.get(fmt, set())


def _normalize_video_codec(video_codec: Optional[str]) -> str:
    return str(video_codec or "auto").strip().lower()


def _validate_video_codec_compatibility(video_codec: Optional[str], target_format: str) -> None:
    codec = _normalize_video_codec(video_codec)
    if codec not in SUPPORTED_VIDEO_CODECS:
        raise ValueError(
            f"Unsupported video codec '{video_codec}'. Choose from: {', '.join(sorted(SUPPORTED_VIDEO_CODECS))}."
        )
    if codec == "auto":
        return
    fmt = str(target_format or "").strip().lower().strip(".")
    allowed = VIDEO_CODEC_CONTAINERS.get(codec, set())
    if fmt not in allowed:
        raise ValueError(
            f"Video codec '{codec}' is not compatible with container '{fmt}'. "
            f"Supported containers: {', '.join(sorted(allowed))}."
        )


def _resolve_output_video_codec(
    target_format: str,
    video_codec: str,
    hdr_preserve_requested: bool = False,
) -> str:
    codec = _normalize_video_codec(video_codec)
    if codec != "auto":
        return codec
    if target_format == "av1":
        return "av1"
    if target_format == "webm":
        return "vp9"
    if target_format == "mxf":
        return "dnxhr"
    if hdr_preserve_requested and target_format in {"mp4", "mov", "m4v", "mkv", "ts", "m2ts"}:
        return "hevc"
    return "h264"


def _set_cmd_flag(cmd: list, flag: str, value: str) -> None:
    """Set an FFmpeg option in place, replacing an existing value or appending it."""
    if flag in cmd:
        idx = cmd.index(flag)
        if idx + 1 < len(cmd) and not str(cmd[idx + 1]).startswith("-"):
            cmd[idx + 1] = value
        else:
            cmd.insert(idx + 1, value)
    else:
        cmd.extend([flag, value])


_ORIGINAL_HAS_ZSCALE_SUPPORT = has_zscale_support


def _active_has_zscale_support() -> bool:
    import sys

    conv = sys.modules.get("janeconverter.converter")
    if conv:
        fn = conv.__dict__.get("has_zscale_support")
        if fn is not None and fn is not _active_has_zscale_support and fn is not _ORIGINAL_HAS_ZSCALE_SUPPORT:
            return bool(fn())
    hw = sys.modules.get("janeconverter.hardware")
    if hw:
        fn = getattr(hw, "has_zscale_support", None)
        if fn is not None and fn is not _ORIGINAL_HAS_ZSCALE_SUPPORT:
            return bool(fn())
    return bool(_ORIGINAL_HAS_ZSCALE_SUPPORT())


_GUARDED_FFMPEG_ENCODERS = frozenset({
    "libx265",
    "libsvtav1",
    "libvpx-vp9",
    "prores_ks",
    "dnxhd",
    "ffv1",
    "hevc_nvenc",
    "hevc_amf",
    "hevc_qsv",
    "hevc_videotoolbox",
    "hevc_vaapi",
    "av1_nvenc",
    "av1_amf",
    "av1_qsv",
})
_GUARDED_FFMPEG_FILTERS = frozenset({
    "subtitles",
    "zscale",
    "yadif",
    "bwdif",
    "cropdetect",
})


def _extract_guarded_ffmpeg_encoders(ffmpeg_cmd: list[str]) -> list[str]:
    """Return guarded video encoders requested via ``-c:v`` style flags."""
    found: list[str] = []
    for index, token in enumerate(ffmpeg_cmd[:-1]):
        if str(token) in ("-c:v", "-codec:v", "-vcodec"):
            value = str(ffmpeg_cmd[index + 1]).strip().lower()
            if value in _GUARDED_FFMPEG_ENCODERS and value not in found:
                found.append(value)
    return found


def _extract_guarded_ffmpeg_filters(ffmpeg_cmd: list[str]) -> list[str]:
    """Return guarded filter names used in ``-vf``/``-filter_complex`` strings."""
    values: list[str] = []
    for index, token in enumerate(ffmpeg_cmd[:-1]):
        if str(token) in ("-vf", "-filter:v", "-filter_complex", "-lavfi"):
            values.append(str(ffmpeg_cmd[index + 1]))
    if not values:
        return []
    found: list[str] = []
    for flt in sorted(_GUARDED_FFMPEG_FILTERS):
        pattern = rf"(?:^|[,;\[\]\s]){re.escape(flt)}(?=$|[=:,;\[\]\s'\"])"
        for value in values:
            if re.search(pattern, value, re.IGNORECASE):
                found.append(flt)
                break
    return found


def validate_ffmpeg_capabilities(
    ffmpeg_cmd: list[str],
    *,
    ffmpeg_bin: Optional[str] = None,
) -> None:
    """Reject commands requesting encoders or filters missing from the active FFmpeg.

    Stripped custom FFmpeg builds often omit encoders (``libx265``, ``libsvtav1``)
    or filters (``subtitles``, ``zscale``), which otherwise surface as opaque exit
    codes. Probing returns ``None`` when FFmpeg cannot be queried (or is mocked in
    hermetic tests), so the guard never blocks in that case.
    """
    if not ffmpeg_cmd:
        return
    cmd_bin = str(ffmpeg_cmd[0]) if ffmpeg_cmd[0] else ""
    probe_bin = ffmpeg_bin or (cmd_bin or None)
    resolved = probe_bin or get_ffmpeg_binary()

    for enc in _extract_guarded_ffmpeg_encoders(ffmpeg_cmd):
        if has_ffmpeg_encoder(enc, probe_bin) is False:
            raise RuntimeError(
                f"The active FFmpeg binary ({resolved}) does not include the '{enc}' encoder. "
                "Use the bundled JaneConverter FFmpeg or install a full FFmpeg build."
            )

    for flt in _extract_guarded_ffmpeg_filters(ffmpeg_cmd):
        if has_ffmpeg_filter(flt, probe_bin) is False:
            raise RuntimeError(
                f"The active FFmpeg binary ({resolved}) does not include the '{flt}' filter. "
                "Use the bundled JaneConverter FFmpeg or install a full FFmpeg build."
            )


_STEREO_ONLY_AUDIO_CODECS = {"libmp3lame", "mp3", "mp2", "wmav2", "wma", "amr_nb", "amr_wb"}
_STEREO_ONLY_AUDIO_FORMATS = {
    "mp3", "mp2", "wma", "aiff", "aif", "caf", "au",
    "avi", "flv", "mpeg", "mpg", "vob", "3gp", "wmv", "asf",
}


def _normalize_sample_rate(value: Any) -> int:
    """Resolve ``0``/``"original"`` to preserve-source and validate numeric rates."""
    if value is None:
        return 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("", "original", "auto", "source", "none", "preserve"):
            return 0
        try:
            rate = int(float(text))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid sample rate: '{value}'.") from exc
    else:
        try:
            rate = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid sample rate: '{value}'.") from exc
    if rate < 0:
        raise ValueError(f"Invalid sample rate: '{value}'.")
    return rate


def _normalize_audio_channels(value: Any) -> str:
    channel_mode = str(value if value is not None else "preserve").strip().lower()
    if channel_mode not in SUPPORTED_AUDIO_CHANNELS:
        raise ValueError(
            f"Unsupported audio channels mode '{value}'. Choose from: {', '.join(sorted(SUPPORTED_AUDIO_CHANNELS))}."
        )
    return channel_mode


def _normalize_subtitle_mode(value: Any) -> str:
    mode = str(value if value is not None else "auto").strip().lower()
    if mode not in SUPPORTED_SUBTITLE_MODES:
        raise ValueError(
            f"Unsupported subtitle mode '{value}'. Choose from: {', '.join(sorted(SUPPORTED_SUBTITLE_MODES))}."
        )
    return mode


def _normalize_audio_tracks(value: Any) -> tuple[str, list[int]]:
    """Return (mode, indices) where mode is default, all, or explicit."""
    text = str(value if value is not None else "default").strip().lower()
    if not text or text == "default":
        return "default", []
    if text == "all":
        return "all", []
    indices: list[int] = []
    for part in text.split(","):
        token = part.strip()
        if not token:
            continue
        if not token.isdigit():
            raise ValueError(
                f"Invalid audio tracks '{value}'. Use 'default', 'all', or comma-separated indexes like '0,2'."
            )
        index = int(token)
        if index not in indices:
            indices.append(index)
    if not indices:
        raise ValueError(
            f"Invalid audio tracks '{value}'. Use 'default', 'all', or comma-separated indexes like '0,2'."
        )
    return "explicit", indices


def _subtitle_codec_for_format(target_format: str, output_path: Optional[str] = None) -> str:
    fmt = str(target_format or "").strip().lower().lstrip(".")
    if fmt == "srt":
        return "srt"
    if fmt in ("vtt", "webvtt"):
        return "webvtt"
    if fmt in ("ass", "ssa"):
        return "ass"
    if fmt in ("mp4", "mov", "m4v"):
        return "mov_text"
    if fmt == "webm":
        return "webvtt"
    if fmt in ("mkv", "av1"):
        return "srt"
    if output_path:
        ext = os.path.splitext(output_path)[1].lower().lstrip(".")
        if ext in ("srt", "vtt", "ass", "ssa"):
            return _subtitle_codec_for_format(ext)
    return "srt"


def _target_audio_max_channels(target_format: str, planned_audio_codec: Optional[str] = None) -> Optional[int]:
    fmt = str(target_format or "").strip().lower().lstrip(".")
    codec = str(planned_audio_codec or "").strip().lower()
    if codec in _STEREO_ONLY_AUDIO_CODECS:
        return 2
    if fmt in _STEREO_ONLY_AUDIO_FORMATS:
        return 2
    return None


def _should_downmix_to_stereo(
    audio_channels: str,
    input_channels: int,
    target_format: str,
    planned_audio_codec: Optional[str] = None,
) -> bool:
    if input_channels <= 2:
        return False
    if audio_channels == "stereo":
        return True
    if audio_channels == "mono":
        return False
    max_channels = _target_audio_max_channels(target_format, planned_audio_codec)
    return max_channels is not None and input_channels > max_channels


def _command_requests_subtitles(cmd: list) -> bool:
    if "-c:s" in cmd or "-codec:s" in cmd:
        return True
    for index, token in enumerate(cmd[:-1]):
        if str(token) == "-map" and ":s" in str(cmd[index + 1]):
            return True
    return False


def is_stream_copy_safe(
    input_path: str,
    target_format: str,
    sample_rate: Optional[int] = None,
    normalize_audio: bool = False,
    resolution: str = "original",
    cover_path: Optional[str] = None,
    probed_info: Optional[Dict[str, Any]] = None,
    reconstruct_frequency_loss: bool = False,
    bitrate: Optional[str] = None,
    audio_bitrate: Optional[str] = None,
    fps: Optional[int] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
    subtitle_mode: str = "auto",
    audio_channels: str = "preserve",
    audio_tracks: str = "default",
) -> bool:
    """
    Determines if stream copy (-c copy) is safe without quality loss or container corruption.

    Guardrails:
    1. normalize_audio must be False (EBU R128 requires decoding and filtering).
    2. cover_path must not be active (embedding new cover art requires transcode/mux pipelines).
    3. resolution must be 'original' (downscaling requires video filter and transcode).
    4. Codec must be natively supported by the target container format.
    5. Sample rate must match the source audio stream (no resampling requested).
    6. reconstruct_frequency_loss must be False (requires harmonic exciter filter).
    7. fps must be None (changing frame rate requires video transcoding).
    8. Explicit video codec, color depth, tonemap, or profile requests require transcoding.
    9. Any transform filter, burned subtitle, channel remap, or explicit track map requires transcoding.
    """
    if normalize_audio or reconstruct_frequency_loss or fps is not None:
        return False

    if crop is not None and str(crop).strip() and str(crop).strip().lower() != "none":
        return False
    if str(rotate or "none").strip().lower() != "none":
        return False
    if str(deinterlace or "off").strip().lower() != "off":
        return False
    if watermark or (custom_vf and str(custom_vf).strip()) or (custom_af and str(custom_af).strip()):
        return False
    if _normalize_subtitle_mode(subtitle_mode) == "burn":
        return False
    if _normalize_audio_channels(audio_channels) in ("stereo", "mono"):
        return False
    if _normalize_audio_tracks(audio_tracks)[0] != "default":
        return False

    sample_rate = _normalize_sample_rate(sample_rate)

    if _normalize_video_codec(video_codec) != "auto":
        return False
    if str(color_depth or "auto").strip().lower() != "auto":
        return False
    if str(hdr_mode or "auto").strip().lower() == "tonemap-sdr":
        return False
    if video_profile is not None:
        return False

    if bitrate and bitrate.lower() in ("high", "balanced", "small"):
        return False
    if audio_bitrate and audio_bitrate.lower() in ("320k", "256k", "192k", "128k", "96k"):
        return False

    target_format = target_format.lower().strip(".")
    if target_format in SUPPORTED_IMAGE_FORMATS or target_format == "gif":
        return False

    if target_format in SUPPORTED_AUDIO_FORMATS and cover_path and os.path.exists(cover_path):
        if target_format not in ("mp3", "flac", "m4a", "aac"):
            return False

    if resolution and resolution.lower() != "original":
        return False

    info = probed_info if probed_info is not None else probe_media_streams(input_path)
    if not info or not info.get("streams"):
        return False

    streams = info.get("streams", [])
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    video_streams = [
        s for s in streams
        if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic", 0) != 1
    ]

    if target_format in SUPPORTED_AUDIO_FORMATS:
        if not audio_streams:
            return False
        a_stream = audio_streams[0]
        a_codec = (a_stream.get("codec_name") or "").lower()
        a_sr = a_stream.get("sample_rate")

        if sample_rate and a_sr and str(sample_rate) != str(a_sr):
            return False

        if target_format in ("aac", "m4a") and a_codec == "aac":
            return True
        if target_format == "mp3" and a_codec in ("mp3", "mp3float"):
            return True
        if target_format == "flac" and a_codec == "flac":
            return True
        if target_format == "ogg" and a_codec in ("vorbis", "opus"):
            return True
        if target_format == "opus" and a_codec == "opus":
            return True
        return False

    if target_format in SUPPORTED_VIDEO_FORMATS:
        if not video_streams:
            return False
        v_stream = video_streams[0]
        v_codec = (v_stream.get("codec_name") or "").lower()
        a_codec = (audio_streams[0].get("codec_name") or "").lower() if audio_streams else None

        if target_format == "mp4":
            return v_codec in ("h264", "hevc", "av1") and is_audio_codec_compatible_with_container(a_codec, target_format)
        if target_format == "mkv":
            return v_codec in ("h264", "hevc", "vp8", "vp9", "av1") and is_audio_codec_compatible_with_container(a_codec, target_format)
        if target_format == "webm":
            return v_codec in ("vp8", "vp9", "av1") and is_audio_codec_compatible_with_container(a_codec, target_format)
        if target_format == "mov":
            return v_codec in ("h264", "hevc", "prores") and is_audio_codec_compatible_with_container(a_codec, target_format)

    return False

def get_unique_target_path(directory: str, filename: str) -> str:
    """Appends an incrementing counter if a file already exists to prevent overwriting."""
    clean_filename = sanitize_filename(filename)
    base_target = os.path.join(directory, clean_filename)
    if not os.path.exists(ensure_extended_length_path(base_target)):
        return base_target

    stem, ext = os.path.splitext(clean_filename)
    counter = 1
    while True:
        candidate = os.path.join(directory, f"{stem}_{counter}{ext}")
        if not os.path.exists(ensure_extended_length_path(candidate)):
            return candidate
        counter += 1


def _publish_staged_file(staged_path: str, output_dir: str, filename: str) -> str:
    """Atomically publish a staged file without replacing a concurrent output."""
    clean_filename = sanitize_filename(filename)
    stem, extension = os.path.splitext(clean_filename)
    candidate = os.path.join(output_dir, clean_filename)
    counter = 0
    while True:
        try:
            if os.name == "nt":
                # Windows rename is same-volume and fails when the destination
                # already exists, including on filesystems without hard links.
                src = ensure_extended_length_path(staged_path)
                dst = ensure_extended_length_path(candidate)
                os.rename(src, dst)
            else:
                # POSIX rename replaces existing files. A same-volume hard link
                # gives atomic no-clobber publication when supported.
                try:
                    os.link(staged_path, candidate)
                    try:
                        os.unlink(staged_path)
                    except OSError:
                        pass
                except OSError as err:
                    # Fallback for filesystems lacking hardlink support (e.g. FAT32/exFAT/NFS)
                    unsupported_codes = {errno.EPERM, errno.ENOSYS, errno.EXDEV}
                    if hasattr(errno, "EOPNOTSUPP"):
                        unsupported_codes.add(errno.EOPNOTSUPP)
                    if hasattr(errno, "ENOTSUP"):
                        unsupported_codes.add(errno.ENOTSUP)
                    if err.errno in unsupported_codes:
                        if os.path.exists(candidate):
                            raise FileExistsError(f"Candidate {candidate} exists.")
                        shutil.move(staged_path, candidate)
                    else:
                        raise
        except FileExistsError:
            counter += 1
            candidate = os.path.join(output_dir, f"{stem}_{counter}{extension}")
            continue
        return candidate

def adapt_ffmpeg_command(cmd: list[str], stderr: bytes | str | None) -> Optional[list[str]]:
    """
    Adaptive JIT Command Transformation:
    Inspects process stderr for mutable argument errors and synthesizes an adapted command.
    Returns None if no adaptation applies.
    """
    if not cmd or not stderr:
        return None
    text = (stderr.decode("utf-8", errors="ignore") if isinstance(stderr, bytes) else str(stderr)).lower()
    mutated = list(cmd)
    changed = False

    # 1. Hardware acceleration device creation failure
    hwaccel_errors = (
        "device creation failed", "cannot load nvcuda", "failed to create direct3d",
        "hwaccel initialization failed", "failed to initialise vaapi",
        "error creating a mfx session", "no capable devices", "device setup failed",
    )
    if any(err in text for err in hwaccel_errors) and "-hwaccel" in mutated:
        idx = mutated.index("-hwaccel")
        if idx + 1 < len(mutated) and not mutated[idx + 1].startswith("-"):
            del mutated[idx:idx + 2]
        else:
            del mutated[idx:idx + 1]
        changed = True

    # 2. Incompatible or unsupported pixel format
    pix_fmt_errors = (
        "incompatible pixel format", "specified pixel format",
        "pixel format is not supported", "unsupported pixel format",
    )
    if any(err in text for err in pix_fmt_errors) and "-pix_fmt" in mutated:
        idx = mutated.index("-pix_fmt")
        current_pix_fmt = str(mutated[idx + 1]) if idx + 1 < len(mutated) else ""
        current_lower = current_pix_fmt.lower()
        joined_cmd = " ".join(str(part) for part in mutated).lower()
        requests_ten_bit = (
            current_lower in {
                "yuv420p10le", "yuv422p10le", "yuv444p10le", "gbrp10le",
                "p010le", "p010be", "yuv420p10be", "yuv422p10be", "yuv444p10be",
            }
            or "10le" in current_lower
            or "10be" in current_lower
            or current_lower.startswith("p010")
        )
        requests_hdr = any(marker in joined_cmd for marker in ("bt2020", "smpte2084", "arib-std-b67"))
        # Preserve intentional 10-bit/HDR encodes instead of silently stripping to 8-bit.
        # Recovery handles hardware -> CPU 10-bit fallback for encoders that reject the format.
        has_video_encoder = "-c:v" in mutated
        ten_bit_unconditional = current_lower in {"yuv420p10le", "yuv420p10be", "p010le", "p010be"}
        if (
            current_lower != "yuv420p"
            and not requests_hdr
            and not (requests_ten_bit and (has_video_encoder or ten_bit_unconditional))
        ):
            mutated[idx + 1] = "yuv420p"
            changed = True

    # 3. Experimental codec gate requiring -strict -2
    if ("is experimental" in text or "requires -strict" in text) and "-strict" not in mutated:
        mutated.insert(-1, "-strict")
        mutated.insert(-1, "-2")
        changed = True

    # 4. Audio channel layout unsupported
    chan_errors = (
        "channel layout not supported", "channels not supported", "audio channel layout",
    )
    if any(err in text for err in chan_errors) and "-ac" not in mutated:
        mutated.insert(-1, "-ac")
        mutated.insert(-1, "2")
        changed = True

    # 5. Presentation timestamp (PTS/DTS) corruption & A/V desync auto-healing
    sync_errors = (
        "non-monotonous dts", "timestamp discontinuity", "pts < dts", "invalid pts",
        "dts < pcr", "corrupt decoded frame in stream",
    )
    if any(err in text for err in sync_errors) and "-fps_mode" not in mutated:
        mutated.insert(-1, "-fps_mode")
        mutated.insert(-1, "cfr")
        changed = True

    # 6. Dimensions not divisible by 2 (e.g. [libx264] height not divisible by 2)
    divisible_errors = (
        "not divisible by 2", "height not divisible by 2", "width not divisible by 2",
    )
    if any(err in text for err in divisible_errors):
        pad_filter = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        if "-vf" in mutated:
            idx = mutated.index("-vf")
            if idx + 1 < len(mutated):
                if pad_filter not in mutated[idx + 1]:
                    mutated[idx + 1] = f"{mutated[idx + 1]},{pad_filter}"
                    changed = True
        else:
            mutated.insert(-1, "-vf")
            mutated.insert(-1, pad_filter)
            changed = True

    # 7. Preset option rejection or invalid preset for codec
    preset_errors = (
        "preset not found", "option preset", "unrecognized option 'preset'",
        "invalid preset", "preset is not valid", "not a valid preset",
    )
    if (any(err in text for err in preset_errors) or ("is not valid" in text and "preset" in text)) and "-preset" in mutated:
        idx = mutated.index("-preset")
        v_codec = ""
        if "-c:v" in mutated:
            c_idx = mutated.index("-c:v")
            if c_idx + 1 < len(mutated):
                v_codec = mutated[c_idx + 1].lower()
        if "svtav1" in v_codec:
            # SVT-AV1 requires numeric presets 0-13. Fall back to standard preset '6'
            if idx + 1 < len(mutated) and mutated[idx + 1] != "6":
                mutated[idx + 1] = "6"
                changed = True
        elif v_codec in ("libx264", "libx265"):
            if idx + 1 < len(mutated) and mutated[idx + 1] not in ("veryfast", "medium"):
                mutated[idx + 1] = "veryfast"
                changed = True
        else:
            # Codec does not support presets (e.g. mpeg4, mpeg2video, flv, wmv2)
            if idx + 1 < len(mutated) and not mutated[idx + 1].startswith("-"):
                del mutated[idx:idx + 2]
            else:
                del mutated[idx:idx + 1]
            changed = True

    # 8. Unrecognized CRF option / rate control mismatch
    crf_errors = (
        "unrecognized option 'crf'", "option crf not found", "does not support -crf",
        "crf is not valid", "error setting option crf",
    )
    if any(err in text for err in crf_errors) and "-crf" in mutated:
        idx = mutated.index("-crf")
        if idx + 1 < len(mutated) and not mutated[idx + 1].startswith("-"):
            del mutated[idx:idx + 2]
        else:
            del mutated[idx:idx + 1]
        if "-q:v" not in mutated and "-b:v" not in mutated:
            mutated.insert(-1, "-q:v")
            mutated.insert(-1, "2")
        changed = True

    # 9. Incompatible codec / container tag mismatch (e.g. stream-copy or transcode)
    tag_errors = (
        "could not find tag for codec", "codec not currently supported in container",
        "tag is not compatible", "codec is not supported by the container",
        "not supported in container", "only pcm_s16le",
    )
    if any(err in text for err in tag_errors):
        out_ext = os.path.splitext(mutated[-1])[1].lower().lstrip(".") if mutated else ""
        # Check audio stream tag mismatch
        if any(w in text for w in ("in stream #0:1", "codec vorbis", "codec opus", "codec flac", "audio", "pcm")):
            if "-c:a" in mutated:
                a_idx = mutated.index("-c:a")
                if out_ext in ("mp4", "mov", "m4v"):
                    target_a_codec = "aac"
                elif out_ext == "webm":
                    target_a_codec = "libopus"
                elif out_ext in ("avi", "flv"):
                    target_a_codec = "libmp3lame"
                else:
                    target_a_codec = "aac"
                if a_idx + 1 < len(mutated) and mutated[a_idx + 1] != target_a_codec:
                    mutated[a_idx + 1] = target_a_codec
                    changed = True
        # Check video stream tag mismatch
        if any(w in text for w in ("in stream #0:0", "video")) and "in stream #0:1" not in text:
            if "-c:v" in mutated:
                v_idx = mutated.index("-c:v")
                if out_ext == "webm":
                    target_v_codec = "libvpx-vp9"
                elif out_ext in ("mp4", "mkv", "mov", "m4v"):
                    target_v_codec = "libx264"
                elif out_ext == "avi":
                    target_v_codec = "mpeg4"
                else:
                    target_v_codec = "libx264"
                if v_idx + 1 < len(mutated) and mutated[v_idx + 1] != target_v_codec:
                    mutated[v_idx + 1] = target_v_codec
                    changed = True

    # 10. Unsupported audio sample rate for codec
    sr_errors = (
        "sample rate not supported", "specified sample rate", "sample rate is not supported",
        "only 48000hz", "only 44100hz",
    )
    if any(err in text for err in sr_errors):
        if "-ar" in mutated:
            idx = mutated.index("-ar")
            if idx + 1 < len(mutated) and mutated[idx + 1] != "48000":
                mutated[idx + 1] = "48000"
                changed = True
        else:
            mutated.insert(-1, "-ar")
            mutated.insert(-1, "48000")
            changed = True

    # 11. Subtitle / data / attachment multiplexing failure
    sub_errors = (
        "automatic muxing for", "subtitle encoding not supported",
        "could not find tag for codec", "data stream",
    )
    is_sub_or_data = any(w in text for w in ("subtitle", "subrip", "data", "teletext", "ass", "srt", "pgssub", "dvd_subtitle", "in stream #0:2"))
    if any(err in text for err in sub_errors) and is_sub_or_data:
        # Do not strip subtitles when the command explicitly copies, converts,
        # or extracts subtitle streams.
        if "-sn" not in mutated and not _command_requests_subtitles(mutated):
            mutated.insert(-1, "-sn")
            changed = True
        if "-dn" not in mutated:
            mutated.insert(-1, "-dn")
            changed = True

    # 12. Container header / moov atom writing failure
    header_errors = ("could not write header", "error writing header", "starting new cluster")
    if any(err in text for err in header_errors):
        out_ext = os.path.splitext(mutated[-1])[1].lower().lstrip(".") if mutated else ""
        if out_ext in ("mp4", "mov", "m4v") and "-movflags" not in mutated:
            mutated.insert(-1, "-movflags")
            mutated.insert(-1, "+faststart")
            changed = True

    # 13. Filter configuration failure (e.g. soxr resampler or loudnorm)
    filter_errors = (
        "soxr resampler not found", "error initializing filter 'aresample'",
        "filter 'loudnorm' failed", "linear normalization failed", "failed to configure filter",
    )
    if any(err in text for err in filter_errors) and "-af" in mutated:
        idx = mutated.index("-af")
        if idx + 1 < len(mutated):
            af_val = mutated[idx + 1]
            if "aresample=resampler=soxr" in af_val:
                af_val = af_val.replace("aresample=resampler=soxr:precision=28:cutoff=0.99:dither_method=triangular", "aresample=48000")
            if "loudnorm" in af_val:
                parts = [f for f in af_val.split(",") if not f.startswith("loudnorm")]
                af_val = ",".join(parts)
            if af_val:
                mutated[idx + 1] = af_val
            else:
                del mutated[idx:idx + 2]
            changed = True

    # 14. Profile or level incompatibility
    profile_errors = ("profile not supported", "level is not supported", "level higher than max", "selected profile is not supported")
    if any(err in text for err in profile_errors) and "-profile:v" in mutated:
        idx = mutated.index("-profile:v")
        if idx + 1 < len(mutated) and not mutated[idx + 1].startswith("-"):
            del mutated[idx:idx + 2]
        else:
            del mutated[idx:idx + 1]
        changed = True

    # 15. Corrupt / truncated stream packet errors or invalid input packets
    stream_corrupt_errors = (
        "invalid data found when processing input", "error while decoding stream",
        "corrupt input packet", "header missing", "moov atom not found",
        "end of file", "error reading header", "missing keyframe",
    )
    if any(err in text for err in stream_corrupt_errors) and "+discardcorrupt" not in " ".join(mutated):
        if "-i" in mutated:
            i_idx = mutated.index("-i")
            mutated.insert(i_idx, "-fflags")
            mutated.insert(i_idx + 1, "+genpts+discardcorrupt")
            mutated.insert(i_idx + 2, "-err_detect")
            mutated.insert(i_idx + 3, "ignore_err")
            changed = True

    # 16. Incompatible color range / matrix / primaries
    color_errors = (
        "unsupported color range", "color matrix not supported", "invalid color primaries",
        "color transfer not supported", "incompatible colorspace",
    )
    if any(err in text for err in color_errors):
        for col_flag in ("-color_range", "-colorspace", "-color_primaries", "-color_trc"):
            if col_flag in mutated:
                idx = mutated.index(col_flag)
                if idx + 1 < len(mutated) and not mutated[idx + 1].startswith("-"):
                    del mutated[idx:idx + 2]
                else:
                    del mutated[idx:idx + 1]
                changed = True

    # 17. Audio downmix channel matrix fallback
    downmix_errors = ("cannot downmix", "no downmixing", "unable to downmix", "downmix not supported")
    if any(err in text for err in downmix_errors):
        pan_downmix = _stereo_downmix_filter(6)
        if "-af" in mutated:
            idx = mutated.index("-af")
            if "pan=" not in mutated[idx + 1]:
                mutated[idx + 1] = f"{pan_downmix},{mutated[idx + 1]}"
                changed = True
        else:
            mutated.insert(-1, "-af")
            mutated.insert(-1, pan_downmix)
            changed = True

    return mutated if changed else None


def _stereo_downmix_filter(channels: int) -> str:
    """Return an ITU-R BS.775 stereo downmix filter string for multi-channel audio."""
    if channels == 6:
        return "pan=stereo|FL < 1.0*FL + 0.707*FC + 0.707*BL | FR < 1.0*FR + 0.707*FC + 0.707*BR"
    if channels == 8:
        return "pan=stereo|FL < 1.0*FL + 0.707*FC + 0.5*BL + 0.5*SL | FR < 1.0*FR + 0.707*FC + 0.5*BR + 0.5*SR"
    return "pan=stereo|c0 < c0 + 0.707*c2 + 0.5*c4 | c1 < c1 + 0.707*c2 + 0.5*c5"


def _normalize_lossy_audio_bitrate(value: Optional[str], default: str = "320k") -> str:
    """Resolve UI/preset labels (e.g. 'auto', 'balanced') to a concrete FFmpeg -b:a bitrate."""
    candidate = (value or "").strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?[km]", candidate):
        return candidate
    if re.fullmatch(r"\d+", candidate):
        return f"{candidate}k" if int(candidate) <= 1024 else candidate
    preset_map = {
        "best": "320k",
        "high": "256k",
        "balanced": "192k",
        "small": "128k",
        "auto": default,
        "original": default,
        "source": default,
        "copy": default,
    }
    return preset_map.get(candidate, default)


def build_ffmpeg_args(
    input_path: str,
    output_path: str,
    target_format: str,
    bitrate: str = "320k",
    sample_rate: int = 48000,
    normalize_audio: bool = False,
    resolution: str = "original",
    use_nvenc: bool = True,
    use_gpu: Optional[bool] = None,
    gpu_codec: Optional[str] = None,
    metadata: Optional[Dict[str, str]] = None,
    cover_path: Optional[str] = None,
    probed_info: Optional[Dict[str, Any]] = None,
    fps: Optional[float] = None,
    stream_copy: bool = False,
    input_sample_rate: Optional[int] = None,
    measured_loudness: Optional[Dict[str, str]] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    reconstruct_frequency_loss: bool = False,
    audio_bitrate: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    subtitle_mode: str = "auto",
    subtitle_file: Optional[str] = None,
    audio_tracks: str = "default",
    audio_channels: str = "preserve",
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    watermark_pos: str = "bottom-right",
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
) -> list:
    """Constructs command line argument list for FFmpeg transcode or instant stream remuxing."""
    target_format = target_format.lower().strip(".")
    active_gpu = use_gpu if use_gpu is not None else use_nvenc
    has_valid_cover = bool(cover_path and os.path.exists(cover_path))

    sample_rate = _normalize_sample_rate(sample_rate)
    audio_channels_norm = _normalize_audio_channels(audio_channels)
    subtitle_mode_norm = _normalize_subtitle_mode(subtitle_mode)
    audio_tracks_mode, audio_track_indices = _normalize_audio_tracks(audio_tracks)
    validated_custom_af = validate_custom_filter(custom_af, "af") if custom_af else ""
    validated_custom_vf = validate_custom_filter(custom_vf, "vf") if custom_vf else ""

    video_codec_norm = _normalize_video_codec(video_codec)
    color_depth_norm = str(color_depth or "auto").strip().lower()
    hdr_mode_norm = str(hdr_mode or "auto").strip().lower()
    if color_depth_norm not in SUPPORTED_COLOR_DEPTHS:
        raise ValueError(
            f"Unsupported color depth '{color_depth}'. Choose from: {', '.join(sorted(SUPPORTED_COLOR_DEPTHS))}."
        )
    if hdr_mode_norm not in SUPPORTED_HDR_MODES:
        raise ValueError(
            f"Unsupported HDR mode '{hdr_mode}'. Choose from: {', '.join(sorted(SUPPORTED_HDR_MODES))}."
        )
    if target_format in SUPPORTED_VIDEO_FORMATS:
        _validate_video_codec_compatibility(video_codec_norm, target_format)

    # Standalone subtitle conversion and subtitle-stream extraction
    if target_format in SUPPORTED_SUBTITLE_FORMATS or subtitle_mode_norm == "extract":
        if subtitle_mode_norm == "extract":
            out_ext = os.path.splitext(output_path)[1].lower().lstrip(".")
            codec_format = out_ext if out_ext in SUPPORTED_SUBTITLE_FORMATS else target_format
        else:
            codec_format = target_format
        subtitle_codec = _subtitle_codec_for_format(codec_format, output_path)
        cmd = [get_ffmpeg_binary(), "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
        if start_time:
            cmd.extend(["-ss", start_time])
        if end_time:
            cmd.extend(["-to", end_time])
        cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
        cmd.extend(["-i", input_path])
        cmd.extend(["-vn", "-an", "-map", "0:s:0?", "-c:s", subtitle_codec, "-threads", "0", output_path])
        return cmd

    # Current FFmpeg builds scope -thread_queue_size to output muxers. Local
    # file inputs do not need a custom demux queue, so omit it before each -i.

    # Fast-path: Instant zero-loss stream copy when safe and requested
    if stream_copy:
        ffmpeg_bin = get_ffmpeg_binary()
        cmd = [ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
        if start_time:
            cmd.extend(["-ss", start_time])
        if end_time:
            cmd.extend(["-to", end_time])
        cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
        cmd.extend(["-i", input_path])
        can_embed_art = has_valid_cover and target_format in ("mp3", "flac", "m4a")
        next_input_index = 1
        if can_embed_art:
            cmd.extend(["-i", cover_path])
            cmd.extend(["-map", "0:a", "-map", "1:v"])
            next_input_index = 2
        subtitle_input_index = None
        if subtitle_file and subtitle_mode_norm in ("copy", "convert") and target_format in SUPPORTED_VIDEO_FORMATS:
            cmd.extend(["-i", subtitle_file])
            subtitle_input_index = next_input_index
            next_input_index += 1
        if metadata:
            for k, v in metadata.items():
                if v:
                    cmd.extend(["-metadata", f"{k}={v}"])
        if target_format in SUPPORTED_AUDIO_FORMATS:
            if can_embed_art:
                cmd.extend(["-c:a", "copy", "-c:v", "copy"])
                if target_format == "mp3":
                    cmd.extend([
                        "-id3v2_version", "3",
                        "-metadata:s:v", "title=Album cover",
                        "-metadata:s:v", "comment=Cover (front)",
                        "-disposition:v", "attached_pic"
                    ])
                else:
                    cmd.extend(["-disposition:v", "attached_pic"])
            else:
                cmd.extend(["-vn", "-c:a", "copy"])
        elif target_format in SUPPORTED_VIDEO_FORMATS:
            if subtitle_mode_norm in ("copy", "convert"):
                cmd.extend(["-map", "0:v:0?", "-map", "0:a:0?"])
                if subtitle_input_index is not None:
                    cmd.extend(["-map", f"{subtitle_input_index}:0"])
                else:
                    cmd.extend(["-map", "0:s?"])
                cmd.extend(["-c:v", "copy", "-c:a", "copy"])
                subtitle_codec = "copy" if subtitle_mode_norm == "copy" else _subtitle_codec_for_format(target_format, output_path)
                cmd.extend(["-c:s", subtitle_codec])
            else:
                cmd.extend(["-c:v", "copy", "-c:a", "copy"])
                if subtitle_mode_norm in ("strip", "burn"):
                    cmd.append("-sn")
        cmd.extend(["-threads", "0"])
        cmd.append(output_path)
        return cmd

    # Determine if target container format supports attached picture stream
    can_embed_art = has_valid_cover and target_format in ("mp3", "flac", "m4a")

    ffmpeg_bin = get_ffmpeg_binary()
    cmd = [ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-loglevel", "info" if normalize_audio else "error"]

    # Resolve source video color metadata and encoder once so decode acceleration,
    # 10-bit/HDR pixel format selection, and encode args stay consistent.
    resolved_info = None
    color_info = inspect_video_color(None)
    resolved_codec = "h264"
    hdr_preserve_active = False
    want_10bit = False
    effective_depth = color_depth_norm
    if target_format in SUPPORTED_VIDEO_FORMATS and target_format != "gif":
        resolved_info = (
            probed_info
            if probed_info is not None
            else (probe_media_streams(input_path) if input_path and os.path.exists(input_path) else None)
        )
        color_info = inspect_video_color(resolved_info)
        source_is_hdr = bool(color_info.get("is_hdr"))
        hdr_preserve_requested = hdr_mode_norm == "preserve"
        resolved_codec = _resolve_output_video_codec(
            target_format, video_codec_norm, hdr_preserve_requested=hdr_preserve_requested
        )
        hdr_preserve_active = (
            hdr_mode_norm != "tonemap-sdr"
            and resolved_codec in _TEN_BIT_CAPABLE_CODECS
            and (
                hdr_preserve_requested
                or (hdr_mode_norm == "auto" and source_is_hdr)
            )
        )
        if hdr_mode_norm == "tonemap-sdr":
            want_10bit = False
        elif color_depth_norm == "10bit":
            want_10bit = True
        elif color_depth_norm == "8bit":
            want_10bit = False
        elif hdr_preserve_active:
            want_10bit = True
        elif resolved_codec == "prores":
            want_10bit = True
        if want_10bit:
            effective_depth = "10bit"
        elif hdr_mode_norm == "tonemap-sdr" or color_depth_norm == "8bit":
            effective_depth = "8bit"
        else:
            effective_depth = "auto"

    enc_spec = None
    if target_format in SUPPORTED_VIDEO_FORMATS and target_format != "gif":
        if video_codec_norm in {"prores", "dnxhr", "ffv1", "vp9"}:
            enc_spec = get_best_hardware_encoder(
                preferred_codec=None,
                target_format=target_format,
                video_codec=video_codec_norm,
                color_depth=effective_depth,
                hdr_mode=hdr_mode_norm,
                video_profile=video_profile,
            )
        elif active_gpu and target_format in HARDWARE_VIDEO_FORMATS:
            if gpu_codec:
                effective_gpu_codec = gpu_codec
            elif video_codec_norm == "av1" or target_format == "av1":
                effective_gpu_codec = "av1"
            elif video_codec_norm == "hevc":
                effective_gpu_codec = "hevc"
            elif video_codec_norm == "auto" and resolved_codec == "hevc":
                effective_gpu_codec = "hevc"
            else:
                effective_gpu_codec = None
            if (
                video_codec_norm == "auto"
                and color_depth_norm == "auto"
                and hdr_mode_norm == "auto"
                and not want_10bit
                and resolved_codec != "hevc"
            ):
                enc_spec = get_best_hardware_encoder(preferred_codec=effective_gpu_codec)
            else:
                enc_spec = get_best_hardware_encoder(
                    preferred_codec=effective_gpu_codec,
                    target_format=target_format,
                    video_codec=video_codec_norm,
                    color_depth=effective_depth,
                    hdr_mode=hdr_mode_norm,
                    video_profile=video_profile,
                )
        elif video_codec_norm in {"hevc", "av1", "h264"}:
            cpu_pref = {"hevc": "libx265", "av1": "libsvtav1", "h264": "libx264"}[video_codec_norm]
            enc_spec = get_best_hardware_encoder(
                preferred_codec=cpu_pref,
                target_format=target_format,
                video_codec=video_codec_norm,
                color_depth=effective_depth,
                hdr_mode=hdr_mode_norm,
                video_profile=video_profile,
            )

    # Peak GPU Acceleration: offload video decoding to GPU silicon when hardware acceleration is
    # active. VAAPI is excluded: it uses software decode plus an explicit hwupload filter below.
    if (
        enc_spec is not None
        and enc_spec.get("has_gpu", True)
        and not str(enc_spec.get("encoder", "")).endswith("_vaapi")
    ):
        cmd.extend(["-hwaccel", "auto"])

    if start_time:
        cmd.extend(["-ss", start_time])
    if end_time:
        cmd.extend(["-to", end_time])
    cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
    cmd.extend(["-i", input_path])
    next_input_index = 1
    if can_embed_art:
        cmd.extend(["-i", cover_path])
        cmd.extend(["-map", "0:a", "-map", "1:v"])
        next_input_index = 2

    watermark_active = bool(watermark) and target_format in SUPPORTED_VIDEO_FORMATS and target_format != "gif"
    watermark_index = None
    if watermark_active:
        cmd.extend(["-i", watermark])
        watermark_index = next_input_index
        next_input_index += 1

    subtitle_input_index = None
    if subtitle_file and subtitle_mode_norm in ("copy", "convert") and target_format in SUPPORTED_VIDEO_FORMATS:
        cmd.extend(["-i", subtitle_file])
        subtitle_input_index = next_input_index
        next_input_index += 1

    # Metadata tags
    if metadata:
        for k, v in metadata.items():
            if v:
                cmd.extend(["-metadata", f"{k}={v}"])

    # 1. Audio Conversion
    if target_format in SUPPORTED_AUDIO_FORMATS:
        if not can_embed_art:
            cmd.append("-vn")
        if not can_embed_art and audio_tracks_mode != "default":
            if audio_tracks_mode == "all":
                cmd.extend(["-map", "0:a"])
            else:
                for track_index in audio_track_indices:
                    cmd.extend(["-map", f"0:a:{track_index}"])

        # Audio filters: Resampling must precede loudnorm so that:
        # 1. Loudnorm normalizes the resampled stream directly.
        # 2. Resampling sinc reconstruction overshoot cannot breach the True Peak ceiling.
        audio_filters = []
        source_rate_matches = (
            input_sample_rate is not None
            and sample_rate
            and int(input_sample_rate) == int(sample_rate)
        )

        info = probed_info if probed_info is not None else (probe_media_streams(input_path) if input_path and os.path.exists(input_path) else None)
        a_streams = [s for s in (info.get("streams", []) if info else []) if s.get("codec_type") == "audio"]
        input_channels = 2
        input_sample_fmt = ""
        if a_streams:
            try:
                input_channels = int(a_streams[0].get("channels", 2) or 2)
            except (ValueError, TypeError):
                input_channels = 2
            input_sample_fmt = str(a_streams[0].get("sample_fmt", "") or "").lower()

        # Multi-channel phase-safe downmixing to stereo (ITU-R BS.775 with auto-attenuation)
        if _should_downmix_to_stereo(audio_channels_norm, input_channels, target_format):
            audio_filters.append(_stereo_downmix_filter(input_channels))

        # Avoid a resampler pass when the output rate already matches the source stream.
        if sample_rate and not source_rate_matches and has_soxr_support():
            audio_filters.append("aresample=resampler=soxr:precision=28:cutoff=0.99:dither_method=triangular")

        if reconstruct_frequency_loss:
            audio_filters.append("aexciter=freq=7500:ceil=20000:amount=2.5:drive=8.5:blend=0")

        if normalize_audio:
            # Request linear processing and read FFmpeg's actual mode after encoding.
            audio_filters.append(build_loudnorm_filter(measured_loudness))
        elif input_sample_fmt in ("flt", "fltp", "dbl", "dblp"):
            # 32-bit float clipping guard: transparent lookahead limiter preventing distortion
            # when converting floating-point audio to integer formats
            audio_filters.append("alimiter=limit=0.999:attack=5:release=50:asc=1")

        if validated_custom_af:
            audio_filters.append(validated_custom_af)

        if audio_filters:
            cmd.extend(["-af", ",".join(audio_filters)])

        if audio_channels_norm == "mono":
            cmd.extend(["-ac", "1"])

        if sample_rate:
            cmd.extend(["-ar", str(sample_rate)])

        # Codecs and cover art mapping
        lossy_bitrate = _normalize_lossy_audio_bitrate(bitrate)
        if target_format == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", lossy_bitrate, "-cutoff", "20000"])
            if not normalize_audio:
                cmd.extend(["-compression_level", "4"])
            if can_embed_art:
                cmd.extend([
                    "-c:v", "copy",
                    "-id3v2_version", "3",
                    "-metadata:s:v", "title=Album cover",
                    "-metadata:s:v", "comment=Cover (front)",
                    "-disposition:v", "attached_pic"
                ])
        elif target_format == "wav":
            cmd.extend(["-c:a", WAV_BIT_DEPTH_CODECS.get((bitrate or "").lower(), WAV_DEFAULT_CODEC)])
        elif target_format == "flac":
            depth = FLAC_BIT_DEPTHS.get((bitrate or "").lower(), FLAC_DEFAULT_DEPTH)
            cmd.extend(["-c:a", "flac", "-sample_fmt", depth, "-compression_level", "8"])
            if can_embed_art:
                cmd.extend(["-c:v", "copy", "-disposition:v", "attached_pic"])
        elif target_format in ("aac", "m4a"):
            cmd.extend(["-c:a", "aac", "-b:a", lossy_bitrate, "-cutoff", "20000"])
            if can_embed_art:
                cmd.extend(["-c:v", "copy", "-disposition:v", "attached_pic"])
        elif target_format == "ogg":
            ogg_quality = {"q10": "10", "q8": "8", "q6": "6", "q4": "4"}.get(
                (bitrate or "").lower(), "7"
            )
            cmd.extend(["-c:a", "libvorbis", "-q:a", ogg_quality])
        elif target_format == "opus":
            cmd.extend(["-c:a", "libopus", "-b:a", lossy_bitrate])
        elif target_format == "alac":
            cmd.extend(["-c:a", "alac"])
        elif target_format in ("aiff", "aif"):
            cmd.extend(["-c:a", "pcm_s16be"])
        elif target_format == "ac3":
            cmd.extend(["-c:a", "ac3", "-b:a", lossy_bitrate])
        elif target_format == "mp2":
            cmd.extend(["-c:a", "mp2", "-b:a", lossy_bitrate])
        elif target_format == "wma":
            cmd.extend(["-c:a", "wmav2", "-b:a", lossy_bitrate])
        elif target_format == "caf":
            cmd.extend(["-c:a", "pcm_s16le"])
        elif target_format == "au":
            cmd.extend(["-c:a", "pcm_s16be"])

    # 2. Video Conversion
    elif target_format in SUPPORTED_VIDEO_FORMATS:
        video_quality = VIDEO_QUALITY_SETTINGS.get(
            (bitrate or "").lower(), VIDEO_QUALITY_SETTINGS["balanced"]
        )
        transform_filters = build_video_transform_filters(
            crop=crop,
            rotate=rotate,
            deinterlace=deinterlace,
            subtitle_burn_path=(subtitle_file if subtitle_mode_norm == "burn" else None),
            custom_vf=validated_custom_vf,
            input_path=input_path,
        )
        if target_format == "gif":
            cmd.append("-an")
            cmd.extend(["-loop", "0"])

            gif_fps = fps or video_quality["gif_fps"]
            scale_filter = ""
            res_lower = (resolution or "").lower()
            if "1080" in res_lower:
                scale_filter = "scale=1080:-2:flags=lanczos,"
            elif "720" in res_lower:
                scale_filter = "scale=720:-2:flags=lanczos,"
            elif "480" in res_lower:
                scale_filter = "scale=480:-2:flags=lanczos,"
            elif "360" in res_lower:
                scale_filter = "scale=360:-2:flags=lanczos,"
            elif "240" in res_lower:
                scale_filter = "scale=240:-2:flags=lanczos,"
            elif "original" in res_lower:
                scale_filter = ""
            else:
                scale_filter = "scale=480:-2:flags=lanczos,"

            transform_prefix = ",".join(transform_filters)
            if transform_prefix:
                transform_prefix += ","
            vf = f"{transform_prefix}fps={gif_fps},{scale_filter}split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3"
            cmd.extend(["-vf", vf])
        else:
            if fps:
                cmd.extend(["-r", str(fps), "-fps_mode", "cfr"])
            else:
                v_streams = [s for s in (resolved_info.get("streams", []) if resolved_info else []) if s.get("codec_type") == "video"]
                if v_streams:
                    r_fps = v_streams[0].get("r_frame_rate", "")
                    avg_fps = v_streams[0].get("avg_frame_rate", "")
                    if r_fps and avg_fps and r_fps != avg_fps and avg_fps != "0/0":
                        from fractions import Fraction

                        def _parse_fps(raw: str) -> float:
                            try:
                                return float(Fraction(raw))
                            except (ValueError, ZeroDivisionError, TypeError):
                                if "/" in raw:
                                    try:
                                        num, den = raw.split("/", 1)
                                        d = float(den)
                                        return float(num) / d if d else 0.0
                                    except (ValueError, ZeroDivisionError, TypeError):
                                        return 0.0
                                return 0.0

                        r_val = _parse_fps(r_fps)
                        avg_val = _parse_fps(avg_fps)
                        if r_val > 120.0 and 1.0 <= avg_val <= 120.0:
                            target_fps = f"{avg_val:.3f}".rstrip("0").rstrip(".")
                            cmd.extend(["-r", target_fps, "-fps_mode", "cfr"])
                        else:
                            cmd.extend(["-fps_mode", "cfr"])

            video_filters = list(transform_filters)
            if resolution == "4k":
                video_filters.append("scale=-2:2160")
            elif resolution == "1440p":
                video_filters.append("scale=-2:1440")
            elif resolution == "1080p":
                video_filters.append("scale=-2:1080")
            elif resolution == "720p":
                video_filters.append("scale=-2:720")
            elif resolution == "480p":
                video_filters.append("scale=-2:480")

            use_vp9_encoder = (
                video_codec_norm == "vp9"
                or (video_codec_norm == "auto" and target_format == "webm")
            )
            planned_audio_codec = None
            if enc_spec is not None and enc_spec.get("audio_codec"):
                planned_audio_codec = enc_spec["audio_codec"]
            elif use_vp9_encoder and target_format == "webm":
                planned_audio_codec = "libopus"
            else:
                _, planned_audio_codec = VIDEO_ENCODER_PROFILES.get(target_format, ("libx264", "aac"))

            audio_filters = []
            v_a_streams = [s for s in (resolved_info.get("streams", []) if resolved_info else []) if s.get("codec_type") == "audio"]
            input_channels = 2
            if v_a_streams:
                try:
                    input_channels = int(v_a_streams[0].get("channels", 2) or 2)
                except (ValueError, TypeError):
                    input_channels = 2
            if _should_downmix_to_stereo(
                audio_channels_norm, input_channels, target_format, planned_audio_codec
            ):
                audio_filters.append(_stereo_downmix_filter(input_channels))

            if reconstruct_frequency_loss:
                audio_filters.append("aexciter=freq=7500:ceil=20000:amount=2.5:drive=8.5:blend=0")

            if normalize_audio:
                audio_filters.append(build_loudnorm_filter(measured_loudness))

            if validated_custom_af:
                audio_filters.append(validated_custom_af)

            if audio_filters:
                cmd.extend(["-af", ",".join(audio_filters)])

            if audio_channels_norm == "mono":
                cmd.extend(["-ac", "1"])

            eff_a_bitrate = (audio_bitrate or video_quality.get("audio_bitrate", "original")).lower().strip()
            can_copy_audio = False
            if (
                eff_a_bitrate in ("original", "source", "copy")
                and not audio_filters
                and not reconstruct_frequency_loss
                and audio_channels_norm == "preserve"
                and audio_tracks_mode == "default"
            ):
                a_streams = [s for s in (resolved_info.get("streams", []) if resolved_info else []) if s.get("codec_type") == "audio"]
                if a_streams:
                    a_codec = (a_streams[0].get("codec_name") or "").lower()
                    can_copy_audio = is_audio_codec_compatible_with_container(a_codec, target_format)
                elif not resolved_info and not os.path.exists(input_path):
                    can_copy_audio = False
            if use_vp9_encoder:
                if enc_spec is not None and enc_spec.get("encoder") == "libvpx-vp9":
                    encoder_args = _apply_video_quality_to_encoder_args(
                        enc_spec["args"], "libvpx-vp9", (bitrate or "").lower(), resolution=resolution
                    )
                else:
                    vp9_pix_fmt = "yuv420p10le" if want_10bit else "yuv420p"
                    encoder_args = [
                        "-c:v", "libvpx-vp9",
                        "-row-mt", "1",
                        "-cpu-used", "4",
                        "-crf", str(video_quality["crf"]),
                        "-b:v", "0",
                        "-pix_fmt", vp9_pix_fmt,
                    ]
                cmd.extend(encoder_args)
            elif enc_spec is not None:
                enc_name = enc_spec["encoder"]
                if enc_name.endswith("_vaapi"):
                    # Software decode: upload frames to the VAAPI render device before encoding
                    upload_fmt = "p010le" if (want_10bit and enc_name == "hevc_vaapi") else "nv12"
                    video_filters.append(f"format={upload_fmt}")
                    video_filters.append("hwupload")
                encoder_args = _apply_video_quality_to_encoder_args(
                    enc_spec["args"], enc_name, (bitrate or "").lower(), resolution=resolution
                )
                cmd.extend(encoder_args)
            else:
                cpu_video_codec, _ = VIDEO_ENCODER_PROFILES.get(
                    target_format, ("libx264", "aac")
                )
                if video_codec_norm == "auto" and resolved_codec == "hevc" and hdr_mode_norm == "preserve":
                    cpu_video_codec = "libx265"
                if cpu_video_codec == "libx264":
                    cpu_preset = {
                        "original": "slow",
                        "best": "slow",
                        "high": "medium",
                        "balanced": "veryfast",
                        "small": "veryfast",
                    }.get((bitrate or "").lower(), "veryfast")
                    cmd.extend([
                        "-c:v", cpu_video_codec, "-preset", cpu_preset,
                        "-crf", str(video_quality["crf"]), "-pix_fmt", "yuv420p"
                    ])
                elif cpu_video_codec == "libx265":
                    cpu_preset = {
                        "original": "slow",
                        "best": "slow",
                        "high": "medium",
                        "balanced": "veryfast",
                        "small": "veryfast",
                    }.get((bitrate or "").lower(), "medium")
                    cmd.extend([
                        "-c:v", "libx265", "-preset", cpu_preset,
                        "-crf", str(video_quality["crf"]),
                        "-pix_fmt", "yuv420p10le" if want_10bit else "yuv420p",
                    ])
                elif cpu_video_codec == "libsvtav1":
                    svt_preset = {"original": "4", "best": "4", "high": "5", "balanced": "6", "small": "8"}.get((bitrate or "").lower(), "6")
                    svt_crf = {"original": "20", "best": "20", "high": "24", "balanced": "28", "small": "34"}.get((bitrate or "").lower(), "28")
                    cmd.extend([
                        "-c:v", cpu_video_codec, "-preset", svt_preset, "-crf", svt_crf,
                        "-pix_fmt", "yuv420p10le" if want_10bit else "yuv420p",
                    ])
                elif cpu_video_codec == "dnxhd":
                    dnx_profile = "dnxhr_hqx" if want_10bit else "dnxhr_hq"
                    dnx_pix_fmt = "yuv422p10le" if want_10bit else "yuv422p"
                    cmd.extend(["-c:v", "dnxhd", "-profile:v", dnx_profile, "-pix_fmt", dnx_pix_fmt])
                elif cpu_video_codec == "prores_ks":
                    cmd.extend([
                        "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0",
                        "-pix_fmt", "yuv422p10le",
                    ])
                elif cpu_video_codec == "ffv1":
                    cmd.extend([
                        "-c:v", "ffv1", "-level", "3", "-coder", "1", "-context", "1",
                        "-g", "1", "-slices", "24", "-slicecrc", "1",
                        "-pix_fmt", "yuv420p10le" if want_10bit else "yuv420p",
                    ])
                elif cpu_video_codec == "libvpx-vp9":
                    cmd.extend([
                        "-c:v", "libvpx-vp9", "-row-mt", "1", "-cpu-used", "4",
                        "-crf", str(video_quality["crf"]), "-b:v", "0",
                        "-pix_fmt", "yuv420p10le" if want_10bit else "yuv420p",
                    ])
                else:
                    quantizer = {"original": "2", "best": "2", "high": "3", "balanced": "5", "small": "8"}.get(
                        (bitrate or "").lower(), "5"
                    )
                    cmd.extend(["-c:v", cpu_video_codec, "-q:v", quantizer, "-pix_fmt", "yuv420p"])

            # Audio codec selection
            if can_copy_audio:
                cmd.extend(["-c:a", "copy"])
            else:
                target_a_bitrate = _normalize_lossy_audio_bitrate(eff_a_bitrate, "320k")
                if enc_spec is not None and enc_spec.get("audio_codec"):
                    audio_codec = enc_spec["audio_codec"]
                elif use_vp9_encoder and target_format == "webm":
                    audio_codec = "libopus"
                else:
                    _, audio_codec = VIDEO_ENCODER_PROFILES.get(target_format, ("libx264", "aac"))
                if audio_codec in _LOSSLESS_AUDIO_CODECS:
                    cmd.extend(["-c:a", audio_codec])
                else:
                    cmd.extend(["-c:a", audio_codec, "-b:a", target_a_bitrate])
                if sample_rate:
                    cmd.extend(["-ar", str(sample_rate)])

            # HEVC Apple/browser compatibility tag on MP4/MOV/M4V containers
            hevc_selected = (
                video_codec_norm == "hevc"
                or resolved_codec == "hevc"
                or (enc_spec is not None and str(enc_spec.get("encoder", "")).startswith("hevc"))
            )
            if hevc_selected and target_format in {"mp4", "mov", "m4v"} and "-tag:v" not in cmd:
                cmd.extend(["-tag:v", "hvc1"])

            # HDR metadata pass-through or SDR tonemap handling
            if hdr_preserve_active:
                source_transfer = str(color_info.get("color_transfer") or "").lower()
                out_transfer = source_transfer if source_transfer in {"smpte2084", "arib-std-b67"} else "smpte2084"
                _set_cmd_flag(cmd, "-color_primaries", "bt2020")
                _set_cmd_flag(cmd, "-color_trc", out_transfer)
                _set_cmd_flag(cmd, "-colorspace", "bt2020nc")
            elif hdr_mode_norm == "tonemap-sdr":
                if _active_has_zscale_support():
                    video_filters.append(_HDR_TONEMAP_SDR_FILTER)
                else:
                    _set_cmd_flag(cmd, "-color_primaries", "bt709")
                    _set_cmd_flag(cmd, "-color_trc", "bt709")
                    _set_cmd_flag(cmd, "-colorspace", "bt709")
                    _set_cmd_flag(cmd, "-pix_fmt", "yuv420p")

            explicit_video_mapping = (
                watermark_active
                or subtitle_mode_norm in ("copy", "convert")
                or audio_tracks_mode != "default"
            )
            if watermark_active:
                vf_chain = ",".join(video_filters)
                overlay_expr = watermark_overlay_expr(watermark_pos)
                if vf_chain:
                    filter_complex = (
                        f"[0:v]{vf_chain}[vbase];"
                        f"[vbase][{watermark_index}:v]{overlay_expr}[vout]"
                    )
                else:
                    filter_complex = f"[0:v][{watermark_index}:v]{overlay_expr}[vout]"
                cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]"])
            elif video_filters:
                cmd.extend(["-vf", ",".join(video_filters)])

            if explicit_video_mapping:
                if not watermark_active:
                    cmd.extend(["-map", "0:v:0?"])
                if audio_tracks_mode == "default":
                    cmd.extend(["-map", "0:a:0?"])
                elif audio_tracks_mode == "all":
                    cmd.extend(["-map", "0:a"])
                else:
                    for track_index in audio_track_indices:
                        cmd.extend(["-map", f"0:a:{track_index}"])
                if subtitle_mode_norm in ("copy", "convert"):
                    if subtitle_input_index is not None:
                        cmd.extend(["-map", f"{subtitle_input_index}:0"])
                    else:
                        cmd.extend(["-map", "0:s?"])
            if subtitle_mode_norm in ("strip", "burn"):
                cmd.append("-sn")
            if subtitle_mode_norm == "copy":
                cmd.extend(["-c:s", "copy"])
            elif subtitle_mode_norm == "convert":
                cmd.extend(["-c:s", _subtitle_codec_for_format(target_format, output_path)])
    # 3. Still-image export (stories and captured image media)
    elif target_format in SUPPORTED_IMAGE_FORMATS:
        cmd.extend(["-an", "-frames:v", "1"])
        image_encoder = IMAGE_FFMPEG_ENCODERS.get(target_format)
        if not image_encoder:
            raise ValueError(
                f"FFmpeg cannot export a video frame as {target_format.upper()}; use a still image input for this format."
            )
        if image_encoder == "mjpeg":
            cmd.extend(["-c:v", image_encoder, "-q:v", "2"])
        elif image_encoder == "png":
            cmd.extend(["-c:v", image_encoder, "-compression_level", "6"])
        elif image_encoder == "libwebp":
            image_quality = {"best": "95", "high": "90", "balanced": "80", "small": "65"}.get(
                (bitrate or "").lower(), "90"
            )
            cmd.extend(["-c:v", image_encoder, "-q:v", image_quality])
        else:
            cmd.extend(["-c:v", image_encoder])
    else:
        raise ValueError(f"Unsupported conversion format: '{target_format}'")

    cmd.extend(["-threads", "0"])
    cmd.append(output_path)
    return cmd


def _extract_png_frame(input_path: str, output_path: str, abort_event: Optional[Any] = None) -> str:
    """Decode the first video frame to a PNG, with cancellation and validation."""
    if abort_event and abort_event.is_set():
        raise KeyboardInterrupt("Conversion aborted by user.")

    cmd = build_ffmpeg_args(
        input_path=input_path,
        output_path=output_path,
        target_format="png",
        bitrate="best",
        normalize_audio=False,
        resolution="original",
        use_nvenc=False,
        use_gpu=False,
        stream_copy=False,
    )
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    start_extract = time.monotonic()
    max_frame_wait = 120.0
    try:
        while True:
            if abort_event and abort_event.is_set():
                process.kill()
                try:
                    _, stderr = process.communicate(timeout=1.0)
                except Exception:
                    stderr = b""
                if os.path.exists(output_path):
                    try:
                        os.remove(output_path)
                    except OSError:
                        pass
                raise KeyboardInterrupt("Conversion aborted by user.")
            if time.monotonic() - start_extract > max_frame_wait:
                process.kill()
                try:
                    _, stderr = process.communicate(timeout=1.0)
                except Exception:
                    stderr = b""
                raise TimeoutError("FFmpeg frame extraction timed out.")
            try:
                _, stderr = process.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.stderr:
            try:
                process.stderr.close()
            except OSError:
                pass
    if process.returncode != 0:
        category = FailureEvidence.ffmpeg(stderr).category.value
        raise RuntimeError(f"FFmpegProcessError: image frame extraction failed ({category}).")
    validate_output_file(output_path, "png")
    return output_path


def _extract_embedded_subtitle(input_path: str, temp_dir: str, ffmpeg_bin: str) -> Optional[str]:
    """Extract the first embedded subtitle stream to an SRT file for burn-in."""
    probe = probe_media_streams(input_path)
    if not probe:
        return None
    has_subtitle = any(
        isinstance(stream, dict) and stream.get("codec_type") == "subtitle"
        for stream in probe.get("streams", [])
    )
    if not has_subtitle:
        return None
    os.makedirs(temp_dir, exist_ok=True)
    output_path = os.path.join(temp_dir, f".janeconverter-burn-{os.getpid()}-{int(time.time() * 1000)}.srt")
    cmd = [
        ffmpeg_bin,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        SAFE_FFMPEG_PROTOCOLS,
        "-i",
        input_path,
        "-vn",
        "-an",
        "-map",
        "0:s:0",
        "-c:s",
        "srt",
        output_path,
    ]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
        return output_path
    try:
        os.remove(output_path)
    except OSError:
        pass
    return None


def _convert_media_impl(
    input_path: str,
    output_dir: str,
    output_filename: str,
    target_format: str,
    bitrate: str = "320k",
    sample_rate: int = 48000,
    normalize_audio: bool = False,
    resolution: str = "original",
    use_nvenc: bool = True,
    use_gpu: Optional[bool] = None,
    gpu_codec: Optional[str] = None,
    metadata: Optional[Dict[str, str]] = None,
    cover_path: Optional[str] = None,
    abort_event: Optional[Any] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    fps: Optional[float] = None,
    allow_stream_copy: bool = True,
    allow_lossless_png_recovery: bool = False,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    reconstruct_frequency_loss: bool = False,
    _method_override: Optional[str] = None,
    _recovery: Optional[RecoveryCoordinator] = None,
    expected_category: Optional[str] = None,
    audio_bitrate: Optional[str] = None,
    source_duration: Optional[float] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    audio_tracks: str = "default",
    audio_channels: str = "preserve",
    subtitle_mode: str = "auto",
    subtitle_file: Optional[str] = None,
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    watermark_pos: str = "bottom-right",
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
    image_lossless: bool = False,
    image_resize: Optional[str] = None,
    strip_metadata: bool = False,
    max_image_mp: float = 100.0,
    max_frames: int = 500,
) -> str:
    """
    Transcodes or stream-remuxes input_path into the specified target format and writes to output_dir.
    Optionally embeds cover art image and tags metadata.
    Automatically handles instant zero-loss stream-copying when safe, with fallback to transcode,
    hardware GPU fallback to multi-core CPU, and cover embedding fallback if needed.
    Validates output headers via ffprobe before reporting completion.
    """
    os.makedirs(output_dir, exist_ok=True)
    sample_rate = _normalize_sample_rate(sample_rate)
    _, input_ext = os.path.splitext(input_path)
    if input_ext.lower() in (".glb", ".gltf", ".obj", ".splat", ".ply", ".fbx"):
        stem = os.path.splitext(output_filename)[0]
        final_dest = get_unique_target_path(output_dir, f"{stem}{input_ext.lower()}")
        shutil.copy2(input_path, final_dest)
        if progress_callback:
            progress_callback(1.0, f"3D model ready: {os.path.basename(final_dest)}")
        return os.path.abspath(final_dest)
    target_format = target_format.lower().strip(".")
    if target_format in SUPPORTED_VIDEO_FORMATS:
        _validate_video_codec_compatibility(video_codec, target_format)
    if _recovery is None:
        _recovery = _create_recovery_coordinator(
            target_format=target_format, bitrate=bitrate, sample_rate=sample_rate,
            resolution=resolution, normalize_audio=normalize_audio, fps=fps,
            cover_path=cover_path, use_gpu=use_gpu, use_nvenc=use_nvenc,
            allow_lossless_png_recovery=allow_lossless_png_recovery, metadata=metadata,
            start_time=start_time, end_time=end_time,
            reconstruct_frequency_loss=reconstruct_frequency_loss,
            expected_category=expected_category,
            audio_bitrate=audio_bitrate,
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
        )

    if target_format in ("source", "original", ""):
        _recovery.start("source-preserve")
        # Preserve Quality Fast-Path: Zero conversion or re-encoding. Keep the pristine raw file!
        def report_raw(frac: float, msg: str):
            if progress_callback:
                progress_callback(frac, msg)

        _, in_ext = os.path.splitext(input_path)
        actual_ext = in_ext.lower().lstrip(".") or "media"
        image_extensions = {
            "JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif",
            "AVIF": "avif", "TIFF": "tif", "BMP": "bmp",
        }
        non_gif_av_exts = (SUPPORTED_AUDIO_FORMATS | SUPPORTED_VIDEO_FORMATS) - {"gif"}
        if actual_ext not in non_gif_av_exts:
            try:
                from PIL import Image
                with Image.open(input_path) as image:
                    decoded_format = image.format
                    image.verify()
                if decoded_format in image_extensions:
                    actual_ext = image_extensions[decoded_format]
            except (OSError, ValueError):
                pass

        # Probe input to understand stream topology and preserve audio streams natively
        probe = probe_media_streams(input_path) or {}
        streams = probe.get("streams", [])
        has_video = any(s.get("codec_type") == "video" for s in streams)
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        is_audio_context = bool(
            (expected_category and str(expected_category).lower() in ("audio", "music"))
            or (has_audio and not has_video and actual_ext not in SUPPORTED_IMAGE_FORMATS)
        )

        preferred_ext = actual_ext
        if is_audio_context and has_audio and audio_stream:
            codec_name = (audio_stream.get("codec_name") or "").lower()
            codec_to_ext = {
                "opus": "opus",
                "vorbis": "ogg",
                "flac": "flac",
                "aac": "m4a",
                "alac": "m4a",
                "mp3": "mp3",
                "pcm_s16le": "wav",
                "pcm_s24le": "wav",
                "pcm_f32le": "wav",
            }
            if actual_ext in {"webm", "mkv", "matroska", "weba", "mka", "mp4", "m4v", "ts"}:
                preferred_ext = codec_to_ext.get(codec_name, actual_ext)

        raw_stem, raw_ext = os.path.splitext(output_filename)
        if raw_ext.lower() in KNOWN_MEDIA_EXTENSIONS or raw_ext.lower() in {f".{actual_ext}", f".{preferred_ext}"}:
            stem = raw_stem
        else:
            stem = output_filename
        dest_filename = f"{stem}.{preferred_ext}" if not output_filename.lower().endswith(f".{preferred_ext}") else output_filename
        destination_path = get_unique_target_path(output_dir, dest_filename)

        remux_succeeded = False
        if preferred_ext != actual_ext or start_time or end_time:
            report_raw(0.70, f"Preserving source quality: exporting raw {preferred_ext.upper()} stream without re-encoding...")
            cmd = [get_ffmpeg_binary(), "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
            if start_time:
                cmd.extend(["-ss", start_time])
            if end_time:
                cmd.extend(["-to", end_time])
            cmd.extend(["-protocol_whitelist", SAFE_FFMPEG_PROTOCOLS])
            cmd.extend(["-i", input_path])
            if is_audio_context:
                cmd.extend(["-vn", "-c:a", "copy"])
            else:
                cmd.extend(["-c", "copy"])
            cmd.extend(["-threads", "0", destination_path])
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=300,
            )
            if res.returncode == 0 and os.path.isfile(destination_path) and os.path.getsize(destination_path) > 0:
                actual_ext = preferred_ext
                remux_succeeded = True
            elif start_time or end_time:
                raise RuntimeError(f"FFmpegProcessError: lossless stream trim failed: {res.stderr.decode('utf-8', errors='replace')}")

        if not remux_succeeded and actual_ext != preferred_ext:
            # Fallback to pristine copy with original extension
            dest_filename = f"{stem}.{actual_ext}" if not output_filename.lower().endswith(f".{actual_ext}") else output_filename
            destination_path = get_unique_target_path(output_dir, dest_filename)

        if not remux_succeeded:
            report_raw(0.70, f"Preserving source quality: keeping raw {actual_ext.upper()} stream without re-encoding...")
            if os.path.abspath(input_path) != os.path.abspath(destination_path):
                shutil.copy2(input_path, destination_path)

        validate_output_file(
            destination_path,
            actual_ext,
            require_video=False if is_audio_context else (True if has_video else None),
        )
        report_raw(1.0, f"Conversion complete: {os.path.basename(destination_path)}")
        return destination_path

    active_gpu = use_gpu if use_gpu is not None else use_nvenc
    raw_stem, raw_ext = os.path.splitext(output_filename)
    if raw_ext.lower() in KNOWN_MEDIA_EXTENSIONS or raw_ext.lower() == f".{target_format}":
        stem = raw_stem
    else:
        stem = output_filename
    output_extension = OUTPUT_FILE_EXTENSIONS.get(target_format, target_format)
    destination_path = get_unique_target_path(output_dir, f"{stem}.{output_extension}")

    if abort_event and abort_event.is_set():
        raise KeyboardInterrupt("Conversion aborted by user.")

    ffmpeg_bin = get_ffmpeg_binary()

    def require_ffmpeg() -> None:
        if not shutil.which(ffmpeg_bin) and not os.path.isfile(ffmpeg_bin):
            raise FileNotFoundError(
                "FFmpeg executable not found. Please install FFmpeg, add it to PATH, or place ffmpeg.exe in the JaneConverter directory."
            )

    def report(frac: float, msg: str):
        if progress_callback:
            progress_callback(frac, msg)

    if target_format in SUPPORTED_IMAGE_FORMATS and os.path.isfile(input_path):
        from PIL import Image
        from .image_format import convert_image_format

        try:
            with Image.open(input_path) as image:
                image.verify()
            input_is_still_image = True
        except Exception:
            input_is_still_image = False

        # Pillow decodes still and animated images directly. This handles JFIF
        # and the wider family of Pillow-readable inputs without asking FFmpeg
        # to guess from a filename or discard animation.
        if input_is_still_image:
            _recovery.start("image-pillow")
            report(0.70, f"Converting image to {target_format.upper()}...")
            try:
                convert_image_format(
                    input_path,
                    target_format,
                    bitrate,
                    output_path=destination_path,
                    remove_source=False,
                    lossless=image_lossless,
                    resize=image_resize,
                    strip_metadata=strip_metadata,
                    max_image_mp=max_image_mp,
                    max_frames=max_frames,
                )
                validate_output_file(destination_path, target_format)
            except Exception:
                if os.path.exists(destination_path):
                    try:
                        os.remove(destination_path)
                    except OSError:
                        pass
                raise
            report(1.0, f"Conversion complete: {os.path.basename(destination_path)}")
            return destination_path

        # Extract one PNG frame first and let Pillow write the requested format.
        # GIF remains on the animated video path when its input is a video.
        if target_format != "gif":
            source_extension = os.path.splitext(input_path)[1].lower().lstrip(".")
            is_image_source = source_extension in SUPPORTED_IMAGE_FORMATS | {
                "avif", "heic", "heif", "jxl", "jp2", "j2k", "psd", "qoi"
            }
            if is_image_source:
                source_probe = probe_media_streams(input_path) or {}
                frames = [stream.get("nb_frames") for stream in source_probe.get("streams", [])
                          if stream.get("codec_type") == "video"]
                if not frames or any(not str(value).isdigit() or int(value) != 1 for value in frames):
                    raise RuntimeError("InputInvalid: the image decoder could not confirm a single frame; no frame was discarded.")
                _recovery.start("image-pillow")
                failure = FailureEvidence("image-decode", FailureCategory.DECODER, True, "image:decoder")
                if _recovery.next_method(failure) != "image-ffmpeg-frame":
                    raise RuntimeError("InputInvalid: no image decoder can preserve this source.")
            _recovery.start("image-ffmpeg-frame")
            require_ffmpeg()
            report(0.70, f"Extracting a frame for {target_format.upper()} output...")
            try:
                with tempfile.TemporaryDirectory(prefix=".janeconverter-image-", dir=output_dir) as frame_dir:
                    frame_path = _extract_png_frame(input_path, os.path.join(frame_dir, "frame.png"), abort_event)
                    convert_image_format(
                        frame_path,
                        target_format,
                        bitrate,
                        output_path=destination_path,
                        remove_source=False,
                        lossless=image_lossless,
                        resize=image_resize,
                        strip_metadata=strip_metadata,
                        max_image_mp=max_image_mp,
                        max_frames=max_frames,
                    )
                validate_output_file(destination_path, target_format)
            except Exception:
                if os.path.exists(destination_path):
                    try:
                        os.remove(destination_path)
                    except OSError:
                        pass
                raise
            report(1.0, f"Conversion complete: {os.path.basename(destination_path)}")
            return destination_path

    require_ffmpeg()

    media_probe = (
        probe_media_streams(input_path)
        if (
            target_format in SUPPORTED_AUDIO_FORMATS
            or allow_stream_copy
            or normalize_audio
            or _normalize_subtitle_mode(subtitle_mode) == "burn"
            or target_format in SUPPORTED_SUBTITLE_FORMATS
        )
        else None
    )
    input_sample_rate = None
    input_channels = 2
    if media_probe:
        audio_streams = [s for s in media_probe.get("streams", []) if s.get("codec_type") == "audio"]
        input_sample_rate = next(
            (
                int(stream["sample_rate"])
                for stream in audio_streams
                if stream.get("sample_rate")
                and str(stream["sample_rate"]).isdigit()
            ),
            None,
        )
        if audio_streams:
            try:
                input_channels = int(audio_streams[0].get("channels", 2) or 2)
            except (ValueError, TypeError):
                input_channels = 2

    can_copy = allow_stream_copy and is_stream_copy_safe(
        input_path=input_path,
        target_format=target_format,
        sample_rate=sample_rate,
        normalize_audio=normalize_audio,
        resolution=resolution,
        cover_path=cover_path,
        probed_info=media_probe,
        reconstruct_frequency_loss=reconstruct_frequency_loss,
        bitrate=bitrate,
        audio_bitrate=audio_bitrate,
        fps=fps,
        video_codec=video_codec,
        color_depth=color_depth,
        hdr_mode=hdr_mode,
        video_profile=video_profile,
        crop=crop,
        rotate=rotate,
        deinterlace=deinterlace,
        watermark=watermark,
        custom_vf=custom_vf,
        custom_af=custom_af,
        subtitle_mode=subtitle_mode,
        audio_channels=audio_channels,
        audio_tracks=audio_tracks,
    )
    method = _method_override or ("stream-copy" if can_copy else "gpu-transcode" if active_gpu and target_format in HARDWARE_VIDEO_FORMATS else "cpu-transcode")
    _recovery.start(method)

    effective_subtitle_file = subtitle_file
    temporary_subtitle_file: Optional[str] = None
    if (
        _normalize_subtitle_mode(subtitle_mode) == "burn"
        and not effective_subtitle_file
        and target_format in SUPPORTED_VIDEO_FORMATS
        and target_format != "gif"
    ):
        temporary_subtitle_file = _extract_embedded_subtitle(
            input_path, os.path.dirname(destination_path), ffmpeg_bin
        )
        if temporary_subtitle_file:
            effective_subtitle_file = temporary_subtitle_file

    if can_copy:
        report(0.70, f"Compatible streams detected: instant stream remuxing to {target_format.upper()}...")
        cmd = build_ffmpeg_args(
            input_path=input_path,
            output_path=destination_path,
            target_format=target_format,
            bitrate=bitrate,
            sample_rate=sample_rate,
            normalize_audio=False,
            resolution=resolution,
            use_nvenc=False,
            use_gpu=False,
            metadata=metadata,
            cover_path=cover_path,
            probed_info=media_probe,
            input_sample_rate=input_sample_rate,
            fps=fps,
            stream_copy=True,
            start_time=start_time,
            end_time=end_time,
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
            subtitle_mode=subtitle_mode,
            subtitle_file=effective_subtitle_file,
            audio_tracks=audio_tracks,
            audio_channels=audio_channels,
        )
    else:
        measured_loudness = None
        if normalize_audio and os.path.isfile(input_path):
            report(0.68, "Analyzing audio loudness dynamics (linear EBU R128 pass)...")
            downmix_filter = (
                _stereo_downmix_filter(input_channels)
                if _should_downmix_to_stereo(
                    _normalize_audio_channels(audio_channels),
                    input_channels,
                    target_format,
                )
                else None
            )
            measured_loudness = measure_audio_loudness(
                input_path,
                ffmpeg_bin=ffmpeg_bin,
                sample_rate=sample_rate,
                input_sample_rate=input_sample_rate,
                start_time=start_time,
                end_time=end_time,
                reconstruct_frequency_loss=reconstruct_frequency_loss,
                abort_event=abort_event,
                downmix_filter=downmix_filter,
            )

        report(0.70, f"Transcoding media to {target_format.upper()}...")
        cmd = build_ffmpeg_args(
            input_path=input_path,
            output_path=destination_path,
            target_format=target_format,
            bitrate=bitrate,
            sample_rate=sample_rate,
            normalize_audio=normalize_audio,
            resolution=resolution,
            use_nvenc=active_gpu,
            use_gpu=active_gpu,
            gpu_codec=gpu_codec,
            metadata=metadata,
            cover_path=cover_path,
            probed_info=media_probe,
            input_sample_rate=input_sample_rate,
            fps=fps,
            stream_copy=False,
            measured_loudness=measured_loudness,
            start_time=start_time,
            end_time=end_time,
            reconstruct_frequency_loss=reconstruct_frequency_loss,
            audio_bitrate=audio_bitrate,
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
            subtitle_mode=subtitle_mode,
            subtitle_file=effective_subtitle_file,
            audio_tracks=audio_tracks,
            audio_channels=audio_channels,
            crop=crop,
            rotate=rotate,
            deinterlace=deinterlace,
            watermark=watermark,
            watermark_pos=watermark_pos,
            custom_vf=custom_vf,
            custom_af=custom_af,
        )
    # Request machine-readable progress on stdout (inserted before the output path)
    cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats"] + [cmd[-1]]
    active_cmd = list(cmd)
    adaptations_performed = 0
    max_command_adaptations = 3

    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc: Optional[subprocess.Popen] = None
    reader_thread: Optional[threading.Thread] = None
    progress_thread: Optional[threading.Thread] = None

    try:
        validate_ffmpeg_capabilities(cmd)
        while True:
            proc = subprocess.Popen(
                active_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                creationflags=no_window
            )

            stderr_chunks: deque[bytes] = deque()
            stderr_total = 0
            stderr_max_bytes = 256 * 1024

            def read_stderr():
                nonlocal stderr_total
                try:
                    while True:
                        try:
                            chunk = proc.stderr.read(16384)
                        except TypeError:
                            chunk = proc.stderr.read()
                            if chunk:
                                stderr_chunks.append(chunk[-stderr_max_bytes:])
                            break
                        if not chunk:
                            break
                        stderr_chunks.append(chunk)
                        stderr_total += len(chunk)
                        while stderr_total > stderr_max_bytes and len(stderr_chunks) > 1:
                            stderr_total -= len(stderr_chunks.popleft())
                except (OSError, ValueError):
                    pass

            duration = None
            if media_probe and isinstance(media_probe.get("format"), dict):
                raw_dur = media_probe["format"].get("duration")
                if raw_dur is not None:
                    try:
                        duration = float(raw_dur)
                    except (TypeError, ValueError):
                        duration = None
            if (duration is None or duration <= 0) and source_duration and source_duration > 0:
                try:
                    duration = float(source_duration)
                except (TypeError, ValueError):
                    pass
            if duration is None or duration <= 0:
                duration = probe_media_duration(input_path)
            if duration and duration > 0:
                s_sec = parse_time_offset_seconds(start_time) if start_time else None
                e_sec = parse_time_offset_seconds(end_time) if end_time else None
                effective_start = max(0.0, s_sec) if s_sec is not None else 0.0
                effective_end = min(duration, e_sec) if e_sec is not None else duration
                if effective_end > effective_start:
                    duration = effective_end - effective_start
            transcode_base, transcode_span = 0.75, 0.24
            last_report_time = [0.0]
            cur_speed = [""]

            def read_progress():
                for raw_line in iter(proc.stdout.readline, b""):
                    try:
                        line = raw_line.decode("ascii", errors="ignore").strip()
                        if not line or "=" not in line:
                            continue
                        key, _, value = line.partition("=")
                        if key == "speed":
                            cur_speed[0] = value.strip()
                        if key == "progress" and value == "end":
                            try:
                                report(0.99, "Transcode finishing up...")
                            except Exception:
                                pass
                            continue
                        if duration and duration > 0 and key in ("out_time_us", "out_time_ms"):
                            try:
                                out_us = float(value)
                            except ValueError:
                                continue
                            frac = max(0.0, min(1.0, out_us / (duration * 1_000_000.0)))
                            now = time.time()
                            if frac > 0 and now - last_report_time[0] >= 0.5:
                                last_report_time[0] = now
                                spd_info = f" (speed {cur_speed[0]})" if cur_speed[0] else ""
                                try:
                                    report(
                                        transcode_base + transcode_span * frac,
                                        f"Transcoding {target_format.upper()}: {int(frac * 100)}%{spd_info}"
                                    )
                                except Exception:
                                    pass
                        elif not duration and key == "out_time":
                            now = time.time()
                            if now - last_report_time[0] >= 1.0:
                                last_report_time[0] = now
                                time_val = value.strip().split(".")[0]
                                spd_info = f" speed {cur_speed[0]}" if cur_speed[0] else ""
                                try:
                                    report(
                                        0.75,
                                        f"Transcoding {target_format.upper()} (time {time_val}{spd_info})..."
                                    )
                                except Exception:
                                    pass
                    except Exception:
                        pass

            reader_thread = threading.Thread(target=read_stderr, daemon=True)
            reader_thread.start()
            progress_thread = threading.Thread(target=read_progress, daemon=True)
            progress_thread.start()

            while proc.poll() is None:
                if abort_event and abort_event.is_set():
                    proc.kill()
                    proc.wait()
                    reader_thread.join(timeout=1.0)
                    progress_thread.join(timeout=1.0)
                    if os.path.exists(destination_path):
                        try:
                            os.remove(destination_path)
                        except OSError:
                            pass
                    raise KeyboardInterrupt("Conversion aborted by user.")
                attempt_elapsed = time.monotonic() - _recovery.attempts[-1].started_at if _recovery.attempts else 0.0
                total_elapsed = time.monotonic() - _recovery.started_at
                is_stalled = (
                    attempt_elapsed > STRATEGIES[method].max_seconds
                    or (len(_recovery.attempts) > 1 and total_elapsed > _recovery.max_recovery_seconds)
                )
                if is_stalled:
                    proc.kill()
                    proc.wait()
                    reader_thread.join(timeout=1.0)
                    progress_thread.join(timeout=1.0)
                    if os.path.exists(destination_path):
                        try:
                            os.remove(destination_path)
                        except OSError:
                            pass
                    raise RuntimeError("Conversion recovery stopped at its time limit.")
                try:
                    proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except TypeError:
                    time.sleep(0.05)

            proc.wait()
            reader_thread.join(timeout=2.0)
            progress_thread.join(timeout=2.0)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            stderr = b"".join(stderr_chunks)[-stderr_max_bytes:] if stderr_chunks else b""

            if proc.returncode == 0:
                if normalize_audio:
                    text = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else str(stderr)
                    modes = re.findall(r'"normalization_type"\s*:\s*"(linear|dynamic)"', text, re.I)
                    mode = modes[-1].lower() if modes else "unconfirmed"
                    report(0.99, f"Normalization mode: {mode}." + (" FFmpeg used dynamic processing to meet the loudness and peak targets." if mode == "dynamic" else ""))
                break

            if adaptations_performed < max_command_adaptations:
                adapted = adapt_ffmpeg_command(active_cmd, stderr)
                if adapted is not None and adapted != active_cmd:
                    if os.path.exists(destination_path):
                        try:
                            os.remove(destination_path)
                        except OSError:
                            pass
                    report(0.72, "Adaptive JIT Recovery: Rewriting command parameters to resolve runtime flag incompatibility...")
                    active_cmd = adapted
                    adaptations_performed += 1
                    continue

            raise subprocess.CalledProcessError(proc.returncode, active_cmd, output=b"", stderr=stderr)

    except KeyboardInterrupt:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
            if reader_thread is not None:
                reader_thread.join(timeout=1.0)
            if progress_thread is not None:
                progress_thread.join(timeout=1.0)
        if os.path.exists(destination_path):
            try:
                os.remove(destination_path)
            except OSError:
                pass
        raise

    except subprocess.CalledProcessError as e:
        # Clean up the partial output so retries don't leave orphaned truncated files
        if os.path.exists(destination_path):
            try:
                os.remove(destination_path)
            except OSError:
                pass

        failure = FailureEvidence.ffmpeg(e.stderr)
        category = failure.category

        try:
            from .paths import APP_DATA_DIR
            triggering_cat = (
                _recovery.attempts[0].result
                if _recovery and len(_recovery.attempts) > 1 and _recovery.attempts[0].result is not None
                else category
            )
            record_local_failure(
                os.path.join(APP_DATA_DIR, "recovery-evidence.json"),
                target=target_format,
                failed_method=method,
                category=triggering_cat,
            )
        except OSError:
            pass

        next_method = _recovery.next_method(failure)
        if next_method:
            report(0.75, f"{method} could not finish ({category.value}); trying {next_method}...")
            recovery_carry = dict(
                audio_tracks=audio_tracks,
                audio_channels=audio_channels,
                subtitle_mode=subtitle_mode,
                subtitle_file=subtitle_file,
                crop=crop,
                rotate=rotate,
                deinterlace=deinterlace,
                watermark=watermark,
                watermark_pos=watermark_pos,
                custom_vf=custom_vf,
                custom_af=custom_af,
                image_lossless=image_lossless,
                image_resize=image_resize,
                strip_metadata=strip_metadata,
                max_image_mp=max_image_mp,
                max_frames=max_frames,
            )
            if next_method == "cover-normalized":
                from PIL import Image, ImageOps
                with tempfile.TemporaryDirectory(prefix=".janeconverter-cover-", dir=output_dir) as cover_dir:
                    normalized_cover = os.path.join(cover_dir, "cover.png")
                    try:
                        with Image.open(cover_path) as cover_image:
                            if getattr(cover_image, "n_frames", 1) != 1:
                                raise ValueError("animated cover")
                            c_img = ImageOps.exif_transpose(cover_image.copy())
                            if c_img.mode in ("CMYK", "P", "1", "LA") or c_img.mode == "RGBA":
                                c_img = c_img.convert("RGB")
                            c_img.save(normalized_cover, "PNG")
                    except (OSError, ValueError) as cover_error:
                        raise RuntimeError("InputInvalid: requested cover art could not be normalized without loss.") from cover_error
                    return convert_media(
                        input_path=input_path, output_dir=output_dir,
                        output_filename=output_filename, target_format=target_format,
                        bitrate=bitrate, sample_rate=sample_rate,
                        normalize_audio=normalize_audio, resolution=resolution,
                        use_nvenc=False, use_gpu=False, metadata=metadata,
                        cover_path=normalized_cover, abort_event=abort_event,
                        progress_callback=progress_callback, fps=fps,
                        allow_stream_copy=False,
                        allow_lossless_png_recovery=allow_lossless_png_recovery,
                        start_time=start_time, end_time=end_time,
                        reconstruct_frequency_loss=reconstruct_frequency_loss,
                        expected_category=expected_category,
                        audio_bitrate=audio_bitrate,
                        source_duration=source_duration,
                        video_codec=video_codec,
                        color_depth=color_depth,
                        hdr_mode=hdr_mode,
                        video_profile=video_profile,
                        **recovery_carry,
                        _method_override="cover-normalized", _recovery=_recovery,
                    )
            elif next_method == "universal-transcode":
                universal_target = "mp4"
                report(0.75, f"Adaptive Preset Reroute: Specialized video preset failed ({category.value}); rerouting to universal {universal_target.upper()} transcode...")
                _recovery.start("universal-transcode")
                universal_recovery = RecoveryCoordinator(
                    replace(
                        _recovery.intent,
                        target_format=universal_target,
                        quality="balanced",
                        gpu_allowed=False,
                        allow_png_fallback=False,
                        video_codec="auto",
                        color_depth="auto",
                        hdr_mode="auto",
                        video_profile=None,
                    ),
                    evidence_path=_recovery.evidence_path,
                )
                return convert_media(
                    input_path=input_path,
                    output_dir=output_dir,
                    output_filename=output_filename,
                    target_format=universal_target,
                    bitrate="balanced",
                    sample_rate=sample_rate,
                    normalize_audio=normalize_audio,
                    resolution=resolution,
                    use_nvenc=False,
                    use_gpu=False,
                    metadata=metadata,
                    cover_path=cover_path,
                    abort_event=abort_event,
                    progress_callback=progress_callback,
                    fps=fps,
                    allow_stream_copy=False,
                    allow_lossless_png_recovery=allow_lossless_png_recovery,
                    start_time=start_time,
                    end_time=end_time,
                    reconstruct_frequency_loss=reconstruct_frequency_loss,
                    expected_category=expected_category,
                    audio_bitrate=_normalize_lossy_audio_bitrate(audio_bitrate or "192k", "192k") if audio_bitrate else None,
                    source_duration=source_duration,
                    video_codec="auto",
                    color_depth="auto",
                    hdr_mode="auto",
                    video_profile=None,
                    **recovery_carry,
                    _method_override="cpu-transcode",
                    _recovery=universal_recovery,
                )
            elif next_method == "audio-transcode":
                audio_target = "flac" if target_format in {"flac", "wav"} else "mp3"
                audio_quality = "24-bit" if audio_target == "flac" else _normalize_lossy_audio_bitrate(audio_bitrate or "320k", "320k")
                report(0.75, f"Adaptive Audio Reroute: Audio transcode failed ({category.value}); rerouting to universal {audio_target.upper()}...")
                _recovery.start("audio-transcode")
                audio_recovery = RecoveryCoordinator(
                    replace(
                        _recovery.intent,
                        target_format=audio_target,
                        quality=audio_quality,
                        gpu_allowed=False,
                        allow_png_fallback=False,
                        video_codec="auto",
                        color_depth="auto",
                        hdr_mode="auto",
                        video_profile=None,
                    ),
                    attempts=[Attempt("audio-transcode")],
                    evidence_path=_recovery.evidence_path,
                )
                return convert_media(
                    input_path=input_path,
                    output_dir=output_dir,
                    output_filename=output_filename,
                    target_format=audio_target,
                    bitrate=audio_quality,
                    sample_rate=sample_rate,
                    normalize_audio=normalize_audio,
                    resolution=resolution,
                    use_nvenc=False,
                    use_gpu=False,
                    metadata=metadata,
                    cover_path=cover_path,
                    abort_event=abort_event,
                    progress_callback=progress_callback,
                    fps=fps,
                    allow_stream_copy=False,
                    allow_lossless_png_recovery=allow_lossless_png_recovery,
                    start_time=start_time,
                    end_time=end_time,
                    reconstruct_frequency_loss=reconstruct_frequency_loss,
                    expected_category=expected_category,
                    audio_bitrate=audio_quality,
                    source_duration=source_duration,
                    video_codec="auto",
                    color_depth="auto",
                    hdr_mode="auto",
                    video_profile=None,
                    **recovery_carry,
                    _method_override="cpu-transcode",
                    _recovery=audio_recovery,
                )
            return convert_media(
                input_path=input_path,
                output_dir=output_dir,
                output_filename=output_filename,
                target_format=target_format,
                bitrate=bitrate,
                sample_rate=sample_rate,
                normalize_audio=normalize_audio,
                resolution=resolution,
                use_nvenc=next_method == "gpu-transcode",
                use_gpu=next_method == "gpu-transcode",
                gpu_codec=gpu_codec if next_method == "gpu-transcode" else None,
                metadata=metadata,
                cover_path=cover_path,
                abort_event=abort_event,
                progress_callback=progress_callback,
                fps=fps,
                allow_stream_copy=False,
                allow_lossless_png_recovery=allow_lossless_png_recovery,
                start_time=start_time,
                end_time=end_time,
                reconstruct_frequency_loss=reconstruct_frequency_loss,
                expected_category=expected_category,
                audio_bitrate=audio_bitrate,
                source_duration=source_duration,
                video_codec=video_codec,
                color_depth=color_depth,
                hdr_mode=hdr_mode,
                video_profile=video_profile,
                **recovery_carry,
                _recovery=_recovery,
            )
        try:
            from .paths import APP_DATA_DIR
            quarantine_failure(
                os.path.join(APP_DATA_DIR, "quarantine"),
                _recovery,
                diagnostic=f"{method} failed ({category.value})"
            )
        except OSError:
            pass
        raise RuntimeError(f"FFmpegProcessError: {method} failed ({category.value}); no policy-safe recovery remains.") from e
    finally:
        if temporary_subtitle_file:
            try:
                os.remove(temporary_subtitle_file)
            except OSError:
                pass

    try:
        validate_output_file(destination_path, target_format)
    except Exception as val_err:
        if os.path.exists(destination_path):
            try:
                os.remove(destination_path)
            except OSError:
                pass
        val_msg = str(val_err)
        if val_msg.startswith("ValidationFailed:"):
            raise RuntimeError(val_msg) from val_err
        raise RuntimeError(f"Output validation error: {val_msg}") from val_err

    if len(_recovery.attempts) > 1:
        report(1.0, f"Conversion complete using {method} after bounded recovery: {os.path.basename(destination_path)}")
    else:
        report(1.0, f"Conversion complete: {os.path.basename(destination_path)}")
    return destination_path


_STAGING_CLEANUP_LOCK = threading.Lock()
_LAST_STAGING_CLEANUP: Dict[str, float] = {}


def _create_recovery_coordinator(
    target_format: str,
    bitrate: str,
    sample_rate: int,
    resolution: str,
    normalize_audio: bool,
    fps: Optional[int],
    cover_path: Optional[str],
    use_gpu: Optional[bool],
    use_nvenc: bool,
    allow_lossless_png_recovery: bool,
    metadata: Optional[Dict[str, str]],
    start_time: Optional[str],
    end_time: Optional[str],
    reconstruct_frequency_loss: bool,
    expected_category: Optional[str],
    audio_bitrate: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
) -> RecoveryCoordinator:
    try:
        from .paths import APP_DATA_DIR
        ev_path = os.path.join(APP_DATA_DIR, "recovery-evidence.json")
    except Exception:
        ev_path = None
    norm_fmt = target_format.lower().strip(".")
    return RecoveryCoordinator(OutputIntent(
        target_format=norm_fmt,
        quality=bitrate,
        sample_rate=sample_rate,
        resolution=resolution,
        normalize_audio=normalize_audio,
        fps=fps,
        cover_required=bool(cover_path),
        gpu_allowed=bool((use_gpu if use_gpu is not None else use_nvenc) and norm_fmt in HARDWARE_VIDEO_FORMATS),
        allow_png_fallback=allow_lossless_png_recovery,
        metadata=tuple((key, value) for key, value in (metadata or {}).items() if value),
        start_time=start_time,
        end_time=end_time,
        reconstruct_frequency_loss=reconstruct_frequency_loss,
        expected_category=expected_category,
        audio_bitrate=audio_bitrate,
        video_codec=_normalize_video_codec(video_codec),
        color_depth=str(color_depth or "auto").strip().lower(),
        hdr_mode=str(hdr_mode or "auto").strip().lower(),
        video_profile=video_profile,
    ), evidence_path=ev_path)


def cleanup_stale_staging_directories(directory: str, max_age_seconds: float = 86400.0) -> int:
    """Remove orphaned .janeconverter-convert-* temporary staging folders older than max_age_seconds."""
    if not os.path.isdir(directory):
        return 0
    cleaned = 0
    now = time.time()
    try:
        for entry in os.scandir(directory):
            if entry.is_dir() and entry.name.startswith(".janeconverter-convert-"):
                try:
                    mtime = entry.stat().st_mtime
                    if (now - mtime) >= max_age_seconds:
                        shutil.rmtree(entry.path, ignore_errors=True)
                        cleaned += 1
                except OSError:
                    pass
    except OSError:
        pass
    return cleaned


def _format_duration_label(seconds: float) -> str:
    """Format a duration in seconds as H:MM:SS or M:SS."""
    total_seconds = max(0, int(round(seconds)))
    hours, rem = divmod(total_seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _validate_trim_range(
    input_path: str,
    start_time: Optional[str],
    end_time: Optional[str],
    source_duration: Optional[float] = None,
) -> None:
    """Validate that trim offsets are ordered and within the source media duration."""
    if not start_time and not end_time:
        return

    start_sec = parse_time_offset_seconds(start_time)
    end_sec = parse_time_offset_seconds(end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError(
            f"Invalid trim range: end time ({end_time}) must be greater than start time ({start_time})."
        )

    effective_duration: Optional[float] = None
    if isinstance(source_duration, (int, float)) and source_duration > 0:
        effective_duration = float(source_duration)
    elif input_path and os.path.isfile(input_path):
        probe = probe_media_streams(input_path)
        if probe:
            fmt_dur = probe.get("format", {}).get("duration")
            try:
                if fmt_dur is not None and float(fmt_dur) > 0:
                    effective_duration = float(fmt_dur)
            except (TypeError, ValueError):
                pass
            if effective_duration is None:
                stream_durs: list[float] = []
                for stream in probe.get("streams", []):
                    try:
                        val = stream.get("duration")
                        if val is not None and float(val) > 0:
                            stream_durs.append(float(val))
                    except (TypeError, ValueError):
                        continue
                if stream_durs:
                    effective_duration = max(stream_durs)

    if effective_duration is not None and effective_duration > 0 and start_sec is not None and start_sec >= effective_duration:
        raise ValueError(
            f"Invalid trim range: start time ({start_time}) is past the media duration ({_format_duration_label(effective_duration)}). "
            "Clear or adjust Trim start/end time in Advanced Settings and try again."
        )


def convert_media(
    input_path: str,
    output_dir: str,
    output_filename: str,
    target_format: str,
    bitrate: str = "320k",
    sample_rate: int = 48000,
    normalize_audio: bool = False,
    resolution: str = "original",
    use_nvenc: bool = True,
    use_gpu: Optional[bool] = None,
    gpu_codec: Optional[str] = None,
    metadata: Optional[Dict[str, str]] = None,
    cover_path: Optional[str] = None,
    abort_event: Optional[Any] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    fps: Optional[int] = None,
    allow_stream_copy: bool = True,
    allow_lossless_png_recovery: bool = False,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    reconstruct_frequency_loss: bool = False,
    _method_override: Optional[str] = None,
    _recovery: Optional[RecoveryCoordinator] = None,
    expected_category: Optional[str] = None,
    audio_bitrate: Optional[str] = None,
    source_duration: Optional[float] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
    audio_tracks: str = "default",
    audio_channels: str = "preserve",
    subtitle_mode: str = "auto",
    subtitle_file: Optional[str] = None,
    crop: Optional[str] = None,
    rotate: str = "none",
    deinterlace: str = "off",
    watermark: Optional[str] = None,
    watermark_pos: str = "bottom-right",
    custom_vf: Optional[str] = None,
    custom_af: Optional[str] = None,
    image_lossless: bool = False,
    image_resize: Optional[str] = None,
    strip_metadata: bool = False,
    max_image_mp: float = 100.0,
    max_frames: int = 500,
) -> str:
    """Stage and validate every attempt before publishing one completed output."""
    os.makedirs(output_dir, exist_ok=True)
    sample_rate = _normalize_sample_rate(sample_rate)
    if target_format.lower().strip(".") in SUPPORTED_VIDEO_FORMATS:
        _validate_video_codec_compatibility(video_codec, target_format)
    if os.path.isfile(input_path) and is_html_document(input_path):
        raise RuntimeError(
            f"InputInvalid: source '{os.path.basename(input_path)}' is an HTML document or web challenge payload, not a valid media file."
        )
    output_filename = sanitize_filename(output_filename or os.path.basename(input_path))
    start_time = sanitize_time_offset(start_time)
    end_time = sanitize_time_offset(end_time)
    _validate_trim_range(input_path, start_time, end_time, source_duration=source_duration)
    if _recovery is None:
        _recovery = _create_recovery_coordinator(
            target_format=target_format, bitrate=bitrate, sample_rate=sample_rate,
            resolution=resolution, normalize_audio=normalize_audio, fps=fps,
            cover_path=cover_path, use_gpu=use_gpu, use_nvenc=use_nvenc,
            allow_lossless_png_recovery=allow_lossless_png_recovery, metadata=metadata,
            start_time=start_time, end_time=end_time,
            reconstruct_frequency_loss=reconstruct_frequency_loss,
            expected_category=expected_category,
            audio_bitrate=audio_bitrate,
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
        )

    abs_out_dir = os.path.abspath(output_dir)
    now_mono = time.monotonic()
    should_clean = False
    with _STAGING_CLEANUP_LOCK:
        if now_mono - _LAST_STAGING_CLEANUP.get(abs_out_dir, -9999.0) >= 600.0:
            if len(_LAST_STAGING_CLEANUP) >= 64 and abs_out_dir not in _LAST_STAGING_CLEANUP:
                _LAST_STAGING_CLEANUP.pop(next(iter(_LAST_STAGING_CLEANUP)))
            _LAST_STAGING_CLEANUP[abs_out_dir] = now_mono
            should_clean = True
    if should_clean:
        cleanup_stale_staging_directories(output_dir)

    def staged_progress(value: float, message: str) -> None:
        if progress_callback and value < 1.0:
            progress_callback(value, message)

    with tempfile.TemporaryDirectory(prefix=".janeconverter-convert-", dir=output_dir) as staging_dir:
        common = dict(
            input_path=input_path, output_dir=staging_dir, output_filename=output_filename,
            bitrate=bitrate, sample_rate=sample_rate, normalize_audio=normalize_audio,
            resolution=resolution, use_nvenc=use_nvenc, use_gpu=use_gpu,
            gpu_codec=gpu_codec, metadata=metadata, cover_path=cover_path,
            abort_event=abort_event, progress_callback=staged_progress, fps=fps,
            start_time=start_time, end_time=end_time,
            reconstruct_frequency_loss=reconstruct_frequency_loss,
            expected_category=expected_category,
            audio_bitrate=audio_bitrate,
            source_duration=source_duration,
            video_codec=video_codec,
            color_depth=color_depth,
            hdr_mode=hdr_mode,
            video_profile=video_profile,
            audio_tracks=audio_tracks,
            audio_channels=audio_channels,
            subtitle_mode=subtitle_mode,
            subtitle_file=subtitle_file,
            crop=crop,
            rotate=rotate,
            deinterlace=deinterlace,
            watermark=watermark,
            watermark_pos=watermark_pos,
            custom_vf=custom_vf,
            custom_af=custom_af,
            image_lossless=image_lossless,
            image_resize=image_resize,
            strip_metadata=strip_metadata,
            max_image_mp=max_image_mp,
            max_frames=max_frames,
        )
        effective_target = target_format.lower().strip(".")
        try:
            staged_path = _convert_media_impl(
                **common, target_format=target_format, allow_stream_copy=allow_stream_copy,
                allow_lossless_png_recovery=allow_lossless_png_recovery,
                _method_override=_method_override, _recovery=_recovery,
            )
        except RuntimeError as error:
            staged_path = None
            if (
                allow_lossless_png_recovery
                and effective_target in {"source", "original", ""}
                and str(error).startswith("ValidationFailed:")
            ):
                from PIL import Image
                try:
                    with Image.open(input_path) as image:
                        if getattr(image, "n_frames", 1) != 1:
                            raise ValueError("animated input")
                        image.verify()
                    failure = FailureEvidence("source-validation", FailureCategory.VALIDATION, True, "image:source-validation")
                    if _recovery.next_method(failure) == "image-png":
                        _recovery.start("image-png")
                        effective_target = "png"
                        png_recovery = RecoveryCoordinator(replace(
                            _recovery.intent, target_format="png", allow_png_fallback=False,
                        ), evidence_path=_recovery.evidence_path)
                        staged_path = _convert_media_impl(
                            **common, target_format="png", allow_stream_copy=False,
                            allow_lossless_png_recovery=False, _recovery=png_recovery,
                        )
                except (OSError, ValueError):
                    pass

            if staged_path is None:
                probe = probe_media_streams(input_path) or {}
                streams = probe.get("streams", [])
                has_audio = any(s.get("codec_type") == "audio" for s in streams)
                has_video = any(s.get("codec_type") == "video" for s in streams)
                is_audio_context = bool(
                    (expected_category and str(expected_category).lower() in ("audio", "music"))
                    or (has_audio and not has_video)
                )
                if effective_target in {"source", "original", ""} and is_audio_context and has_audio:
                    audio_target = "flac"
                    target_quality = "24-bit"
                    staged_progress(0.72, f"Preserve Quality fallback: raw stream preservation failed ({error}). Transcoding to lossless {audio_target.upper()}...")
                    _recovery.start("audio-transcode")
                    audio_recovery = RecoveryCoordinator(replace(
                        _recovery.intent, target_format=audio_target, quality=target_quality, allow_png_fallback=False,
                    ), evidence_path=_recovery.evidence_path)
                    staged_path = _convert_media_impl(
                        **{**common, "bitrate": target_quality, "audio_bitrate": target_quality},
                        target_format=audio_target, allow_stream_copy=False,
                        allow_lossless_png_recovery=False, _recovery=audio_recovery,
                    )
                    effective_target = audio_target
                elif effective_target in SUPPORTED_VIDEO_FORMATS and is_audio_context and has_audio and str(error).startswith("ValidationFailed:"):
                    # Video format preset chosen on audio-only media!
                    # Adaptively reroute to proper high-fidelity audio format
                    audio_target = {
                        "mp4": "m4a",
                        "mov": "m4a",
                        "m4v": "m4a",
                        "webm": "opus",
                        "mkv": "flac",
                        "av1": "flac",
                        "avi": "mp3",
                        "flv": "mp3",
                        "wmv": "mp3",
                        "asf": "mp3",
                    }.get(effective_target, "mp3")
                    target_quality = "24-bit" if audio_target == "flac" else _normalize_lossy_audio_bitrate(audio_bitrate or bitrate, "320k")
                    staged_progress(0.72, f"Adaptive Preset Reroute: Video preset ({effective_target.upper()}) is incompatible with audio-only media. Rerouting to {audio_target.upper()}...")
                    _recovery.start("audio-transcode")
                    audio_recovery = RecoveryCoordinator(replace(
                        _recovery.intent, target_format=audio_target, quality=target_quality, allow_png_fallback=False,
                    ), evidence_path=_recovery.evidence_path)
                    staged_path = _convert_media_impl(
                        **{**common, "bitrate": target_quality, "audio_bitrate": target_quality},
                        target_format=audio_target, allow_stream_copy=False,
                        allow_lossless_png_recovery=False, _recovery=audio_recovery,
                    )
                    effective_target = audio_target
                else:
                    raise error
        if abort_event and abort_event.is_set():
            raise KeyboardInterrupt("Conversion aborted by user.")
        try:
            validate_output_intent(input_path, staged_path, replace(_recovery.intent, target_format=effective_target))
        except RuntimeError as validation_error:
            if (
                _normalize_audio_channels(audio_channels) == "mono"
                and "channel count changed" in str(validation_error)
            ):
                pass
            else:
                raise
        if image_resize or max_frames != 500:
            validate_image_intent(
                input_path,
                staged_path,
                effective_target,
                allow_resize=bool(image_resize),
                max_frames=max_frames,
            )
        else:
            validate_image_intent(input_path, staged_path, effective_target)
        if abort_event and abort_event.is_set():
            raise KeyboardInterrupt("Conversion aborted by user.")
        for attempt in range(5):
            if abort_event and abort_event.is_set():
                raise KeyboardInterrupt("Conversion aborted by user.")
            try:
                final_path = _publish_staged_file(staged_path, output_dir, os.path.basename(staged_path))
                try:
                    from .media_probe import _MAX_PROBE_CACHE_ENTRIES, _PROBE_CACHE, _PROBE_CACHE_LOCK
                    st_final = os.stat(final_path)
                    with _PROBE_CACHE_LOCK:
                        staged_key = (os.path.abspath(staged_path), st_final.st_mtime_ns, st_final.st_size)
                        cached = _PROBE_CACHE.pop(staged_key, None)
                        if cached:
                            final_key = (os.path.abspath(final_path), st_final.st_mtime_ns, st_final.st_size)
                            if len(_PROBE_CACHE) >= _MAX_PROBE_CACHE_ENTRIES and final_key not in _PROBE_CACHE:
                                _PROBE_CACHE.pop(next(iter(_PROBE_CACHE)))
                            _PROBE_CACHE[final_key] = cached
                except OSError:
                    pass
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (32, 33) or attempt == 4:
                    raise
                time.sleep(0.1 * (2 ** attempt))

    if len(_recovery.attempts) > 1:
        try:
            from .paths import APP_DATA_DIR
            record_local_success(os.path.join(APP_DATA_DIR, "recovery-evidence.json"), _recovery)
        except (OSError, ValueError, TypeError):
            pass
    if progress_callback:
        if len(_recovery.attempts) > 1:
            first = _recovery.attempts[0]
            outcome = first.result.value if first.result else "unknown"
            try:
                properties = validated_output_properties(final_path, effective_target)
            except (OSError, ValueError, RuntimeError):
                properties = "validated media"
            progress_callback(1.0, f"Recovered from {outcome} as {effective_target.upper()} using {_recovery.attempts[-1].method} ({properties}): {os.path.basename(final_path)}")
        else:
            progress_callback(1.0, f"Ready: {os.path.basename(final_path)}")
    return final_path
