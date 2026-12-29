"""
Hardware GPU acceleration discovery and encoder selection subsystem for JaneConverter.
Provides NVENC, AMF, Quick Sync, and VAAPI encoder probing and quality profiles.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, Optional

from .binaries import get_ffmpeg_binary
from .constants import (
    DNXHR_PROFILES,
    PRORES_PROFILES,
    VAAPI_ENCODER_ARGS,
    VIDEO_QUALITY_SETTINGS,
)
from .paths import get_ytdlp_cache_dir

_encoder_cache: Dict[Optional[str], Dict[str, Any]] = {}
_encoder_cache_lock = threading.Lock()

def get_host_gpus() -> list:
    """
    Discovers all physical and integrated GPUs on the host system.
    Supports Windows (Registry & PowerShell), Linux (lspci / sysfs), and macOS (system_profiler / sysctl).
    """
    gpus = []
    if sys.platform == "win32":
        try:
            import winreg
            key_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                for i in range(20):
                    try:
                        sub_name = winreg.EnumKey(k, i)
                        with winreg.OpenKey(k, sub_name) as sk:
                            try:
                                desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                                if desc and desc not in gpus:
                                    low = desc.lower()
                                    if not any(v in low for v in ["virtual", "mirage", "remote", "vbox", "parsec", "rdp"]):
                                        gpus.append(desc)
                            except OSError:
                                pass
                    except OSError:
                        break
        except OSError:
            pass

    elif sys.platform.startswith("linux"):
        try:
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(["lspci"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", timeout=2.0, creationflags=no_win)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if any(k in line.lower() for k in ["vga", "3d", "display"]):
                        parts = line.split(":", 2)
                        model = parts[-1].strip() if len(parts) >= 3 else line.strip()
                        if model and model not in gpus:
                            gpus.append(model)
        except (OSError, subprocess.SubprocessError):
            pass

    elif sys.platform == "darwin":
        try:
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", timeout=2.0, creationflags=no_win)
            if res.returncode == 0 and "apple" in res.stdout.lower():
                gpus.append(f"{res.stdout.strip()} (GPU)")
        except (OSError, subprocess.SubprocessError):
            pass
        if not gpus:
            gpus.append("Apple Silicon GPU")

    return gpus

_probed_hardware_encoders: Dict[str, bool] = {}
_hw_probe_lock = threading.Lock()
_hw_disk_cache_lock = threading.Lock()

_HW_CACHE_FILENAME = "hw_encoder_cache.json"
_HW_CACHE_OK_TTL_SECONDS = 7 * 24 * 60 * 60
_HW_CACHE_FAIL_TTL_SECONDS = 60 * 60


def _get_hw_cache_path() -> Optional[str]:
    """Return the default hardware probe cache file, or None when caching is suppressed."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        cache_dir = get_ytdlp_cache_dir()
    except Exception:
        return None
    if not cache_dir:
        return None
    return os.path.join(cache_dir, _HW_CACHE_FILENAME)


def _resolve_hw_cache_path(cache_path: Optional[str] = None) -> Optional[str]:
    """Resolve an explicit cache path for tests or the default user cache path."""
    if cache_path:
        return os.path.abspath(cache_path)
    return _get_hw_cache_path()


def _ffmpeg_fingerprint(ffmpeg_bin: str) -> Optional[str]:
    """Build a path/size/mtime fingerprint so replacing FFmpeg invalidates cached probes."""
    resolved = shutil.which(ffmpeg_bin)
    if not resolved and os.path.isfile(ffmpeg_bin):
        resolved = ffmpeg_bin
    if not resolved:
        return None
    resolved_path = os.path.realpath(resolved)
    try:
        info = os.stat(resolved_path)
    except OSError:
        return None
    return f"{resolved_path}|{info.st_size}|{info.st_mtime_ns}"


def _read_hw_disk_cache(path: Optional[str]) -> Dict[str, Any]:
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _lookup_hw_disk_cache(path: Optional[str], cache_key: str, now: float) -> Optional[bool]:
    data = _read_hw_disk_cache(path)
    entry = data.get(cache_key)
    if not isinstance(entry, dict):
        return None
    ok = entry.get("ok")
    ts = entry.get("ts")
    if not isinstance(ok, bool):
        return None
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    ttl = _HW_CACHE_OK_TTL_SECONDS if ok else _HW_CACHE_FAIL_TTL_SECONDS
    age = now - float(ts)
    if age < 0 or age > ttl:
        return None
    return ok


def _store_hw_disk_cache_entry(path: Optional[str], cache_key: str, ok: bool, now: float) -> None:
    if not path:
        return
    try:
        cache_dir = os.path.dirname(os.path.abspath(path))
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
        with _hw_disk_cache_lock:
            data = _read_hw_disk_cache(path)
            data[cache_key] = {"ok": bool(ok), "ts": float(now)}
            fd, tmp_path = tempfile.mkstemp(prefix=".hw_encoder_cache-", suffix=".tmp", dir=cache_dir or None)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    fd = -1
                    json.dump(data, handle, indent=2, sort_keys=True)
                os.replace(tmp_path, path)
            finally:
                if fd != -1:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
    except (OSError, TypeError, ValueError):
        # A cache failure must never break encoder probing or conversion.
        return


def probe_hardware_encoder(
    encoder: str,
    *,
    cache_path: Optional[str] = None,
    now: Optional[float] = None,
) -> bool:
    """
    Probes if a hardware encoder can initialize on local hardware without failing.
    Results are cached in memory for the active session and in a small JSON disk cache
    keyed by the resolved FFmpeg binary fingerprint so replacing FFmpeg invalidates
    stale entries. Positive results live for 7 days and failures for 1 hour.
    """
    if not encoder or encoder.startswith("lib"):
        return True
    if os.environ.get("JANECONVERTER_SKIP_HW_PROBE"):
        return True
    with _hw_probe_lock:
        if encoder in _probed_hardware_encoders:
            return _probed_hardware_encoders[encoder]
    ffmpeg_bin = get_ffmpeg_binary()
    fingerprint = _ffmpeg_fingerprint(ffmpeg_bin)
    if not fingerprint:
        return False
    cache_key = f"{fingerprint}|{encoder}"
    resolved_cache_path = _resolve_hw_cache_path(cache_path)
    timestamp = time.time() if now is None else float(now)

    cached_result = _lookup_hw_disk_cache(resolved_cache_path, cache_key, timestamp)
    if cached_result is not None:
        with _hw_probe_lock:
            _probed_hardware_encoders[encoder] = cached_result
        return cached_result

    cmd = [
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=s=256x256:d=0.04",
        "-c:v", encoder, "-frames:v", "1", "-f", "null", "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=1.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        is_ok = (res.returncode == 0)
    except (subprocess.SubprocessError, OSError):
        is_ok = False
    with _hw_probe_lock:
        _probed_hardware_encoders[encoder] = is_ok
    _store_hw_disk_cache_entry(resolved_cache_path, cache_key, is_ok, timestamp)
    return is_ok

def _format_short_gpu_name(gpu_name: str, fallback: str = "") -> str:
    """Shorten a raw GPU adapter name for compact UI and CLI display."""
    short = (
        gpu_name
        .replace("NVIDIA ", "")
        .replace("GeForce ", "")
        .replace("AMD ", "")
        .replace("Radeon(TM) ", "Radeon ")
        .replace("Intel(R) ", "")
        .replace("Graphics", "")
        .strip()
    )
    return short or fallback


def _wants_ten_bit(color_depth: str = "auto", hdr_mode: str = "auto") -> bool:
    """Resolve whether an explicit or HDR-preserving encode needs 10-bit output."""
    depth = (color_depth or "auto").lower().strip()
    hdr = (hdr_mode or "auto").lower().strip()
    if hdr == "tonemap-sdr":
        return False
    if depth == "10bit":
        return True
    if depth == "8bit":
        return False
    return hdr == "preserve"


def _hw_pix_fmt(encoder: str, ten_bit: bool) -> str:
    """Return the hardware upload pixel format for an encoder."""
    if ten_bit:
        return "p010le"
    if encoder in ("h264_qsv", "av1_qsv", "hevc_qsv"):
        return "nv12"
    if encoder.endswith("_vaapi"):
        return "nv12"
    return "yuv420p"


def _cpu_spec(
    encoder: str,
    label: str,
    args: list,
    *,
    short_name: str = "CPU Mode",
    audio_codec: Optional[str] = None,
) -> Dict[str, Any]:
    spec: Dict[str, Any] = {
        "has_gpu": False,
        "vendor": "cpu",
        "gpu_name": "Multi-Core CPU",
        "short_name": short_name,
        "encoder": encoder,
        "encoder_label": label,
        "args": list(args),
    }
    if audio_codec:
        spec["audio_codec"] = audio_codec
    return spec


def _prores_spec(video_profile: Optional[str] = None) -> Dict[str, Any]:
    profile_name = str(video_profile or "hq").strip().lower()
    if profile_name in PRORES_PROFILES:
        profile_id = PRORES_PROFILES[profile_name]
    elif profile_name.isdigit():
        profile_id = profile_name
    else:
        profile_id = "3"
    return _cpu_spec(
        "prores_ks",
        "Apple ProRes (prores_ks)",
        [
            "-c:v", "prores_ks",
            "-profile:v", profile_id,
            "-vendor", "apl0",
            "-pix_fmt", "yuv422p10le",
        ],
        short_name="ProRes",
        audio_codec="pcm_s16le",
    )


def _dnxhr_spec(video_profile: Optional[str] = None, ten_bit: bool = False) -> Dict[str, Any]:
    profile_name = str(video_profile or "").strip().lower()
    if profile_name in DNXHR_PROFILES:
        profile_value = DNXHR_PROFILES[profile_name]
    elif profile_name in DNXHR_PROFILES.values():
        profile_value = profile_name
    else:
        profile_value = "dnxhr_hqx" if ten_bit else "dnxhr_hq"
    if profile_value == "dnxhr_hqx":
        ten_bit = True
    pix_fmt = "yuv422p10le" if ten_bit else "yuv422p"
    return _cpu_spec(
        "dnxhd",
        "Avid DNxHR (dnxhd)",
        ["-c:v", "dnxhd", "-profile:v", profile_value, "-pix_fmt", pix_fmt],
        short_name="DNxHR",
        audio_codec="pcm_s16le",
    )


def _ffv1_spec(ten_bit: bool = False) -> Dict[str, Any]:
    return _cpu_spec(
        "ffv1",
        "FFV1 Lossless",
        [
            "-c:v", "ffv1",
            "-level", "3",
            "-coder", "1",
            "-context", "1",
            "-g", "1",
            "-slices", "24",
            "-slicecrc", "1",
            "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p",
        ],
        short_name="FFV1",
        audio_codec="pcm_s16le",
    )


def _vp9_spec(ten_bit: bool = False) -> Dict[str, Any]:
    return _cpu_spec(
        "libvpx-vp9",
        "Google VP9 (libvpx-vp9)",
        [
            "-c:v", "libvpx-vp9",
            "-row-mt", "1",
            "-cpu-used", "4",
            "-crf", "32",
            "-b:v", "0",
            "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p",
        ],
        short_name="VP9",
    )


def get_best_hardware_encoder(
    preferred_codec: Optional[str] = None,
    target_format: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Selects the optimal hardware video encoder for the current system (cached per session).
    Supports NVIDIA (NVENC), AMD (AMF/VAAPI), Intel (QSV), Apple (VideoToolbox), and CPU fallback.
    Also supports explicit pro video codecs (HEVC, AV1, ProRes, DNxHR, FFV1, VP9).
    """
    video_codec_value = (video_codec or "auto").lower().strip()
    color_depth_value = (color_depth or "auto").lower().strip()
    hdr_mode_value = (hdr_mode or "auto").lower().strip()
    legacy_call = (
        target_format is None
        and video_codec_value == "auto"
        and color_depth_value == "auto"
        and hdr_mode_value == "auto"
        and video_profile is None
    )
    cache_key = preferred_codec if preferred_codec else "__auto__"
    if not legacy_call:
        cache_key = "|".join([
            cache_key,
            str(target_format or "").lower(),
            video_codec_value,
            color_depth_value,
            hdr_mode_value,
            str(video_profile or "").lower(),
        ])
    with _encoder_cache_lock:
        cached = _encoder_cache.get(cache_key)
    if cached is not None:
        return dict(cached)
    spec = _detect_best_hardware_encoder(
        preferred_codec,
        target_format=target_format,
        video_codec=video_codec_value,
        color_depth=color_depth_value,
        hdr_mode=hdr_mode_value,
        video_profile=video_profile,
    )
    with _encoder_cache_lock:
        _encoder_cache[cache_key] = spec
    return dict(spec)


def _detect_best_hardware_encoder(
    preferred_codec: Optional[str] = None,
    *,
    target_format: Optional[str] = None,
    video_codec: str = "auto",
    color_depth: str = "auto",
    hdr_mode: str = "auto",
    video_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Performs the actual GPU registry walk / platform probe for get_best_hardware_encoder.
    """
    ten_bit = _wants_ten_bit(color_depth, hdr_mode)
    codec = (video_codec or "auto").lower().strip()
    fmt = (target_format or "").lower().strip(".")
    pref = (preferred_codec or "").lower().strip() or None

    # Explicit pro video codecs are CPU encoders with deterministic profiles.
    if codec == "prores" or pref == "prores_ks":
        return _prores_spec(video_profile)
    if codec == "dnxhr" or pref == "dnxhd":
        return _dnxhr_spec(video_profile, ten_bit)
    if codec == "ffv1" or pref == "ffv1":
        return _ffv1_spec(ten_bit)
    if codec == "vp9" or pref == "libvpx-vp9":
        return _vp9_spec(ten_bit)

    # Explicit HEVC / AV1 / libx265 CPU selections.
    if pref == "libx265" or (codec == "hevc" and not pref):
        if pref == "libx265":
            return _cpu_spec(
                "libx265",
                "CPU HEVC (libx265)",
                [
                    "-c:v", "libx265",
                    "-preset", "medium",
                    "-crf", "24",
                    "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p",
                ],
                short_name="CPU Mode",
            )
        pref = "hevc"

    if pref == "hevc":
        gpus = get_host_gpus()
        has_nvidia = any(any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"]) for g in gpus)
        has_amd = any(any(k in g.lower() for k in ["amd", "radeon"]) for g in gpus)
        has_intel = any(any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"]) for g in gpus)
        if has_nvidia and probe_hardware_encoder("hevc_nvenc"):
            gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"])), "NVIDIA GPU")
            return {
                "has_gpu": True, "vendor": "nvidia", "gpu_name": gpu_name,
                "short_name": _format_short_gpu_name(gpu_name),
                "encoder": "hevc_nvenc", "encoder_label": "NVIDIA HEVC NVENC",
                "args": ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", "24", "-b:v", "0",
                         "-pix_fmt", _hw_pix_fmt("hevc_nvenc", ten_bit)],
            }
        if has_amd:
            gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["amd", "radeon"])), "AMD Radeon GPU")
            short = _format_short_gpu_name(gpu_name, "Radeon")
            if sys.platform == "win32" and probe_hardware_encoder("hevc_amf"):
                return {
                    "has_gpu": True, "vendor": "amd", "gpu_name": gpu_name, "short_name": short,
                    "encoder": "hevc_amf", "encoder_label": "AMD HEVC AMF",
                    "args": ["-c:v", "hevc_amf", "-quality", "speed",
                             "-pix_fmt", _hw_pix_fmt("hevc_amf", ten_bit)],
                }
            if sys.platform.startswith("linux") and probe_hardware_encoder("hevc_vaapi"):
                return {
                    "has_gpu": True, "vendor": "amd", "gpu_name": gpu_name, "short_name": short,
                    "encoder": "hevc_vaapi", "encoder_label": "AMD HEVC VAAPI",
                    "args": ["-vaapi_device", "/dev/dri/renderD128", "-c:v", "hevc_vaapi", "-qp", "24"],
                }
        if has_intel and probe_hardware_encoder("hevc_qsv"):
            gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"])), "Intel GPU")
            return {
                "has_gpu": True, "vendor": "intel", "gpu_name": gpu_name,
                "short_name": _format_short_gpu_name(gpu_name, "Intel HD/Arc"),
                "encoder": "hevc_qsv", "encoder_label": "Intel Quick Sync HEVC",
                "args": ["-c:v", "hevc_qsv", "-preset", "veryfast", "-global_quality", "24",
                         "-pix_fmt", _hw_pix_fmt("hevc_qsv", ten_bit)],
            }
        if sys.platform == "darwin" and probe_hardware_encoder("hevc_videotoolbox"):
            gpu_name = gpus[0] if gpus else "Apple Silicon GPU"
            short = "Apple M-Series" if "apple" in gpu_name.lower() else "Apple GPU"
            return {
                "has_gpu": True, "vendor": "apple", "gpu_name": gpu_name, "short_name": short,
                "encoder": "hevc_videotoolbox", "encoder_label": "Apple HEVC VideoToolbox",
                "args": ["-c:v", "hevc_videotoolbox", "-q:v", "65", "-realtime", "0",
                         "-pix_fmt", _hw_pix_fmt("hevc_videotoolbox", ten_bit)],
            }
        return _cpu_spec(
            "libx265",
            "CPU HEVC (libx265)",
            ["-c:v", "libx265", "-preset", "medium", "-crf", "24",
             "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p"],
            short_name="CPU Mode",
        )

    if pref == "libx264":
        return _cpu_spec(
            "libx264",
            "CPU Multi-Core",
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"],
        )

    if pref == "libsvtav1":
        return _cpu_spec(
            "libsvtav1",
            "CPU SVT-AV1",
            ["-c:v", "libsvtav1", "-preset", "6", "-crf", "28",
             "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p"],
        )

    if (codec == "av1" or fmt == "av1") and not pref:
        pref = "av1"

    preferred_codec = pref
    if preferred_codec:
        if preferred_codec == "h264_nvenc":
            return {
                "has_gpu": True, "vendor": "nvidia", "gpu_name": "NVIDIA GPU", "short_name": "NVIDIA",
                "encoder": "h264_nvenc", "encoder_label": "NVIDIA NVENC",
                "args": ["-c:v", "h264_nvenc", "-preset", "p2", "-cq", "23", "-b:v", "0", "-pix_fmt", "yuv420p"]
            }
        elif preferred_codec == "av1_nvenc":
            return {
                "has_gpu": True, "vendor": "nvidia", "gpu_name": "NVIDIA GPU", "short_name": "NVIDIA",
                "encoder": "av1_nvenc", "encoder_label": "NVIDIA AV1 NVENC",
                "args": ["-c:v", "av1_nvenc", "-preset", "p4", "-cq", "28", "-b:v", "0",
                         "-pix_fmt", _hw_pix_fmt("av1_nvenc", ten_bit)]
            }
        elif preferred_codec == "h264_amf":
            return {
                "has_gpu": True, "vendor": "amd", "gpu_name": "AMD Radeon GPU", "short_name": "AMD",
                "encoder": "h264_amf", "encoder_label": "AMD AMF",
                "args": ["-c:v", "h264_amf", "-quality", "speed", "-pix_fmt", "yuv420p"]
            }
        elif preferred_codec == "av1_amf":
            return {
                "has_gpu": True, "vendor": "amd", "gpu_name": "AMD Radeon GPU", "short_name": "AMD",
                "encoder": "av1_amf", "encoder_label": "AMD AV1 AMF",
                "args": ["-c:v", "av1_amf", "-quality", "speed",
                         "-pix_fmt", _hw_pix_fmt("av1_amf", ten_bit)]
            }
        elif preferred_codec == "h264_qsv":
            return {
                "has_gpu": True, "vendor": "intel", "gpu_name": "Intel GPU", "short_name": "Intel",
                "encoder": "h264_qsv", "encoder_label": "Intel Quick Sync",
                "args": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23", "-pix_fmt", "nv12"]
            }
        elif preferred_codec == "av1_qsv":
            return {
                "has_gpu": True, "vendor": "intel", "gpu_name": "Intel GPU", "short_name": "Intel",
                "encoder": "av1_qsv", "encoder_label": "Intel Quick Sync AV1",
                "args": ["-c:v", "av1_qsv", "-preset", "veryfast", "-global_quality", "28",
                         "-pix_fmt", _hw_pix_fmt("av1_qsv", ten_bit)]
            }
        elif preferred_codec == "h264_videotoolbox":
            return {
                "has_gpu": True, "vendor": "apple", "gpu_name": "Apple Silicon", "short_name": "Apple",
                "encoder": "h264_videotoolbox", "encoder_label": "Apple VideoToolbox",
                "args": ["-c:v", "h264_videotoolbox", "-q:v", "65", "-realtime", "0", "-pix_fmt", "yuv420p"]
            }
        elif preferred_codec == "h264_vaapi":
            return {
                "has_gpu": True, "vendor": "linux_vaapi", "gpu_name": "VAAPI Display", "short_name": "VAAPI",
                "encoder": "h264_vaapi", "encoder_label": "Linux VAAPI",
                "args": list(VAAPI_ENCODER_ARGS)
            }
        elif preferred_codec == "hevc_nvenc":
            return {
                "has_gpu": True, "vendor": "nvidia", "gpu_name": "NVIDIA GPU", "short_name": "NVIDIA",
                "encoder": "hevc_nvenc", "encoder_label": "NVIDIA HEVC NVENC",
                "args": ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", "24", "-b:v", "0",
                         "-pix_fmt", _hw_pix_fmt("hevc_nvenc", ten_bit)]
            }
        elif preferred_codec == "hevc_amf":
            return {
                "has_gpu": True, "vendor": "amd", "gpu_name": "AMD Radeon GPU", "short_name": "AMD",
                "encoder": "hevc_amf", "encoder_label": "AMD HEVC AMF",
                "args": ["-c:v", "hevc_amf", "-quality", "speed",
                         "-pix_fmt", _hw_pix_fmt("hevc_amf", ten_bit)]
            }
        elif preferred_codec == "hevc_qsv":
            return {
                "has_gpu": True, "vendor": "intel", "gpu_name": "Intel GPU", "short_name": "Intel",
                "encoder": "hevc_qsv", "encoder_label": "Intel Quick Sync HEVC",
                "args": ["-c:v", "hevc_qsv", "-preset", "veryfast", "-global_quality", "24",
                         "-pix_fmt", _hw_pix_fmt("hevc_qsv", ten_bit)]
            }
        elif preferred_codec == "hevc_videotoolbox":
            return {
                "has_gpu": True, "vendor": "apple", "gpu_name": "Apple Silicon", "short_name": "Apple",
                "encoder": "hevc_videotoolbox", "encoder_label": "Apple HEVC VideoToolbox",
                "args": ["-c:v", "hevc_videotoolbox", "-q:v", "65", "-realtime", "0",
                         "-pix_fmt", _hw_pix_fmt("hevc_videotoolbox", ten_bit)]
            }
        elif preferred_codec == "hevc_vaapi":
            return {
                "has_gpu": True, "vendor": "linux_vaapi", "gpu_name": "VAAPI Display", "short_name": "VAAPI",
                "encoder": "hevc_vaapi", "encoder_label": "Linux HEVC VAAPI",
                "args": ["-vaapi_device", "/dev/dri/renderD128", "-c:v", "hevc_vaapi", "-qp", "24"]
            }
        elif preferred_codec == "libx265":
            return _cpu_spec(
                "libx265",
                "CPU HEVC (libx265)",
                ["-c:v", "libx265", "-preset", "medium", "-crf", "24",
                 "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p"],
            )
        elif preferred_codec in ("libsvtav1", "libaom-av1"):
            return {
                "has_gpu": False, "vendor": "cpu", "gpu_name": "Multi-Core CPU", "short_name": "CPU Mode",
                "encoder": "libsvtav1", "encoder_label": "CPU SVT-AV1",
                "args": ["-c:v", "libsvtav1", "-preset", "6", "-crf", "28",
                         "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p"]
            }
        elif preferred_codec == "libx264":
            return {
                "has_gpu": False, "vendor": "cpu", "gpu_name": "Multi-Core CPU", "short_name": "CPU Mode",
                "encoder": "libx264", "encoder_label": "CPU Multi-Core",
                "args": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
            }
        elif preferred_codec == "av1":
            gpus = get_host_gpus()
            has_nvidia = any(any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"]) for g in gpus)
            has_amd = any(any(k in g.lower() for k in ["amd", "radeon"]) for g in gpus)
            has_intel = any(any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"]) for g in gpus)
            if has_nvidia and probe_hardware_encoder("av1_nvenc"):
                gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"])), "NVIDIA GPU")
                short = _format_short_gpu_name(gpu_name)
                return {
                    "has_gpu": True, "vendor": "nvidia", "gpu_name": gpu_name, "short_name": short,
                    "encoder": "av1_nvenc", "encoder_label": "NVIDIA AV1 NVENC",
                    "args": ["-c:v", "av1_nvenc", "-preset", "p4", "-cq", "28", "-b:v", "0",
                             "-pix_fmt", _hw_pix_fmt("av1_nvenc", ten_bit)]
                }
            if has_amd and sys.platform == "win32" and probe_hardware_encoder("av1_amf"):
                gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["amd", "radeon"])), "AMD Radeon GPU")
                short = _format_short_gpu_name(gpu_name, "Radeon")
                return {
                    "has_gpu": True, "vendor": "amd", "gpu_name": gpu_name, "short_name": short,
                    "encoder": "av1_amf", "encoder_label": "AMD AV1 AMF",
                    "args": ["-c:v", "av1_amf", "-quality", "speed",
                             "-pix_fmt", _hw_pix_fmt("av1_amf", ten_bit)]
                }
            if has_intel and probe_hardware_encoder("av1_qsv"):
                gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"])), "Intel GPU")
                short = _format_short_gpu_name(gpu_name, "Intel HD/Arc")
                return {
                    "has_gpu": True, "vendor": "intel", "gpu_name": gpu_name, "short_name": short,
                    "encoder": "av1_qsv", "encoder_label": "Intel Quick Sync AV1",
                    "args": ["-c:v", "av1_qsv", "-preset", "veryfast", "-global_quality", "28",
                             "-pix_fmt", _hw_pix_fmt("av1_qsv", ten_bit)]
                }
            return {
                "has_gpu": False, "vendor": "cpu", "gpu_name": "Multi-Core CPU", "short_name": "CPU Mode",
                "encoder": "libsvtav1", "encoder_label": "CPU SVT-AV1",
                "args": ["-c:v", "libsvtav1", "-preset", "6", "-crf", "28",
                         "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p"]
            }

    gpus = get_host_gpus()
    has_nvidia = any(any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"]) for g in gpus)
    has_amd = any(any(k in g.lower() for k in ["amd", "radeon"]) for g in gpus)
    has_intel = any(any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"]) for g in gpus)
    has_apple = (sys.platform == "darwin")

    # Priority 1: NVIDIA GPU (NVENC)
    if has_nvidia and probe_hardware_encoder("h264_nvenc"):
        gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["nvidia", "geforce", "quadro", "rtx", "gtx", "tesla"])), "NVIDIA GPU")
        short = _format_short_gpu_name(gpu_name)
        return {
            "has_gpu": True,
            "vendor": "nvidia",
            "gpu_name": gpu_name,
            "short_name": short,
            "encoder": "h264_nvenc",
            "encoder_label": "NVIDIA NVENC",
            "args": ["-c:v", "h264_nvenc", "-preset", "p2", "-cq", "23", "-b:v", "0", "-pix_fmt", "yuv420p"]
        }

    # Priority 2: AMD GPU (AMF on Windows, AMF/VAAPI on Linux)
    if has_amd:
        gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["amd", "radeon"])), "AMD Radeon GPU")
        short = _format_short_gpu_name(gpu_name, "Radeon")
        encoder = "h264_amf" if sys.platform == "win32" else "h264_vaapi"
        if probe_hardware_encoder(encoder):
            label = "AMD AMF" if sys.platform == "win32" else "AMD VAAPI"
            args = ["-c:v", encoder, "-quality", "speed", "-pix_fmt", "yuv420p"] if encoder == "h264_amf" else list(VAAPI_ENCODER_ARGS)
            return {
                "has_gpu": True,
                "vendor": "amd",
                "gpu_name": gpu_name,
                "short_name": short,
                "encoder": encoder,
                "encoder_label": label,
                "args": args
            }

    # Priority 3: Intel GPU (QSV)
    if has_intel and probe_hardware_encoder("h264_qsv"):
        gpu_name = next((g for g in gpus if any(k in g.lower() for k in ["intel", "arc", "iris", "uhd"])), "Intel GPU")
        short = _format_short_gpu_name(gpu_name, "Intel HD/Arc")
        return {
            "has_gpu": True,
            "vendor": "intel",
            "gpu_name": gpu_name,
            "short_name": short,
            "encoder": "h264_qsv",
            "encoder_label": "Intel Quick Sync",
            "args": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23", "-pix_fmt", "nv12"]
        }

    # Priority 4: Apple Silicon / macOS (VideoToolbox)
    if has_apple:
        gpu_name = gpus[0] if gpus else "Apple Silicon GPU"
        short = "Apple M-Series" if "apple" in gpu_name.lower() else "Apple GPU"
        return {
            "has_gpu": True,
            "vendor": "apple",
            "gpu_name": gpu_name,
            "short_name": short,
            "encoder": "h264_videotoolbox",
            "encoder_label": "Apple VideoToolbox",
            "args": ["-c:v", "h264_videotoolbox", "-q:v", "65", "-realtime", "0", "-pix_fmt", "yuv420p"]
        }

    # Priority 5: Linux generic VAAPI
    if sys.platform.startswith("linux") and gpus:
        return {
            "has_gpu": True,
            "vendor": "linux_vaapi",
            "gpu_name": gpus[0],
            "short_name": "VAAPI GPU",
            "encoder": "h264_vaapi",
            "encoder_label": "Linux VAAPI",
            "args": list(VAAPI_ENCODER_ARGS)
        }

    # CPU Fallback
    return {
        "has_gpu": False,
        "vendor": "cpu",
        "gpu_name": "Multi-Core CPU",
        "short_name": "CPU Mode",
        "encoder": "libx264",
        "encoder_label": "CPU Multi-Core",
        "args": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"]
    }


def _apply_video_quality_to_encoder_args(
    encoder_args: list,
    encoder: str,
    quality_name: str,
    resolution: str = "original",
) -> list:
    """Apply the selected visual-quality level and optimal VBR rate control to each hardware encoder."""
    quality = VIDEO_QUALITY_SETTINGS.get(
        (quality_name or "").lower(), VIDEO_QUALITY_SETTINGS["balanced"]
    )
    crf = str(quality["crf"])
    args = list(encoder_args)

    def replace_value(option: str, value: str) -> None:
        if option in args:
            args[args.index(option) + 1] = value

    def existing_pix_fmt(default: str = "yuv420p") -> str:
        if "-pix_fmt" in args:
            idx = args.index("-pix_fmt")
            if idx + 1 < len(args):
                return args[idx + 1]
        return default

    if encoder == "h264_nvenc":
        quality_name = (quality_name or "").lower()
        # NVENC p7 is the slowest/highest-quality preset; use faster presets for balanced and small output.
        nvenc_preset = {
            "original": "p7",
            "best": "p7",
            "high": "p5",
            "balanced": "p4",
            "small": "p2",
        }.get(quality_name, "p4")
        res_lower = (resolution or "original").lower()
        if "4k" in res_lower or "2160" in res_lower:
            maxrate = "60M"
            bufsize = "120M"
        elif "1440" in res_lower:
            maxrate = "35M"
            bufsize = "70M"
        elif "1080" in res_lower:
            maxrate = "20M"
            bufsize = "40M"
        elif "720" in res_lower:
            maxrate = "12M"
            bufsize = "24M"
        else:
            maxrate = "60M"
            bufsize = "120M"

        nvenc_args = ["-c:v", "h264_nvenc", "-preset", nvenc_preset]
        if quality_name in ("original", "best", "high"):
            nvenc_args.extend(["-tune", "hq"])
        nvenc_args.extend([
            "-rc:v", "vbr",
            "-cq", crf,
            "-b:v", "0",
            "-qmin", crf,
            "-qmax", str(int(crf) + 4),
            "-maxrate", maxrate,
            "-bufsize", bufsize,
            "-profile:v", "high",
            "-spatial-aq", "1",
            "-temporal-aq", "1",
            "-pix_fmt", existing_pix_fmt("yuv420p"),
        ])
        return nvenc_args
    elif encoder == "hevc_nvenc":
        quality_name = (quality_name or "").lower()
        nvenc_preset = {
            "original": "p7",
            "best": "p7",
            "high": "p5",
            "balanced": "p4",
            "small": "p2",
        }.get(quality_name, "p4")
        pix_fmt = existing_pix_fmt("yuv420p")
        hevc_nvenc_args = ["-c:v", "hevc_nvenc", "-preset", nvenc_preset]
        if quality_name in ("original", "best", "high"):
            hevc_nvenc_args.extend(["-tune", "hq"])
        hevc_nvenc_args.extend([
            "-rc:v", "vbr",
            "-cq", crf,
            "-b:v", "0",
            "-profile:v", "main10" if pix_fmt == "p010le" else "main",
            "-spatial-aq", "1",
            "-temporal-aq", "1",
            "-pix_fmt", pix_fmt,
        ])
        return hevc_nvenc_args
    elif encoder == "h264_qsv":
        replace_value("-global_quality", crf)
    elif encoder == "hevc_qsv":
        hevc_crf = {"original": "18", "best": "18", "high": "22", "balanced": "24", "small": "30"}.get(
            (quality_name or "").lower(), "24"
        )
        replace_value("-global_quality", hevc_crf)
    elif encoder == "av1_qsv":
        crf_val = {"original": "20", "best": "20", "high": "24", "balanced": "28", "small": "34"}.get((quality_name or "").lower(), "28")
        replace_value("-global_quality", crf_val)
    elif encoder == "h264_vaapi":
        replace_value("-qp", crf)
    elif encoder == "hevc_vaapi":
        replace_value("-qp", {"original": "20", "best": "20", "high": "22", "balanced": "24", "small": "28"}.get(
            (quality_name or "").lower(), "24"
        ))
    elif encoder in ("h264_amf", "av1_amf", "hevc_amf"):
        replace_value("-quality", {
            "original": "quality",
            "best": "quality",
            "high": "quality",
            "balanced": "balanced",
            "small": "speed",
        }.get((quality_name or "").lower(), "balanced"))
    elif encoder == "av1_nvenc":
        quality_name = (quality_name or "").lower()
        nvenc_preset = {"original": "p7", "best": "p7", "high": "p5", "balanced": "p4", "small": "p2"}.get(quality_name, "p4")
        cq_val = {"original": "20", "best": "20", "high": "24", "balanced": "28", "small": "34"}.get(quality_name, "28")
        return [
            "-c:v", "av1_nvenc", "-preset", nvenc_preset,
            "-rc:v", "vbr", "-cq", cq_val, "-b:v", "0",
            "-spatial-aq", "1", "-temporal-aq", "1",
            "-pix_fmt", existing_pix_fmt("yuv420p"),
        ]
    elif encoder == "libsvtav1":
        preset = {"original": "4", "best": "4", "high": "5", "balanced": "6", "small": "8"}.get((quality_name or "").lower(), "6")
        crf_val = {"original": "20", "best": "20", "high": "24", "balanced": "28", "small": "34"}.get((quality_name or "").lower(), "28")
        return ["-c:v", "libsvtav1", "-preset", preset, "-crf", crf_val,
                "-pix_fmt", existing_pix_fmt("yuv420p")]
    elif encoder == "libx265":
        preset = {"original": "slow", "best": "slow", "high": "medium", "balanced": "veryfast", "small": "veryfast"}.get(
            (quality_name or "").lower(), "medium"
        )
        return ["-c:v", "libx265", "-preset", preset, "-crf", crf,
                "-pix_fmt", existing_pix_fmt("yuv420p")]
    elif encoder == "libx264":
        preset = {"original": "slow", "best": "slow", "high": "medium", "balanced": "veryfast", "small": "veryfast"}.get(
            (quality_name or "").lower(), "veryfast"
        )
        return ["-c:v", "libx264", "-preset", preset, "-crf", crf,
                "-pix_fmt", existing_pix_fmt("yuv420p")]
    elif encoder == "libvpx-vp9":
        return [
            "-c:v", "libvpx-vp9", "-row-mt", "1", "-cpu-used", "4",
            "-crf", crf, "-b:v", "0",
            "-pix_fmt", existing_pix_fmt("yuv420p"),
        ]
    elif encoder in ("prores_ks", "dnxhd", "ffv1"):
        return args
    elif encoder == "h264_videotoolbox" or encoder == "hevc_videotoolbox":
        replace_value("-q:v", {
            "original": "75",
            "best": "75",
            "high": "65",
            "balanced": "55",
            "small": "40",
        }.get((quality_name or "").lower(), "55"))

    return args


_FFMPEG_ENCODERS_CACHE: Dict[str, Optional[frozenset[str]]] = {}
_FFMPEG_FILTERS_CACHE: Dict[str, Optional[frozenset[str]]] = {}
_ffmpeg_capability_lock = threading.Lock()
_FFMPEG_CAPABILITY_TIMEOUT_SECONDS = 8.0
_FFMPEG_ENCODER_LINE_RE = re.compile(
    r"^\s*[VAS\.][F\.][S\.][X\.][B\.][D\.]\s+([a-zA-Z0-9_\-]+)\b"
)
_FFMPEG_FILTER_LINE_RE = re.compile(
    r"^\s*[T\.][S\.][C\.]?\s+([a-zA-Z0-9_\-]+)\b"
)


def _run_ffmpeg_list_query(ffmpeg_bin: str, flag: str) -> Optional[str]:
    """Run ``ffmpeg -hide_banner <flag>`` and return stdout, or None on failure."""
    try:
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [ffmpeg_bin, "-hide_banner", flag],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_FFMPEG_CAPABILITY_TIMEOUT_SECONDS,
            creationflags=no_win,
        )
    except Exception:
        # Probing must fail open: a mocked or broken FFmpeg process (including
        # tests that patch subprocess.Popen globally) yields None rather than
        # blocking conversion with a non-capability error.
        return None
    if res.returncode != 0:
        return None
    stdout = res.stdout
    if isinstance(stdout, (bytes, bytearray)):
        return stdout.decode("utf-8", errors="replace")
    return stdout or ""


def _parse_ffmpeg_capability_names(
    output: Optional[str], line_re: re.Pattern[str]
) -> Optional[frozenset[str]]:
    if output is None:
        return None
    names: set[str] = set()
    for line in output.splitlines():
        match = line_re.match(line)
        if match:
            names.add(match.group(1).lower())
    return frozenset(names)


def clear_ffmpeg_capability_caches() -> None:
    """Clear cached FFmpeg encoder/filter probes (for tests or binary swaps)."""
    global _zscale_supported
    with _ffmpeg_capability_lock:
        _FFMPEG_ENCODERS_CACHE.clear()
        _FFMPEG_FILTERS_CACHE.clear()
    with _zscale_lock:
        _zscale_supported = None


def ffmpeg_available_encoders(ffmpeg_bin: Optional[str] = None) -> Optional[frozenset[str]]:
    """Return encoder names reported by FFmpeg, or None when it cannot be queried."""
    resolved = str(ffmpeg_bin) if ffmpeg_bin else get_ffmpeg_binary()
    with _ffmpeg_capability_lock:
        if resolved in _FFMPEG_ENCODERS_CACHE:
            return _FFMPEG_ENCODERS_CACHE[resolved]
    encoders = _parse_ffmpeg_capability_names(
        _run_ffmpeg_list_query(resolved, "-encoders"),
        _FFMPEG_ENCODER_LINE_RE,
    )
    with _ffmpeg_capability_lock:
        _FFMPEG_ENCODERS_CACHE[resolved] = encoders
    return encoders


def ffmpeg_available_filters(ffmpeg_bin: Optional[str] = None) -> Optional[frozenset[str]]:
    """Return filter names reported by FFmpeg, or None when it cannot be queried."""
    resolved = str(ffmpeg_bin) if ffmpeg_bin else get_ffmpeg_binary()
    with _ffmpeg_capability_lock:
        if resolved in _FFMPEG_FILTERS_CACHE:
            return _FFMPEG_FILTERS_CACHE[resolved]
    filters = _parse_ffmpeg_capability_names(
        _run_ffmpeg_list_query(resolved, "-filters"),
        _FFMPEG_FILTER_LINE_RE,
    )
    with _ffmpeg_capability_lock:
        _FFMPEG_FILTERS_CACHE[resolved] = filters
    return filters


def has_ffmpeg_encoder(name: str, ffmpeg_bin: Optional[str] = None) -> Optional[bool]:
    """Return whether FFmpeg includes an encoder, or None when it cannot be queried."""
    encoders = ffmpeg_available_encoders(ffmpeg_bin)
    if encoders is None:
        return None
    return str(name or "").strip().lower() in encoders


def has_ffmpeg_filter(name: str, ffmpeg_bin: Optional[str] = None) -> Optional[bool]:
    """Return whether FFmpeg includes a filter, or None when it cannot be queried."""
    filters = ffmpeg_available_filters(ffmpeg_bin)
    if filters is None:
        return None
    return str(name or "").strip().lower() in filters


_zscale_supported: Optional[bool] = None
_zscale_lock = threading.Lock()


def has_zscale_support() -> bool:
    """Checks if the active FFmpeg binary includes the zscale video filter."""
    global _zscale_supported
    with _zscale_lock:
        if _zscale_supported is not None:
            return _zscale_supported
        ffmpeg_bin = get_ffmpeg_binary()
        cache_path = None
        cache_key = None
        try:
            fingerprint = _ffmpeg_fingerprint(ffmpeg_bin)
            cache_path = _resolve_hw_cache_path()
            if fingerprint and cache_path:
                cache_key = f"{fingerprint}|zscale"
                cached = _lookup_hw_disk_cache(cache_path, cache_key, time.time())
                if cached is not None:
                    _zscale_supported = cached
                    return cached
        except Exception:
            cache_path = None
            cache_key = None
        try:
            # Drop any stale memory entry so the process-level zscale probe runs
            # fresh when its own cache was cleared (e.g. in tests).
            with _ffmpeg_capability_lock:
                _FFMPEG_FILTERS_CACHE.pop(str(ffmpeg_bin), None)
            _zscale_supported = has_ffmpeg_filter("zscale", ffmpeg_bin) is True
        except Exception:
            _zscale_supported = False
        if cache_path and cache_key:
            try:
                _store_hw_disk_cache_entry(cache_path, cache_key, _zscale_supported, time.time())
            except Exception:
                pass
        return _zscale_supported


has_zscale_support.cache_clear = clear_ffmpeg_capability_caches  # type: ignore[attr-defined]
