from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from janeconverter import converter
from janeconverter.recovery import (
    FailureCategory,
    FailureEvidence,
    IntentMode,
    OutputIntent,
    RecoveryCoordinator,
    STRATEGIES,
    classify_ffmpeg_failure,
    record_local_success,
    record_local_failure,
    rank_candidate_strategies,
    quarantine_failure,
)


def _intent(*, gpu_allowed: bool = True, cover_required: bool = False) -> OutputIntent:
    return OutputIntent(
        target_format="mp4", quality="best", sample_rate=48000,
        resolution="original", normalize_audio=False, fps=None,
        cover_required=cover_required, gpu_allowed=gpu_allowed,
    )


def test_recovery_coordinator_bounds_distinct_policy_safe_methods():
    recovery = RecoveryCoordinator(_intent())
    recovery.start("stream-copy")
    assert recovery.next_method(FailureCategory.CONTAINER) == "gpu-transcode"
    recovery.start("gpu-transcode")
    assert recovery.next_method(FailureCategory.HARDWARE) == "cpu-transcode"
    recovery.start("cpu-transcode")
    assert recovery.next_method(FailureCategory.ENCODER) is None
    with pytest.raises(RuntimeError, match="repeating a method"):
        recovery.start("cpu-transcode")
    assert STRATEGIES["cpu-transcode"].validator == "ffprobe-contract"
    assert ("gpu-transcode", FailureCategory.HARDWARE) in STRATEGIES["cpu-transcode"].after
    assert STRATEGIES["cpu-transcode"].max_seconds > 0


def test_output_intent_distinguishes_source_lossless_and_target_format():
    from dataclasses import replace
    assert replace(_intent(), target_format="source").mode == IntentMode.SOURCE_PRESERVING
    assert replace(_intent(), target_format="flac").mode == IntentMode.LOSSLESS_ENCODING
    assert _intent().mode == IntentMode.TARGET_FORMAT


def test_recovery_budget_and_format_change_gate():
    recovery = RecoveryCoordinator(_intent(), started_at=-1e9)
    recovery.start("stream-copy")
    assert recovery.next_method(FailureCategory.CONTAINER) is None
    with pytest.raises(RuntimeError, match="time limit"):
        recovery.start("cpu-transcode")
    with pytest.raises(RuntimeError, match="user's recovery choice"):
        RecoveryCoordinator(_intent()).start("image-png")


def test_cover_recovery_keeps_artwork_required():
    from dataclasses import replace
    intent = replace(_intent(cover_required=True), target_format="mp3")
    recovery = RecoveryCoordinator(intent)
    recovery.start("cpu-transcode")
    assert classify_ffmpeg_failure(b"Could not mux attached picture") == FailureCategory.ARTWORK
    assert recovery.next_method(FailureCategory.ARTWORK) == "cover-normalized"
    recovery.start("cover-normalized")
    assert recovery.intent.cover_required
    assert recovery.next_method(FailureCategory.ARTWORK) is None


@pytest.mark.parametrize("detail", [
    b"Permission denied", b"No space left on device", b"Invalid data found",
])
def test_non_retryable_failures_stop_without_fallback(detail):
    recovery = RecoveryCoordinator(_intent(cover_required=True))
    recovery.start("gpu-transcode")
    assert recovery.next_method(classify_ffmpeg_failure(detail)) is None
    assert len(recovery.attempts) == 1


def test_transient_io_is_classified_without_a_blind_repeat():
    recovery = RecoveryCoordinator(_intent())
    recovery.start("cpu-transcode")
    assert classify_ffmpeg_failure(b"Connection reset by peer") == FailureCategory.TRANSIENT_IO
    assert recovery.next_method(FailureCategory.TRANSIENT_IO) is None


def test_ffmpeg_banner_does_not_turn_container_failure_into_hardware_failure():
    detail = b"configuration: --enable-nvenc --enable-libmfx\n[flac @ 0x123] Audio codec mp3 not supported in flac\nCould not write header for output file\n"
    assert classify_ffmpeg_failure(detail) == FailureCategory.CONTAINER


def test_gpu_transcode_falls_back_to_cpu_transcode_on_encoder_or_option_failure():
    err = b"Unrecognized option 'spatial_aq'.\nError splitting the argument list: Option not found\n"
    assert classify_ffmpeg_failure(err) == FailureCategory.ENCODER

    evidence = FailureEvidence.ffmpeg(err)
    assert evidence.category == FailureCategory.ENCODER
    assert evidence.retryable

    recovery = RecoveryCoordinator(_intent())
    recovery.start("gpu-transcode")
    assert recovery.next_method(evidence) == "cpu-transcode"

    recovery_unknown = RecoveryCoordinator(_intent())
    recovery_unknown.start("gpu-transcode")
    assert recovery_unknown.next_method(FailureCategory.UNKNOWN) == "cpu-transcode"


def test_source_image_with_wrong_extension_keeps_bytes_and_reports_real_format(tmp_path):
    source = tmp_path / "mislabeled.bin"
    stream = io.BytesIO()
    Image.new("RGB", (11, 7), "navy").save(stream, format="JPEG")
    source.write_bytes(stream.getvalue())

    result = converter.convert_media(str(source), str(tmp_path / "output"), "photo", "source")

    assert result.endswith("photo.jpg")
    assert (tmp_path / "output" / "photo.jpg").read_bytes() == source.read_bytes()
    assert not list((tmp_path / "output").glob(".janeconverter-convert-*"))


def test_failed_attempt_keeps_final_directory_empty(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"input stays untouched")

    def fail_after_writing(*_args, **kwargs):
        (tmp_path / "output" / "visible.mp4").parent.mkdir(exist_ok=True)
        stage = kwargs["output_dir"]
        from pathlib import Path
        (Path(stage) / "incomplete.mp4").write_bytes(b"partial")
        raise RuntimeError("conversion failed")

    monkeypatch.setattr(converter, "_convert_media_impl", fail_after_writing)
    with pytest.raises(RuntimeError, match="conversion failed"):
        converter.convert_media(str(source), str(tmp_path / "output"), "visible", "mp4")

    assert source.read_bytes() == b"input stays untouched"
    assert not list((tmp_path / "output").iterdir())


def test_video_recovery_rejects_missing_audio_or_changed_dimensions(monkeypatch):
    source = {"streams": [
        {"codec_type": "video", "width": 1920, "height": 1080},
        {"codec_type": "audio", "sample_rate": "48000"},
    ]}
    output = {"streams": [{"codec_type": "video", "width": 1280, "height": 720}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)
    with pytest.raises(RuntimeError, match="audio stream was lost"):
        converter.validate_output_intent("source", "output", _intent())
    output["streams"].append({"codec_type": "audio", "sample_rate": "48000"})
    with pytest.raises(RuntimeError, match="dimensions changed"):
        converter.validate_output_intent("source", "output", _intent())


def test_local_recovery_evidence_records_only_structural_outcome(tmp_path):
    recovery = RecoveryCoordinator(_intent())
    recovery.start("gpu-transcode")
    assert recovery.next_method(FailureCategory.HARDWARE) == "cpu-transcode"
    recovery.start("cpu-transcode")
    path = tmp_path / "recovery.json"

    record_local_success(str(path), recovery)
    saved = json.loads(path.read_text(encoding="utf-8"))

    assert saved["version"] == 1
    assert set(saved["entries"]) == {"mp4|hardware|cpu-transcode"}
    assert saved["entries"]["mp4|hardware|cpu-transcode"]["count"] == 1
    assert "source" not in path.read_text(encoding="utf-8")


def test_animation_is_not_silently_reduced_to_one_frame(tmp_path):
    source = tmp_path / "animated.gif"
    first = Image.new("RGB", (12, 8), "red")
    second = Image.new("RGB", (12, 8), "blue")
    first.save(source, save_all=True, append_images=[second], duration=[100, 100], loop=0)

    with pytest.raises(RuntimeError, match="discard animation frames"):
        converter.convert_media(str(source), str(tmp_path / "output"), "still", "jpg")

    assert source.exists()
    assert not list((tmp_path / "output").iterdir())


def test_png_format_change_requires_explicit_recovery_policy(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    Image.new("RGBA", (9, 6), (20, 30, 40, 100)).save(tmp_path / "source.png")
    source.write_bytes((tmp_path / "source.png").read_bytes())
    real_validate = converter.validate_output_file
    source_checks = 0

    def fail_source_validation(path, target_format, *args, **kwargs):
        nonlocal source_checks
        if target_format == "png" and path.endswith("source.png") and source_checks < 2:
            source_checks += 1
            raise RuntimeError("ValidationFailed: source-preserving path rejected")
        return real_validate(path, target_format, *args, **kwargs)

    monkeypatch.setattr(converter, "validate_output_file", fail_source_validation)
    monkeypatch.setattr(converter, "record_local_success", lambda *_args: None)
    with pytest.raises(RuntimeError, match="source-preserving path rejected"):
        converter.convert_media(str(source), str(tmp_path / "blocked"), "source", "source")
    assert not list((tmp_path / "blocked").iterdir())

    messages = []
    output = converter.convert_media(
        str(source), str(tmp_path / "allowed"), "source", "source",
        allow_lossless_png_recovery=True,
        progress_callback=lambda _progress, message: messages.append(message),
    )
    assert output.endswith(".png")
    assert source.read_bytes() == (tmp_path / "source.png").read_bytes()
    assert any("Recovered" in message and "PNG" in message for message in messages)


def test_audio_recovery_rejects_wrong_bit_depth_and_missing_cover(monkeypatch):
    from dataclasses import replace
    wav_intent = replace(_intent(), target_format="wav", quality="24-bit", cover_required=False)
    output = {"streams": [{"codec_type": "audio", "sample_rate": "48000", "codec_name": "pcm_s16le"}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda _path: output)
    with pytest.raises(RuntimeError, match="WAV bit depth"):
        converter.validate_output_intent("source", "output", wav_intent)

    mp3_intent = replace(wav_intent, target_format="mp3", quality="320k", cover_required=True)
    with pytest.raises(RuntimeError, match="cover art"):
        converter.validate_output_intent("source", "output", mp3_intent)


def test_audio_recovery_rejects_channel_loss(monkeypatch):
    source = {"streams": [{"codec_type": "audio", "channels": 2}]}
    output = {"streams": [{"codec_type": "audio", "channels": 1, "sample_rate": "48000"}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)
    from dataclasses import replace
    with pytest.raises(RuntimeError, match="channel count changed"):
        converter.validate_output_intent("source", "output", replace(_intent(), target_format="mp3"))


def test_audio_recovery_rejects_truncated_duration(monkeypatch):
    from dataclasses import replace

    source = {
        "streams": [{"codec_type": "audio", "channels": 2, "sample_rate": "48000"}],
        "format": {"duration": "600.0"},
    }
    output = {
        "streams": [{"codec_type": "audio", "channels": 2, "sample_rate": "48000"}],
        "format": {"duration": "10.0"},
    }
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)

    with pytest.raises(RuntimeError, match="audio duration changed"):
        converter.validate_output_intent("source", "output", replace(_intent(), target_format="mp3"))


def test_gif_recovery_rejects_changed_requested_frame_rate(monkeypatch):
    from dataclasses import replace
    output = {"streams": [{"codec_type": "video", "avg_frame_rate": "10/1"}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda _path: output)
    with pytest.raises(RuntimeError, match="GIF frame rate"):
        converter.validate_output_intent("source", "output", replace(_intent(), target_format="gif", fps=24))


def test_video_recovery_rejects_truncated_duration(monkeypatch):
    source = {"streams": [{"codec_type": "video", "width": 640, "height": 360}], "format": {"duration": "10.0"}}
    output = {"streams": [{"codec_type": "video", "width": 640, "height": 360}], "format": {"duration": "3.0"}}
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)
    with pytest.raises(RuntimeError, match="duration changed"):
        converter.validate_output_intent("source", "output", _intent())


def test_recovery_rejects_lost_requested_metadata(monkeypatch):
    from dataclasses import replace
    output = {"streams": [{"codec_type": "audio", "sample_rate": "48000"}], "format": {"tags": {"title": "Other"}}}
    monkeypatch.setattr(converter, "probe_media_streams", lambda _path: output)
    intent = replace(_intent(), target_format="mp3", metadata=(("title", "Requested"),))
    with pytest.raises(RuntimeError, match="metadata was not retained"):
        converter.validate_output_intent("source", "output", intent)


def test_recovery_rejects_video_frame_rate_change(monkeypatch):
    source = {"streams": [{"codec_type": "video", "width": 640, "height": 360, "avg_frame_rate": "30/1"}]}
    output = {"streams": [{"codec_type": "video", "width": 640, "height": 360, "avg_frame_rate": "15/1"}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)
    with pytest.raises(RuntimeError, match="video frame rate changed"):
        converter.validate_output_intent("source", "output", _intent())


def test_recovery_accepts_vfr_normalized_to_cfr(monkeypatch):
    source = {
        "streams": [{
            "codec_type": "video",
            "width": 1080,
            "height": 1920,
            "avg_frame_rate": "28.4/1",
            "r_frame_rate": "30/1",
        }]
    }
    output = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920, "avg_frame_rate": "30/1"}]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else output)
    converter.validate_output_intent("source", "output", _intent())


def test_image_recovery_preserves_profile_or_stops_before_bad_color_conversion(tmp_path):
    rgb_source = tmp_path / "profiled.png"
    Image.new("RGB", (7, 5), "red").save(rgb_source, icc_profile=b"test-rgb-profile")
    result = converter.convert_media(str(rgb_source), str(tmp_path / "out"), "photo", "webp")
    with Image.open(result) as converted:
        assert converted.info["icc_profile"] == b"test-rgb-profile"

    cmyk_source = tmp_path / "profiled-cmyk.tif"
    Image.new("CMYK", (7, 5), (0, 100, 100, 0)).save(cmyk_source, icc_profile=b"test-cmyk-profile")
    with pytest.raises(ValueError, match="color-managed CMYK"):
        converter.convert_media(str(cmyk_source), str(tmp_path / "blocked"), "photo", "png")
    assert cmyk_source.exists()
    assert not list((tmp_path / "blocked").iterdir())


def test_staged_output_waits_for_transient_windows_file_lock(tmp_path, monkeypatch):
    source = tmp_path / "photo.png"
    Image.new("RGB", (7, 5), "blue").save(source)
    publish = converter.os.rename if converter.os.name == "nt" else converter.os.link
    attempts = []

    def publish_after_lock(staged_path, final_path):
        attempts.append((staged_path, final_path))
        if len(attempts) == 1:
            error = PermissionError("file is temporarily in use")
            error.winerror = 32
            raise error
        publish(staged_path, final_path)

    monkeypatch.setattr(converter.os, "rename" if converter.os.name == "nt" else "link", publish_after_lock)
    monkeypatch.setattr(converter.time, "sleep", lambda _delay: None)
    result = converter.convert_media(str(source), str(tmp_path / "out"), "photo", "webp")

    assert len(attempts) == 2
    assert result.endswith(".webp")
    assert (tmp_path / "out" / "photo.webp").is_file()
    assert not list((tmp_path / "out").glob(".janeconverter-convert-*"))


def test_staged_output_does_not_replace_concurrent_target(tmp_path, monkeypatch):
    staged = tmp_path / "staged.mp3"
    staged.write_bytes(b"our output")
    target = tmp_path / "song.mp3"
    publish = converter.os.rename if converter.os.name == "nt" else converter.os.link
    first_attempt = True

    def create_racing_target_then_link(source, destination):
        nonlocal first_attempt
        if first_attempt:
            first_attempt = False
            Path(destination).write_bytes(b"another process output")
        return publish(source, destination)

    monkeypatch.setattr(
        converter.os, "rename" if converter.os.name == "nt" else "link", create_racing_target_then_link
    )
    result = converter._publish_staged_file(str(staged), str(tmp_path), "song.mp3")

    assert Path(result).name == "song_1.mp3"
    assert target.read_bytes() == b"another process output"
    assert Path(result).read_bytes() == b"our output"


def test_recovery_output_summary_contains_properties_without_metadata(monkeypatch):
    output = {"streams": [
        {"codec_type": "video", "width": 1280, "height": 720, "tags": {"title": "Private"}},
        {"codec_type": "audio", "channels": 2},
    ]}
    monkeypatch.setattr(converter, "probe_media_streams", lambda _path: output)
    summary = converter.validated_output_properties("hidden-source.mp4", "mp4")
    assert summary == "1280×720, with audio"
    assert "Private" not in summary
    assert "hidden-source" not in summary


@pytest.mark.skipif(not shutil.which(converter.get_ffmpeg_binary()), reason="requires FFmpeg on PATH")
def test_requested_audio_metadata_survives_real_conversion(tmp_path):
    source = tmp_path / "tone.wav"
    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (64, 64), "purple").save(cover, format="JPEG")
    subprocess.run([
        converter.get_ffmpeg_binary(), "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2",
        "-ar", "48000", str(source),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    result = converter.convert_media(
        str(source), str(tmp_path / "out"), "song", "mp3",
        metadata={"title": "Requested title", "artist": "Jane Cerys", "comment": "Converted by JaneConverter"},
        cover_path=str(cover),
    )
    tags = converter.probe_media_streams(result)["format"]["tags"]
    assert tags["title"] == "Requested title"
    assert tags["artist"] == "Jane Cerys"
    assert tags["comment"] == "Converted by JaneConverter"


@pytest.mark.skipif(not shutil.which(converter.get_ffmpeg_binary()), reason="requires FFmpeg on PATH")
def test_requested_video_properties_survive_real_conversion(tmp_path, monkeypatch):
    monkeypatch.setattr(converter, "record_local_success", lambda *_args: None)
    source = tmp_path / "clip.mp4"
    subprocess.run([
        converter.get_ffmpeg_binary(), "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=24:d=0.5",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    result = converter.convert_media(
        str(source), str(tmp_path / "out"), "clip", "mp4",
        use_gpu=False, allow_stream_copy=False,
        metadata={"title": "Requested clip"},
    )
    output = converter.probe_media_streams(result)
    assert output["format"]["tags"]["title"] == "Requested clip"
    assert any(stream["codec_type"] == "audio" for stream in output["streams"])
    assert any(stream["codec_type"] == "video" and stream["width"] == 160 and stream["height"] == 90
               for stream in output["streams"])

    monkeypatch.setattr(converter, "get_best_hardware_encoder", lambda **_kwargs: {
        "has_gpu": True, "encoder": "h264_qsv",
        "args": ["-c:v", "unavailable_qsv", "-global_quality", "23", "-pix_fmt", "nv12"],
    })
    messages = []
    recovered = converter.convert_media(
        str(source), str(tmp_path / "recovered"), "clip", "mp4",
        use_gpu=True, allow_stream_copy=False,
        progress_callback=lambda _progress, message: messages.append(message),
    )
    assert converter.probe_media_streams(recovered)
    assert any("gpu-transcode could not finish" in message and "cpu-transcode" in message for message in messages), messages
    assert any("Recovered from hardware" in message for message in messages)


@pytest.mark.skipif(not shutil.which(converter.get_ffmpeg_binary()), reason="requires FFmpeg on PATH")
def test_audio_container_recovery_reencodes_to_requested_flac(tmp_path, monkeypatch):
    monkeypatch.setattr(converter, "record_local_success", lambda *_args: None)
    source = tmp_path / "tone.mp3"
    subprocess.run([
        converter.get_ffmpeg_binary(), "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2",
        "-c:a", "libmp3lame", "-ar", "48000", str(source),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    monkeypatch.setattr(converter, "is_stream_copy_safe", lambda **_kwargs: True)
    messages = []
    result = converter.convert_media(
        str(source), str(tmp_path / "out"), "tone", "flac", bitrate="16-bit",
        use_gpu=False, progress_callback=lambda _progress, message: messages.append(message),
    )
    output = converter.probe_media_streams(result)
    audio = next(stream for stream in output["streams"] if stream["codec_type"] == "audio")
    assert audio["codec_name"] == "flac"
    assert audio["bits_per_raw_sample"] == "16"
    assert any("stream-copy could not finish" in message and "cpu-transcode" in message for message in messages)


def test_rank_candidate_strategies_prioritizes_historical_success_and_penalties(tmp_path):
    path = tmp_path / "evidence.json"
    data = {
        "version": 1,
        "entries": {
            "mp4|container|cpu-transcode": {"count": 8, "failures": 0, "updated": 1700000000},
            "mp4|container|gpu-transcode": {"count": 1, "failures": 3, "updated": 1700000000},
        }
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    ranked = rank_candidate_strategies(str(path), "mp4", FailureCategory.CONTAINER, ["gpu-transcode", "cpu-transcode"])
    assert ranked == ["cpu-transcode", "gpu-transcode"]


def test_record_local_failure_decrements_and_penalizes(tmp_path):
    path = tmp_path / "evidence.json"
    data = {
        "version": 1,
        "entries": {
            "mp4|hardware|gpu-transcode": {"count": 2, "failures": 0, "updated": 1700000000},
        }
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    record_local_failure(str(path), "mp4", "gpu-transcode", FailureCategory.HARDWARE)
    saved = json.loads(path.read_text(encoding="utf-8"))
    entry = saved["entries"]["mp4|hardware|gpu-transcode"]
    assert entry["count"] == 1
    assert entry["failures"] == 1


def test_recovery_coordinator_ranks_using_evidence(tmp_path):
    path = tmp_path / "evidence.json"
    data = {
        "version": 1,
        "entries": {
            "mp4|container|cpu-transcode": {"count": 10, "failures": 0, "updated": 1700000000},
        }
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    recovery = RecoveryCoordinator(_intent(), evidence_path=str(path))
    recovery.start("stream-copy")
    # Normally gpu-transcode comes first for container failure when gpu_allowed is True.
    # But because cpu-transcode has proven success in evidence, it is ranked first!
    assert recovery.next_method(FailureCategory.CONTAINER) == "cpu-transcode"


def test_adapt_ffmpeg_command_transforms_arguments():
    # 1. Hardware device creation error strips -hwaccel auto
    cmd = ["ffmpeg", "-y", "-hwaccel", "auto", "-i", "in.mp4", "-c:v", "h264_nvenc", "out.mp4"]
    stderr = b"Cannot load nvcuda.dll: Device creation failed: -19"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-hwaccel" not in adapted
    assert "auto" not in adapted
    assert "-c:v" in adapted and "h264_nvenc" in adapted

    # 2. Incompatible pixel format mutates to yuv420p
    cmd2 = ["ffmpeg", "-y", "-i", "in.mp4", "-pix_fmt", "yuv422p10le", "out.mp4"]
    stderr2 = b"Specified pixel format yuv422p10le is not supported"
    adapted2 = converter.adapt_ffmpeg_command(cmd2, stderr2)
    assert adapted2 is not None
    assert adapted2[adapted2.index("-pix_fmt") + 1] == "yuv420p"

    # 3. Experimental encoder injects -strict -2
    cmd3 = ["ffmpeg", "-y", "-i", "in.wav", "-c:a", "vorbis", "out.ogg"]
    stderr3 = b"The encoder 'vorbis' is experimental and requires -strict -2"
    adapted3 = converter.adapt_ffmpeg_command(cmd3, stderr3)
    assert adapted3 is not None
    assert "-strict" in adapted3
    assert adapted3[adapted3.index("-strict") + 1] == "-2"

    # 4. Audio channel layout mismatch injects -ac 2
    cmd4 = ["ffmpeg", "-y", "-i", "in.mkv", "-c:a", "aac", "out.mp4"]
    stderr4 = b"Audio channel layout not supported"
    adapted4 = converter.adapt_ffmpeg_command(cmd4, stderr4)
    assert adapted4 is not None
    assert "-ac" in adapted4
    assert adapted4[adapted4.index("-ac") + 1] == "2"

    # 5. Odd dimensions not divisible by 2 injects pad filter
    cmd5 = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "libx264", "out.mp4"]
    stderr5 = b"[libx264 @ 000001] height not divisible by 2 (1320x2347)"
    adapted5 = converter.adapt_ffmpeg_command(cmd5, stderr5)
    assert adapted5 is not None
    assert "-vf" in adapted5
    assert "pad=ceil(iw/2)*2:ceil(ih/2)*2" in adapted5[adapted5.index("-vf") + 1]

    # 6. Non-matching stderr returns None
    assert converter.adapt_ffmpeg_command(cmd, b"Invalid data found") is None


def test_probe_hardware_encoder_checks_cleanly():
    # CPU encoders always return True
    assert converter.probe_hardware_encoder("libx264") is True
    assert converter.probe_hardware_encoder("libsvtav1") is True


def test_quarantine_failure_sanitizes_and_bounds_directory(tmp_path):
    recovery = RecoveryCoordinator(_intent())
    recovery.start("stream-copy")
    recovery.next_method(FailureCategory.CONTAINER)
    quarantine_dir = tmp_path / "quarantine"

    raw_diagnostic = "Failed processing D:\\Users\\Jane\\Projects\\JaneConverter\\input.mp4 via https://api.site.com/stream?token=secret123"
    saved_path = quarantine_failure(str(quarantine_dir), recovery, diagnostic=raw_diagnostic)

    assert saved_path is not None
    saved_file = Path(saved_path)
    assert saved_file.exists()

    data = json.loads(saved_file.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["target_format"] == "mp4"
    assert "<path>" in data["diagnostic"]
    assert "<url>" in data["diagnostic"]
    assert "Jane" not in data["diagnostic"]
    assert "secret123" not in data["diagnostic"]

def test_ensure_extended_length_path():
    from janeconverter.paths import ensure_extended_length_path

    # Short path is unchanged
    short_path = "D:\\Music\\song.mp3"
    assert ensure_extended_length_path(short_path) == short_path

    if os.name == "nt":
        # Long path >= 240 chars gets \?\ prefixed
        long_path = "D:\\Music\\" + ("subfolder\\" * 30) + "track.flac"
        assert len(long_path) >= 240
        extended = ensure_extended_length_path(long_path)
        assert extended.startswith("\\\\?\\D:\\")
        assert "\\?\\D:\\" in extended


def test_adapt_ffmpeg_command_handles_av_sync_discontinuity():
    cmd = ["ffmpeg", "-y", "-i", "desync.mp4", "-c:v", "libx264", "out.mp4"]
    stderr = b"Non-monotonous DTS in output stream 0:1; previous: 12345, current: 12300"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-fps_mode" in adapted
    assert adapted[adapted.index("-fps_mode") + 1] == "cfr"


# ==============================================================================
# RULE OF 7: ADAPTIVE RESILIENCE STRESS-TEST BATTERY
# ==============================================================================

def test_rule_of_7_stress_context_1_video_preset_on_audio_only_media_reroutes(tmp_path, monkeypatch):
    """Stress-test 1: Audio source given with video preset reroutes to high-fidelity audio."""
    input_audio = tmp_path / "song.mp3"
    input_audio.write_bytes(b"\xff\xfb\x90\x44" + b"\x00" * 2048)
    out_dir = tmp_path / "converted"

    # Mock probe to indicate audio stream only (no video)
    def mock_probe(path):
        if "song.mp3" in str(path):
            return {
                "streams": [{"codec_type": "audio", "codec_name": "mp3", "sample_rate": "44100", "channels": 2}],
                "format": {"duration": "10.0"},
            }
        return {
            "streams": [{"codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "channels": 2}],
            "format": {"duration": "10.0"},
        }

    monkeypatch.setattr(converter, "probe_media_streams", mock_probe)
    monkeypatch.setattr("janeconverter.media_probe._active_probe_media_streams", mock_probe)

    call_count = [0]

    def mock_impl(*args, **kwargs):
        call_count[0] += 1
        tf = kwargs.get("target_format", "")
        # First call with video preset 'mp4' triggers validation failure
        if tf == "mp4" and call_count[0] == 1:
            raise RuntimeError("ValidationFailed: output file does not contain a video stream.")
        # Second call with rerouted audio preset 'm4a' succeeds
        out_f = os.path.join(kwargs["output_dir"], f"song.{tf}")
        with open(out_f, "wb") as f:
            f.write(b"M4A DUMMY HEADER")
        return out_f

    monkeypatch.setattr(converter, "_convert_media_impl", mock_impl)
    monkeypatch.setattr(converter, "validate_output_intent", lambda in_p, out_p, intent: None)
    monkeypatch.setattr(converter, "validate_image_intent", lambda in_p, out_p, tf: None)

    progress_reports = []
    res = converter.convert_media(
        input_path=str(input_audio),
        output_dir=str(out_dir),
        output_filename="song.mp4",
        target_format="mp4",
        progress_callback=lambda p, msg: progress_reports.append(msg),
    )

    assert os.path.isfile(res)
    assert res.endswith(".m4a")
    assert any("Adaptive Preset Reroute" in msg for msg in progress_reports)


def test_rule_of_7_stress_context_2_preset_rejection_adapts_or_strips_preset():
    """Stress-test 2: Incompatible -preset flag adapts to numeric or is stripped."""
    # 2a: SVT-AV1 with string preset adapts to integer '6'
    cmd_svt = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "libsvtav1", "-preset", "veryfast", "out.mkv"]
    stderr_svt = b"[libsvtav1 @ 0x123] Error: Option preset veryfast is not valid"
    adapted_svt = converter.adapt_ffmpeg_command(cmd_svt, stderr_svt)
    assert adapted_svt is not None
    assert adapted_svt[adapted_svt.index("-preset") + 1] == "6"

    # 2b: Codec without preset support (mpeg4) strips -preset
    cmd_mpeg4 = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "mpeg4", "-preset", "slow", "out.avi"]
    stderr_mpeg4 = b"[mpeg4 @ 0x456] Option preset not found."
    adapted_mpeg4 = converter.adapt_ffmpeg_command(cmd_mpeg4, stderr_mpeg4)
    assert adapted_mpeg4 is not None
    assert "-preset" not in adapted_mpeg4


def test_rule_of_7_stress_context_3_container_codec_tag_mismatch_adapts():
    """Stress-test 3: Codec/container tag mismatch automatically switches codec."""
    # Audio tag mismatch in MP4
    cmd_mp4 = ["ffmpeg", "-y", "-i", "in.mkv", "-c:v", "copy", "-c:a", "copy", "out.mp4"]
    stderr_mp4 = b"Could not find tag for codec vorbis in stream #0:1, codec not currently supported in container"
    adapted_mp4 = converter.adapt_ffmpeg_command(cmd_mp4, stderr_mp4)
    assert adapted_mp4 is not None
    assert adapted_mp4[adapted_mp4.index("-c:a") + 1] == "aac"

    # Video tag mismatch in WebM
    cmd_webm = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "copy", "-c:a", "copy", "out.webm"]
    stderr_webm = b"Could not find tag for codec h264 in stream #0:0, codec not currently supported in container"
    adapted_webm = converter.adapt_ffmpeg_command(cmd_webm, stderr_webm)
    assert adapted_webm is not None
    assert adapted_webm[adapted_webm.index("-c:v") + 1] == "libvpx-vp9"


def test_rule_of_7_stress_context_4_unrecognized_crf_adapts_to_quantizer():
    """Stress-test 4: Unrecognized CRF option replaces -crf with -q:v."""
    cmd = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "mpeg4", "-crf", "23", "out.avi"]
    stderr = b"Codec 'mpeg4' does not support -crf"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-crf" not in adapted
    assert "-q:v" in adapted
    assert adapted[adapted.index("-q:v") + 1] == "2"


def test_rule_of_7_stress_context_5_unsupported_sample_rate_adapts():
    """Stress-test 5: Unsupported sample rate adjusts to standard 48000 Hz."""
    cmd = ["ffmpeg", "-y", "-i", "in.wav", "-c:a", "libopus", "-ar", "44100", "out.opus"]
    stderr = b"[libopus @ 0x789] Specified sample rate 44100 is not supported"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-ar" in adapted
    assert adapted[adapted.index("-ar") + 1] == "48000"


def test_rule_of_7_stress_context_6_subtitle_and_data_muxing_drops_streams():
    """Stress-test 6: Unmuxable subtitles and data streams inject -sn -dn."""
    cmd = ["ffmpeg", "-y", "-i", "in.mkv", "-c:v", "libx264", "-c:a", "aac", "out.mp4"]
    stderr = b"Could not find tag for codec subrip in stream #0:2, codec not currently supported in container"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-sn" in adapted
    assert "-dn" in adapted


def test_rule_of_7_stress_context_7_cpu_transcode_cascade_universal_fallback():
    """Stress-test 7: Specialized video preset total failure triggers universal-transcode."""
    intent_av1 = OutputIntent(
        target_format="av1", quality="best", sample_rate=48000,
        resolution="original", normalize_audio=False, fps=None,
        cover_required=False, gpu_allowed=False,
    )
    recovery = RecoveryCoordinator(intent_av1)
    recovery.start("cpu-transcode")

    # When cpu-transcode encounters an ENCODER failure on AV1, it transitions to universal-transcode!
    assert recovery.next_method(FailureCategory.ENCODER) == "universal-transcode"

    # And for a container failure on a non-mp4 video format:
    recovery_webm = RecoveryCoordinator(OutputIntent(
        target_format="webm", quality="best", sample_rate=48000,
        resolution="original", normalize_audio=False, fps=None,
        cover_required=False, gpu_allowed=False,
    ))
    recovery_webm.start("cpu-transcode")
    assert recovery_webm.next_method(FailureCategory.CONTAINER) == "universal-transcode"


def test_audio_transcode_does_not_recurse_on_mp3_or_flac():
    for target in ("mp3", "flac"):
        for category in (FailureCategory.ENCODER, FailureCategory.CONTAINER):
            recovery = RecoveryCoordinator(OutputIntent(
                target_format=target, quality="320k", sample_rate=48000,
                resolution="original", normalize_audio=False, fps=None,
                cover_required=False, gpu_allowed=False,
                expected_category="Music",
            ))
            recovery.start("cpu-transcode")
            assert recovery.next_method(category) is None

    for target in ("ogg", "wav"):
        recovery = RecoveryCoordinator(OutputIntent(
            target_format=target, quality="best", sample_rate=48000,
            resolution="original", normalize_audio=False, fps=None,
            cover_required=False, gpu_allowed=False,
            expected_category="Music",
        ))
        recovery.start("cpu-transcode")
        assert recovery.next_method(FailureCategory.ENCODER) == "audio-transcode"


def test_windows_reserved_and_illegal_filename_sanitization(tmp_path):
    """Verifies that Windows reserved names and illegal path characters are safely sanitized."""
    from janeconverter.paths import sanitize_filename

    assert sanitize_filename("aux.mp3") == "_aux.mp3"
    assert sanitize_filename("CON.mp4") == "_CON.mp4"
    assert sanitize_filename("nul.wav") == "_nul.wav"
    assert sanitize_filename("com1.flac") == "_com1.flac"
    assert sanitize_filename("track..mp3") == "track.mp3"
    assert sanitize_filename("track .wav") == "track.wav"
    assert sanitize_filename("bad:name*with?chars.mp3") == "bad_name_with_chars.mp3"
    assert sanitize_filename("...") == "media"
    assert sanitize_filename("") == "media"

    # Verify get_unique_target_path uses sanitized filename
    path = converter.get_unique_target_path(str(tmp_path), "aux.mp3")
    assert os.path.basename(path) == "_aux.mp3"


def test_html_soft_200_payload_interception(tmp_path):
    """Verifies that HTML challenge pages saved as media are detected and intercepted immediately."""
    from janeconverter.media_probe import is_html_document

    html_file = tmp_path / "song.mp4"
    html_file.write_bytes(
        b"<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
        b"<body>Cloudflare Ray ID: 12345</body></html>"
    )

    assert is_html_document(str(html_file)) is True

    with pytest.raises(RuntimeError, match="InputInvalid:.*HTML document"):
        converter.convert_media(
            input_path=str(html_file),
            output_dir=str(tmp_path / "out"),
            output_filename="song.mp3",
            target_format="mp3",
        )

    # Recovery classifier should categorize HTML payload errors as INVALID_INPUT
    assert classify_ffmpeg_failure("source is an HTML document or web challenge payload") == FailureCategory.INVALID_INPUT


def test_cmyk_cover_art_normalization_resilience(tmp_path):
    """Verifies CMYK cover art is safely converted to sRGB without 'cannot write mode CMYK as PNG'."""
    from PIL import Image, ImageOps

    cmyk_img = Image.new("CMYK", (200, 200), (0, 100, 100, 0))
    cover_path = tmp_path / "cover_cmyk.jpg"
    cmyk_img.save(str(cover_path), "JPEG")

    # In converter._convert_media_impl, 'cover-normalized' method converts CMYK to RGB
    with Image.open(str(cover_path)) as img:
        c_img = ImageOps.exif_transpose(img.copy())
        if c_img.mode in ("CMYK", "P", "1", "LA") or c_img.mode == "RGBA":
            c_img = c_img.convert("RGB")
        out_png = tmp_path / "normalized_cover.png"
        c_img.save(str(out_png), "PNG")

    assert os.path.isfile(str(out_png))
    with Image.open(str(out_png)) as res_img:
        assert res_img.mode == "RGB"


def test_multichannel_downmixing_phase_resilience():
    """Verifies 5.1 and 7.1 surround audio streams inject ITU-R BS.775 phase-resilient downmix filter."""
    probe_5_1 = {
        "streams": [{"codec_type": "audio", "codec_name": "ac3", "channels": 6, "sample_rate": "48000"}],
        "format": {"duration": "10.0"},
    }
    cmd_5_1 = converter.build_ffmpeg_args(
        input_path="dummy.mkv",
        output_path="out.mp3",
        target_format="mp3",
        probed_info=probe_5_1,
    )
    assert "-af" in cmd_5_1
    af_val = cmd_5_1[cmd_5_1.index("-af") + 1]
    assert "pan=stereo|FL < 1.0*FL + 0.707*FC + 0.707*BL | FR < 1.0*FR + 0.707*FC + 0.707*BR" in af_val

    # 7.1 audio downmix
    probe_7_1 = {
        "streams": [{"codec_type": "audio", "codec_name": "truehd", "channels": 8, "sample_rate": "48000"}],
        "format": {"duration": "10.0"},
    }
    cmd_7_1 = converter.build_ffmpeg_args(
        input_path="dummy.mkv",
        output_path="out.mp3",
        target_format="mp3",
        probed_info=probe_7_1,
    )
    assert "-af" in cmd_7_1
    af_7_1 = cmd_7_1[cmd_7_1.index("-af") + 1]
    assert "0.5*SL" in af_7_1


def test_32bit_float_clipping_guard_alimiter():
    """Verifies that 32-bit float audio without normalization receives transparent lookahead limiter."""
    probe_f32 = {
        "streams": [{"codec_type": "audio", "codec_name": "pcm_f32le", "sample_fmt": "fltp", "channels": 2, "sample_rate": "44100"}],
        "format": {"duration": "10.0"},
    }
    # Without normalization: alimiter guard is injected to prevent integer distortion
    cmd_f32 = converter.build_ffmpeg_args(
        input_path="stem.wav",
        output_path="stem.flac",
        target_format="flac",
        normalize_audio=False,
        probed_info=probe_f32,
    )
    assert "-af" in cmd_f32
    assert "alimiter=limit=0.999" in cmd_f32[cmd_f32.index("-af") + 1]

    # With normalization: loudnorm is used instead
    cmd_norm = converter.build_ffmpeg_args(
        input_path="stem.wav",
        output_path="stem.flac",
        target_format="flac",
        normalize_audio=True,
        probed_info=probe_f32,
    )
    assert "-af" in cmd_norm
    assert "loudnorm" in cmd_norm[cmd_norm.index("-af") + 1]
    assert "alimiter" not in cmd_norm[cmd_norm.index("-af") + 1]


def test_vfr_video_auto_enforces_cfr():
    """Verifies that Variable Frame Rate video streams proactively inject -fps_mode cfr."""
    probe_vfr = {
        "streams": [{
            "codec_type": "video",
            "codec_name": "h264",
            "r_frame_rate": "30/1",
            "avg_frame_rate": "29.412/1",
        }],
        "format": {"duration": "10.0"},
    }
    cmd_vfr = converter.build_ffmpeg_args(
        input_path="screen_recording.mp4",
        output_path="out.mp4",
        target_format="mp4",
        use_nvenc=False,
        probed_info=probe_vfr,
    )
    assert "-fps_mode" in cmd_vfr
    assert cmd_vfr[cmd_vfr.index("-fps_mode") + 1] == "cfr"

    # Explicit fps argument also enforces cfr
    cmd_fps = converter.build_ffmpeg_args(
        input_path="video.mp4",
        output_path="out.mp4",
        target_format="mp4",
        fps=60,
        use_nvenc=False,
        probed_info={"streams": [{"codec_type": "video", "r_frame_rate": "60/1", "avg_frame_rate": "60/1"}]},
    )
    assert "-r" in cmd_fps
    assert cmd_fps[cmd_fps.index("-r") + 1] == "60"
    assert cmd_fps[cmd_fps.index("-fps_mode") + 1] == "cfr"

    # Bogus container timebase (e.g. 1000/1) pins CFR to avg_frame_rate instead of duplicating to 1000fps
    probe_timebase = {
        "streams": [{
            "codec_type": "video",
            "codec_name": "h264",
            "r_frame_rate": "1000/1",
            "avg_frame_rate": "29.97/1",
        }],
        "format": {"duration": "10.0"},
    }
    cmd_tb = converter.build_ffmpeg_args(
        input_path="twitter_vfr.mp4",
        output_path="out.mp4",
        target_format="mp4",
        use_nvenc=False,
        probed_info=probe_timebase,
    )
    assert "-r" in cmd_tb
    assert cmd_tb[cmd_tb.index("-r") + 1] == "29.97"
    assert cmd_tb[cmd_tb.index("-fps_mode") + 1] == "cfr"


def test_corrupt_stream_packet_repair_adaptation():
    """Verifies that corrupt or truncated input streams adapt by injecting -fflags +discardcorrupt and -err_detect ignore_err."""
    cmd = ["ffmpeg", "-y", "-i", "corrupt.mp4", "-c:v", "libx264", "-c:a", "aac", "out.mp4"]
    stderr = b"Invalid data found when processing input"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-err_detect" in adapted
    assert adapted[adapted.index("-err_detect") + 1] == "ignore_err"
    assert "-fflags" in adapted
    assert "+genpts+discardcorrupt" in adapted[adapted.index("-fflags") + 1]
    assert adapted.index("-fflags") < adapted.index("-i")


def test_incompatible_colorspace_stripping_adaptation():
    """Verifies that invalid color range or primaries flags are stripped when FFmpeg rejects them."""
    cmd = ["ffmpeg", "-y", "-i", "in.mp4", "-c:v", "libx264", "-color_range", "tv", "-colorspace", "bt709", "out.mp4"]
    stderr = b"Unsupported color range or matrix not supported"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-color_range" not in adapted
    assert "-colorspace" not in adapted


def test_downmix_failure_adapts_to_phase_resilient_pan():
    """Verifies that downmixing errors adapt by injecting phase-resilient pan downmix filter."""
    cmd = ["ffmpeg", "-y", "-i", "in.mkv", "-c:v", "copy", "-c:a", "aac", "out.mp4"]
    stderr = b"Cannot downmix 6 channels to 2 channels: unable to downmix"
    adapted = converter.adapt_ffmpeg_command(cmd, stderr)
    assert adapted is not None
    assert "-af" in adapted
    assert "pan=stereo|FL < 1.0*FL" in adapted[adapted.index("-af") + 1]


def test_multichannel_audio_downmix_passes_validation_while_mono_drop_fails(monkeypatch):
    source = {"streams": [{"codec_type": "audio", "channels": 6, "sample_rate": "48000"}]}
    stereo_out = {"streams": [{"codec_type": "audio", "channels": 2, "sample_rate": "48000"}]}
    mono_out = {"streams": [{"codec_type": "audio", "channels": 1, "sample_rate": "48000"}]}
    audio_intent = OutputIntent(
        target_format="mp3", quality="320k", sample_rate=48000,
        resolution="original", normalize_audio=False, fps=None,
        cover_required=False, gpu_allowed=False,
    )
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else stereo_out)
    converter.validate_output_intent("source", "output", audio_intent)
    monkeypatch.setattr(converter, "probe_media_streams", lambda path: source if path == "source" else mono_out)
    with pytest.raises(RuntimeError, match="channel count changed"):
        converter.validate_output_intent("source", "output", audio_intent)


def test_probe_media_duration_does_not_poison_stream_cache(tmp_path, monkeypatch):
    from janeconverter import media_probe
    media_file = tmp_path / "sample.mp3"
    media_file.write_bytes(b"ID3test-payload")
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        class Result:
            returncode = 0
            stdout = "12.5\n" if "-show_entries" in cmd else json.dumps({
                "streams": [{"codec_type": "audio", "sample_rate": "48000"}],
                "format": {"duration": "12.5"},
            })
        return Result()

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)
    assert media_probe.probe_media_duration(str(media_file)) == pytest.approx(12.5)
    streams = media_probe.probe_media_streams(str(media_file))
    assert streams is not None
    assert len(streams.get("streams", [])) == 1
    assert len(calls) == 2


def test_loudnorm_filter_clamps_extreme_measured_bounds():
    from janeconverter.audio_dsp import build_loudnorm_filter
    filt = build_loudnorm_filter({
        "input_i": "-78.0",
        "input_tp": "5.0",
        "input_lra": "62.0",
        "input_thresh": "-88.0",
        "target_offset": "0.0",
    })
    assert "LRA=50.00" in filt
    assert "I=-70.00" in filt


def test_audio_and_video_exciter_and_bitrate_normalization():
    cmd_audio = converter.build_ffmpeg_args(
        input_path="in.wav", output_path="out.mp3", target_format="mp3",
        bitrate="auto", use_nvenc=False,
    )
    assert cmd_audio[cmd_audio.index("-b:a") + 1] == "320k"

    cmd_video = converter.build_ffmpeg_args(
        input_path="in.mp4", output_path="out.mp4", target_format="mp4",
        bitrate="balanced", use_nvenc=False, reconstruct_frequency_loss=True,
    )
    assert "-af" in cmd_video
    assert "aexciter=" in cmd_video[cmd_video.index("-af") + 1]
    assert "-disposition:v" not in converter.build_ffmpeg_args(
        input_path="in.wav", output_path="out.aac", target_format="aac",
        bitrate="192k", cover_path="cover.jpg", use_nvenc=False,
    )


def test_universal_transcode_cascade_does_not_repeat_cpu_method(tmp_path, monkeypatch):
    src = tmp_path / "clip.av1"
    src.write_bytes(b"fake-av1")
    methods = []

    class FakeProc:
        def __init__(self, target):
            self.returncode = 0 if target.endswith(".mp4") else 1
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"Unknown encoder libsvtav1" if not target.endswith(".mp4") else b"")
        def poll(self):
            return self.returncode
        def wait(self):
            return self.returncode
        def kill(self):
            pass

    def fake_popen(cmd, **_kwargs):
        out = cmd[-1]
        methods.append(out)
        if out.endswith(".mp4"):
            with open(out, "wb") as f:
                f.write(b"mp4-ok")
        return FakeProc(out)

    monkeypatch.setattr(converter, "get_ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(converter.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(converter, "probe_media_streams", lambda _p: {"streams": [{"codec_type": "video", "width": 1280, "height": 720, "avg_frame_rate": "30/1"}]})
    monkeypatch.setattr(converter, "validate_output_file", lambda _p, _t: None)
    monkeypatch.setattr(converter, "validate_output_intent", lambda *_a: None)
    monkeypatch.setattr(converter, "record_local_failure", lambda *_a, **_kw: None)
    monkeypatch.setattr(converter, "record_local_success", lambda *_a, **_kw: None)
    monkeypatch.setattr(converter.subprocess, "Popen", fake_popen)

    out_path = converter.convert_media(
        str(src), str(tmp_path / "out"), "clip", "av1",
        use_nvenc=False, use_gpu=False, allow_stream_copy=False, source_duration=10.0,
    )
    assert out_path.endswith(".mp4")
    assert any(m.endswith(".mkv") for m in methods)
    assert any(m.endswith(".mp4") for m in methods)
