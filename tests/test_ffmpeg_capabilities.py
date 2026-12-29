"""Unit tests for bundled FFmpeg resolution and FFmpeg capability guards."""

from __future__ import annotations

import os

import pytest

from janeconverter import binaries, converter, hardware


REAL_ENCODERS_OUTPUT = """Encoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 .F.... = Frame-level multithreading
 ..S... = Slice-level multithreading
 ...X.. = Codec is experimental
 ....B. = Supports draw_horiz_band
 .....D = Supports direct rendering method 1
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 V....D libx265              libx265 H.265 / HEVC (codec hevc)
 V..... libsvtav1            SVT-AV1 (codec av1)
 V....D libvpx-vp9           libvpx VP9 (codec vp9)
 V....D prores_ks            Apple ProRes (iCodec Pro) (codec prores)
 V..... dnxhd                Avid DNxHD (SMPTE VC-3) (codec dnxhd)
 V....D ffv1                 FFmpeg video codec #1
 V....D hevc_nvenc           NVIDIA NVENC hevc encoder (codec hevc)
 V....D av1_nvenc            NVIDIA NVENC av1 encoder (codec av1)
 A....D aac                  AAC (Advanced Audio Coding)
"""

REAL_FILTERS_OUTPUT = """Filters:
 T.. = Timeline support
 .S. = Slice threading
 ..C = Command support
 A = Audio input/output
 V = Video input/output
 ... scale             V->V       Scale the input video size and/or convert the image format.
 .. subtitles          V->V       Render text subtitles onto input video using the libass library.
 T. zscale             V->V       Apply zscale filter
 TS yadif              V->V       Deinterlace video.
 .. bwdif              V->V       Deinterlace video.
 T. cropdetect         V->V       Auto-detect the crop size.
 ... format            V->V       Convert the input video to one of the specified pixel formats.
"""

STRIPPED_ENCODERS_OUTPUT = """Encoders:
 V..... = Video
 A..... = Audio
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 A....D aac                  AAC (Advanced Audio Coding)
"""

STRIPPED_FILTERS_OUTPUT = """Filters:
 T.. = Timeline support
 ... scale             V->V       Scale the input video size and/or convert the image format.
 ... format            V->V       Convert the input video to one of the specified pixel formats.
"""


@pytest.fixture(autouse=True)
def _reset_caches():
    binaries.get_ffmpeg_binary.cache_clear()
    binaries.get_ffprobe_binary.cache_clear()
    hardware.clear_ffmpeg_capability_caches()
    yield
    binaries.get_ffmpeg_binary.cache_clear()
    binaries.get_ffprobe_binary.cache_clear()
    hardware.clear_ffmpeg_capability_caches()


def _make_fake_runtime(tmp_path):
    """Create a minimal frozen layout: <root>/engine/JaneConverterEngine.exe + <root>/bin."""
    suffix = ".exe" if os.name == "nt" else ""
    root = tmp_path / "runtime"
    engine_dir = root / "engine"
    bin_dir = root / "bin"
    engine_dir.mkdir(parents=True)
    bin_dir.mkdir(parents=True)
    fake_exe = engine_dir / f"JaneConverterEngine{suffix}"
    fake_exe.write_bytes(b"fake-engine")
    sibling_ffmpeg = bin_dir / f"ffmpeg{suffix}"
    sibling_ffmpeg.write_bytes(b"fake-ffmpeg")
    sibling_ffprobe = bin_dir / f"ffprobe{suffix}"
    sibling_ffprobe.write_bytes(b"fake-ffprobe")
    return fake_exe, sibling_ffmpeg, sibling_ffprobe


def test_get_ffmpeg_binary_prefers_env_then_sibling_over_path(tmp_path, monkeypatch):
    fake_exe, sibling_ffmpeg, _ = _make_fake_runtime(tmp_path)
    explicit = tmp_path / "explicit_ffmpeg"
    explicit.write_bytes(b"explicit-ffmpeg")
    system_path = tmp_path / "system_ffmpeg"
    system_path.write_bytes(b"system-ffmpeg")

    monkeypatch.setattr(binaries.sys, "executable", str(fake_exe))
    monkeypatch.setattr(binaries, "PROJECT_ROOT", str(tmp_path / "project_root"))
    monkeypatch.setattr(binaries, "ENGINE_DIR", str(tmp_path / "engine_src"))
    which_calls = []

    def fake_which(name):
        which_calls.append(name)
        if name == "ffmpeg":
            return str(system_path)
        if name == "ffprobe":
            return str(tmp_path / "system_ffprobe")
        return None

    monkeypatch.setattr(binaries.shutil, "which", fake_which)

    monkeypatch.setenv("JANECONVERTER_FFMPEG_PATH", str(explicit))
    assert binaries.get_ffmpeg_binary() == os.path.abspath(str(explicit))
    assert which_calls == []

    monkeypatch.delenv("JANECONVERTER_FFMPEG_PATH", raising=False)
    binaries.get_ffmpeg_binary.cache_clear()
    assert binaries.get_ffmpeg_binary() == os.path.abspath(str(sibling_ffmpeg))
    assert which_calls == []


def test_get_ffmpeg_binary_falls_back_to_path_when_no_local_candidate(tmp_path, monkeypatch):
    suffix = ".exe" if os.name == "nt" else ""
    fake_exe = tmp_path / "engine" / f"JaneConverterEngine{suffix}"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"fake-engine")
    system_path = tmp_path / "system_ffmpeg"
    system_path.write_bytes(b"system-ffmpeg")

    monkeypatch.delenv("JANECONVERTER_FFMPEG_PATH", raising=False)
    monkeypatch.setattr(binaries.sys, "executable", str(fake_exe))
    monkeypatch.setattr(binaries, "PROJECT_ROOT", str(tmp_path / "project_root"))
    monkeypatch.setattr(binaries, "ENGINE_DIR", str(tmp_path / "engine_src"))
    monkeypatch.setattr(
        binaries.shutil,
        "which",
        lambda name: str(system_path) if name == "ffmpeg" else None,
    )

    assert binaries.get_ffmpeg_binary() == str(system_path)


def test_get_ffprobe_binary_prefers_env_then_sibling_bundles(tmp_path, monkeypatch):
    fake_exe, sibling_ffmpeg, sibling_ffprobe = _make_fake_runtime(tmp_path)
    explicit_probe = tmp_path / "explicit_ffprobe"
    explicit_probe.write_bytes(b"explicit-ffprobe")

    monkeypatch.setattr(binaries.sys, "executable", str(fake_exe))
    monkeypatch.setattr(binaries, "PROJECT_ROOT", str(tmp_path / "project_root"))
    monkeypatch.setattr(binaries, "ENGINE_DIR", str(tmp_path / "engine_src"))
    monkeypatch.setattr(binaries.shutil, "which", lambda name: str(tmp_path / f"system_{name}"))
    monkeypatch.delenv("JANECONVERTER_FFPROBE_PATH", raising=False)

    monkeypatch.setenv("JANECONVERTER_FFPROBE_PATH", str(explicit_probe))
    assert binaries.get_ffprobe_binary() == os.path.abspath(str(explicit_probe))

    monkeypatch.delenv("JANECONVERTER_FFPROBE_PATH", raising=False)
    binaries.get_ffprobe_binary.cache_clear()
    binaries.get_ffmpeg_binary.cache_clear()
    # Sibling next to the resolved FFmpeg binary wins.
    assert binaries.get_ffmpeg_binary() == os.path.abspath(str(sibling_ffmpeg))
    assert binaries.get_ffprobe_binary() == os.path.abspath(str(sibling_ffprobe))


class _FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_ffmpeg_available_encoders_parses_and_caches(tmp_path, monkeypatch):
    fake_bin = str(tmp_path / "fake-ffmpeg")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        assert cmd == [fake_bin, "-hide_banner", "-encoders"]
        return _FakeCompleted(0, REAL_ENCODERS_OUTPUT)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)

    encoders = hardware.ffmpeg_available_encoders(fake_bin)
    assert encoders == frozenset({
        "libx264", "libx265", "libsvtav1", "libvpx-vp9",
        "prores_ks", "dnxhd", "ffv1", "hevc_nvenc", "av1_nvenc", "aac",
    })
    assert hardware.has_ffmpeg_encoder("libx265", fake_bin) is True
    assert hardware.has_ffmpeg_encoder("libsvtav1", fake_bin) is True
    assert hardware.has_ffmpeg_encoder("hevc_amf", fake_bin) is False
    # Repeated lookups reuse the cached probe.
    assert hardware.ffmpeg_available_encoders(fake_bin) is encoders
    assert len(calls) == 1


def test_ffmpeg_available_filters_parses_real_format_and_caches(tmp_path, monkeypatch):
    fake_bin = str(tmp_path / "fake-ffmpeg")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        assert cmd == [fake_bin, "-hide_banner", "-filters"]
        return _FakeCompleted(0, REAL_FILTERS_OUTPUT)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)

    filters = hardware.ffmpeg_available_filters(fake_bin)
    assert filters == frozenset({"scale", "subtitles", "zscale", "yadif", "bwdif", "cropdetect", "format"})
    assert hardware.has_ffmpeg_filter("zscale", fake_bin) is True
    assert hardware.has_ffmpeg_filter("subtitles", fake_bin) is True
    assert filters is hardware.ffmpeg_available_filters(fake_bin)
    assert len(calls) == 1


def test_capability_probes_return_none_when_ffmpeg_unqueryable(tmp_path, monkeypatch):
    fake_bin = str(tmp_path / "missing-ffmpeg")

    def failing_run(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(hardware.subprocess, "run", failing_run)

    assert hardware.ffmpeg_available_encoders(fake_bin) is None
    assert hardware.ffmpeg_available_filters(fake_bin) is None
    assert hardware.has_ffmpeg_encoder("libx265", fake_bin) is None
    assert hardware.has_ffmpeg_filter("zscale", fake_bin) is None


@pytest.mark.parametrize("encoder", ["libx265", "libsvtav1"])
def test_validate_ffmpeg_capabilities_rejects_missing_encoder(tmp_path, monkeypatch, encoder):
    stripped_bin = str(tmp_path / "stripped-ffmpeg")

    def fake_run(cmd, **kwargs):
        assert cmd == [stripped_bin, "-hide_banner", "-encoders"]
        return _FakeCompleted(0, STRIPPED_ENCODERS_OUTPUT)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    cmd = [stripped_bin, "-y", "-i", "in.mp4", "-c:v", encoder, "out.mp4"]

    with pytest.raises(RuntimeError) as exc_info:
        converter.validate_ffmpeg_capabilities(cmd)
    message = str(exc_info.value)
    assert stripped_bin in message
    assert f"'{encoder}' encoder" in message
    assert "bundled JaneConverter FFmpeg" in message


@pytest.mark.parametrize(
    "flag,filter_value,filter_name",
    [
        ("-vf", "subtitles='C\\:/subs.srt'", "subtitles"),
        ("-vf", "zscale=t=linear:npl=100,format=yuv420p", "zscale"),
        ("-filter_complex", "[0:v]zscale=t=linear:matrixin=bt2020[vout]", "zscale"),
    ],
)
def test_validate_ffmpeg_capabilities_rejects_missing_filter(
    tmp_path, monkeypatch, flag, filter_value, filter_name
):
    stripped_bin = str(tmp_path / "stripped-ffmpeg")

    def fake_run(cmd, **kwargs):
        assert cmd == [stripped_bin, "-hide_banner", "-filters"]
        return _FakeCompleted(0, STRIPPED_FILTERS_OUTPUT)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    cmd = [stripped_bin, "-y", "-i", "in.mp4", flag, filter_value, "out.mp4"]

    with pytest.raises(RuntimeError) as exc_info:
        converter.validate_ffmpeg_capabilities(cmd)
    message = str(exc_info.value)
    assert stripped_bin in message
    assert f"'{filter_name}' filter" in message
    assert "bundled JaneConverter FFmpeg" in message


def test_validate_ffmpeg_capabilities_succeeds_when_capabilities_present(tmp_path, monkeypatch):
    full_bin = str(tmp_path / "full-ffmpeg")

    def fake_run(cmd, **kwargs):
        if cmd[-1] == "-encoders":
            return _FakeCompleted(0, REAL_ENCODERS_OUTPUT)
        if cmd[-1] == "-filters":
            return _FakeCompleted(0, REAL_FILTERS_OUTPUT)
        raise AssertionError(cmd)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    cmd = [
        full_bin, "-y", "-i", "in.mkv",
        "-c:v", "libx265",
        "-vf", "zscale=t=linear:npl=100,subtitles='subs.srt'",
        "out.mp4",
    ]

    converter.validate_ffmpeg_capabilities(cmd)


def test_validate_ffmpeg_capabilities_noops_when_probe_returns_none(tmp_path, monkeypatch):
    unavailable_bin = str(tmp_path / "unqueryable-ffmpeg")

    def failing_run(cmd, **kwargs):
        return _FakeCompleted(1, "", "ffmpeg failed")

    monkeypatch.setattr(hardware.subprocess, "run", failing_run)
    cmd = [
        unavailable_bin, "-y", "-i", "in.mkv",
        "-c:v", "libx265",
        "-vf", "zscale=t=linear,subtitles='subs.srt'",
        "out.mp4",
    ]

    converter.validate_ffmpeg_capabilities(cmd)
