"""Release-package contract tests for the single production desktop UI."""

import json
from pathlib import Path
import subprocess
import sys
import zipfile

from janeconverter.version import __version__


REPO_ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_manifest_defines_one_ui_engine_and_toolset():
    manifest = json.loads(read("packaging/consumer-manifest.json"))

    assert manifest["schema"] == 2
    assert manifest["ui"] == {
        "windows": "JaneConverter.exe",
        "linux": "JaneConverter",
        "macos": "JaneConverter.app",
    }
    assert manifest["private_runtime"] == "resources/runtime"
    assert manifest["documents"] == [
        "LICENSE",
        "THIRD-PARTY-NOTICES.md",
        "FFMPEG-BUILD-INFO.txt",
        "FFMPEG-SOURCE-INFO.txt",
    ]
    assert manifest["engine"]["pyinstaller_mode"] == "onedir"
    assert manifest["engine"]["support_directory"] == "_internal"
    assert manifest["tools"]["windows"] == [
        "ffmpeg.exe",
        "ffprobe.exe",
        "node.exe",
    ]
    assert manifest["tools"]["linux"] == ["ffmpeg", "ffprobe", "node"]
    assert manifest["engine"]["macos"] == "JaneConverterEngine"
    assert manifest["tools"]["macos"] == ["ffmpeg", "ffprobe", "node"]
    assert manifest["artifacts"] == [
        "JaneConverter-<version>-windows-x64-setup.exe",
        "JaneConverter-<version>-windows-x64-portable.zip",
        "JaneConverter-<version>-linux-x86_64.AppImage",
        "JaneConverter-<version>-macos-arm64.dmg",
        "JaneConverter-<version>-macos-x86_64.dmg",
    ]
    assert len(manifest["artifacts"]) == 5


def test_windows_build_stages_one_private_runtime_for_both_outputs():
    script = read("packaging/build_consumer.ps1")

    assert "--onedir" in script
    assert "--collect-all yt_dlp_ejs" in script
    assert "--onefile" not in script
    assert '"resources\\runtime"' in script
    assert '"engine"' in script and '"bin"' in script
    assert "$SkipInstaller" in script and "$SkipPortable" in script
    assert "windows-x64-setup.exe" in script
    assert "windows-x64-portable.zip" in script
    assert "installMode = \"currentUser\"" in script
    assert '"Packaged engine conversion smoke test"' in script
    assert "FFMPEG-SOURCE-INFO.txt" in script
    assert "installerHooks" not in script
    for obsolete in ("Program.cs", "JaneConverterPython.exe", "JaneConverterNative.exe"):
        assert script.count(obsolete) == 1  # rejection list only


def test_continuous_manifest_uses_the_signed_windows_setup_executable(tmp_path):
    commit = "a" * 40
    version = f"{__version__}+build.7.g{commit}"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    expected_assets = {
        "windows-x86_64": "JaneConverter-continuous-windows-x64-setup.exe",
        "linux-x86_64": "JaneConverter-continuous-linux-x86_64.AppImage",
        "darwin-aarch64": "JaneConverter-continuous-macos-arm64.app.tar.gz",
        "darwin-x86_64": "JaneConverter-continuous-macos-x86_64.app.tar.gz",
    }
    for platform, filename in expected_assets.items():
        (artifacts / filename).write_bytes(b"signed package")
        (artifacts / f"{filename}.sig").write_text(f"signature-{platform}\n", encoding="utf-8")

    output = tmp_path / "latest.json"
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "packaging" / "create_updater_manifest.py"),
            "--version",
            version,
            "--commit",
            commit,
            "--repository",
            "jeongchaeul/JaneConverter",
            "--artifacts-dir",
            str(artifacts),
            "--output",
            str(output),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    manifest = json.loads(output.read_text(encoding="utf-8"))
    windows = manifest["platforms"]["windows-x86_64"]
    assert windows["url"].endswith(f"/continuous/{expected_assets['windows-x86_64']}")
    assert windows["signature"] == "signature-windows-x86_64"

    script = read("packaging/build_consumer.ps1")
    workflow = read(".github/workflows/continuous-updates.yml")
    assert '"JaneConverter-continuous-windows-x64-setup.exe"' in script
    assert '-Filter "*-setup.exe"' in script
    assert '"$($builtUpdater.FullName).sig"' in script
    assert "dist/JaneConverter-continuous-windows-x64-setup.exe" in workflow
    assert "dist/JaneConverter-continuous-windows-x64-setup.exe.sig" in workflow


def test_continuous_manifest_tolerates_a_starved_platform(tmp_path):
    """A missing macOS runner must not withhold a Linux or Windows fix."""
    commit = "b" * 40
    version = f"{__version__}+build.9.g{commit}"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    produced = {
        "linux-x86_64": "JaneConverter-continuous-linux-x86_64.AppImage",
        "windows-x86_64": "JaneConverter-continuous-windows-x64-setup.exe",
    }
    for platform, filename in produced.items():
        (artifacts / filename).write_bytes(b"signed package")
        (artifacts / f"{filename}.sig").write_text(f"signature-{platform}\n", encoding="utf-8")

    output = tmp_path / "latest.json"

    def run(*extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "packaging" / "create_updater_manifest.py"),
                "--version",
                version,
                "--commit",
                commit,
                "--repository",
                "jeongchaeul/JaneConverter",
                "--artifacts-dir",
                str(artifacts),
                "--output",
                str(output),
                *extra,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    strict = run()
    assert strict.returncode != 0
    assert "missing or empty" in (strict.stdout + strict.stderr)

    relaxed = run("--allow-missing-platforms")
    assert relaxed.returncode == 0, relaxed.stdout + relaxed.stderr
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert set(manifest["platforms"]) == {"linux-x86_64", "windows-x86_64"}

    workflow = read(".github/workflows/continuous-updates.yml")
    assert "--allow-missing-platforms" in workflow
    assert "matrix_os" in workflow
    # GitHub's macOS runner pool is routinely starved, and a job that never gets
    # a machine marks the whole reusable workflow failed, which would withhold a
    # Windows or Linux fix. The continuous feed therefore validates without
    # macOS; the standalone CI run still covers it on every pull request.
    assert "matrix_os" in workflow
    assert 'matrix_os: \'["windows-latest","ubuntu-latest"]\'' in workflow
    assert "needs.validate.result == 'success'" in workflow

    ci = read(".github/workflows/ci.yml")
    assert "matrix_os" in ci
    assert "macos-latest" in ci
    # The default must keep all three platforms for pull requests and releases,
    # selected by falsiness so it never depends on null-vs-empty-string equality.
    assert 'fromJSON(inputs.matrix_os ||' in ci
    # Standalone CI must not duplicate every push to main: continuous-updates.yml
    # and release.yml already call this workflow through workflow_call.
    triggers = ci.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "  pull_request:\n" in triggers
    assert "  workflow_call:\n" in triggers
    assert "  workflow_dispatch:\n" in triggers
    assert "  push:\n" not in triggers
    # Python 3.10 compatibility is still checked, but only on Linux so the
    # matrix does not burn Windows or macOS runners for an old interpreter.
    assert "exclude:" in ci
    assert "- os: windows-latest\n            python-version: \"3.10\"" in ci
    assert "- os: macos-latest\n            python-version: \"3.10\"" in ci
    release = read(".github/workflows/release.yml")
    # Tagged releases must keep validating every platform.
    assert "matrix_os" not in release


def test_linux_build_produces_appimage_and_supports_updater():
    script = read("packaging/build_linux.sh")

    assert script.startswith("#!/usr/bin/env bash")
    assert "x86_64" in script and "Unsupported architecture" in script
    assert "--ffmpeg" in script and "--ffprobe" in script and "--node" in script
    assert "--onedir" in script
    assert "linux-x86_64.tar.gz" not in script
    assert "install -m 0755" in script
    assert 'uv run --locked python "$REPO_ROOT/packaging/smoke_test_engine.py"' in script
    assert '--engine "$RUNTIME_ENGINE/JaneConverterEngine"' in script
    assert "--enable-updater" in script
    assert "--updater-only" in script
    assert 'UPDATER_ARTIFACT="$OUTPUT_DIR/JaneConverter-$VERSION-linux-x86_64.AppImage"' in script
    assert 'UPDATER_ARTIFACT="$OUTPUT_DIR/JaneConverter-continuous-linux-x86_64.AppImage"' in script


def test_macos_build_is_native_arch_specific_and_ad_hoc_signed():
    script = read("packaging/build_macos.sh")

    assert script.startswith("#!/usr/bin/env bash")
    assert '"$(uname -s)" != "Darwin"' in script
    assert '"arm64"' in script and '"x86_64"' in script
    assert "sysctl.proc_translated" in script
    for option in ("--ffmpeg", "--ffprobe", "--node", "--output-dir", "--keep-staging"):
        assert option in script
    assert "uv run --locked pyinstaller" in script
    assert "--onedir" in script and "--onefile" not in script
    assert 'RUNTIME_ROOT="$STAGING_ROOT/runtime"' in script
    assert "install -m 0755" in script
    assert "assert_macho_arch" in script
    assert "xattr -dr com.apple.quarantine" in script
    assert "codesign --force --sign -" in script
    assert 'config["bundle"]["targets"] = ["app"] if os.environ.get("JANECONVERTER_UPDATER_ONLY") == "1" else ["app", "dmg"]' in script
    assert 'setdefault("macOS", {})["signingIdentity"] = "-"' in script
    assert "macos-$ARCH.dmg" in script
    assert "shasum -a 256" in script
    assert "uv run --locked python" in script
    # python3 is reserved for the cached-updater fast path, whose helpers are
    # stdlib-only; the full build still goes through uv and never pip.
    assert "pip " not in script


def test_tauri_runtime_paths_support_frozen_windows_linux_and_macos_engines():
    paths = read("desktop-ui/src-tauri/src/paths.rs")
    process = read("desktop-ui/src-tauri/src/process.rs")

    assert 'join("resources").join("runtime")' in paths
    assert 'join("engine")' in paths
    assert '"JaneConverterEngine.exe"' in paths
    assert '"JaneConverterEngine"' in paths
    assert 'join("bin")' in paths
    assert 'command.env("PATH"' in paths
    assert 'command.env("JANECONVERTER_DATA_DIR"' in paths
    assert 'var_os("XDG_DATA_HOME")' in paths
    assert 'var_os("LOCALAPPDATA")' in paths
    assert 'join("Library")' in paths
    assert 'join("Application Support")' in paths
    assert 'join("Resources").join("runtime")' in paths
    assert "macos_bundle_runtime(directory)" in paths
    assert 'join("pyproject.toml")' in paths
    assert 'join("uv.lock")' in paths
    assert '"run", "--locked", "janeconverter"' in process
    assert "!packaged_engine(&engine)" in process


def test_tauri_relaunch_starts_the_current_desktop_executable():
    system_path = REPO_ROOT / "desktop-ui/src-tauri/src/commands/system.rs"
    library = read("desktop-ui/src-tauri/src/commands/system.rs") if system_path.exists() else read("desktop-ui/src-tauri/src/lib.rs")
    relaunch = library.split("fn relaunch", 1)[1]
    if "fn format_update_summary" in relaunch:
        relaunch = relaunch.split("fn format_update_summary", 1)[0]
    elif "fn check_updates" in relaunch:
        relaunch = relaunch.split("fn check_updates", 1)[0]

    assert "std::env::current_exe()" in relaunch
    assert "JaneConverter.exe" not in relaunch
    assert "run_converter.sh" not in relaunch


def test_release_workflow_builds_and_publishes_all_agreed_platforms():
    workflow = read(".github/workflows/release.yml")

    assert "workflow_dispatch:" in workflow
    assert 'tags:\n      - "v*"' in workflow
    assert "windows-latest" in workflow
    assert "ubuntu-22.04" in workflow
    assert "- arch: arm64\n            runner: macos-latest" in workflow
    assert "- arch: x86_64\n            runner: macos-15-intel" in workflow
    assert "arch: arm64" in workflow and "arch: x86_64" in workflow
    assert 'node-version: "22"' in workflow
    assert 'command -v node' in workflow
    assert "eugeneware/ffmpeg-static/releases/download/b6.1.1" in workflow
    assert "ffmpeg-darwin-arm64" in workflow
    assert "ffprobe-darwin-arm64" in workflow
    assert "ffmpeg-darwin-x64" in workflow
    assert "ffprobe-darwin-x64" in workflow
    for checksum in (
        "a90e3db6a3fd35f6074b013f948b1aa45b31c6375489d39e572bea3f18336584",
        "bb2db6f5d8cef919da12fbf592119a987202a8c060a886f3cab091f9cab90b64",
        "ebdddc936f61e14049a2d4b549a412b8a40deeff6540e58a9f2a2da9e6b18894",
        "fa3add0ce901f7241abe0dfc0155d958fc834aca3f8ce61f87cc712ae669c1e0",
    ):
        assert checksum in workflow
    assert "bash packaging/build_macos.sh" in workflow
    assert "macos-${{ matrix.arch }}.dmg.sha256" in workflow
    assert "uses: ./.github/workflows/ci.yml" in workflow
    assert "needs: [validate, windows-x64, linux-x86_64, linux-distro-check, macos]" in workflow
    assert "checksums.sha256" not in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "actions/download-artifact@v4" in workflow
    assert "gh release create" in workflow
    assert "--prerelease" not in workflow
    assert "github.token" in workflow
    assert workflow.count("uv run --locked python packaging/set_version.py --check") == 3
    assert "JaneConverter-*-linux-x86_64.AppImage" in workflow
    assert "JaneConverter-*-linux-x86_64.AppImage.sig" in workflow
    # The AppImage layout is only exercised off Debian, which is where it broke.
    assert "linux-distro-check:" in workflow
    assert "container: fedora:41" in workflow
    assert "--self-check" in workflow
    # A bare Fedora image has no WebKitGTK, so the binary dies in the dynamic
    # linker before main() and the gate would prove nothing.
    distro_job = workflow.split("linux-distro-check:", 1)[1].split("macos:", 1)[0]
    assert "webkit2gtk4.1" in distro_job
    assert "gtk3" in distro_job
    assert "--appimage-extract" in distro_job
    assert 'APPDIR="$PWD"' in distro_job


def test_linux_appimage_declares_its_payload_and_self_checks_it():
    script = read("packaging/build_linux.sh")
    paths = read("desktop-ui/src-tauri/src/paths.rs")

    # Both artifact shapes must register the same resources map. Registering it
    # only for the updater build is what let the AppImage ship an unreachable
    # runtime while the portable tarball masked the bug.
    resources_block = script.split('config["bundle"]["resources"] = {', 1)[1].split("}", 1)[0]
    assert 'os.environ["JANECONVERTER_RUNTIME_ROOT"]: "runtime"' in resources_block
    assert 'if os.environ["JANECONVERTER_ENABLE_UPDATER"] == "1":' in script.split('config["bundle"]["resources"] = {', 1)[1]
    assert "verify_appimage_payload" in script
    assert "--appimage-extract" in script
    assert "usr/lib/JaneConverter/runtime/engine/JaneConverterEngine" in script
    assert '"--self-check"' in script or "--self-check" in script

    # The AppImage resource directory has to be a resolution candidate, and a
    # release build must never fall back to the machine that compiled it.
    assert "appimage_resource_candidates" in paths
    assert 'var_os("APPDIR")' in paths
    assert 'join("lib")' in paths
    assert "debug_assertions" in paths


def test_native_shell_logs_its_resolved_runtime_at_startup():
    lib = read("desktop-ui/src-tauri/src/lib.rs")
    log = read("desktop-ui/src-tauri/src/native_log.rs")
    system = read("desktop-ui/src-tauri/src/commands/system.rs")

    assert "native_log::log_startup()" in lib
    assert ".setup(" in lib
    assert "native_log_path" in lib and "runtime_self_check" in lib
    assert "try_self_check" in read("desktop-ui/src-tauri/src/main.rs")
    for field in ("project_root", "data_root", "python_path", "ffmpeg_path", "appdir"):
        assert field in log
    assert "native_log_path" in system and "runtime_self_check" in system


def test_frozen_engine_entrypoint_calls_installed_package_cli():
    entrypoint = read("packaging/engine_entry.py")

    assert "from janeconverter.cli import main" in entrypoint
    assert "run_converter.py" not in entrypoint


def test_each_consumer_build_runs_a_packaged_local_conversion_smoke_test():
    for path in (
        "packaging/build_consumer.ps1",
        "packaging/build_linux.sh",
        "packaging/build_macos.sh",
    ):
        script = read(path)
        assert "smoke_test_engine.py" in script
        assert "--runtime-bin" in script


def test_every_build_stages_the_blender_extractor_as_a_data_file():
    """The packaged runtime forbids *.py, but Blender needs a real .py to run.

    Each build stages ``src/janeconverter/renderware/blender_script.py`` as
    ``_internal/janeconverter/renderware/blender_script.src`` right after
    PyInstaller, and the frozen engine materialises a ``.py`` copy inside the
    conversion's disposable work directory. The ``*.py`` gate stays untouched.
    """
    windows = read("packaging/build_consumer.ps1")
    linux = read("packaging/build_linux.sh")
    macos = read("packaging/build_macos.sh")

    # Windows
    assert '"src\\janeconverter\\renderware\\blender_script.py"' in windows
    assert '"_internal\\janeconverter\\renderware"' in windows
    assert '"blender_script.src"' in windows
    assert '-Filter "*.py"' in windows

    # Linux and macOS share one shell idiom.
    for script in (linux, macos):
        assert '"$REPO_ROOT/src/janeconverter/renderware/blender_script.py"' in script
        assert '"$RUNTIME_ENGINE/_internal/janeconverter/renderware/blender_script.src"' in script
        assert '"$ENGINE_CACHE_DIR/_internal/janeconverter/renderware/blender_script.src"' in script
        assert "-name '*.py'" in script

    # The staging has to happen before both the smoke test and the *.py gate,
    # otherwise the packaged engine is rejected for shipping nothing usable.
    forbidden_gate = {
        "packaging/build_consumer.ps1": "Private runtime unexpectedly contains Python source files.",
        "packaging/build_linux.sh": "Private runtime contains a forbidden source or build-tool file.",
        "packaging/build_macos.sh": "Private runtime contains a forbidden source or build-tool file.",
    }
    for path, gate_message in forbidden_gate.items():
        script = read(path)
        staged_at = script.index("blender_script.src")
        assert staged_at < script.index("smoke_test_engine.py")
        assert staged_at < script.index(gate_message)


def test_packaged_engine_smoke_test_requires_the_staged_extractor():
    smoke = read("packaging/smoke_test_engine.py")

    assert '"blender_script.src"' in smoke
    assert '"_internal"' in smoke
    # A source checkout runs the module directly and must stay exempt.
    staging_start = smoke.index("staged_script")
    guard = smoke.rindex("if args.engine:", 0, staging_start)
    assert guard < staging_start
    assert "\n" in smoke[guard:staging_start]



def test_engine_cache_key_invalidates_engines_without_the_staged_extractor():
    workflow = read(".github/workflows/continuous-updates.yml")

    # The cached engine is republished as the standalone CLI engine archive, so
    # a cache predating the staged extractor must never be reused.
    assert "pyinstaller-engine-v1" not in workflow
    assert workflow.count("pyinstaller-engine-v2") == 3


def test_rebuild_guide_stages_the_blender_extractor_after_pyinstaller():
    guide = read("packaging/REBUILD.md")

    assert "blender_script.src" in guide
    assert "_internal/janeconverter/renderware" in guide
    assert guide.index("blender_script.src") < guide.index("--version")



def test_release_workflows_pin_ffmpeg_asset_digests():
    for path in (
        ".github/workflows/release.yml",
        ".github/workflows/continuous-updates.yml",
    ):
        workflow = read(path)
        assert "85c4a4636b93d681a07588ffa6f1d8f5c064d9c3fb0622066662906b6fd718a1" in workflow
        assert "3a2a94e704752287833604501a79505c2319ad1d8b2f5577c63f2b1b7a6f2b66" in workflow
        assert "checksums.sha256" not in workflow


def test_every_build_collects_the_3d_submodules():
    for path in (
        "packaging/build_consumer.ps1",
        "packaging/build_linux.sh",
        "packaging/build_macos.sh",
    ):
        script = read(path)
        assert "--collect-submodules janeconverter.renderware" in script
        assert "--collect-submodules janeconverter.mesh3d" in script


def test_every_build_collects_the_nextgen_image_plugins():
    for path in (
        "packaging/build_consumer.ps1",
        "packaging/build_linux.sh",
        "packaging/build_macos.sh",
    ):
        script = read(path)
        for module in ("pillow_heif", "pillow_jxl", "rawpy", "resvg_py"):
            assert f"--collect-all {module}" in script, (path, module)


def test_every_build_strips_collected_python_sources_before_the_gate():
    windows = read("packaging/build_consumer.ps1")
    assert '"yt_dlp_ejs", "pillow_heif", "pillow_jxl", "rawpy", "resvg_py"' in windows
    for path in ("packaging/build_linux.sh", "packaging/build_macos.sh"):
        script = read(path)
        assert "for collected_package in yt_dlp_ejs pillow_heif pillow_jxl rawpy resvg_py; do" in script


def test_packaging_notices_ship_nextgen_image_plugins_as_bundled_runtime():
    notices = read("packaging/THIRD-PARTY-NOTICES.md")

    runtime_section = notices.split("## 6.", 1)[1].split("## 7.", 1)[0]
    for component in ("pillow-heif", "pillow-jxl-plugin", "rawpy", "resvg-py", "NumPy"):
        assert component in runtime_section, component
    optional_section = notices.split("## 7.", 1)[1]
    assert "pillow-heif" not in optional_section
    assert "pillow-jxl-plugin" not in optional_section
    assert "rawpy" not in optional_section


def test_packaging_records_ffmpeg_build_and_source_provenance():
    notices = read("packaging/THIRD-PARTY-NOTICES.md")
    assert "complete corresponding source" in notices
    assert "FFMPEG-SOURCE-INFO.txt" in notices
    assert "yt-dlp-ejs" in notices


def test_browser_bridge_archive_matches_the_source_extension(tmp_path):
    from runpy import run_path
    builder = run_path(str(REPO_ROOT / "packaging" / "build_browser_bridge.py"))["build"]
    manifest = json.loads(read("browser-extension/manifest.json"))
    source_popup = (REPO_ROOT / "browser-extension" / "popup.js").read_text(encoding="utf-8")
    built_archive = builder(REPO_ROOT / "browser-extension", tmp_path)
    assert built_archive.stem.endswith(manifest["version"])
    assert "allFrames: true" in source_popup
    assert "blob:" in source_popup
    assert "captureStream" in source_popup
    assert "MAX_RENDERED_CAPTURE_BYTES" in source_popup

    with zipfile.ZipFile(built_archive) as archive:
        names = set(archive.namelist())
        assert names == {"manifest.json", "media-utils.js", "adaptation.js", "popup.html", "popup.js", "README.md", "collect.js", "service-worker.js", "network-capture.js", "extension-worker.js"}
        for name in names:
            assert archive.read(name) == (REPO_ROOT / "browser-extension" / name).read_bytes().replace(b"\r\n", b"\n")
        packaged_manifest = json.loads(archive.read("manifest.json"))

    assert packaged_manifest == manifest
    assert packaged_manifest["host_permissions"] == [
        "http://127.0.0.1/*",
        "http://localhost/*",
    ]
    assert packaged_manifest["optional_host_permissions"] == manifest["optional_host_permissions"]
    assert "*://*/*" not in json.dumps(packaged_manifest["optional_host_permissions"])
    assert "https://facebook.com/*" in packaged_manifest["optional_host_permissions"]
    assert "debugger" in packaged_manifest["permissions"]


def test_browser_bridge_archive_is_independent_of_checkout_line_endings(tmp_path):
    from runpy import run_path
    builder = run_path(str(REPO_ROOT / "packaging" / "build_browser_bridge.py"))["build"]
    source = tmp_path / "extension"
    source.mkdir()
    (source / "manifest.json").write_bytes(b'{"version":"2.0.1"}\r\n')
    (source / "README.md").write_bytes(b"Browser Bridge\r\n")
    (source / "worker.js").write_bytes(b"const protocol = 2;\r\n")
    archive = builder(source, tmp_path / "output")
    with zipfile.ZipFile(archive) as packaged:
        assert packaged.read("worker.js") == b"const protocol = 2;\n"
        assert packaged.read("manifest.json") == b'{"version":"2.0.1"}\n'


def test_engine_has_a_packaged_update_check_mode():
    assert "--check-updates" in read("src/janeconverter/cli.py")


def test_python_project_exposes_the_supported_console_command():
    project = read("pyproject.toml")

    assert 'janeconverter = "janeconverter.cli:main"' in project
    assert 'path = "src/janeconverter/version.py"' in project
    assert (REPO_ROOT / "src" / "janeconverter" / "__init__.py").is_file()


def test_application_versions_are_aligned():
    package = json.loads(read("desktop-ui/package.json"))
    package_lock = json.loads(read("desktop-ui/package-lock.json"))
    tauri = json.loads(read("desktop-ui/src-tauri/tauri.conf.json"))
    cargo = read("desktop-ui/src-tauri/Cargo.toml")
    cargo_lock = read("desktop-ui/src-tauri/Cargo.lock")

    assert package["version"] == __version__
    assert package_lock["version"] == __version__
    assert package_lock["packages"][""]["version"] == __version__
    assert tauri["version"] == __version__
    assert f'name = "janeconverter-desktop"\nversion = "{__version__}"' in cargo
    assert f'name = "janeconverter-desktop"\nversion = "{__version__}"' in cargo_lock


def test_version_tool_check_mode_reports_aligned_metadata():
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "packaging" / "set_version.py"), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"synchronized at {__version__}" in result.stdout


def test_continuous_cargo_profile_is_faster_than_release():
    """Continuous updater packages trade LTO for wall time; releases do not."""
    cargo = read("desktop-ui/src-tauri/Cargo.toml")

    # The release profile that tagged releases use must stay exactly as it was.
    release_profile = cargo.split("[profile.release]", 1)[1].split("[profile.continuous]", 1)[0]
    assert 'lto = "thin"' in release_profile
    assert "codegen-units = 1" in release_profile
    assert "strip = true" in release_profile
    assert 'panic = "abort"' in release_profile

    continuous_profile = cargo.split("[profile.continuous]", 1)[1]
    assert 'inherits = "release"' in continuous_profile
    assert "lto = false" in continuous_profile
    assert "codegen-units = 16" in continuous_profile


def test_packaging_scripts_accept_a_cargo_profile_without_changing_the_default():
    """Every new knob must default to the release behaviour tagged builds rely on."""
    windows = read("packaging/build_consumer.ps1")
    linux = read("packaging/build_linux.sh")
    macos = read("packaging/build_macos.sh")

    assert '[string]$CargoProfile = "release"' in windows
    assert '[string]$NsisCompression = ""' in windows
    # Only the algorithms Tauri's NSIS schema actually accepts.
    assert '$validNsisCompression = @("zlib", "bzip2", "lzma", "none")' in windows
    assert "$nsisConfig.compression = $NsisCompression" in windows

    for script in (linux, macos):
        assert 'CARGO_PROFILE="${CARGO_PROFILE:-release}"' in script
        assert "--cargo-profile) CARGO_PROFILE=" in script
        # The Tauri CLI has no --profile flag, so the profile is applied through
        # Cargo's own CARGO_PROFILE_<NAME>_<KEY> overrides.
        assert "CARGO_PROFILE_RELEASE_LTO=false" in script
        assert "CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16" in script
        assert "target/release/bundle" in script

    # The override values must agree with the profile declared in Cargo.toml,
    # otherwise the two definitions would silently drift apart.
    cargo = read("desktop-ui/src-tauri/Cargo.toml")
    continuous = cargo.split("[profile.continuous]", 1)[1]
    assert "lto = false" in continuous
    assert "codegen-units = 16" in continuous

    release_workflow = read(".github/workflows/release.yml")
    for flag in ("-CargoProfile", "-NsisCompression", "--cargo-profile", "CARGO_PROFILE"):
        assert flag not in release_workflow


def test_continuous_workflow_builds_early_but_still_gates_on_validation():
    workflow = read(".github/workflows/continuous-updates.yml")

    validate = workflow.split("\n  validate:", 1)[1].split("\n  prepare:", 1)[0]
    # The bundled engine is Python 3.12, so the gate only runs that interpreter.
    assert "python_versions: '[\"3.12\"]'" in validate

    prepare = workflow.split("\n  prepare:", 1)[1].split("\n  windows-x64:", 1)[0]
    # Packaging starts on push instead of after the whole test matrix.
    assert "\n    needs:" not in prepare
    assert "github.ref == 'refs/heads/main'" in prepare
    # Version computation uses the runner's stdlib python3, not a synced env.
    assert "uv sync" not in prepare

    for job in ("windows-x64:", "linux-x86_64:", "macos:"):
        body = workflow.split(f"\n  {job}", 1)[1]
        assert "needs: prepare" in body.split("runs-on:", 1)[0]

    publish = workflow.split("\n  publish:", 1)[1]
    assert "needs: [validate, prepare, windows-x64, linux-x86_64, macos]" in publish
    assert "needs.validate.result == 'success'" in publish
    assert "needs.prepare.result == 'success'" in publish
    assert "needs.windows-x64.result == 'success' || needs.linux-x86_64.result == 'success' || needs.macos.result == 'success'" in publish
    assert "--allow-missing-platforms" in workflow

    # The speedups apply to the continuous feed only.
    assert "-CargoProfile continuous" in workflow
    assert "-NsisCompression zlib" in workflow
    assert workflow.count("--cargo-profile continuous") == 2

    # zlib is the fastest NSIS algorithm Tauri accepts, and releases keep LZMA.
    release = read(".github/workflows/release.yml")
    assert "zlib" not in release


def test_release_workflow_keeps_the_release_profile_and_lzma_compression():
    release = read(".github/workflows/release.yml")

    assert "build_consumer.ps1" in release
    assert "build_linux.sh" in release
    assert "build_macos.sh" in release
    for continuous_only in (
        "CargoProfile",
        "NsisCompression",
        "cargo-profile",
        "continuous",
        "bzip2",
        "zlib",
        "CARGO_PROFILE_RELEASE_LTO",
    ):
        assert continuous_only not in release
    # LZMA stays the NSIS default, so the release script must not override it.
    assert "compression" not in release

