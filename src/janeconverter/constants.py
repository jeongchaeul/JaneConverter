"""
Constants, supported format definitions, and time-offset utilities for JaneConverter.
"""

from __future__ import annotations

import math
import re
from typing import Optional

# Industry standard EBU R128 loudness normalization targets
LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11"

# Universal safe protocol whitelist for FFmpeg/FFprobe to prevent protocol injection and SSRF
SAFE_FFMPEG_PROTOCOLS = "file,http,https,tcp,tls,crypto,pipe"

SUPPORTED_AUDIO_FORMATS = {
    "mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "aiff", "aif",
    "alac", "ac3", "mp2", "wma", "caf", "au",
}
SUPPORTED_VIDEO_FORMATS = {
    "mp4", "mkv", "webm", "av1", "mov", "gif", "avi", "flv", "m4v", "ts",
    "m2ts", "mpeg", "mpg", "vob", "3gp", "wmv", "asf", "mxf",
}
SUPPORTED_IMAGE_FORMATS = {
    "jpg", "jpeg", "jfif", "png", "webp", "bmp", "tif", "tiff", "gif",
    "ico", "tga", "ppm", "pgm", "pbm", "avif", "heic", "heif", "jxl", "pdf",
}
SUPPORTED_SUBTITLE_FORMATS = {"srt", "vtt", "ass", "ssa"}
SUPPORTED_AUDIO_CHANNELS = {"preserve", "stereo", "mono"}
SUPPORTED_SUBTITLE_MODES = {"auto", "copy", "convert", "burn", "extract", "strip"}
SUPPORTED_ROTATIONS = {"none", "90", "180", "270", "hflip", "vflip"}
SUPPORTED_DEINTERLACE_MODES = {"off", "yadif", "bwdif"}
SUPPORTED_WATERMARK_POSITIONS = {
    "top-left", "top-right", "bottom-left", "bottom-right", "center",
}
SUPPORTED_SAMPLE_RATES = {0, 44100, 48000, 96000, 192000}
OUTPUT_FILE_EXTENSIONS = {"alac": "m4a", "av1": "mkv"}

# Static image outputs are normalized through Pillow so output support is not
# tied to which optional image encoders happen to be present in a platform's
# FFmpeg build. Video-to-image exports first decode a PNG frame through FFmpeg.
IMAGE_FFMPEG_ENCODERS = {
    "jpg": "mjpeg", "jpeg": "mjpeg", "jfif": "mjpeg", "png": "png",
    "webp": "libwebp", "bmp": "bmp", "tif": "tiff", "tiff": "tiff",
    "tga": "targa", "ppm": "ppm", "pgm": "pgm", "pbm": "pbm",
}

HARDWARE_VIDEO_FORMATS = {"mp4", "mkv", "av1", "mov", "m4v", "ts", "m2ts"}
VIDEO_ENCODER_PROFILES = {
    "mp4": ("libx264", "aac"),
    "mkv": ("libx264", "aac"),
    "av1": ("libsvtav1", "aac"),
    "mov": ("libx264", "aac"),
    "m4v": ("libx264", "aac"),
    "ts": ("libx264", "aac"),
    "m2ts": ("libx264", "aac"),
    "avi": ("mpeg4", "libmp3lame"),
    "flv": ("flv", "libmp3lame"),
    "mpeg": ("mpeg2video", "mp2"),
    "mpg": ("mpeg2video", "mp2"),
    "vob": ("mpeg2video", "mp2"),
    "3gp": ("mpeg4", "aac"),
    "wmv": ("wmv2", "wmav2"),
    "asf": ("wmv2", "wmav2"),
    "mxf": ("dnxhd", "pcm_s16le"),
}

# Pro video codecs, color depth, and HDR pipeline controls
SUPPORTED_VIDEO_CODECS = {"auto", "h264", "hevc", "av1", "vp9", "prores", "dnxhr", "ffv1"}
SUPPORTED_COLOR_DEPTHS = {"auto", "8bit", "10bit"}
SUPPORTED_HDR_MODES = {"auto", "preserve", "tonemap-sdr"}
VIDEO_CODEC_CONTAINERS = {
    "h264": {"mp4", "mkv", "mov", "m4v", "ts", "m2ts", "flv", "avi"},
    "hevc": {"mp4", "mkv", "mov", "m4v", "ts", "m2ts"},
    "av1": {"mp4", "mkv", "webm", "av1"},
    "vp9": {"webm", "mkv"},
    "prores": {"mov", "mkv", "mxf"},
    "dnxhr": {"mov", "mkv", "mxf"},
    "ffv1": {"mkv", "avi"},
}
PRORES_PROFILES = {"proxy": "0", "lt": "1", "standard": "2", "hq": "3", "4444": "4"}
DNXHR_PROFILES = {
    "lb": "dnxhr_lb", "sq": "dnxhr_sq", "hq": "dnxhr_hq", "hqx": "dnxhr_hqx",
}
KNOWN_MEDIA_EXTENSIONS = {
    f".{format_name}"
    for format_name in SUPPORTED_AUDIO_FORMATS | SUPPORTED_VIDEO_FORMATS | SUPPORTED_IMAGE_FORMATS
} | {
    ".oga", ".m4b", ".m4p", ".ape", ".aifc", ".amr", ".dts", ".mka", ".mpc",
    ".ra", ".ram", ".tta", ".voc", ".wv", ".wvc", ".3ga", ".3g2", ".asx",
    ".avchd", ".divx", ".dv", ".f4v", ".m2v", ".mjpg", ".mjpeg", ".mts",
    ".mxf", ".ogv", ".qt", ".rm", ".rmvb", ".yuv", ".apng", ".avif", ".cur",
    ".dib", ".emf", ".eps", ".exr", ".heic", ".heif", ".icns", ".j2k", ".jp2",
    ".jpe", ".jfi", ".jif", ".jxl", ".pcx", ".pfm", ".pic", ".psd", ".ras",
    ".sgi", ".svg", ".xbm", ".xpm", ".qoi",
}

# Explicit bit-depth selection for lossless containers (no substring sniffing)
WAV_BIT_DEPTH_CODECS = {
    "16": "pcm_s16le", "16-bit": "pcm_s16le", "16bit": "pcm_s16le",
    "32": "pcm_f32le", "32-bit": "pcm_f32le", "32bit": "pcm_f32le",
    "32-bit float": "pcm_f32le", "float": "pcm_f32le",
}
FLAC_BIT_DEPTHS = {
    "16": "s16", "16-bit": "s16", "16bit": "s16",
}
FLAC_DEFAULT_DEPTH = "s32"
WAV_DEFAULT_CODEC = "pcm_s24le"

CONTAINER_AUDIO_CODECS = {
    "mp4": {"aac", "mp3", "opus"},
    "mkv": {"aac", "mp3", "opus", "flac", "vorbis", "alac", "ac3", "eac3", "pcm_s16le", "pcm_s24le"},
    "webm": {"opus", "vorbis"},
    "mov": {"aac", "pcm_s16le", "pcm_s24le", "alac", "mp3"},
    "m4v": {"aac", "mp3", "ac3"},
    "ts": {"aac", "mp3", "mp2", "ac3"},
    "m2ts": {"aac", "ac3", "pcm_bluray"},
    "avi": {"mp3", "ac3", "pcm_s16le"},
    "flv": {"mp3", "aac"},
    "3gp": {"aac", "amr_nb", "amr_wb"},
    "mxf": {"pcm_s16le", "pcm_s24le"},
}

VAAPI_ENCODER_ARGS = ["-vaapi_device", "/dev/dri/renderD128", "-c:v", "h264_vaapi", "-qp", "23"]

def sanitize_time_offset(value: Optional[str]) -> Optional[str]:
    """
    Validates and normalizes time offsets for FFmpeg / yt-dlp.
    Accepts seconds (e.g. '90', '45.5') or timestamp formats (e.g. '01:30', '00:01:30', '01:15:20.5').
    Rejects malformed input.
    """
    if value is None:
        return None
    val = str(value).strip()
    if not val:
        return None
    if re.match(r"^(?:\d+)(?::\d{2}){0,2}(?:\.\d+)?$", val):
        return val
    try:
        f = float(val)
        if f >= 0 and math.isfinite(f):
            return str(val)
    except (ValueError, TypeError):
        pass
    raise ValueError(f"Invalid time offset: '{val}'. Expected seconds (e.g. 90) or timestamp (e.g. 01:30, 00:01:30).")


def parse_time_offset_seconds(val: Optional[str]) -> Optional[float]:
    """Parse a sanitized time string ('90', '01:30', '00:01:30.5') into seconds."""
    if not val:
        return None
    val_str = str(val).strip()
    if not val_str:
        return None
    parts = val_str.split(":")
    try:
        if len(parts) == 1:
            return float(parts[0])
        elif len(parts) == 2:
            return float(parts[0]) * 60.0 + float(parts[1])
        elif len(parts) == 3:
            return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
    except (ValueError, TypeError):
        return None
    return None

VIDEO_QUALITY_SETTINGS = {
    "original": {"crf": 16, "audio_bitrate": "original", "gif_fps": 30},
    "best": {"crf": 16, "audio_bitrate": "192k", "gif_fps": 30},
    "high": {"crf": 18, "audio_bitrate": "160k", "gif_fps": 24},
    "balanced": {"crf": 23, "audio_bitrate": "128k", "gif_fps": 15},
    "small": {"crf": 28, "audio_bitrate": "96k", "gif_fps": 10},
}
