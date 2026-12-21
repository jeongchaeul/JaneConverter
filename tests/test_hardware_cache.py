"""Unit tests for the persistent hardware encoder probe cache."""

import json
import os

import pytest

from janeconverter import hardware


class _ProbeResult:
    def __init__(self, returncode):
        self.returncode = returncode


@pytest.fixture(autouse=True)
def _isolate_hardware_probe_state(monkeypatch):
    monkeypatch.setattr(hardware, "_probed_hardware_encoders", {})
    monkeypatch.delenv("JANECONVERTER_SKIP_HW_PROBE", raising=False)


@pytest.fixture
def fake_ffmpeg(tmp_path):
    executable = tmp_path / "ffmpeg.exe"
    executable.write_bytes(b"fake-ffmpeg-v1")
    return executable


def _patch_probe(monkeypatch, executable, calls, returncode=0):
    monkeypatch.setattr(hardware, "get_ffmpeg_binary", lambda: str(executable))

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _ProbeResult(returncode)

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)


def test_positive_disk_cache_entry_avoids_second_probe(tmp_path, fake_ffmpeg, monkeypatch):
    cache_file = tmp_path / "cache" / "hw_encoder_cache.json"
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=0)

    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=1000.0) is True
    assert len(calls) == 1

    stored = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(stored) == 1
    cache_key, entry = next(iter(stored.items()))
    assert cache_key.endswith("|h264_nvenc")
    assert f"|{fake_ffmpeg.stat().st_size}|" in cache_key
    assert entry == {"ok": True, "ts": 1000.0}

    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=1100.0) is True
    assert len(calls) == 1


def test_negative_disk_cache_entry_avoids_second_probe(tmp_path, fake_ffmpeg, monkeypatch):
    cache_file = tmp_path / "hw_encoder_cache.json"
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=1)

    assert hardware.probe_hardware_encoder("h264_amf", cache_path=str(cache_file), now=2000.0) is False
    assert len(calls) == 1

    stored = json.loads(cache_file.read_text(encoding="utf-8"))
    entry = next(iter(stored.values()))
    assert entry == {"ok": False, "ts": 2000.0}

    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder("h264_amf", cache_path=str(cache_file), now=2100.0) is False
    assert len(calls) == 1


def test_ttl_expiry_invalidates_cached_probe(tmp_path, fake_ffmpeg, monkeypatch):
    cache_file = tmp_path / "hw_encoder_cache.json"
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=0)

    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=10_000.0) is True
    assert len(calls) == 1

    seven_days = 7 * 24 * 60 * 60
    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder(
        "h264_nvenc", cache_path=str(cache_file), now=10_000.0 + seven_days - 1
    ) is True
    assert len(calls) == 1

    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder(
        "h264_nvenc", cache_path=str(cache_file), now=10_000.0 + seven_days + 1
    ) is True
    assert len(calls) == 2

    # Negative results expire after one hour rather than seven days.
    calls.clear()
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=1)
    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder("h264_qsv", cache_path=str(cache_file), now=20_000.0) is False
    assert len(calls) == 1
    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder("h264_qsv", cache_path=str(cache_file), now=23_599.0) is False
    assert len(calls) == 1
    hardware._probed_hardware_encoders.clear()
    assert hardware.probe_hardware_encoder("h264_qsv", cache_path=str(cache_file), now=23_601.0) is False
    assert len(calls) == 2


def test_fingerprint_changes_invalidate_cache(tmp_path, fake_ffmpeg, monkeypatch):
    cache_file = tmp_path / "hw_encoder_cache.json"
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=0)

    original_stat = fake_ffmpeg.stat()
    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=1000.0) is True
    assert len(calls) == 1

    # mtime_ns change alone invalidates the entry.
    hardware._probed_hardware_encoders.clear()
    os.utime(fake_ffmpeg, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1_000_000_000))
    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=1001.0) is True
    assert len(calls) == 2

    # size change with preserved mtime_ns also invalidates the entry.
    hardware._probed_hardware_encoders.clear()
    mtime_after_utime = fake_ffmpeg.stat().st_mtime_ns
    fake_ffmpeg.write_bytes(b"fake-ffmpeg-v2-with-different-size")
    os.utime(fake_ffmpeg, ns=(original_stat.st_atime_ns, mtime_after_utime))
    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=1002.0) is True
    assert len(calls) == 3

    stored = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(stored) == 3


@pytest.mark.parametrize("payload", ["not-json{{{", "[1, 2, 3]", '"just a string"'])
def test_corrupt_cache_is_ignored_and_replaced(tmp_path, fake_ffmpeg, monkeypatch, payload):
    cache_file = tmp_path / "hw_encoder_cache.json"
    cache_file.write_text(payload, encoding="utf-8")
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=0)

    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=3000.0) is True
    assert len(calls) == 1
    stored = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(stored) == 1
    assert next(iter(stored.values())) == {"ok": True, "ts": 3000.0}
    assert not list(tmp_path.glob(".hw_encoder_cache-*.tmp"))


def test_pytest_environment_skips_default_cache_but_explicit_path_works(tmp_path, fake_ffmpeg, monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_pytest_environment_skips_default_cache_but_explicit_path_works")
    assert hardware._resolve_hw_cache_path() is None
    explicit = str(tmp_path / "explicit.json")
    assert hardware._resolve_hw_cache_path(explicit) == os.path.abspath(explicit)

    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=0)
    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=explicit, now=4000.0) is True
    assert os.path.isfile(explicit)
    assert len(calls) == 1


def test_skip_hw_probe_env_bypasses_probe_and_cache(tmp_path, fake_ffmpeg, monkeypatch):
    cache_file = tmp_path / "hw_encoder_cache.json"
    calls = []
    _patch_probe(monkeypatch, fake_ffmpeg, calls, returncode=1)
    monkeypatch.setenv("JANECONVERTER_SKIP_HW_PROBE", "1")

    assert hardware.probe_hardware_encoder("h264_nvenc", cache_path=str(cache_file), now=5000.0) is True
    assert calls == []
    assert not cache_file.exists()


def test_default_cache_path_uses_shared_cache_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(hardware, "get_ytdlp_cache_dir", lambda: str(tmp_path))
    resolved = hardware._resolve_hw_cache_path()
    assert resolved == os.path.join(str(tmp_path), hardware._HW_CACHE_FILENAME)
