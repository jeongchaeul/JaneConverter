"""Unit tests for pro video codecs, 10-bit color, and the HDR pipeline."""

import argparse
import shutil
import subprocess

import pytest

from janeconverter import converter, hardware
from janeconverter.binaries import get_ffmpeg_binary
from janeconverter.constants import (
    DNXHR_PROFILES,
    PRORES_PROFILES,
    SUPPORTED_COLOR_DEPTHS,
    SUPPORTED_HDR_MODES,
    SUPPORTED_VIDEO_CODECS,
    SUPPORTED_VIDEO_FORMATS,
    VIDEO_CODEC_CONTAINERS,
)
from janeconverter.converter import (
    _apply_video_quality_to_encoder_args,
    adapt_ffmpeg_command,
    build_ffmpeg_args,
    convert_media,
    inspect_video_color,
    is_stream_copy_safe,
    probe_media_streams,
)
from janeconverter.recovery import OutputIntent


HDR_PQ_PROBE = {
    "streams": [{
        "codec_type": "video",
        "codec_name": "hevc",
        "pix_fmt": "yuv420p10le",
        "color_primaries": "bt2020",
        "color_transfer": "smpte2084",
        "color_space": "bt2020nc",
        "side_data_list": [{"side_data_type": "Mastering display metadata"}],
    }]
}
HDR_HLG_PROBE = {
    "streams": [{
        "codec_type": "video",
        "pix_fmt": "yuv420p10le",
        "color_primaries": "bt2020",
        "color_transfer": "arib-std-b67",
        "color_space": "bt2020nc",
    }]
}
SDR_PROBE = {
    "streams": [{
        "codec_type": "video",
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "color_primaries": "bt709",
        "color_transfer": "bt709",
        "color_space": "bt709",
    }]
}


def _opt(cmd, flag):
    assert flag in cmd, f"missing {flag} in {cmd}"
    return cmd[cmd.index(flag) + 1]


# ---------------------------------------------------------------------------
# Constants and container compatibility
# ---------------------------------------------------------------------------

def test_pro_video_constants_are_registered():
    assert "mxf" in SUPPORTED_VIDEO_FORMATS
    assert SUPPORTED_VIDEO_CODECS == {"auto", "h264", "hevc", "av1", "vp9", "prores", "dnxhr", "ffv1"}
    assert SUPPORTED_COLOR_DEPTHS == {"auto", "8bit", "10bit"}
    assert SUPPORTED_HDR_MODES == {"auto", "preserve", "tonemap-sdr"}
    assert VIDEO_CODEC_CONTAINERS["prores"] == {"mov", "mkv", "mxf"}
    assert PRORES_PROFILES["hq"] == "3"
    assert DNXHR_PROFILES["hqx"] == "dnxhr_hqx"


def test_video_codec_container_validation_accepts_valid_pairs():
    for codec, containers in VIDEO_CODEC_CONTAINERS.items():
        for fmt in sorted(containers):
            cmd = build_ffmpeg_args(
                input_path="in.mp4",
                output_path=f"out.{fmt}",
                target_format=fmt,
                video_codec=codec,
                use_gpu=False,
            )
            assert cmd[-1].endswith(f".{fmt}")


@pytest.mark.parametrize("codec,fmt", [
    ("ffv1", "mp4"),
    ("prores", "mp4"),
    ("dnxhr", "webm"),
    ("vp9", "mp4"),
    ("hevc", "webm"),
    ("av1", "avi"),
])
def test_video_codec_container_validation_rejects_invalid_pairs(codec, fmt):
    with pytest.raises(ValueError, match="not compatible"):
        build_ffmpeg_args(
            input_path="in.mp4",
            output_path=f"out.{fmt}",
            target_format=fmt,
            video_codec=codec,
            use_gpu=False,
        )


def test_convert_media_rejects_incompatible_codec_container_pair(tmp_path):
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"not-real-media")
    with pytest.raises(ValueError, match="not compatible"):
        convert_media(
            input_path=str(source),
            output_dir=str(tmp_path / "out"),
            output_filename="out",
            target_format="mp4",
            video_codec="prores",
        )


# ---------------------------------------------------------------------------
# HEVC, ProRes, DNxHR, FFV1, VP9
# ---------------------------------------------------------------------------

def test_hevc_cpu_emits_libx265_and_hvc1_on_mp4_and_mov():
    mp4_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        video_codec="hevc", use_gpu=False,
    )
    assert _opt(mp4_cmd, "-c:v") == "libx265"
    assert _opt(mp4_cmd, "-tag:v") == "hvc1"

    mov_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mov", target_format="mov",
        video_codec="hevc", use_gpu=False,
    )
    assert _opt(mov_cmd, "-tag:v") == "hvc1"

    mkv_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mkv", target_format="mkv",
        video_codec="hevc", use_gpu=False,
    )
    assert _opt(mkv_cmd, "-c:v") == "libx265"
    assert "-tag:v" not in mkv_cmd


def test_hevc_hardware_encoder_selection_and_p010(monkeypatch):
    monkeypatch.setattr(hardware, "_encoder_cache", {})
    monkeypatch.setattr(hardware, "get_host_gpus", lambda: ["NVIDIA GeForce RTX 5060"])
    monkeypatch.setattr(hardware, "probe_hardware_encoder", lambda encoder: encoder == "hevc_nvenc")

    spec = hardware.get_best_hardware_encoder(video_codec="hevc", color_depth="10bit")
    assert spec["encoder"] == "hevc_nvenc"
    assert spec["has_gpu"] is True
    assert "p010le" in spec["args"]

    spec_8bit = hardware.get_best_hardware_encoder(video_codec="hevc", color_depth="8bit")
    assert spec_8bit["encoder"] == "hevc_nvenc"
    assert "yuv420p" in spec_8bit["args"]


def test_hevc_hardware_falls_back_to_libx265(monkeypatch):
    monkeypatch.setattr(hardware, "_encoder_cache", {})
    monkeypatch.setattr(hardware, "get_host_gpus", lambda: ["NVIDIA GeForce RTX 5060"])
    monkeypatch.setattr(hardware, "probe_hardware_encoder", lambda encoder: False)

    spec = hardware.get_best_hardware_encoder(video_codec="hevc", color_depth="10bit")
    assert spec["encoder"] == "libx265"
    assert spec["has_gpu"] is False
    assert "yuv420p10le" in spec["args"]


def test_hevc_gpu_converter_command_uses_p010_and_hdr_metadata(monkeypatch):
    calls = []

    def fake_best_encoder(preferred_codec=None, **kwargs):
        calls.append((preferred_codec, kwargs))
        return {
            "has_gpu": True,
            "encoder": "hevc_nvenc",
            "args": ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", "24",
                     "-b:v", "0", "-pix_fmt", "p010le"],
        }

    monkeypatch.setattr(converter, "get_best_hardware_encoder", fake_best_encoder)
    cmd = build_ffmpeg_args(
        input_path="in.mkv",
        output_path="out.mp4",
        target_format="mp4",
        video_codec="hevc",
        color_depth="10bit",
        hdr_mode="preserve",
        use_gpu=True,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(cmd, "-c:v") == "hevc_nvenc"
    assert _opt(cmd, "-pix_fmt") == "p010le"
    assert _opt(cmd, "-tag:v") == "hvc1"
    assert calls and calls[0][1]["video_codec"] == "hevc"
    assert calls[0][1]["color_depth"] == "10bit"


def test_prores_profiles_and_audio():
    cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mov", target_format="mov",
        video_codec="prores", video_profile="4444", use_gpu=False,
    )
    assert _opt(cmd, "-c:v") == "prores_ks"
    assert _opt(cmd, "-profile:v") == "4"
    assert _opt(cmd, "-vendor") == "apl0"
    assert _opt(cmd, "-pix_fmt") == "yuv422p10le"
    assert _opt(cmd, "-c:a") == "pcm_s16le"
    assert "-b:a" not in cmd

    default_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mov", target_format="mov",
        video_codec="prores", use_gpu=False,
    )
    assert _opt(default_cmd, "-profile:v") == "3"


def test_dnxhr_8bit_and_10bit_profiles():
    cmd_8 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mov", target_format="mov",
        video_codec="dnxhr", use_gpu=False,
    )
    assert _opt(cmd_8, "-c:v") == "dnxhd"
    assert _opt(cmd_8, "-profile:v") == "dnxhr_hq"
    assert _opt(cmd_8, "-pix_fmt") == "yuv422p"

    cmd_10 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mov", target_format="mov",
        video_codec="dnxhr", color_depth="10bit", use_gpu=False,
    )
    assert _opt(cmd_10, "-c:v") == "dnxhd"
    assert _opt(cmd_10, "-profile:v") == "dnxhr_hqx"
    assert _opt(cmd_10, "-pix_fmt") == "yuv422p10le"

    cmd_profile = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mxf", target_format="mxf",
        video_codec="dnxhr", video_profile="sq", use_gpu=False,
    )
    assert _opt(cmd_profile, "-profile:v") == "dnxhr_sq"
    assert _opt(cmd_profile, "-c:a") == "pcm_s16le"


def test_ffv1_lossless_flags_and_bit_depth():
    cmd_8 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mkv", target_format="mkv",
        video_codec="ffv1", use_gpu=False,
    )
    assert _opt(cmd_8, "-c:v") == "ffv1"
    assert _opt(cmd_8, "-level") == "3"
    assert _opt(cmd_8, "-coder") == "1"
    assert _opt(cmd_8, "-context") == "1"
    assert _opt(cmd_8, "-g") == "1"
    assert _opt(cmd_8, "-slices") == "24"
    assert _opt(cmd_8, "-slicecrc") == "1"
    assert _opt(cmd_8, "-pix_fmt") == "yuv420p"

    cmd_10 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mkv", target_format="mkv",
        video_codec="ffv1", color_depth="10bit", use_gpu=False,
    )
    assert _opt(cmd_10, "-pix_fmt") == "yuv420p10le"


def test_vp9_8bit_and_10bit_commands():
    cmd_8 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.webm", target_format="webm",
        video_codec="vp9", use_gpu=False,
    )
    assert _opt(cmd_8, "-c:v") == "libvpx-vp9"
    assert _opt(cmd_8, "-pix_fmt") == "yuv420p"
    assert _opt(cmd_8, "-c:a") == "libopus"

    cmd_10 = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mkv", target_format="mkv",
        video_codec="vp9", color_depth="10bit", use_gpu=False,
    )
    assert _opt(cmd_10, "-c:v") == "libvpx-vp9"
    assert _opt(cmd_10, "-pix_fmt") == "yuv420p10le"


# ---------------------------------------------------------------------------
# 10-bit pixel formats and HDR metadata
# ---------------------------------------------------------------------------

def test_av1_cpu_10bit_uses_yuv420p10le():
    cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mkv", target_format="mkv",
        video_codec="av1", color_depth="10bit", use_gpu=False,
    )
    assert _opt(cmd, "-c:v") == "libsvtav1"
    assert _opt(cmd, "-pix_fmt") == "yuv420p10le"


def test_apply_video_quality_preserves_10bit_pixel_formats():
    nvenc = _apply_video_quality_to_encoder_args(
        ["-c:v", "hevc_nvenc", "-pix_fmt", "p010le"], "hevc_nvenc", "best"
    )
    assert _opt(nvenc, "-pix_fmt") == "p010le"
    assert _opt(nvenc, "-profile:v") == "main10"

    av1 = _apply_video_quality_to_encoder_args(
        ["-c:v", "av1_nvenc", "-pix_fmt", "p010le"], "av1_nvenc", "best"
    )
    assert _opt(av1, "-pix_fmt") == "p010le"

    svt = _apply_video_quality_to_encoder_args(
        ["-c:v", "libsvtav1", "-pix_fmt", "yuv420p10le"], "libsvtav1", "small"
    )
    assert _opt(svt, "-pix_fmt") == "yuv420p10le"

    x265 = _apply_video_quality_to_encoder_args(
        ["-c:v", "libx265", "-pix_fmt", "yuv420p10le"], "libx265", "balanced"
    )
    assert _opt(x265, "-pix_fmt") == "yuv420p10le"


def test_inspect_video_color_detects_10bit_and_hdr():
    pq = inspect_video_color(HDR_PQ_PROBE)
    assert pq["pix_fmt"] == "yuv420p10le"
    assert pq["is_10bit"] is True
    assert pq["is_hdr"] is True
    assert pq["has_mastering_display"] is True
    assert pq["color_primaries"] == "bt2020"
    assert pq["color_transfer"] == "smpte2084"
    assert pq["color_space"] == "bt2020nc"

    hlg = inspect_video_color(HDR_HLG_PROBE)
    assert hlg["is_hdr"] is True
    assert hlg["color_transfer"] == "arib-std-b67"

    sdr = inspect_video_color(SDR_PROBE)
    assert sdr["is_10bit"] is False
    assert sdr["is_hdr"] is False

    assert inspect_video_color(None)["is_10bit"] is False
    assert inspect_video_color(None)["is_hdr"] is False

    p010 = inspect_video_color({"streams": [{"codec_type": "video", "pix_fmt": "p010le"}]})
    assert p010["is_10bit"] is True

    bits = inspect_video_color({"streams": [{"codec_type": "video", "pix_fmt": "yuv420p",
                                             "bits_per_raw_sample": "10"}]})
    assert bits["is_10bit"] is True


def test_hdr_preserve_emits_bt2020_metadata_and_10bit():
    cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        video_codec="hevc", hdr_mode="preserve", use_gpu=False,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(cmd, "-pix_fmt") == "yuv420p10le"
    assert _opt(cmd, "-color_primaries") == "bt2020"
    assert _opt(cmd, "-color_trc") == "smpte2084"
    assert _opt(cmd, "-colorspace") == "bt2020nc"

    hlg_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        video_codec="hevc", hdr_mode="preserve", use_gpu=False,
        probed_info=HDR_HLG_PROBE,
    )
    assert _opt(hlg_cmd, "-color_trc") == "arib-std-b67"


def test_hdr_auto_preserves_detected_hdr_only_for_10bit_capable_codec():
    hevc_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        video_codec="hevc", hdr_mode="auto", use_gpu=False,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(hevc_cmd, "-pix_fmt") == "yuv420p10le"
    assert _opt(hevc_cmd, "-color_primaries") == "bt2020"
    assert _opt(hevc_cmd, "-color_trc") == "smpte2084"

    h264_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mp4", target_format="mp4",
        video_codec="h264", hdr_mode="auto", use_gpu=False,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(h264_cmd, "-pix_fmt") == "yuv420p"
    assert "-color_primaries" not in h264_cmd


def test_hdr_auto_does_not_upgrade_sdr_source():
    cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        video_codec="hevc", hdr_mode="auto", use_gpu=False,
        probed_info=SDR_PROBE,
    )
    assert _opt(cmd, "-pix_fmt") == "yuv420p"
    assert "-color_primaries" not in cmd


# ---------------------------------------------------------------------------
# Tonemapping to SDR
# ---------------------------------------------------------------------------

def test_tonemap_sdr_with_zscale_appends_filter_chain(monkeypatch):
    monkeypatch.setattr(converter, "has_zscale_support", lambda: True)
    cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mp4", target_format="mp4",
        video_codec="hevc", hdr_mode="tonemap-sdr", use_gpu=False,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(cmd, "-pix_fmt") == "yuv420p"
    vf = _opt(cmd, "-vf")
    assert "zscale=t=linear:npl=100" in vf
    assert "format=gbrpf32le" in vf
    assert "tonemap=tonemap=hable:desat=0" in vf
    assert "zscale=t=bt709:m=bt709:p=bt709:r=tv" in vf
    assert "format=yuv420p" in vf
    assert "-color_primaries" not in cmd


def test_tonemap_sdr_without_zscale_uses_sdr_fallback_flags(monkeypatch):
    monkeypatch.setattr(converter, "has_zscale_support", lambda: False)
    cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mp4", target_format="mp4",
        video_codec="hevc", hdr_mode="tonemap-sdr", use_gpu=False,
        probed_info=HDR_PQ_PROBE,
    )
    assert _opt(cmd, "-pix_fmt") == "yuv420p"
    assert _opt(cmd, "-color_primaries") == "bt709"
    assert _opt(cmd, "-color_trc") == "bt709"
    assert _opt(cmd, "-colorspace") == "bt709"
    assert "-vf" not in cmd


def test_has_zscale_support_probe_is_cached(monkeypatch):
    monkeypatch.setattr(hardware, "_zscale_supported", None)
    monkeypatch.setattr(hardware, "get_ffmpeg_binary", lambda: "ffmpeg")
    calls = []

    class FakeResult:
        returncode = 0
        stdout = " ... zscale            V->V       Apply zscale filter\n"

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return FakeResult()

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    assert hardware.has_zscale_support() is True
    assert hardware.has_zscale_support() is True
    assert len(calls) == 1
    assert "-filters" in calls[0]


# ---------------------------------------------------------------------------
# Adaptive command guardrails
# ---------------------------------------------------------------------------

def test_adapt_ffmpeg_command_does_not_downgrade_10bit_or_hdr():
    cmd_10bit = [
        "ffmpeg", "-y", "-i", "in.mov", "-c:v", "libx265",
        "-pix_fmt", "yuv420p10le", "out.mp4",
    ]
    assert adapt_ffmpeg_command(cmd_10bit, b"Specified pixel format yuv420p10le is not supported") is None

    cmd_gpu = [
        "ffmpeg", "-y", "-i", "in.mov", "-c:v", "hevc_nvenc",
        "-pix_fmt", "p010le", "-color_primaries", "bt2020",
        "-color_trc", "smpte2084", "-colorspace", "bt2020nc", "out.mp4",
    ]
    assert adapt_ffmpeg_command(cmd_gpu, b"Specified pixel format p010le is not supported") is None

    cmd_prores = [
        "ffmpeg", "-y", "-i", "in.mov", "-c:v", "prores_ks",
        "-pix_fmt", "yuv422p10le", "out.mov",
    ]
    assert adapt_ffmpeg_command(cmd_prores, b"Specified pixel format yuv422p10le is not supported") is None


def test_adapt_ffmpeg_command_legacy_pixel_format_downgrade_still_works():
    cmd = ["ffmpeg", "-y", "-i", "in.mp4", "-pix_fmt", "yuv422p10le", "out.mp4"]
    adapted = adapt_ffmpeg_command(cmd, b"Specified pixel format yuv422p10le is not supported")
    assert adapted is not None
    assert _opt(adapted, "-pix_fmt") == "yuv420p"


# ---------------------------------------------------------------------------
# Stream-copy guardrails and intent threading
# ---------------------------------------------------------------------------

def test_is_stream_copy_safe_disables_copy_for_explicit_video_options():
    probed = {
        "streams": [
            {"codec_type": "video", "codec_name": "h264"},
            {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"},
        ]
    }
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed) is True
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed, video_codec="auto",
                               color_depth="auto", hdr_mode="auto") is True
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed, video_codec="hevc") is False
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed, color_depth="10bit") is False
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed, hdr_mode="tonemap-sdr") is False
    assert is_stream_copy_safe("clip.mp4", "mp4", probed_info=probed, video_profile="hq") is False


def test_output_intent_carries_video_options():
    intent = OutputIntent(
        target_format="mp4",
        quality="best",
        sample_rate=48000,
        resolution="original",
        normalize_audio=False,
        fps=None,
        cover_required=False,
        gpu_allowed=True,
        video_codec="hevc",
        color_depth="10bit",
        hdr_mode="preserve",
        video_profile="hq",
    )
    assert intent.video_codec == "hevc"
    assert intent.color_depth == "10bit"
    assert intent.hdr_mode == "preserve"
    assert intent.video_profile == "hq"


# ---------------------------------------------------------------------------
# CLI validation
# ---------------------------------------------------------------------------

def _cli_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="x")
    parser.add_argument("--format", default="mp4")
    parser.add_argument("--bitrate", default="best")
    parser.add_argument("--sample-rate", type=int, default=48000)
    parser.add_argument("--resolution", default="original")
    parser.add_argument("--playlist", action="store_true")
    parser.add_argument("--audio-bitrate", default=None)
    return parser


def _cli_args(**overrides):
    defaults = {
        "source": "clip.mp4",
        "format": "mp4",
        "bitrate": "original",
        "sample_rate": 48000,
        "resolution": "original",
        "playlist": False,
        "audio_bitrate": None,
        "video_codec": "auto",
        "video_profile": None,
        "color_depth": "auto",
        "hdr_mode": "auto",
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_cli_validates_pro_video_flags():
    from janeconverter.cli import validate_cli_args

    parser = _cli_parser()
    args = _cli_args(video_codec="hevc", color_depth="10bit", hdr_mode="preserve")
    fmt, _bitrate = validate_cli_args(args, parser)
    assert fmt == "mp4"
    assert args.video_codec == "hevc"
    assert args.color_depth == "10bit"
    assert args.hdr_mode == "preserve"

    with pytest.raises(SystemExit):
        validate_cli_args(_cli_args(video_codec="unknown"), parser)
    with pytest.raises(SystemExit):
        validate_cli_args(_cli_args(color_depth="12bit"), parser)
    with pytest.raises(SystemExit):
        validate_cli_args(_cli_args(hdr_mode="invalid"), parser)
    with pytest.raises(SystemExit):
        validate_cli_args(_cli_args(video_codec="prores", format="mp4"), parser)


# ---------------------------------------------------------------------------
# Real FFmpeg smoke test (rawvideo input avoids relying on lavfi)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which(get_ffmpeg_binary()), reason="requires FFmpeg on PATH")
def test_real_ffmpeg_10bit_ffv1_smoke(tmp_path):
    ffmpeg = get_ffmpeg_binary()
    width, height, frames = 160, 90, 5
    raw_path = tmp_path / "frames.yuv"
    with open(raw_path, "wb") as handle:
        for index in range(frames):
            handle.write(bytes([16 + index]) * (width * height))
            handle.write(bytes([128]) * (width * height // 2))

    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p",
            "-s", f"{width}x{height}", "-r", "10", "-i", str(raw_path),
            "-c:v", "ffv1", str(source),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )

    result = convert_media(
        input_path=str(source),
        output_dir=str(tmp_path / "out"),
        output_filename="clip_ffv1",
        target_format="mkv",
        bitrate="best",
        video_codec="ffv1",
        color_depth="10bit",
        use_gpu=False,
        allow_stream_copy=False,
    )
    info = probe_media_streams(result)
    assert info is not None
    video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
    assert video["codec_name"] == "ffv1"
    assert video["pix_fmt"] == "yuv420p10le"
    assert str(video.get("bits_per_raw_sample")) == "10"
