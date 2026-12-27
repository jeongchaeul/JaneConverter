"""Runtime paths for the portable, project-local JaneConverter layout.

JaneConverter is distributed as a portable folder, so keeping its generated
data beside the application avoids filling the system drive and makes the
whole installation easy to back up or move. A user-supplied data directory
and a safe per-user fallback are still supported for protected locations.
"""

import os
import filecmp
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path


_source_root = Path(__file__).resolve().parents[2]
BASE_DIR = str(
    _source_root
    if (_source_root / "pyproject.toml").is_file()
    else Path(__file__).resolve().parents[1]
)
_local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
LEGACY_APP_DATA_DIR = os.path.join(_local_app_data, "JaneConverter") if _local_app_data else ""

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


_SANITIZE_BAD_CHARS_RE = re.compile(
    r'[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069<>:"/\\|?*]'
)


def sanitize_filename(filename: str) -> str:
    """
    Sanitize a filename to be safe across Windows, macOS, and Linux filesystems.

    1. Removes or replaces reserved characters (< > : " / \\ | ? * and ASCII controls).
    2. Strips trailing dots and spaces that cause Win32 filesystem path truncation or lockouts.
    3. Handles Windows reserved DOS device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9).
    4. Limits maximum stem length to prevent MAX_PATH or filesystem 255-byte overflows.
    5. Fallbacks to 'media' if the stem becomes completely empty.
    """
    if not filename or not isinstance(filename, str):
        return "media"

    # Normalize unicode (NFKC) to prevent combining character oddities
    filename = unicodedata.normalize("NFKC", filename)

    # Strip leading directory components if accidentally passed
    filename = os.path.basename(filename)

    # Separate stem and extension
    stem, ext = os.path.splitext(filename)

    # Replace forbidden Windows characters: < > : " / \ | ? * and ASCII/C1 controls
    stem = _SANITIZE_BAD_CHARS_RE.sub('_', stem)
    ext = _SANITIZE_BAD_CHARS_RE.sub('_', ext)

    # Strip trailing periods and whitespace from stem (Windows filesystem limitation)
    stem = stem.rstrip(". ").lstrip()
    if not stem:
        stem = "media"

    # Check for Windows reserved device names (e.g. aux.mp3, con.tar.mp3, com1.wav)
    if stem.upper().split(".")[0] in WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"

    # Limit stem length to 180 UTF-8 bytes so multi-byte scripts stay under 255-byte filesystem caps
    encoded = stem.encode("utf-8")
    if len(encoded) > 180:
        stem = encoded[:180].decode("utf-8", errors="ignore").rstrip(". ") or "media"

    return f"{stem}{ext}"


def clean_windows_path(path: str) -> str:
    """Strip extended-length Windows verbatim prefixes (\\\\?\\) for standard Win32/Explorer compatibility."""
    if not isinstance(path, str):
        return ""
    trimmed = path.strip()
    if trimmed.startswith("\\\\?\\UNC\\"):
        return "\\\\" + trimmed[8:]
    if trimmed.startswith("\\\\?\\"):
        return trimmed[4:]
    return trimmed


def ensure_extended_length_path(path: str) -> str:
    """
    On Windows, converts paths whose absolute form is 240+ chars to the Win32 extended-length
    syntax to bypass MAX_PATH (260 character) limits.
    """
    prefix = "\\\\?\\"
    unc_prefix = "\\\\?\\UNC\\"
    if os.name == "nt" and isinstance(path, str) and path:
        if path.startswith(prefix):
            return path
        norm = os.path.normpath(os.path.abspath(path))
        if len(norm) >= 240:
            if norm.startswith("\\\\"):
                return unc_prefix + norm[2:]
            if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
                return prefix + norm
    return path

_WRITABLE_CACHE: dict[str, bool] = {}

def _writable_directory(path: str) -> bool:
    """Return whether *path* can be created and written to."""
    clean = os.path.abspath(path)
    if clean in _WRITABLE_CACHE:
        return _WRITABLE_CACHE[clean]
    probe = None
    try:
        os.makedirs(ensure_extended_length_path(clean), exist_ok=True)
        # Use an exclusive, unique probe so a real user file named
        # ``.write-test`` can never be overwritten or deleted by startup.
        with tempfile.NamedTemporaryFile(
            prefix=".write-test-",
            suffix=".tmp",
            dir=clean,
            delete=False,
        ) as handle:
            probe = handle.name
            handle.write(b"JaneConverter write test\n")
        os.remove(probe)
        _WRITABLE_CACHE[clean] = True
        return True
    except OSError:
        if probe:
            try:
                os.remove(probe)
            except OSError:
                pass
        _WRITABLE_CACHE[clean] = False
        return False


def _unique_destination(path: str) -> str:
    """Return a non-existing path so a migration never overwrites data."""
    if not os.path.exists(path):
        return path
    stem, extension = os.path.splitext(path)
    counter = 1
    while True:
        candidate = f"{stem} (migrated {counter}){extension}"
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def _merge_entry(source: str, destination: str) -> None:
    """Move an entry, recursively merging directories when both exist."""
    if os.path.isdir(source) and not os.path.islink(source):
        if os.path.isdir(destination) and not os.path.islink(destination):
            with os.scandir(source) as children:
                for child in children:
                    _merge_entry(child.path, os.path.join(destination, child.name))
            os.rmdir(source)
            return
    if os.path.isfile(source) and os.path.isfile(destination):
        # A previous attempt may have copied the file but been unable to remove
        # the source because another process has it open. Remove the duplicate
        # source when it is identical instead of moving it as a migrated copy.
        if filecmp.cmp(source, destination, shallow=False):
            try:
                os.remove(source)
            except OSError:
                pass
            return
    shutil.move(source, _unique_destination(destination))


def _rewrite_legacy_destination(config_path: str, legacy_root: str, new_root: str) -> None:
    """Update a migrated settings file that still points to AppData."""
    try:
        import json

        with open(config_path, "r", encoding="utf-8") as settings_file:
            settings = json.load(settings_file)
        destination = settings.get("destination")
        old_converted = os.path.normcase(
            os.path.abspath(os.path.join(legacy_root, "converted"))
        )
        if isinstance(destination, str) and os.path.normcase(os.path.abspath(destination)) == old_converted:
            settings["destination"] = os.path.join(new_root, "converted")
            with open(config_path, "w", encoding="utf-8") as settings_file:
                json.dump(settings, settings_file, indent=2)
    except (OSError, ValueError, TypeError):
        # A malformed settings file should not prevent the application from launching.
        return


PROGRAM_FILE_NAMES = {
    "janeconverter.exe",
    "uninstall janeconverter.exe",
    "uninstall.exe",
    "resources",
    "_internal",
    "browser-extension",
    "license",
}


def migrate_legacy_app_data(legacy_root: str, new_root: str) -> bool:
    """Merge the old AppData store into the project-local store.

    Existing files are retained and conflicts receive a ``(migrated N)``
    suffix. The old root is removed only after every child has been moved.
    Returns ``True`` when anything was migrated.
    """
    if not legacy_root:
        return False
    legacy_root = os.path.abspath(legacy_root)
    new_root = os.path.abspath(new_root)
    if not os.path.isdir(legacy_root):
        return False
    if os.path.normcase(legacy_root) == os.path.normcase(new_root):
        return False
    if not _writable_directory(new_root):
        return False

    migrated = False
    with os.scandir(legacy_root) as entries:
        for entry in entries:
            name_lower = entry.name.lower()
            if name_lower in PROGRAM_FILE_NAMES or name_lower.endswith(".exe"):
                continue
            # The current portable settings win when both locations already have
            # a config file. This also avoids generating config (migrated N).json
            # when Windows has temporarily locked the legacy file.
            if entry.name == "config.json" and os.path.exists(os.path.join(new_root, entry.name)):
                continue
            try:
                _merge_entry(entry.path, os.path.join(new_root, entry.name))
                migrated = True
            except OSError:
                # Keep inaccessible legacy data in place and allow the app to use
                # the new default. A later launch can retry after permissions or
                # file locks have been resolved.
                continue

    config_path = os.path.join(new_root, "config.json")
    if os.path.isfile(config_path):
        _rewrite_legacy_destination(config_path, legacy_root, new_root)
    try:
        os.rmdir(legacy_root)
    except OSError:
        pass
    return migrated


def get_app_data_dir() -> str:
    configured = os.environ.get("JANECONVERTER_DATA_DIR", "").strip()
    if configured:
        return os.path.abspath(configured)

    # Portable installs keep exports, settings, logs, and scratch files beside
    # JaneConverter. This is the normal path and avoids silently consuming C:.
    if _writable_directory(BASE_DIR):
        return BASE_DIR

    # Protected install locations (for example Program Files) need a writable
    # per-user fallback. This keeps the application functional for consumers.
    app_data = os.environ.get("APPDATA", "").strip() or os.environ.get("LOCALAPPDATA", "").strip()
    if app_data:
        candidate = os.path.join(app_data, "JaneConverter")
        if _writable_directory(candidate):
            return candidate
    return os.path.join(tempfile.gettempdir(), "JaneConverter")


def get_temp_dir() -> str:
    """Return the active temporary scratch directory for staging operations."""
    configured = os.environ.get("JANECONVERTER_TEMP_DIR", "").strip()
    if configured:
        try:
            os.makedirs(configured, exist_ok=True)
            return os.path.abspath(configured)
        except OSError:
            pass
    fallback = os.path.join(APP_DATA_DIR, "temp")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def get_ytdlp_cache_dir() -> str:
    """Return the persistent yt-dlp cache directory for player JS and challenge reuse."""
    configured = os.environ.get("JANECONVERTER_CACHE_DIR", "").strip()
    if configured:
        try:
            os.makedirs(configured, exist_ok=True)
            return os.path.abspath(configured)
        except OSError:
            pass
    fallback = os.path.join(APP_DATA_DIR, "ytdlp_cache")
    try:
        os.makedirs(fallback, exist_ok=True)
    except OSError:
        pass
    return fallback


def initialize_app_data() -> None:
    """Validate the selected store and migrate legacy data during CLI startup."""
    if not _writable_directory(APP_DATA_DIR):
        if os.environ.get("JANECONVERTER_DATA_DIR", "").strip():
            raise OSError(f"JANECONVERTER_DATA_DIR is not writable: {APP_DATA_DIR}")
        raise OSError(f"JaneConverter's application data folder is not writable: {APP_DATA_DIR}")
    if not os.environ.get("JANECONVERTER_DATA_DIR", "").strip():
        migrate_legacy_app_data(LEGACY_APP_DATA_DIR, APP_DATA_DIR)


APP_DATA_DIR = get_app_data_dir()
DEFAULT_CONVERTED_DIR = os.path.join(APP_DATA_DIR, "converted")
DEFAULT_TEMP_DIR = get_temp_dir()
