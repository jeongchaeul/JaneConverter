"""
Binary resolution utilities for JaneConverter.
Locates FFmpeg, FFprobe, JavaScript runtimes (Node, Deno, Bun), and Blender.
"""

from __future__ import annotations

import functools
import glob
import json
import os
import re
import shutil
import sys
from typing import Optional

from .paths import BASE_DIR as PROJECT_ROOT

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))

FFMPEG_ENV_VAR = "JANECONVERTER_FFMPEG_PATH"
FFPROBE_ENV_VAR = "JANECONVERTER_FFPROBE_PATH"


def _env_binary_path(env_var: str) -> Optional[str]:
    """Return the absolute path from an explicit binary override env var, if valid."""
    configured = os.environ.get(env_var, "").strip()
    if configured and os.path.isfile(configured):
        return os.path.abspath(configured)
    return None


def _sibling_executable_candidates(exe_name: str) -> list[str]:
    """Bundled executable candidates relative to ``sys.executable``."""
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent_dir = os.path.dirname(exe_dir)
    return [
        os.path.join(exe_dir, exe_name),
        os.path.join(exe_dir, "bin", exe_name),
        os.path.join(parent_dir, "bin", exe_name),
    ]


@functools.lru_cache(maxsize=1)
def get_ffmpeg_binary() -> str:
    """
    Finds FFmpeg executable from an explicit override, bundled runtime paths,
    the application root/bin folder, or system PATH.
    """
    env_path = _env_binary_path(FFMPEG_ENV_VAR)
    if env_path:
        return env_path

    exe_name = "ffmpeg" + (".exe" if os.name == "nt" else "")
    candidates = [
        *_sibling_executable_candidates(exe_name),
        os.path.join(PROJECT_ROOT, exe_name),
        os.path.join(PROJECT_ROOT, "bin", exe_name),
        os.path.join(ENGINE_DIR, exe_name),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return os.path.abspath(c)

    which_path = shutil.which("ffmpeg")
    if which_path:
        return which_path

    return "ffmpeg"


@functools.lru_cache(maxsize=1)
def get_ffprobe_binary() -> str:
    """
    Finds FFprobe from an explicit override, next to the selected FFmpeg binary,
    bundled runtime paths, or system PATH.
    """
    env_path = _env_binary_path(FFPROBE_ENV_VAR)
    if env_path:
        return env_path

    probe_name = "ffprobe" + (".exe" if os.name == "nt" else "")
    ffmpeg_bin = get_ffmpeg_binary()
    if ffmpeg_bin and os.path.isabs(ffmpeg_bin):
        sibling = os.path.join(os.path.dirname(ffmpeg_bin), probe_name)
        if os.path.isfile(sibling):
            return os.path.abspath(sibling)
    for candidate in _sibling_executable_candidates(probe_name):
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    which_path = shutil.which("ffprobe")
    if which_path:
        return which_path
    return "ffprobe"


@functools.lru_cache(maxsize=1)
def get_node_binary() -> Optional[str]:
    """Finds Node.js executable next to FFmpeg, in application root, or system PATH."""
    ffmpeg_bin = get_ffmpeg_binary()
    if ffmpeg_bin and os.path.isfile(ffmpeg_bin):
        sibling = os.path.join(
            os.path.dirname(os.path.abspath(ffmpeg_bin)),
            "node" + (".exe" if os.name == "nt" else ""),
        )
        if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
            return os.path.abspath(sibling)

    candidate = os.path.join(PROJECT_ROOT, "bin", "node" + (".exe" if os.name == "nt" else ""))
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return os.path.abspath(candidate)

    which_path = shutil.which("node")
    if which_path:
        return which_path

    if os.name == "nt":
        candidates = [
            os.path.expandvars(r"%ProgramFiles%\nodejs\node.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\nodejs\node.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\node\node.exe"),
            os.path.expandvars(r"%APPDATA%\npm\node.exe"),
            os.path.expandvars(r"%USERPROFILE%\AppData\Local\hermes\node\node.exe"),
            r"C:\nodejs\node.exe",
            r"D:\nodejs\node.exe",
            r"D:\node.js\Node.js\node.exe",
        ]
        for c in candidates:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return os.path.abspath(c)
    else:
        home = os.path.expanduser("~")
        posix_candidates = [
            "/opt/homebrew/bin/node",
            "/usr/local/bin/node",
            "/usr/bin/node",
            "/opt/local/bin/node",
            os.path.join(home, ".nvm/current/bin/node"),
            os.path.join(home, ".volta/bin/node"),
            os.path.join(home, ".fnm/current/bin/node"),
            os.path.join(home, ".asdf/shims/node"),
        ]
        nvm_dir = os.path.join(home, ".nvm", "versions", "node")
        if os.path.isdir(nvm_dir):
            try:
                for ver in sorted(os.listdir(nvm_dir), reverse=True):
                    posix_candidates.append(os.path.join(nvm_dir, ver, "bin", "node"))
            except OSError:
                pass
        for c in posix_candidates:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return os.path.abspath(c)

    return None


@functools.lru_cache(maxsize=1)
def _detect_js_runtimes_config() -> dict:
    node_bin = get_node_binary()
    if node_bin:
        return {"node": {"path": node_bin}}
    home = os.path.expanduser("~")
    for name, extra_paths in (
        ("deno", ["/opt/homebrew/bin/deno", "/usr/local/bin/deno", os.path.join(home, ".deno/bin/deno")]),
        ("bun", ["/opt/homebrew/bin/bun", "/usr/local/bin/bun", os.path.join(home, ".bun/bin/bun")]),
    ):
        w = shutil.which(name)
        if w:
            return {name: {"path": w}}
        for p in extra_paths:
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return {name: {"path": os.path.abspath(p)}}
    return {"node": {"path": None}}


def get_js_runtimes_config() -> dict:
    """Detect an available JavaScript runtime (Node, Deno, Bun) for yt-dlp EJS challenges."""
    return {name: dict(cfg) for name, cfg in _detect_js_runtimes_config().items()}


get_js_runtimes_config.cache_clear = _detect_js_runtimes_config.cache_clear  # type: ignore[attr-defined]


def run_subprocess_binary(
    cmd: list[str],
    timeout: Optional[float] = None,
    capture_output: bool = True,
) -> tuple[int, str, str]:
    """Execute an external binary with platform-appropriate flags and clean output decoding."""
    import subprocess
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture_output else subprocess.DEVNULL,
            timeout=timeout,
            creationflags=creationflags,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
        stderr = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="replace") if exc.stdout else ""
        stderr = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else ""
        return -1, stdout, f"TimeoutExpired: {stderr}"


# ---------------------------------------------------------------------------
# Blender
# ---------------------------------------------------------------------------
# Blender is only needed for the RenderWare (DFF/TXD) conversion path and is
# optional: every resolver below returns None instead of raising when Blender
# is not installed, so the rest of JaneConverter keeps working.

BLENDER_ENV_VAR = "JANECONVERTER_BLENDER_PATH"
BLENDER_VERSION_TIMEOUT = 8.0
BLENDER_ADDON_TIMEOUT = 20.0
BLENDER_ADDON_PROBE_MARKER = "JCN_ADDONS_JSON:"
BLENDER_ADDON_PROBE_EXPRESSION = (
    "import bpy, json; "
    "print('" + BLENDER_ADDON_PROBE_MARKER + "' + json.dumps("
    "sorted({m.module for m in bpy.context.preferences.addons})))"
)
BLENDER_COMBINED_PROBE_MARKER = "JCN_BLENDER_INFO:"
BLENDER_COMBINED_PROBE_EXPRESSION = (
    "import bpy, json; "
    "print('" + BLENDER_COMBINED_PROBE_MARKER + "' + json.dumps({"
    "'version': getattr(bpy.app, 'version_string', ''), "
    "'addons': sorted({m.module for m in bpy.context.preferences.addons})}))"
)
# Addon modules Blender may expose for MMD (.pmx/.pmd) and DFF import/export.
BLENDER_MMD_ADDONS = (
    "mmd_tools",
    "bl_ext.blender_org.mmd_tools",
    "bl_ext.user_default.mmd_tools",
    "cats_blender_plugin",
)
BLENDER_DFF_ADDONS = (
    "io_scene_dragonff",
    "dragonff",
    "bl_ext.blender_org.io_scene_dragonff",
    "bl_ext.user_default.io_scene_dragonff",
)


def _blender_executable_names() -> tuple[str, ...]:
    """Executable file names Blender installs under, in lookup priority order."""
    if os.name == "nt":
        return ("blender.exe", "blender")
    return ("blender", "Blender")


def _is_executable_file(path: str) -> bool:
    """True when *path* is an existing executable file (existence only on Windows)."""
    if not path or not os.path.isfile(path):
        return False
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def _clean_binary_hint(value: Optional[str]) -> str:
    """Normalise a user-supplied binary path or folder hint."""
    if not value or not isinstance(value, str):
        return ""
    cleaned = value.strip().strip('"').strip("'")
    if not cleaned:
        return ""
    return os.path.expanduser(os.path.expandvars(cleaned))


def _resolve_blender_hint(value: Optional[str]) -> Optional[str]:
    """Resolve a file path, install folder, or macOS ``.app`` bundle to blender."""
    cleaned = _clean_binary_hint(value)
    if not cleaned:
        return None
    if os.path.isfile(cleaned):
        return os.path.abspath(cleaned) if _is_executable_file(cleaned) else None
    if not os.path.isdir(cleaned):
        return None
    for name in _blender_executable_names():
        candidate = os.path.join(cleaned, name)
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    # macOS application bundle: Blender.app/Contents/MacOS/Blender
    for nested in (
        os.path.join(cleaned, "Contents", "MacOS", "Blender"),
        os.path.join(cleaned, "blender.app", "Contents", "MacOS", "Blender"),
        os.path.join(cleaned, "Blender.app", "Contents", "MacOS", "Blender"),
    ):
        if _is_executable_file(nested):
            return os.path.abspath(nested)
    return None


def _parse_blender_version(text: str) -> str:
    """Extract a ``major.minor[.patch]`` version from ``blender --version`` output."""
    match = re.search(r"Blender\s+(\d+\.\d+(?:\.\d+)?)", text or "", re.IGNORECASE)
    if match:
        return match.group(1)
    fallback = re.search(r"(\d+\.\d+(?:\.\d+)?)", text or "")
    return fallback.group(1) if fallback else ""


def _version_sort_key(name: str) -> tuple[int, ...]:
    """Sort key that puts the newest Blender install directory first."""
    parts = tuple(int(chunk) for chunk in re.findall(r"\d+", name or "")[:3])
    return parts or (0,)


def _blender_install_roots() -> list[str]:
    """OS-specific directories that may contain Blender installations."""
    if os.name == "nt":
        roots = [
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Blender Foundation"),
            os.path.join(
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                "Blender Foundation",
            ),
            os.path.join(os.environ.get("ProgramW6432", r"C:\Program Files"), "Blender Foundation"),
        ]
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            roots.append(os.path.join(local_app_data, "Programs", "Blender Foundation"))
        return [root for root in roots if root and os.path.isdir(root)]

    if sys.platform == "darwin":
        home = os.path.expanduser("~")
        return [
            "/Applications",
            os.path.join(home, "Applications"),
            "/opt/homebrew/opt/blender",
        ]
    return []


def _bundled_blender_locations() -> list[str]:
    """Portable locations inside the JaneConverter install folder."""
    executable_names = _blender_executable_names()
    locations: list[str] = []
    for folder in ("blender", "bin"):
        for name in executable_names:
            locations.append(os.path.join(PROJECT_ROOT, folder, name))
    for name in executable_names:
        locations.append(os.path.join(PROJECT_ROOT, name))
    return locations


def _standard_blender_locations() -> list[str]:
    """Known system install locations, newest version first."""
    if os.name == "nt":
        found: list[str] = []
        for root in _blender_install_roots():
            try:
                entries = sorted(os.listdir(root), key=_version_sort_key, reverse=True)
            except OSError:
                continue
            for entry in entries:
                if not entry.lower().startswith("blender"):
                    continue
                for name in _blender_executable_names():
                    found.append(os.path.join(root, entry, name))
            for name in _blender_executable_names():
                found.append(os.path.join(root, name))
        return found

    if sys.platform == "darwin":
        return [
            "/Applications/Blender.app/Contents/MacOS/Blender",
            os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
            "/opt/homebrew/bin/blender",
        ]

    return [
        "/usr/bin/blender",
        "/snap/bin/blender",
        "/usr/local/bin/blender",
        "/opt/blender/blender",
        "/var/lib/flatpak/exports/bin/org.blender.Blender",
    ]


# Uninstall registry keys Windows records Blender installs under. A portable
# or custom-directory install (``D:\Programs\Blender``) never lands in
# ``Program Files``, so the registry is the only reliable pointer to it.
BLENDER_REGISTRY_KEYS = (
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
)


def _registry_value(winreg, key, name: str) -> str:
    """Read one string value from a registry key, or "" when absent."""
    try:
        value, _kind = winreg.QueryValueEx(key, name)
    except (OSError, ValueError):
        return ""
    return value.strip() if isinstance(value, str) else ""


def _blender_from_registry_entry(install_location: str, display_icon: str) -> Optional[str]:
    """Turn an uninstall entry's location fields into a Blender executable path."""
    candidates: list[str] = []

    location = install_location.strip().strip('"')
    if location:
        candidates.append(os.path.join(location, _blender_executable_names()[0]))

    icon = display_icon.strip().strip('"')
    if icon:
        # DisplayIcon is often "C:\path\blender.exe,0" or a bare .exe path.
        if "," in icon:
            icon = icon.rsplit(",", 1)[0].strip().strip('"')
        if icon.lower().endswith(".exe"):
            candidates.append(icon)
        elif os.path.isdir(icon):
            candidates.append(os.path.join(icon, _blender_executable_names()[0]))

    for candidate in candidates:
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)
    return None


def _registry_blender_locations() -> list[str]:
    """Blender executables recorded in the Windows uninstall registry.

    Returns an empty list on non-Windows platforms, when ``winreg`` is
    unavailable, or when the registry denies access, so the resolver never
    fails because of a locked-down hive.
    """
    if os.name != "nt":
        return []
    try:
        import winreg  # noqa: PLC0415 - Windows only, deliberately local
    except ImportError:
        return []

    hives = {
        "HKLM": getattr(winreg, "HKEY_LOCAL_MACHINE", None),
        "HKCU": getattr(winreg, "HKEY_CURRENT_USER", None),
    }
    key_read = getattr(winreg, "KEY_READ", 0)
    wow64_views = []
    for attribute in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        extra = getattr(winreg, attribute, 0)
        if extra:
            wow64_views.append(key_read | extra)
    default_views = wow64_views if wow64_views else [key_read]

    found: list[str] = []
    seen: set[str] = set()
    for hive_name, subkey in BLENDER_REGISTRY_KEYS:
        hive = hives.get(hive_name)
        if hive is None:
            continue
        views = [key_read] if "wow6432node" in subkey.lower() else default_views
        for access in views:
            try:
                with winreg.OpenKey(hive, subkey, 0, access) as root:
                    entry_count = winreg.QueryInfoKey(root)[0]
                    for index in range(entry_count):
                        try:
                            child_name = winreg.EnumKey(root, index)
                        except OSError:
                            continue
                        try:
                            with winreg.OpenKey(root, child_name, 0, access) as child:
                                display_name = _registry_value(winreg, child, "DisplayName")
                                if "blender" not in display_name.lower():
                                    continue
                                executable = _blender_from_registry_entry(
                                    _registry_value(winreg, child, "InstallLocation"),
                                    _registry_value(winreg, child, "DisplayIcon"),
                                )
                        except OSError:
                            continue
                        if executable and executable not in seen:
                            seen.add(executable)
                            found.append(executable)
            except (OSError, AttributeError):
                continue
    return found


def get_blender_binary(custom_path: Optional[str] = None) -> Optional[str]:
    """
    Resolve the Blender executable, or None when Blender is not installed.

    Resolution order: an explicit ``custom_path`` (file, install folder, or
    ``.app`` bundle), ``JANECONVERTER_BLENDER_PATH``, the portable bundled
    folders, ``PATH``, the standard OS install locations, then the Windows
    uninstall registry.
    """
    for hint in (custom_path, os.environ.get(BLENDER_ENV_VAR, "")):
        resolved = _resolve_blender_hint(hint)
        if resolved:
            return resolved

    for candidate in _bundled_blender_locations():
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)

    which_path = shutil.which("blender")
    if which_path:
        return which_path

    for candidate in _standard_blender_locations():
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)

    # Custom and portable Windows installs (for example D:\Programs\Blender)
    # are only discoverable through the uninstall registry.
    for candidate in _registry_blender_locations():
        if _is_executable_file(candidate):
            return os.path.abspath(candidate)

    # Last resort: a versioned Windows install that is not under the standard
    # roots, or an unpacked portable Blender folder.
    if os.name == "nt":
        patterns = [
            os.path.expandvars(r"%ProgramFiles%\Blender*\blender.exe"),
            os.path.expandvars(r"%ProgramFiles%\Blender Foundation\*\blender.exe"),
        ]
        for pattern in patterns:
            for candidate in sorted(glob.glob(pattern), key=_version_sort_key, reverse=True):
                if _is_executable_file(candidate):
                    return os.path.abspath(candidate)
    return None


def _blender_addon_config_dirs() -> list[str]:
    """Per-version Blender addon folders in the user configuration directory."""
    home = os.path.expanduser("~")
    if os.name == "nt":
        base = os.path.join(os.environ.get("APPDATA", ""), "Blender Foundation", "Blender")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support", "Blender")
    else:
        base = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "blender")
    if not base or not os.path.isdir(base):
        return []
    dirs: list[str] = []
    try:
        versions = sorted(os.listdir(base), key=_version_sort_key, reverse=True)
    except OSError:
        return []
    for version in versions:
        for relative in (
            os.path.join("scripts", "addons"),
            os.path.join("scripts", "addons_core"),
            "extensions",
        ):
            folder = os.path.join(base, version, relative)
            if os.path.isdir(folder):
                dirs.append(folder)
                # Blender 4.2+ extension repositories nest packages one level down.
                try:
                    for repo in os.listdir(folder):
                        nested = os.path.join(folder, repo)
                        if os.path.isdir(nested):
                            dirs.append(nested)
                except OSError:
                    continue
    return dirs


def _scan_blender_addon_folders() -> list[str]:
    """Fallback addon discovery when Blender cannot report enabled addons."""
    names: list[str] = []
    for folder in _blender_addon_config_dirs():
        try:
            names.extend(os.listdir(folder))
        except OSError:
            continue
    return names


def _query_blender_addons(blender_path: str) -> list[str]:
    """Ask Blender for its enabled addon module names, with a folder-scan fallback."""
    code, stdout, stderr = run_subprocess_binary(
        [blender_path, "--background", "-noaudio", "--python-expr", BLENDER_ADDON_PROBE_EXPRESSION],
        timeout=BLENDER_ADDON_TIMEOUT,
    )
    names: list[str] = []
    for line in f"{stdout}\n{stderr}".splitlines():
        index = line.find(BLENDER_ADDON_PROBE_MARKER)
        if index == -1:
            continue
        payload = line[index + len(BLENDER_ADDON_PROBE_MARKER):].strip()
        if not payload:
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, list):
            names.extend(str(item) for item in parsed)
    if names:
        return names
    return _scan_blender_addon_folders()


def _probe_blender_combined(blender_path: str) -> dict:
    """Probe version and enabled addons in a single Blender process.

    Returns a dict with ``returncode`` (int or None), ``output`` (combined
    stdout/stderr), ``parsed`` (bool: marker JSON was decoded), ``version``
    and ``addons`` (list or None when the marker was absent/unusable).
    """
    result: dict = {
        "returncode": None,
        "output": "",
        "parsed": False,
        "version": "",
        "addons": None,
    }
    try:
        code, stdout, stderr = run_subprocess_binary(
            [
                blender_path,
                "--background",
                "-noaudio",
                "--python-expr",
                BLENDER_COMBINED_PROBE_EXPRESSION,
            ],
            timeout=BLENDER_ADDON_TIMEOUT,
        )
    except OSError:
        return result
    combined = f"{stdout}\n{stderr}"
    result["returncode"] = code
    result["output"] = combined
    for line in combined.splitlines():
        index = line.find(BLENDER_COMBINED_PROBE_MARKER)
        if index == -1:
            continue
        payload = line[index + len(BLENDER_COMBINED_PROBE_MARKER):].strip()
        if not payload:
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(parsed, dict):
            continue
        result["parsed"] = True
        version = parsed.get("version")
        if isinstance(version, str):
            result["version"] = version
        addons = parsed.get("addons")
        if isinstance(addons, list):
            result["addons"] = [str(item) for item in addons]
        break
    return result


def _addon_present(addon_names: list[str], candidates: tuple[str, ...]) -> bool:
    """Match enabled addon module names against the known module aliases."""
    if not addon_names:
        return False
    candidate_set = {candidate.lower() for candidate in candidates}
    for name in addon_names:
        lowered = (name or "").lower().replace("-", "_")
        if any(candidate in lowered for candidate in candidate_set):
            return True
    return False


def detect_blender_info(custom_path: Optional[str] = None) -> dict:
    """
    Report whether Blender is usable and which RenderWare/MMD addons it has.

    Returns ``{"available": bool, "path": str, "version": str,
    "addons": {"mmd_tools": bool, "dragonff": bool}}`` and never raises when
    Blender is missing, broken, or too slow to answer.
    """
    info: dict = {
        "available": False,
        "path": "",
        "version": "",
        "addons": {"mmd_tools": False, "dragonff": False},
    }
    try:
        blender_path = get_blender_binary(custom_path)
    except OSError:
        return info
    if not blender_path:
        return info
    info["path"] = blender_path

    # Single-process probe: one Blender launch reports version + addons.
    probe = _probe_blender_combined(blender_path)
    addon_names: Optional[list[str]] = None
    version = ""
    if probe["parsed"]:
        info["available"] = True
        version = _parse_blender_version(probe["version"] or probe["output"])
        addon_names = probe["addons"]
    elif probe["returncode"] == 0:
        version = _parse_blender_version(probe["output"])
        if version:
            info["available"] = True

    if not info["available"]:
        # Fallback: combined probe could not confirm Blender runs.
        try:
            code, stdout, stderr = run_subprocess_binary(
                [blender_path, "--version"], timeout=BLENDER_VERSION_TIMEOUT
            )
        except OSError:
            return info
        version = _parse_blender_version(f"{stdout}\n{stderr}")
        if code != 0 and not version:
            return info
        info["available"] = True
        addon_names = None

    info["version"] = version

    if not addon_names:
        try:
            addon_names = _scan_blender_addon_folders()
        except (OSError, ValueError):
            addon_names = []
    info["addons"]["mmd_tools"] = _addon_present(addon_names, BLENDER_MMD_ADDONS)
    info["addons"]["dragonff"] = _addon_present(addon_names, BLENDER_DFF_ADDONS)
    return info

