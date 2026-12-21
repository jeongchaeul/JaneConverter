"""Hermetic tests for the standalone JaneConverterEngine self-updater."""

import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import zipfile

import pytest

from janeconverter import cli, updater


BASE_URL = "https://example.invalid/continuous"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_tar_gz(files, symlinks=None, hardlinks=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
        for name, target in (hardlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.LNKTYPE
            info.linkname = target
            archive.addfile(info)
    return buffer.getvalue()


def _build_zip(entries, symlinks=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, target)
    return buffer.getvalue()


def _make_fetcher(responses, requested):
    def fetcher(url):
        requested.append(url)
        if url not in responses:
            raise AssertionError(f"Unexpected fetch URL: {url}")
        return responses[url]

    return fetcher


def _staging_leftovers(parent):
    return [
        name
        for name in os.listdir(parent)
        if name.startswith(".janeconverter-update-")
    ]


def test_resolve_cli_engine_asset_supported_targets():
    assert (
        updater.resolve_cli_engine_asset("linux", "x86_64")
        == "JaneConverterEngine-continuous-linux-x86_64.tar.gz"
    )
    assert (
        updater.resolve_cli_engine_asset("linux", "amd64")
        == "JaneConverterEngine-continuous-linux-x86_64.tar.gz"
    )
    assert (
        updater.resolve_cli_engine_asset("darwin", "arm64")
        == "JaneConverterEngine-continuous-macos-arm64.tar.gz"
    )
    assert (
        updater.resolve_cli_engine_asset("darwin", "aarch64")
        == "JaneConverterEngine-continuous-macos-arm64.tar.gz"
    )
    assert (
        updater.resolve_cli_engine_asset("darwin", "x86_64")
        == "JaneConverterEngine-continuous-macos-x86_64.tar.gz"
    )
    assert (
        updater.resolve_cli_engine_asset("win32", "amd64")
        == "JaneConverterEngine-continuous-windows-x64.zip"
    )
    assert (
        updater.resolve_cli_engine_asset("windows", "x86_64")
        == "JaneConverterEngine-continuous-windows-x64.zip"
    )


def test_resolve_cli_engine_asset_rejects_unsupported_targets():
    for system, machine in (
        ("freebsd", "x86_64"),
        ("linux", "arm64"),
        ("darwin", "ppc64"),
        ("win32", "arm64"),
        ("", ""),
    ):
        with pytest.raises(ValueError):
            updater.resolve_cli_engine_asset(system, machine)


def test_parse_sha256_file_valid_and_binary_marker():
    digest = "A" * 64
    assert (
        updater.parse_sha256_file(f"{digest}  JaneConverterEngine-continuous-linux-x86_64.tar.gz")
        == digest.lower()
    )
    assert (
        updater.parse_sha256_file(
            f"{digest} *JaneConverterEngine-continuous-windows-x64.zip\n",
            expected_filename="JaneConverterEngine-continuous-windows-x64.zip",
        )
        == digest.lower()
    )


def test_parse_sha256_file_rejects_invalid_and_mismatched():
    with pytest.raises(ValueError):
        updater.parse_sha256_file("")
    with pytest.raises(ValueError):
        updater.parse_sha256_file("a" * 63 + "  archive.zip")
    with pytest.raises(ValueError):
        updater.parse_sha256_file("a" * 65 + "  archive.zip")
    with pytest.raises(ValueError):
        updater.parse_sha256_file("g" * 64 + "  archive.zip")
    with pytest.raises(ValueError):
        updater.parse_sha256_file(
            "a" * 64 + "  other.zip",
            expected_filename="archive.zip",
        )
    with pytest.raises(ValueError):
        updater.parse_sha256_file("a" * 64, expected_filename="archive.zip")


def test_safe_extract_tar_rejects_tar_slip_paths_and_links(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()

    traversal = _build_tar_gz({"../escape.txt": b"owned", "safe.txt": b"ok"})
    traversal_path = tmp_path / "traversal.tar.gz"
    traversal_path.write_bytes(traversal)
    with pytest.raises(ValueError):
        updater._safe_extract_tar(str(traversal_path), str(dest))
    assert not (tmp_path / "escape.txt").exists()
    assert not (dest / "safe.txt").exists()

    absolute = _build_tar_gz({"/absolute.txt": b"owned"})
    absolute_path = tmp_path / "absolute.tar.gz"
    absolute_path.write_bytes(absolute)
    with pytest.raises(ValueError):
        updater._safe_extract_tar(str(absolute_path), str(dest))
    assert not (dest / "absolute.txt").exists()

    symlink = _build_tar_gz(
        {"link.txt": b""},
        symlinks={"link.txt": "/etc/passwd"},
    )
    symlink_path = tmp_path / "symlink.tar.gz"
    symlink_path.write_bytes(symlink)
    with pytest.raises(ValueError):
        updater._safe_extract_tar(str(symlink_path), str(dest))

    hardlink = _build_tar_gz(
        {"hardlink.txt": b""},
        hardlinks={"hardlink.txt": "safe.txt"},
    )
    hardlink_path = tmp_path / "hardlink.tar.gz"
    hardlink_path.write_bytes(hardlink)
    with pytest.raises(ValueError):
        updater._safe_extract_tar(str(hardlink_path), str(dest))


def test_safe_extract_zip_rejects_zip_slip_paths_and_symlinks(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()

    traversal = _build_zip({"../escape.txt": b"owned", "safe.txt": b"ok"})
    traversal_path = tmp_path / "traversal.zip"
    traversal_path.write_bytes(traversal)
    with pytest.raises(ValueError):
        updater._safe_extract_zip(str(traversal_path), str(dest))
    assert not (tmp_path / "escape.txt").exists()
    assert not (dest / "safe.txt").exists()

    absolute = _build_zip({"/absolute.txt": b"owned"})
    absolute_path = tmp_path / "absolute.zip"
    absolute_path.write_bytes(absolute)
    with pytest.raises(ValueError):
        updater._safe_extract_zip(str(absolute_path), str(dest))
    assert not (dest / "absolute.txt").exists()

    symlink = _build_zip(
        {"regular.txt": b""},
        symlinks={"link.txt": "/etc/passwd"},
    )
    symlink_path = tmp_path / "symlink.zip"
    symlink_path.write_bytes(symlink)
    with pytest.raises(ValueError):
        updater._safe_extract_zip(str(symlink_path), str(dest))


def test_self_update_tar_replaces_engine_and_preserves_user_data(tmp_path):
    install_dir = tmp_path / "install"
    (install_dir / "_internal").mkdir(parents=True)
    (install_dir / "converted").mkdir()
    (install_dir / "fetched").mkdir()
    (install_dir / "JaneConverterEngine").write_bytes(b"old-engine")
    (install_dir / "_internal" / "old_module.txt").write_bytes(b"old-internal")
    (install_dir / "converted" / "keep.txt").write_bytes(b"user-output")
    (install_dir / "fetched" / "keep.bin").write_bytes(b"user-fetch")
    (install_dir / "settings.json").write_text('{"theme": "dark"}', encoding="utf-8")

    asset_name = "JaneConverterEngine-continuous-linux-x86_64.tar.gz"
    archive = _build_tar_gz(
        {
            "./JaneConverterEngine": b"new-engine",
            "./_internal/new_module.txt": b"new-internal",
            "./_internal/lib/nested.bin": b"nested",
        }
    )
    digest = _sha256(archive)
    responses = {
        f"{BASE_URL}/{asset_name}.sha256": f"{digest}  {asset_name}\n".encode("ascii"),
        f"{BASE_URL}/{asset_name}": archive,
    }
    requested = []
    result = updater.self_update_cli_engine(
        install_dir=str(install_dir),
        base_url=BASE_URL,
        system="linux",
        machine="x86_64",
        fetcher=_make_fetcher(responses, requested),
    )

    assert result["success"] is True
    assert result["updated"] is True
    assert result["asset"] == asset_name
    assert result["sha256"] == digest
    assert (install_dir / "JaneConverterEngine").read_bytes() == b"new-engine"
    assert (install_dir / "_internal" / "new_module.txt").read_bytes() == b"new-internal"
    assert (install_dir / "_internal" / "lib" / "nested.bin").read_bytes() == b"nested"
    assert not (install_dir / "_internal" / "old_module.txt").exists()
    assert (install_dir / "converted" / "keep.txt").read_bytes() == b"user-output"
    assert (install_dir / "fetched" / "keep.bin").read_bytes() == b"user-fetch"
    assert (install_dir / "settings.json").read_text(encoding="utf-8") == '{"theme": "dark"}'
    assert (install_dir / ".engine-sha256").read_text(encoding="ascii").strip() == digest
    assert not (install_dir / "_internal.bak").exists()
    assert _staging_leftovers(tmp_path) == []
    if os.name != "nt":
        mode = stat.S_IMODE(os.stat(install_dir / "JaneConverterEngine").st_mode)
        assert mode & 0o111

    requested.clear()
    second = updater.self_update_cli_engine(
        install_dir=str(install_dir),
        base_url=BASE_URL,
        system="linux",
        machine="x86_64",
        fetcher=_make_fetcher(responses, requested),
    )
    assert second == {
        "success": True,
        "updated": False,
        "asset": asset_name,
        "sha256": digest,
        "message": "JaneConverterEngine is already up to date.",
    }
    assert f"{BASE_URL}/{asset_name}" not in requested
    assert f"{BASE_URL}/{asset_name}.sha256" in requested


def test_self_update_zip_replaces_engine_and_preserves_user_data(tmp_path):
    install_dir = tmp_path / "install"
    (install_dir / "_internal").mkdir(parents=True)
    (install_dir / "converted").mkdir()
    (install_dir / "JaneConverterEngine.exe").write_bytes(b"old-engine")
    (install_dir / "_internal" / "old_module.txt").write_bytes(b"old-internal")
    (install_dir / "converted" / "keep.txt").write_bytes(b"user-output")

    asset_name = "JaneConverterEngine-continuous-windows-x64.zip"
    archive = _build_zip(
        {
            "JaneConverterEngine.exe": b"new-engine",
            "_internal/new_module.txt": b"new-internal",
        }
    )
    digest = _sha256(archive)
    responses = {
        f"{BASE_URL}/{asset_name}.sha256": f"{digest}  {asset_name}\n".encode("ascii"),
        f"{BASE_URL}/{asset_name}": archive,
    }
    requested = []
    result = updater.self_update_cli_engine(
        install_dir=str(install_dir),
        base_url=BASE_URL,
        system="win32",
        machine="amd64",
        fetcher=_make_fetcher(responses, requested),
    )

    assert result["success"] is True
    assert result["updated"] is True
    assert result["asset"] == asset_name
    assert result["sha256"] == digest
    assert (install_dir / "JaneConverterEngine.exe").read_bytes() == b"new-engine"
    assert (install_dir / "_internal" / "new_module.txt").read_bytes() == b"new-internal"
    assert not (install_dir / "_internal" / "old_module.txt").exists()
    assert (install_dir / "converted" / "keep.txt").read_bytes() == b"user-output"
    assert (install_dir / ".engine-sha256").read_text(encoding="ascii").strip() == digest
    assert not (install_dir / "_internal.bak").exists()
    assert _staging_leftovers(tmp_path) == []


def test_self_update_checksum_mismatch_aborts_without_changes(tmp_path):
    install_dir = tmp_path / "install"
    (install_dir / "_internal").mkdir(parents=True)
    (install_dir / "JaneConverterEngine").write_bytes(b"old-engine")
    (install_dir / "_internal" / "old_module.txt").write_bytes(b"old-internal")

    asset_name = "JaneConverterEngine-continuous-linux-x86_64.tar.gz"
    archive = _build_tar_gz(
        {
            "./JaneConverterEngine": b"tampered-engine",
            "./_internal/new_module.txt": b"new-internal",
        }
    )
    wrong_digest = "0" * 64
    assert wrong_digest != _sha256(archive)
    responses = {
        f"{BASE_URL}/{asset_name}.sha256": f"{wrong_digest}  {asset_name}\n".encode("ascii"),
        f"{BASE_URL}/{asset_name}": archive,
    }
    requested = []
    result = updater.self_update_cli_engine(
        install_dir=str(install_dir),
        base_url=BASE_URL,
        system="linux",
        machine="x86_64",
        fetcher=_make_fetcher(responses, requested),
    )

    assert result["success"] is False
    assert result["updated"] is False
    assert "Checksum mismatch" in result["message"]
    assert (install_dir / "JaneConverterEngine").read_bytes() == b"old-engine"
    assert (install_dir / "_internal" / "old_module.txt").read_bytes() == b"old-internal"
    assert not (install_dir / "_internal" / "new_module.txt").exists()
    assert not (install_dir / ".engine-sha256").exists()
    assert not (install_dir / "_internal.bak").exists()
    assert _staging_leftovers(tmp_path) == []


def test_self_update_rejects_non_frozen_source_checkout(monkeypatch):
    monkeypatch.setattr(updater.sys, "frozen", False, raising=False)

    def fail_if_called(url):
        raise AssertionError(f"source checkout must not fetch updates: {url}")

    result = updater.self_update_cli_engine(fetcher=fail_if_called)
    assert result == {
        "success": False,
        "updated": False,
        "message": (
            "Self-update is only for the standalone JaneConverterEngine binary. "
            "In a source checkout, run: git pull && uv sync --locked"
        ),
    }


def test_cli_self_update_emits_json_and_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(
        updater,
        "self_update_cli_engine",
        lambda: {
            "success": True,
            "updated": True,
            "asset": "JaneConverterEngine-continuous-linux-x86_64.tar.gz",
            "sha256": "a" * 64,
            "message": "JaneConverterEngine updated successfully.",
        },
    )
    monkeypatch.setattr(sys, "argv", ["janeconverter", "--self-update"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert payload["updated"] is True

    monkeypatch.setattr(
        updater,
        "self_update_cli_engine",
        lambda: {
            "success": False,
            "updated": False,
            "message": "Checksum mismatch",
            "error": "Checksum mismatch",
        },
    )
    monkeypatch.setattr(sys, "argv", ["janeconverter", "--self-update"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is False
    assert payload["error"] == "Checksum mismatch"
