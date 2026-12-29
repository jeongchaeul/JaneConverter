"""Unit tests for Phase 2 streams, subtitles, filters, concat, and Phase 3b/4/5 CLI wiring."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from PIL import Image

from janeconverter import cli, converter, media_probe, transforms
from janeconverter.constants import (
    SUPPORTED_AUDIO_CHANNELS,
    SUPPORTED_DEINTERLACE_MODES,
    SUPPORTED_IMAGE_FORMATS,
    SUPPORTED_ROTATIONS,
    SUPPORTED_SAMPLE_RATES,
    SUPPORTED_SUBTITLE_FORMATS,
    SUPPORTED_SUBTITLE_MODES,
    SUPPORTED_WATERMARK_POSITIONS,
)
from janeconverter.converter import adapt_ffmpeg_command, build_ffmpeg_args, convert_media, is_stream_copy_safe
from janeconverter.transforms import (
    build_video_transform_filters,
    concat_media_files,
    escape_ffmpeg_subtitle_path,
    validate_custom_filter,
    watermark_overlay_expr,
)

VIDEO_AUDIO_PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
        {"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"},
    ]
}
SURROUND_PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
        {"codec_type": "audio", "codec_name": "ac3", "channels": 6, "sample_rate": "48000"},
    ]
}


def _opt(cmd, flag):
    assert flag in cmd, f"missing {flag} in {cmd}"
    return cmd[cmd.index(flag) + 1]


def _all_values(cmd, flag):
    return [cmd[index + 1] for index, token in enumerate(cmd[:-1]) if token == flag]


# ---------------------------------------------------------------------------
# Constants and detailed probing
# ---------------------------------------------------------------------------


def test_phase2_constants_are_registered():
    assert SUPPORTED_SUBTITLE_FORMATS == {"srt", "vtt", "ass", "ssa"}
    assert {"avif", "heic", "heif", "jxl", "pdf"} <= SUPPORTED_IMAGE_FORMATS
    assert SUPPORTED_AUDIO_CHANNELS == {"preserve", "stereo", "mono"}
    assert SUPPORTED_SUBTITLE_MODES == {"auto", "copy", "convert", "burn", "extract", "strip"}
    assert SUPPORTED_ROTATIONS == {"none", "90", "180", "270", "hflip", "vflip"}
    assert SUPPORTED_DEINTERLACE_MODES == {"off", "yadif", "bwdif"}
    assert SUPPORTED_WATERMARK_POSITIONS == {
        "top-left", "top-right", "bottom-left", "bottom-right", "center",
    }
    assert SUPPORTED_SAMPLE_RATES == {0, 44100, 48000, 96000, 192000}


def test_probe_media_streams_detailed_shape(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"stub")
    payload = {
        "format": {"filename": str(source), "duration": "42.5", "format_name": "matroska,webm"},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "codec_long_name": "H.264",
                "width": 1920,
                "height": 1080,
                "disposition": {"default": 1, "attached_pic": 0},
                "tags": {"language": "und"},
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "ac3",
                "channels": 6,
                "channel_layout": "5.1",
                "sample_rate": "48000",
                "disposition": {"default": 1},
                "tags": {"language": "eng", "title": "Surround"},
            },
            {
                "index": 2,
                "codec_type": "subtitle",
                "codec_name": "subrip",
                "disposition": {"default": 0},
                "tags": {"language": "eng", "title": "English"},
            },
        ],
        "chapters": [{"id": 0, "start_time": "0.000", "end_time": "42.500", "tags": {"title": "Intro"}}],
    }

    def fake_run(cmd, **_kwargs):
        assert "-show_chapters" in cmd
        assert "-show_streams" in cmd
        assert "-show_format" in cmd
        class Result:
            returncode = 0
            stdout = json.dumps(payload)
        return Result()

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)
    result = media_probe.probe_media_streams_detailed(str(source))
    assert set(result) == {"format", "videoStreams", "audioStreams", "subtitleStreams", "chapters"}
    assert result["format"]["duration"] == "42.5"
    assert len(result["videoStreams"]) == 1
    assert result["videoStreams"][0]["codecName"] == "h264"
    assert result["videoStreams"][0]["width"] == 1920
    assert len(result["audioStreams"]) == 1
    assert result["audioStreams"][0]["channels"] == 6
    assert result["audioStreams"][0]["language"] == "eng"
    assert result["audioStreams"][0]["channelLayout"] == "5.1"
    assert len(result["subtitleStreams"]) == 1
    assert result["subtitleStreams"][0]["codecName"] == "subrip"
    assert result["chapters"][0]["tags"]["title"] == "Intro"


def test_probe_media_streams_detailed_missing_file_returns_empty_shape(tmp_path):
    result = media_probe.probe_media_streams_detailed(str(tmp_path / "missing.mkv"))
    assert result == {
        "format": {},
        "videoStreams": [],
        "audioStreams": [],
        "subtitleStreams": [],
        "chapters": [],
    }


def test_cli_probe_streams_prints_json(monkeypatch, capsys):
    payload = {"format": {"duration": "1"}, "videoStreams": [], "audioStreams": [], "subtitleStreams": [], "chapters": []}
    monkeypatch.setattr(media_probe, "probe_media_streams_detailed", lambda path: payload)
    monkeypatch.setattr(sys, "argv", ["janeconverter", "--probe-streams", "clip.mkv"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == payload


# ---------------------------------------------------------------------------
# Multi-track audio and channel layout
# ---------------------------------------------------------------------------


def test_audio_tracks_all_and_explicit_maps_for_video_and_audio():
    cmd_all = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, audio_tracks="all",
    )
    maps = _all_values(cmd_all, "-map")
    assert "0:v:0?" in maps
    assert "0:a" in maps

    cmd_explicit = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, audio_tracks="0,2",
    )
    maps_explicit = _all_values(cmd_explicit, "-map")
    assert "0:v:0?" in maps_explicit
    assert "0:a:0" in maps_explicit
    assert "0:a:2" in maps_explicit
    assert "0:a" not in maps_explicit

    cmd_audio = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.flac", target_format="flac",
        probed_info=VIDEO_AUDIO_PROBE, audio_tracks="0,2",
    )
    maps_audio = _all_values(cmd_audio, "-map")
    assert "0:a:0" in maps_audio
    assert "0:a:2" in maps_audio
    assert "0:v:0?" not in maps_audio

    with pytest.raises(ValueError, match="Invalid audio tracks"):
        build_ffmpeg_args(
            input_path="in.mkv", output_path="out.mkv", target_format="mkv",
            probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, audio_tracks="bad",
        )


def test_audio_channels_preserve_stereo_and_mono():
    # Preserve keeps 5.1 on FLAC, MKV and AAC instead of silently downmixing.
    for target, output in (("flac", "out.flac"), ("aac", "out.m4a")):
        cmd = build_ffmpeg_args(
            input_path="in.mkv", output_path=output, target_format=target,
            probed_info=SURROUND_PROBE, audio_channels="preserve",
        )
        af = _opt(cmd, "-af") if "-af" in cmd else ""
        assert "pan=" not in af
        assert "-ac" not in cmd

    mkv_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=SURROUND_PROBE, use_gpu=False, audio_channels="preserve",
    )
    mkv_af = _opt(mkv_cmd, "-af") if "-af" in mkv_cmd else ""
    assert "pan=" not in mkv_af

    # MP3 cannot carry multichannel audio, so preserve still downmixes to stereo.
    mp3_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mp3", target_format="mp3",
        probed_info=SURROUND_PROBE, audio_channels="preserve",
    )
    assert "pan=stereo" in _opt(mp3_cmd, "-af")

    # Explicit stereo downmix works even for multichannel-capable targets.
    stereo_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.flac", target_format="flac",
        probed_info=SURROUND_PROBE, audio_channels="stereo",
    )
    assert "pan=stereo" in _opt(stereo_cmd, "-af")

    # Mono emits -ac 1.
    mono_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.flac", target_format="flac",
        probed_info=SURROUND_PROBE, audio_channels="mono",
    )
    assert _opt(mono_cmd, "-ac") == "1"

    mono_video_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=SURROUND_PROBE, use_gpu=False, audio_channels="mono",
    )
    assert _opt(mono_video_cmd, "-ac") == "1"

    with pytest.raises(ValueError, match="Unsupported audio channels mode"):
        build_ffmpeg_args(
            input_path="in.mkv", output_path="out.flac", target_format="flac",
            probed_info=SURROUND_PROBE, audio_channels="quad",
        )


# ---------------------------------------------------------------------------
# Sample rate passthrough and 192 kHz
# ---------------------------------------------------------------------------


def test_sample_rate_original_omits_ar_and_192000_is_emitted():
    for value in (0, "original"):
        cmd_audio = build_ffmpeg_args(
            input_path="in.wav", output_path="out.flac", target_format="flac",
            sample_rate=value, probed_info=SURROUND_PROBE,
        )
        assert "-ar" not in cmd_audio

        cmd_video = build_ffmpeg_args(
            input_path="in.mkv", output_path="out.mkv", target_format="mkv",
            sample_rate=value, probed_info=VIDEO_AUDIO_PROBE, use_gpu=False,
        )
        assert "-ar" not in cmd_video

    hi_audio = build_ffmpeg_args(
        input_path="in.wav", output_path="out.flac", target_format="flac",
        sample_rate=192000, probed_info=SURROUND_PROBE,
    )
    assert _opt(hi_audio, "-ar") == "192000"

    hi_video = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        sample_rate=192000, probed_info=VIDEO_AUDIO_PROBE, use_gpu=False,
    )
    assert _opt(hi_video, "-ar") == "192000"


def test_cli_sample_rate_parser_and_validation():
    assert cli._parse_sample_rate_arg("original") == 0
    assert cli._parse_sample_rate_arg("192000") == 192000

    parser = cli.argparse.ArgumentParser()
    parser.add_argument("--source", default="x")
    parser.add_argument("--format", default="mp4")
    parser.add_argument("--bitrate", default="original")
    parser.add_argument("--sample-rate", type=cli._parse_sample_rate_arg, default=48000)
    parser.add_argument("--resolution", default="original")
    parser.add_argument("--playlist", action="store_true")
    parser.add_argument("--audio-bitrate", default=None)
    args = cli.argparse.Namespace(
        source="clip.mp4", format="mp4", bitrate="original",
        sample_rate="original", resolution="original", playlist=False, audio_bitrate=None,
    )
    fmt, _bitrate = cli.validate_cli_args(args, parser)
    assert fmt == "mp4"
    assert args.sample_rate == 0


# ---------------------------------------------------------------------------
# Subtitles
# ---------------------------------------------------------------------------


def test_subtitle_strip_copy_convert_and_external_file():
    strip_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, subtitle_mode="strip",
    )
    assert "-sn" in strip_cmd

    copy_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, subtitle_mode="copy",
    )
    assert "0:s?" in _all_values(copy_cmd, "-map")
    assert _opt(copy_cmd, "-c:s") == "copy"

    external_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False,
        subtitle_mode="copy", subtitle_file="subs.srt",
    )
    inputs = _all_values(external_cmd, "-i")
    assert "subs.srt" in inputs
    assert "1:0" in _all_values(external_cmd, "-map")
    assert _opt(external_cmd, "-c:s") == "copy"

    mp4_convert = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, subtitle_mode="convert",
    )
    assert _opt(mp4_convert, "-c:s") == "mov_text"

    mkv_convert = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.mkv", target_format="mkv",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, subtitle_mode="convert",
    )
    assert _opt(mkv_convert, "-c:s") == "srt"

    webm_convert = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.webm", target_format="webm",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, subtitle_mode="convert",
    )
    assert _opt(webm_convert, "-c:s") == "webvtt"


def test_subtitle_burn_windows_path_escaping_and_rule11_guard():
    cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False,
        subtitle_mode="burn", subtitle_file=r"C:\foo\bar.srt",
    )
    vf = _opt(cmd, "-vf")
    assert "subtitles='C\\:/foo/bar.srt'" in vf
    assert "-sn" in cmd

    assert escape_ffmpeg_subtitle_path(r"C:\foo\bar.srt") == "C\\:/foo/bar.srt"
    assert escape_ffmpeg_subtitle_path("a'b,[c],d.srt") == "a\\'b\\,\\[c\\]\\,d.srt"

    cmd_copy = ["ffmpeg", "-y", "-i", "in.mkv", "-map", "0:s?", "-c:s", "copy", "out.mkv"]
    adapted = adapt_ffmpeg_command(cmd_copy, b"Subtitle encoding not supported")
    assert adapted is not None
    assert "-sn" not in adapted

    cmd_bare = ["ffmpeg", "-y", "-i", "in.mkv", "-c:v", "copy", "-c:a", "copy", "out.mkv"]
    adapted_bare = adapt_ffmpeg_command(cmd_bare, b"Subtitle encoding not supported")
    assert adapted_bare is not None
    assert "-sn" in adapted_bare


def test_subtitle_extract_and_standalone_conversion():
    extract_cmd = build_ffmpeg_args(
        input_path="in.mkv", output_path="out.srt", target_format="srt",
        subtitle_mode="extract",
    )
    assert "-vn" in extract_cmd
    assert "-an" in extract_cmd
    assert _opt(extract_cmd, "-c:s") == "srt"
    assert extract_cmd[-1] == "out.srt"

    srt_to_vtt = build_ffmpeg_args(
        input_path="in.srt", output_path="out.vtt", target_format="vtt",
    )
    assert "-vn" in srt_to_vtt
    assert "-an" in srt_to_vtt
    assert _opt(srt_to_vtt, "-c:s") == "webvtt"

    srt_to_ass = build_ffmpeg_args(
        input_path="in.srt", output_path="out.ass", target_format="ass",
    )
    assert _opt(srt_to_ass, "-c:s") == "ass"


# ---------------------------------------------------------------------------
# Transform filters and custom filter allowlist
# ---------------------------------------------------------------------------


def test_fps_crop_rotate_deinterlace_and_watermark_filters(monkeypatch):
    fps_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, fps=24,
    )
    assert _opt(fps_cmd, "-r") == "24"
    assert _opt(fps_cmd, "-fps_mode") == "cfr"

    crop_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, crop="640:480:10:20",
    )
    assert "crop=640:480:10:20" in _opt(crop_cmd, "-vf")

    with pytest.raises(ValueError, match="Invalid crop"):
        build_ffmpeg_args(
            input_path="in.mp4", output_path="out.mp4", target_format="mp4",
            probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, crop="bad",
        )

    monkeypatch.setattr(transforms, "detect_crop_box", lambda path: "1280:720:0:0")
    auto_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, crop="auto",
    )
    assert "crop=1280:720:0:0" in _opt(auto_cmd, "-vf")

    rotations = {
        "90": "transpose=1",
        "180": "transpose=1,transpose=1",
        "270": "transpose=2",
        "hflip": "hflip",
        "vflip": "vflip",
    }
    for rotation, expected in rotations.items():
        cmd = build_ffmpeg_args(
            input_path="in.mp4", output_path="out.mp4", target_format="mp4",
            probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, rotate=rotation,
        )
        assert expected in _opt(cmd, "-vf")

    yadif_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, deinterlace="yadif",
    )
    assert "yadif=mode=0:parity=-1:deint=0" in _opt(yadif_cmd, "-vf")

    bwdif_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, deinterlace="bwdif",
    )
    assert "bwdif=mode=0:parity=-1:deint=0" in _opt(bwdif_cmd, "-vf")

    watermark_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False,
        watermark="logo.png", watermark_pos="top-right",
    )
    assert "logo.png" in _all_values(watermark_cmd, "-i")
    filter_complex = _opt(watermark_cmd, "-filter_complex")
    assert "overlay=W-w-16:16" in filter_complex
    assert "[vout]" in _all_values(watermark_cmd, "-map")


def test_watermark_overlay_positions():
    assert watermark_overlay_expr("top-left") == "overlay=16:16"
    assert watermark_overlay_expr("top-right") == "overlay=W-w-16:16"
    assert watermark_overlay_expr("bottom-left") == "overlay=16:H-h-16"
    assert watermark_overlay_expr("bottom-right") == "overlay=W-w-16:H-h-16"
    assert watermark_overlay_expr("center") == "overlay=(W-w)/2:(H-h)/2"
    with pytest.raises(ValueError, match="Unsupported watermark position"):
        watermark_overlay_expr("diagonal")


def test_custom_filter_allowlist_accepts_safe_and_rejects_unsafe():
    assert validate_custom_filter("scale=1280:-2,eq=contrast=1.1", "vf") == "scale=1280:-2,eq=contrast=1.1"
    assert validate_custom_filter("equalizer=f=1000:t=q:w=1:g=3", "af") == "equalizer=f=1000:t=q:w=1:g=3"
    assert validate_custom_filter("  ", "vf") == ""

    bad_expressions = [
        "scale=1;rm",
        "scale=1|cat",
        "scale=1&id",
        "scale=1`id`",
        "scale=1$(id)",
        "movie=http://evil.example/x.mp4",
        "amovie=/etc/passwd",
        "http://evil.example/x",
        "https://evil.example/x",
        "ftp://evil.example/x",
        "file:///etc/passwd",
        "pipe:0",
        "subtitles=/tmp/x.srt",
        "ass=/tmp/x.ass",
        "sendcmd=1",
        "zmq=1",
        "scale=1\nfps=24",
        "scale=1,,fps=24",
        "bad filter!",
    ]
    for expression in bad_expressions:
        with pytest.raises(ValueError):
            validate_custom_filter(expression, "vf")

    vf_cmd = build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, custom_vf="scale=1280:-2",
    )
    assert "scale=1280:-2" in _opt(vf_cmd, "-vf")

    af_cmd = build_ffmpeg_args(
        input_path="in.wav", output_path="out.flac", target_format="flac",
        probed_info=VIDEO_AUDIO_PROBE, custom_af="equalizer=f=1000:t=q:w=1:g=3",
    )
    assert "equalizer=f=1000:t=q:w=1:g=3" in _opt(af_cmd, "-af")

    with pytest.raises(ValueError):
        build_ffmpeg_args(
            input_path="in.mp4", output_path="out.mp4", target_format="mp4",
            probed_info=VIDEO_AUDIO_PROBE, use_gpu=False, custom_vf="movie=http://evil",
        )


def test_build_video_transform_filters_order_and_validation():
    filters = build_video_transform_filters(
        crop="640:480:0:0",
        rotate="90",
        deinterlace="yadif",
        subtitle_burn_path=r"C:\subs.srt",
        custom_vf="hflip",
    )
    assert filters == [
        "yadif=mode=0:parity=-1:deint=0",
        "crop=640:480:0:0",
        "transpose=1",
        "subtitles='C\\:/subs.srt'",
        "hflip",
    ]
    with pytest.raises(ValueError):
        build_video_transform_filters(rotate="45")
    with pytest.raises(ValueError):
        build_video_transform_filters(deinterlace="blend")


# ---------------------------------------------------------------------------
# Stream-copy guardrails
# ---------------------------------------------------------------------------


def test_is_stream_copy_safe_rejects_transforms_subtitles_channels_and_tracks():
    probed = {
        "streams": [
            {"codec_type": "video", "codec_name": "h264"},
            {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
        ]
    }
    base = dict(input_path="clip.mp4", target_format="mp4", probed_info=probed)
    assert is_stream_copy_safe(**base) is True

    rejections = [
        {"fps": 24},
        {"crop": "640:480:0:0"},
        {"rotate": "90"},
        {"deinterlace": "yadif"},
        {"watermark": "logo.png"},
        {"custom_vf": "scale=1280:-2"},
        {"custom_af": "equalizer=f=1000:t=q:w=1:g=3"},
        {"subtitle_mode": "burn"},
        {"audio_channels": "stereo"},
        {"audio_channels": "mono"},
        {"audio_tracks": "all"},
        {"audio_tracks": "0,2"},
    ]
    for extra in rejections:
        assert is_stream_copy_safe(**base, **extra) is False, extra

    assert is_stream_copy_safe(
        "clip.m4a", "m4a", sample_rate=0, probed_info={
            "streams": [{"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"}]
        },
    ) is True


# ---------------------------------------------------------------------------
# Concat
# ---------------------------------------------------------------------------


def test_concat_media_files_lossless_demuxer_path(tmp_path, monkeypatch):
    first = tmp_path / "it's first.mp4"
    second = tmp_path / "second.mp4"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    output = tmp_path / "joined.mp4"
    recorded = {}

    def fake_run(cmd, **_kwargs):
        recorded["cmd"] = cmd
        list_index = cmd.index("-i") + 1
        list_path = cmd[list_index]
        recorded["list_path"] = list_path
        with open(list_path, encoding="utf-8") as handle:
            recorded["list_content"] = handle.read()
        assert cmd[cmd.index("-f") + 1] == "concat"
        assert cmd[cmd.index("-safe") + 1] == "0"
        assert cmd[cmd.index("-c") + 1] == "copy"
        output.write_bytes(b"joined")
        class Result:
            returncode = 0
            stderr = b""
        return Result()

    monkeypatch.setattr(transforms.subprocess, "run", fake_run)
    result = concat_media_files([str(first), str(second)], str(output), target_format="mp4")
    assert result == os.path.abspath(str(output))
    assert output.read_bytes() == b"joined"
    content = recorded["list_content"]
    assert "it'\\''s first.mp4" in content.replace("\\", "/") or "it'\\''s first.mp4" in content
    assert "second.mp4" in content
    assert not os.path.exists(recorded["list_path"])


def test_concat_media_files_falls_back_to_concat_filter(tmp_path, monkeypatch):
    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mp4"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    output = tmp_path / "joined.mp4"
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            class FailResult:
                returncode = 1
                stderr = b"Stream map parameters mismatch"
            return FailResult()
        assert "-filter_complex" in cmd
        filter_value = cmd[cmd.index("-filter_complex") + 1]
        assert "concat=n=2:v=1:a=1" in filter_value
        assert "[0:v:0][0:a:0][1:v:0][1:a:0]" in filter_value
        output.write_bytes(b"encoded")
        class OkResult:
            returncode = 0
            stderr = b""
        return OkResult()

    monkeypatch.setattr(transforms.subprocess, "run", fake_run)
    result = concat_media_files([str(first), str(second)], str(output), target_format="mp4")
    assert result == os.path.abspath(str(output))
    assert len(calls) == 2
    assert output.read_bytes() == b"encoded"


def test_concat_media_files_validates_inputs(tmp_path):
    one = tmp_path / "one.mp4"
    one.write_bytes(b"a")
    with pytest.raises(ValueError, match="At least two"):
        concat_media_files([str(one)], str(tmp_path / "out.mp4"))
    with pytest.raises(ValueError, match="not found"):
        concat_media_files([str(one), str(tmp_path / "missing.mp4")], str(tmp_path / "out.mp4"))


# ---------------------------------------------------------------------------
# Image controls threaded through convert_media
# ---------------------------------------------------------------------------


def test_convert_media_threads_image_controls(tmp_path, monkeypatch):
    source = tmp_path / "source.png"
    Image.new("RGB", (100, 80), (10, 20, 30)).save(source)
    captured = {}
    original = converter.__dict__  # keep pyflakes happy about local references

    from janeconverter import image_format as image_format_module

    real_convert = image_format_module.convert_image_format

    def wrapped(*args, **kwargs):
        captured.update(kwargs)
        return real_convert(*args, **kwargs)

    monkeypatch.setattr(image_format_module, "convert_image_format", wrapped)
    result = convert_media(
        input_path=str(source),
        output_dir=str(tmp_path / "out"),
        output_filename="resized",
        target_format="png",
        allow_stream_copy=False,
        image_lossless=True,
        image_resize="40x20:exact",
        strip_metadata=True,
        max_image_mp=5.0,
        max_frames=10,
    )
    assert captured["lossless"] is True
    assert captured["resize"] == "40x20:exact"
    assert captured["strip_metadata"] is True
    assert captured["max_image_mp"] == 5.0
    assert captured["max_frames"] == 10
    with Image.open(result) as output:
        assert output.size == (40, 20)
    assert original is not None


# ---------------------------------------------------------------------------
# CLI dispatch for Phase 3b/4/5 schemas
# ---------------------------------------------------------------------------


def test_cli_image_capabilities(monkeypatch, capsys):
    payload = {
        "avif": True,
        "heic": False,
        "jxl": False,
        "pdf": True,
        "svg": False,
        "raw": True,
        "backends": {"ffmpeg": True},
    }
    from janeconverter import image_format as image_format_module

    monkeypatch.setattr(image_format_module, "detect_image_capabilities", lambda: payload)
    monkeypatch.setattr(sys, "argv", ["janeconverter", "--image-capabilities"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == payload


def test_cli_mesh_convert_success_and_failure_schema(tmp_path, monkeypatch, capsys):
    import janeconverter.mesh3d as mesh3d_module

    source = tmp_path / "hero.obj"
    source.write_text("v 0 0 0\n", encoding="utf-8")
    calls = []

    def fake_convert(source_path, target_format, **kwargs):
        calls.append((source_path, target_format, kwargs))
        return {
            "success": True,
            "sourcePath": str(source),
            "outputPath": str(tmp_path / "hero.glb"),
            "sourceFormat": "obj",
            "targetFormat": "glb",
            "backend": "native",
            "vertexCount": 4,
            "triangleCount": 2,
            "outputSizeBytes": 128,
        }

    monkeypatch.setattr(mesh3d_module, "convert_mesh", fake_convert)
    monkeypatch.setattr(sys, "argv", [
        "janeconverter",
        "--mesh-convert", str(source),
        "--mesh-format", "glb",
        "--mesh-output-dir", str(tmp_path),
        "--mesh-decimate", "0.5",
        "--mesh-pack-textures",
        "--mesh-blender-path", "blender",
    ])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert payload["backend"] == "native"
    assert set(payload) == {
        "success", "sourcePath", "outputPath", "sourceFormat", "targetFormat",
        "backend", "vertexCount", "triangleCount", "outputSizeBytes",
    }
    assert calls[0][0] == str(source)
    assert calls[0][1] == "glb"
    assert calls[0][2]["output_dir"] == str(tmp_path)
    assert calls[0][2]["decimate_ratio"] == 0.5
    assert calls[0][2]["pack_textures"] is True
    assert calls[0][2]["blender_path"] == "blender"

    def failing_convert(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(mesh3d_module, "convert_mesh", failing_convert)
    monkeypatch.setattr(sys, "argv", [
        "janeconverter", "--mesh-convert", str(source), "--mesh-format", "glb",
    ])
    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["success"] is False
    assert failure["error"] == "boom"
    assert set(failure) == {
        "success", "sourcePath", "outputPath", "sourceFormat", "targetFormat",
        "backend", "vertexCount", "triangleCount", "outputSizeBytes", "error",
    }


def test_cli_universal_detect_schema(monkeypatch, capsys):
    import janeconverter.universal as universal_module

    raw = {
        "families": {"documents": {}, "data": {}, "archives": {}, "fonts": {}},
        "pandoc": {"available": True, "path": "pandoc", "version": "3.1.9"},
        "libreoffice": {"available": False, "path": "", "version": ""},
        "fonttools": {"fontTools": True, "brotli": False},
        "py7zr": True,
        "zstandard": False,
    }
    monkeypatch.setattr(universal_module, "detect_universal_capabilities", lambda: raw)
    monkeypatch.setattr(sys, "argv", ["janeconverter", "--universal-detect"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {
        "families", "pandoc", "libreoffice", "fonttools", "brotli", "py7zr", "zstandard",
    }
    assert payload["families"] == ["documents", "data", "archives", "fonts"]
    assert payload["pandoc"] == {"available": True, "path": "pandoc", "version": "3.1.9"}
    assert payload["libreoffice"] == {"available": False, "path": "", "version": ""}
    assert payload["fonttools"] is True
    assert payload["brotli"] is False
    assert payload["py7zr"] is True
    assert payload["zstandard"] is False


def test_cli_universal_convert_success_and_failure_schema(tmp_path, monkeypatch, capsys):
    import janeconverter.universal as universal_module

    source = tmp_path / "report.md"
    source.write_text("# Title\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    calls = []

    def fake_convert(source_path, target_format, output_dir=None, **_kwargs):
        calls.append((source_path, target_format, output_dir))
        return {
            "success": True,
            "family": "documents",
            "sourcePath": str(source),
            "outputPath": str(out_dir / "report.html"),
            "sourceFormat": "md",
            "targetFormat": "html",
            "backend": "builtin",
            "outputSizeBytes": 64,
        }

    monkeypatch.setattr(universal_module, "convert_universal", fake_convert)
    monkeypatch.setattr(sys, "argv", [
        "janeconverter", "--universal-convert", str(source),
        "--to", "html", "--universal-output-dir", str(out_dir),
    ])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert payload["family"] == "documents"
    assert calls == [(str(source), "html", str(out_dir))]
    assert set(payload) == {
        "success", "family", "sourcePath", "outputPath", "sourceFormat",
        "targetFormat", "backend", "outputSizeBytes",
    }

    def failing_convert(*_args, **_kwargs):
        raise ValueError("Pandoc not found")

    monkeypatch.setattr(universal_module, "convert_universal", failing_convert)
    monkeypatch.setattr(sys, "argv", [
        "janeconverter", "--universal-convert", str(source), "--to", "pdf",
    ])
    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["success"] is False
    assert failure["error"] == "Pandoc not found"
    assert set(failure) == {
        "success", "family", "sourcePath", "outputPath", "sourceFormat",
        "targetFormat", "backend", "outputSizeBytes", "error",
    }
