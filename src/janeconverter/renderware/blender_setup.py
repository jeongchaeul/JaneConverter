"""
Install the Blender add-ons the RenderWare pipeline leans on.

The converter does not require any add-on (the native PMX/PMD/OBJ/STL parsers
cover the common cases), but two of them make the Blender backend much better:

* ``mmd_tools`` mirrors MMD's own physics/material model on import, which keeps
  PMX morphs and material groups intact.
* ``DragonFF`` (``DragonFF``) adds DFF/TXD import-export, useful when a model
  has to be inspected or round-tripped inside Blender.

Both ship as GitHub repositories rather than Blender extension packages, so a
plain ``addon_install`` of the release archive registers the wrong module: the
archive root is ``<repo>-<branch>/`` instead of a folder named after the add-on.
:func:`setup_blender_addons` therefore downloads the branch archive, repacks
only the real package directory (plus ``blender_manifest.toml`` when the repo
carries one) into a clean ``<module>.zip``, and then drives headless Blender to
install and enable it, falling back to a direct extraction into Blender's user
``scripts/addons`` folder when the operator refuses the zip. If the module still
will not import because Blender's Python lacks one of its dependencies (for
example ``opencc`` for ``mmd_tools``), the add-on's requirement list is pip
installed into Blender's own site-packages and the enable is retried.
Temporary files are always removed, and the returned payload is the camelCase
``RwAddonSetupResult`` shape the desktop bridge expects.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from typing import Optional

from ..binaries import detect_blender_info, get_blender_binary, run_subprocess_binary
from .converter import blender_info_payload

# Line prefix the headless install script prints its JSON report on.
ADDON_RESULT_MARKER = "JCN_ADDON_RESULT:"
DOWNLOAD_TIMEOUT = 180.0
INSTALL_TIMEOUT = 600.0
USER_AGENT = "JaneConverter-RenderWareAddonSetup/1.0"

MMD_TOOLS_URLS = (
    "https://github.com/MMD-Blender/blender_mmd_tools/archive/refs/heads/main.zip",
    "https://github.com/MMD-Blender/blender_mmd_tools/archive/refs/heads/master.zip",
)
DRAGONFF_URLS = (
    "https://github.com/Parik27/DragonFF/archive/refs/heads/master.zip",
    "https://github.com/Parik27/DragonFF/archive/refs/heads/main.zip",
)

# One entry per selectable add-on: the branch archives to try, the directory
# name Blender must register, and the module name it reports once enabled.
ADDON_SPECS: dict[str, dict] = {
    "mmd_tools": {
        "module": "mmd_tools",
        "package": "mmd_tools",
        "urls": MMD_TOOLS_URLS,
    },
    "dragonff": {
        "module": "DragonFF",
        "package": "DragonFF",
        "urls": DRAGONFF_URLS,
    },
}

DEFAULT_ADDONS = ("mmd_tools", "dragonff")

# Python packages an add-on imports at load time but Blender does not bundle.
# Keyed by the module name Blender's import error reports.
ADDON_PYTHON_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "opencc": ("opencc-python-reimplemented",),
}

_COPY_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".git", ".github", ".gitignore", ".gitattributes",
)

_INSTALL_SCRIPT = r'''
import bpy
import importlib
import json
import os
import re
import sys
import zipfile

MARKER = "__MARKER__"
REQUIREMENTS = __REQUIREMENTS__
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
zip_path, module = argv[0], argv[1]
report = {"module": module, "installed": False, "enabled": False, "notes": []}


def note(text):
    report["notes"].append(str(text))


def enable():
    try:
        bpy.ops.preferences.addon_enable(module=module)
        return True
    except Exception as exc:
        note("addon_enable failed: %s" % exc)
        return False


def pip_install(packages):
    """Install add-on python dependencies into Blender's own site-packages."""
    try:
        from pip._internal.cli.main import main as pip_main
    except Exception as exc:
        note("pip is unavailable: %s" % exc)
        return False
    targets = [
        path for path in sys.path
        if path.endswith("site-packages") and os.path.isdir(path)
    ]
    target = next((path for path in targets if os.access(path, os.W_OK)), "")
    args = [
        "install",
        "--no-input",
        "--disable-pip-version-check",
        "--no-warn-script-location",
    ] + list(packages)
    if target:
        args += ["--target", target]
    try:
        code = pip_main(args)
    except SystemExit as exc:
        code = exc.code
    except Exception as exc:
        note("pip install failed: %s" % exc)
        return False
    if code not in (0, None):
        note("pip install exited %s" % code)
        return False
    importlib.invalidate_caches()
    if target and target not in sys.path:
        sys.path.insert(0, target)
    note("installed python dependencies: %s" % ", ".join(packages))
    return True


def install_dependencies():
    """Resolve the modules Blender reported as missing, then retry the enable."""
    missing = []
    for text in report["notes"]:
        for name in re.findall(r"No module named '([^']+)'", text):
            if name not in missing:
                missing.append(name)
    if not missing:
        return False
    packages = []
    for name in missing:
        packages.extend(REQUIREMENTS.get(name) or [name])
    note("attempting dependencies for %s: %s" % (", ".join(missing), ", ".join(packages)))
    if not pip_install(packages):
        return False
    return enable()


try:
    bpy.ops.preferences.addon_install(filepath=zip_path, overwrite=True)
    report["installed"] = True
except Exception as exc:
    note("addon_install failed: %s" % exc)

report["enabled"] = enable()

if not report["enabled"]:
    # Blender 4.2+ prefers extensions, and 5.x can refuse a legacy zip outright.
    # Dropping the package straight into scripts/addons still registers it.
    try:
        target = bpy.utils.user_resource('SCRIPTS', path="addons", create=True)
        if target:
            os.makedirs(target, exist_ok=True)
            with zipfile.ZipFile(zip_path) as archive:
                archive.extractall(target)
            note("extracted the package into %s" % target)
            report["installed"] = True
            try:
                bpy.utils.refresh_script_paths()
            except Exception:
                pass
            report["enabled"] = enable()
        else:
            note("Blender reported no user scripts directory")
    except Exception as exc:
        note("manual extraction failed: %s" % exc)

if not report["enabled"]:
    report["enabled"] = install_dependencies()

if report["enabled"]:
    try:
        bpy.ops.wm.save_userpref()
        note("saved user preferences")
    except Exception as exc:
        note("save_userpref failed: %s" % exc)

print(MARKER + json.dumps(report))
'''


# --- download / repack helpers --------------------------------------------


def _download(url: str, destination: str) -> str:
    """Stream *url* into *destination* and return the local path."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
        with open(destination, "wb") as handle:
            shutil.copyfileobj(response, handle)
    if os.path.getsize(destination) <= 0:
        raise RuntimeError(f"{url} returned an empty archive")
    return destination


def _download_first(urls: tuple[str, ...], destination: str) -> str:
    """Try each branch archive in order and return the first one that lands."""
    problems: list[str] = []
    for url in urls:
        try:
            return _download(url, destination)
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            problems.append(f"{url}: {exc}")
            try:
                if os.path.isfile(destination):
                    os.unlink(destination)
            except OSError:
                pass
    raise RuntimeError("could not download the add-on archive (" + "; ".join(problems) + ")")


def _safe_extract(zip_path: str, destination: str) -> None:
    """Extract *zip_path* into *destination*, refusing entries that escape it."""
    root = os.path.abspath(destination)
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            target = os.path.abspath(os.path.join(root, member.filename))
            if target != root and not target.startswith(root + os.sep):
                continue
            archive.extract(member, root)


def _looks_like_addon(path: str) -> bool:
    """True when *path* holds a legacy ``__init__.py`` or an extension manifest."""
    return os.path.isfile(os.path.join(path, "__init__.py")) or os.path.isfile(
        os.path.join(path, "blender_manifest.toml")
    )


def _find_package_dir(root: str, package: str) -> str:
    """Locate the real add-on package directory inside an extracted archive."""
    entries = sorted(os.listdir(root)) if os.path.isdir(root) else []

    for name in entries:
        candidate = os.path.join(root, name)
        if os.path.isdir(candidate) and name.lower() == package.lower() and _looks_like_addon(candidate):
            return candidate

    for name in entries:
        nested = os.path.join(root, name)
        if not os.path.isdir(nested):
            continue
        candidate = os.path.join(nested, package)
        if os.path.isdir(candidate) and _looks_like_addon(candidate):
            return candidate
        # GitHub archives wrap the repo as "<repo>-<branch>/"; for DragonFF the
        # repository root *is* the add-on package.
        if _looks_like_addon(nested) and os.path.isfile(os.path.join(nested, "__init__.py")):
            return nested
    return ""


def _repack_package(package_dir: str, package_name: str, zip_path: str, staging: str) -> str:
    """Rewrite *package_dir* as ``<package_name>.zip`` with a clean top folder."""
    target = os.path.join(staging, package_name)
    if os.path.isdir(target):
        shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(package_dir, target, ignore=_COPY_IGNORE)

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder, _subdirs, filenames in os.walk(target):
            for filename in filenames:
                absolute = os.path.join(folder, filename)
                arcname = os.path.join(package_name, os.path.relpath(absolute, target))
                archive.write(absolute, arcname.replace(os.sep, "/"))
    return zip_path


def _prepare_addon_zip(spec: dict, work_dir: str) -> str:
    """Download, unpack and repack one add-on into an installable zip."""
    module = str(spec["module"])
    package = str(spec["package"])
    download_dir = os.path.join(work_dir, "download")
    extract_dir = os.path.join(work_dir, f"extract_{module}")
    staging_dir = os.path.join(work_dir, f"staging_{module}")
    for directory in (download_dir, extract_dir, staging_dir):
        os.makedirs(directory, exist_ok=True)

    archive = _download_first(tuple(spec["urls"]), os.path.join(download_dir, f"{module}.zip"))
    _safe_extract(archive, extract_dir)

    package_dir = _find_package_dir(extract_dir, package)
    if not package_dir:
        raise RuntimeError(
            f"the {module} archive holds no '{package}' package directory with an __init__.py"
        )

    return _repack_package(
        package_dir, package, os.path.join(staging_dir, f"{module}.zip"), staging_dir
    )


# --- headless install -----------------------------------------------------


def _write_install_script(work_dir: str) -> str:
    script_path = os.path.join(work_dir, "install_addon.py")
    script = (
        _INSTALL_SCRIPT.replace("__MARKER__", ADDON_RESULT_MARKER)
        .replace("__REQUIREMENTS__", repr(ADDON_PYTHON_REQUIREMENTS))
    )
    with open(script_path, "w", encoding="utf-8") as handle:
        handle.write(script)
    return script_path


def _parse_report(stdout: str, stderr: str) -> Optional[dict]:
    for line in f"{stdout}\n{stderr}".splitlines():
        index = line.find(ADDON_RESULT_MARKER)
        if index == -1:
            continue
        payload = line[index + len(ADDON_RESULT_MARKER):].strip()
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _install_addon_zip(
    blender_path: str, script_path: str, zip_path: str, module: str
) -> tuple[bool, list[str]]:
    """Run Blender headless to install and enable one repacked add-on zip."""
    argv = [
        blender_path,
        "--background",
        "--python",
        script_path,
        "--",
        zip_path,
        module,
    ]
    code, stdout, stderr = run_subprocess_binary(argv, timeout=INSTALL_TIMEOUT)
    report = _parse_report(stdout, stderr)
    if report is None:
        detail = [line.strip() for line in f"{stderr}\n{stdout}".splitlines() if line.strip()]
        tail = detail[-1] if detail else "no output"
        return False, [f"Blender exited {code} without reporting on {module}: {tail}"]

    notes = [str(note) for note in report.get("notes") or []]
    if report.get("enabled"):
        # Either addon_install or the direct-extraction fallback registered it.
        return True, notes
    if not notes:
        notes.append(f"Blender did not enable the {module} module")
    return False, notes


# --- public entry point ---------------------------------------------------


def setup_blender_addons(
    blender_path: Optional[str] = None,
    addons: tuple[str, ...] = DEFAULT_ADDONS,
) -> dict:
    """Install and enable the requested Blender add-ons for the RW pipeline.

    ``addons`` accepts ``"mmd_tools"`` and ``"dragonff"``. Returns the
    camelCase ``RwAddonSetupResult`` payload:

    ``{"success": bool, "installed": list[str], "errors": list[str],
    "message": str, "blender": RwBlenderInfo}``.

    Never raises: a missing Blender, a download failure, or a refused install
    is reported in ``errors`` with the refreshed Blender info attached.
    """
    try:
        resolved = get_blender_binary(blender_path)
    except OSError:
        resolved = None
    if not resolved:
        message = "Blender executable not found."
        return {
            "success": False,
            "installed": [],
            "errors": [message],
            "message": message,
            "blender": blender_info_payload(detect_blender_info(blender_path)),
        }

    requested: list[str] = []
    errors: list[str] = []
    installed: list[str] = []
    for raw in addons or ():
        key = str(raw or "").strip().lower()
        if key in ADDON_SPECS:
            if key not in requested:
                requested.append(key)
        else:
            errors.append(
                f"unknown add-on {raw!r}; supported: {', '.join(sorted(ADDON_SPECS))}"
            )

    work_dir = tempfile.mkdtemp(prefix="janeconverter-blender-addons-")
    try:
        script_path = _write_install_script(work_dir)
        for key in requested:
            spec = ADDON_SPECS[key]
            module = str(spec["module"])
            try:
                zip_path = _prepare_addon_zip(spec, work_dir)
            except (RuntimeError, OSError, zipfile.BadZipFile) as exc:
                errors.append(f"{module}: {exc}")
                continue
            try:
                ok, notes = _install_addon_zip(resolved, script_path, zip_path, module)
            except OSError as exc:
                errors.append(f"{module}: Blender could not start: {exc}")
                continue
            if ok:
                installed.append(module)
            else:
                errors.append(f"{module}: " + "; ".join(notes))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    info = detect_blender_info(blender_path)
    success = not errors and bool(installed) and len(installed) == len(requested)

    if success:
        message = f"Installed and enabled {', '.join(installed)} in {os.path.basename(resolved)}."
    elif installed:
        message = (
            f"Installed {', '.join(installed)}; "
            f"{len(errors)} problem(s) reported for the remaining add-ons."
        )
    elif errors:
        message = errors[0]
    else:
        message = "No add-ons were requested."

    return {
        "success": success,
        "installed": installed,
        "errors": errors,
        "message": message,
        "blender": blender_info_payload(info),
    }
