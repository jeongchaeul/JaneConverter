"""
Convert arbitrary 3D assets into a GTA San Andreas ``.dff`` + ``.txd`` pair.

Two backends feed one packing pipeline:

* **Blender** (headless, ``--background --factory-startup``) handles every
  format the pure-Python parsers cannot read (``.fbx``, ``.glb``, ``.gltf``,
  ``.dae``, ``.ply``, ``.blend``, ``.x3d``) and is the preferred path for
  ``.obj``/``.stl`` because its importer normalises UV seams and material
  slots far better than a hand written parser.
* **Native** parsers cover ``.obj``, ``.stl``, ``.pmx`` and ``.pmd`` with no
  external dependency, which is what makes the pipeline work on a machine
  without Blender and gives MMD models a fallback when ``mmd_tools`` is
  missing.

Failures cascade instead of aborting: a Blender import that dies on a
malformed ``.obj`` drops to the native parser, and an MMD model without
``mmd_tools`` goes straight to the native PMX/PMD readers.

Every material gets a texture. When the source has no image on disk a 64x64
swatch is synthesised from the material's diffuse colour, so the dictionary
always holds a texture the material names resolve to and the model never
renders untextured white in game.
"""

from __future__ import annotations

import array
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
import zipfile
from functools import lru_cache
from typing import Optional

from PIL import Image, ImageFile

from ..binaries import detect_blender_info, get_blender_binary, run_subprocess_binary
from ..paths import DEFAULT_CONVERTED_DIR
from .blender_script import materialize_blender_script
from .constants import (
    ARCHIVE_3D_INPUT_EXTENSIONS,
    DEFAULT_RW_PRESET,
    MAX_TEX_NAME_LEN,
    MODEL_3D_INPUT_EXTENSIONS,
    NATIVE_PARSE_EXTENSIONS,
    SUPPORTED_3D_INPUT_EXTENSIONS,
    get_rw_preset,
)
from .dff_writer import estimate_dff_size_bytes, write_dff_with_budget
from .mesh_parsers import MeshParseError, parse_3d_file_native
from .models import MeshData, MeshMaterial, RwConvertResult
from .dxt import _meaningful_alpha
from .txd_writer import estimate_txd_size_bytes, sanitize_rw_name, write_txd_with_budget
from .verifier import verify_rw_pair

# Hard floor for a budget so a tiny max_size_mb still emits a writable pair.
MIN_SIZE_BYTES = 65536
# Side length of the solid swatch synthesised for an untextured material.
SWATCH_SIZE = 64
# Share of the pair budget the dictionary may claim before the mesh starts
# giving up geometry. The mesh keeps the rest, 55 percent of a full budget.
TXD_BUDGET_SHARE = 0.45
# Texture resolution ladder ``write_txd_with_budget`` walks, highest first.
TXD_LADDER = (1024, 512, 256, 128, 64)
# Headroom added to a chosen rung so 4 byte padding and an alpha threshold flip
# after resizing can never push the written dictionary past its reserve.
TXD_RESERVE_HEADROOM = 4096
# Blender's importer can take a while on dense scans and 4K texture sets.
BLENDER_EXTRACT_TIMEOUT = 900.0

MMD_EXTENSIONS = (".pmx", ".pmd")
BLENDER_REQUIRED_EXTENSIONS = (".fbx", ".glb", ".gltf", ".dae", ".ply", ".blend", ".x3d")

# A damaged image can make any Pillow plugin raise anything from OSError to
# struct.error or a zlib error, so every Exception is treated as a decode
# failure and falls back to a colour swatch instead of aborting the convert.
_TEXTURE_DECODE_ERRORS = (Exception,)


class RwConvertError(RuntimeError):
    """Raised for a conversion the pipeline cannot complete."""


# --- payload decoding -----------------------------------------------------


def _clamp_byte(value, fallback: int = 255) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    if number < 0:
        return 0
    if number > 255:
        return 255
    return number


def _payload_color(raw, default=(255, 255, 255, 255)) -> tuple[int, int, int, int]:
    """Normalise a material colour, accepting 0..1 floats or 0..255 integers."""
    if not raw:
        return default
    try:
        values = [float(component) for component in raw][:4]
    except (TypeError, ValueError):
        return default
    if len(values) == 3:
        values.append(1.0)
    if len(values) < 4:
        return default
    # Blender and MTL exporters both emit 0..1; MTL diffuse is also 0..1 but a
    # hand-written file may use 0..255. Any component above 1.5 means 0..255.
    if max(values) <= 1.5:
        return tuple(_clamp_byte(component * 255) for component in values)  # type: ignore[return-value]
    return tuple(_clamp_byte(component) for component in values)  # type: ignore[return-value]


def mesh_from_payload(payload: dict, fallback_name: str = "mesh") -> MeshData:
    """Build a :class:`MeshData` from the JSON Blender's extractor writes."""
    if not isinstance(payload, dict):
        raise RwConvertError("Blender returned no mesh payload")

    vertices = [
        (float(v[0]), float(v[1]), float(v[2]))
        for v in payload.get("vertices") or []
        if isinstance(v, (list, tuple)) and len(v) >= 3
    ]
    if not vertices:
        raise RwConvertError("Blender extracted no vertices from the source asset")

    raw_normals = payload.get("normals") or []
    normals = [
        (float(n[0]), float(n[1]), float(n[2]))
        for n in raw_normals
        if isinstance(n, (list, tuple)) and len(n) >= 3
    ]
    raw_uvs = payload.get("uvs") or []
    uvs = [
        (float(uv[0]), float(uv[1]))
        for uv in raw_uvs
        if isinstance(uv, (list, tuple)) and len(uv) >= 2
    ]

    faces: list[tuple[int, int, int, int]] = []
    for face in payload.get("faces") or []:
        if not isinstance(face, (list, tuple)) or len(face) < 3:
            continue
        try:
            v0, v1, v2 = int(face[0]), int(face[1]), int(face[2])
        except (TypeError, ValueError):
            continue
        material = int(face[3]) if len(face) > 3 else 0
        if not (0 <= v0 < len(vertices) and 0 <= v1 < len(vertices) and 0 <= v2 < len(vertices)):
            continue
        faces.append((v0, v1, v2, material))
    if not faces:
        raise RwConvertError("Blender extracted no triangles from the source asset")

    materials: list[MeshMaterial] = []
    for index, raw in enumerate(payload.get("materials") or []):
        if not isinstance(raw, dict):
            continue
        materials.append(
            MeshMaterial(
                name=str(raw.get("name") or f"material_{index}"),
                texture_name=str(raw.get("texture_name") or ""),
                texture_path=str(raw.get("texture_path") or ""),
                color=_payload_color(raw.get("color")),
            )
        )
    if not materials:
        materials = [MeshMaterial(name="material_0")]

    material_slots = len(materials)
    faces = [
        (v0, v1, v2, material if 0 <= material < material_slots else 0)
        for v0, v1, v2, material in faces
    ]

    return MeshData(
        name=str(payload.get("name") or fallback_name),
        vertices=vertices,
        normals=normals if len(normals) == len(vertices) else [],
        uvs=uvs if len(uvs) == len(vertices) else [],
        faces=faces,
        materials=materials,
    )


# --- Blender backend ------------------------------------------------------


def _case_insensitive_file(directory: str, basename: str) -> str:
    """Return ``directory/basename`` matched case-insensitively, or ``""``."""
    wanted = basename.lower()
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.lower() != wanted:
                    continue
                try:
                    if entry.is_file():
                        return entry.path
                except OSError:
                    continue
    except OSError:
        return ""
    return ""


# Texture folders converted models commonly keep their images in, matched
# case insensitively against the model directory and its parent.
_TEXTURE_SUBDIRECTORIES = (
    "tex",
    "textures",
    "texture",
    "images",
    "img",
    "maps",
    "materials",
    "mat",
    "テクスチャ",
)
_TEXTURE_SUBDIRECTORY_FOLDS = frozenset(name.casefold() for name in _TEXTURE_SUBDIRECTORIES)

# Image extensions a texture stem may be stored under, in preference order.
_TEXTURE_EXTENSION_PREFERENCE = (
    ".png",
    ".tga",
    ".bmp",
    ".jpg",
    ".jpeg",
    ".webp",
    ".dds",
    ".tif",
    ".tiff",
    ".psd",
    ".gif",
    ".spa",
    ".sph",
)
# Sphere maps share the extension list but never stand in for a diffuse map.
_BASE_IMAGE_EXTENSIONS = frozenset(_TEXTURE_EXTENSION_PREFERENCE) - {".spa", ".sph"}
_BASE_IMAGE_PREFERENCE = tuple(
    extension
    for extension in _TEXTURE_EXTENSION_PREFERENCE
    if extension in _BASE_IMAGE_EXTENSIONS
)

# Depth the recursive index walks below each search root. MMD archives nest
# tex/face/Face.png, which is depth 2, so four levels cover every layout seen.
_TEXTURE_INDEX_DEPTH = 4
_TEXTURE_INDEX_CACHE_LIMIT = 16

# A drive letter or a UNC root, which POSIX does not consider absolute.
_WINDOWS_ABSOLUTE_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//)")
_QUOTE_CHARS = "\"'"
# $VAR, ${VAR} and %VAR% spellings, so a reference written on either platform
# expands even when the host's os.path.expandvars only knows one form.
_ENV_VAR_RE = re.compile(
    r"\$(?:\{(?P<braced>[^}]+)\}|(?P<plain>[A-Za-z_][A-Za-z0-9_]*))"
    r"|%(?P<percent>[A-Za-z_][A-Za-z0-9_]*)%"
)
# Zips of Japanese models unzipped on Linux without "-O cp932" turn CP932 bytes
# into CP437/Latin-1/CP1252 mojibake, so both directions have to be tried.
_MOJIBAKE_WRONG_ENCODINGS = ("cp437", "latin-1", "cp1252")
_MOJIBAKE_RIGHT_ENCODINGS = ("cp932", "utf-8")


@lru_cache(maxsize=8192)
def _fold_name(text: str) -> str:
    """Case and Unicode-normalisation insensitive key for a file name."""
    return unicodedata.normalize("NFC", text).casefold()


@lru_cache(maxsize=8192)
def _mojibake_variants(text: str) -> tuple[str, ...]:
    """Every spelling of ``text`` a mis-decoded archive could have produced."""
    variants: set[str] = {text}
    for target in _MOJIBAKE_RIGHT_ENCODINGS:
        try:
            raw = text.encode(target)
        except (UnicodeEncodeError, LookupError):
            continue
        for source in _MOJIBAKE_WRONG_ENCODINGS:
            try:
                variants.add(raw.decode(source))
            except (UnicodeDecodeError, LookupError):
                continue
    for source in _MOJIBAKE_WRONG_ENCODINGS:
        try:
            raw = text.encode(source)
        except (UnicodeEncodeError, LookupError):
            continue
        for target in _MOJIBAKE_RIGHT_ENCODINGS:
            try:
                variants.add(raw.decode(target))
            except (UnicodeDecodeError, LookupError):
                continue
    variants.discard("")
    return tuple(sorted(variants, key=lambda value: (_fold_name(value), value)))


def _suffix_keys(text: str) -> tuple[str, ...]:
    """Folded spelling keys for ``text``: itself first, then mojibake repairs."""
    keys: list[str] = []
    first = _fold_name(text) if text else ""
    if first:
        keys.append(first)
    for variant in _mojibake_variants(text):
        key = _fold_name(variant)
        if key and key not in keys:
            keys.append(key)
    return tuple(keys)


def _preferred_base_texture(parts: list[str]) -> str:
    """Pick the diffuse image out of PMD's ``face.bmp*toon.sph`` pairs."""
    for part in parts:
        if os.path.splitext(part)[1].casefold() in _BASE_IMAGE_EXTENSIONS:
            return part
    return parts[0]


def _clean_texture_reference(raw) -> str:
    """Strip quoting, NUL padding and PMD sphere syntax from a reference."""
    text = str(raw or "")
    if not text:
        return ""
    text = text.replace("\x00", "").strip()
    for _ in range(4):
        if len(text) >= 2 and text[0] == text[-1] and text[0] in _QUOTE_CHARS:
            text = text[1:-1].strip()
            continue
        break
    if not text:
        return ""
    if "*" in text:
        parts = [part.strip().strip(_QUOTE_CHARS) for part in text.split("*")]
        parts = [part for part in parts if part]
        if parts:
            text = _preferred_base_texture(parts)
    try:
        if "~" in text:
            text = os.path.expanduser(text)
        if "$" in text or "%" in text:
            text = _ENV_VAR_RE.sub(
                lambda match: os.environ.get(
                    match.group("braced")
                    or match.group("plain")
                    or match.group("percent")
                    or "",
                    match.group(0),
                ),
                text,
            )
    except (OSError, ValueError):
        pass
    return text.replace("\x00", "").strip()


def _relative_tail(text: str) -> str:
    """Reduce any absolute spelling to the part below its drive or root."""
    candidate = text.replace("\\", "/")
    candidate = re.sub(r"^[A-Za-z]:", "", candidate)
    return candidate.lstrip("/").replace("/", os.sep)


def _split_reference(text: str) -> tuple[str, str, str]:
    """Return ``(tail, basename, stem)`` for a cleaned texture reference."""
    native = text.replace("\\", os.sep).replace("/", os.sep)
    absolute = os.path.isabs(native) or bool(_WINDOWS_ABSOLUTE_RE.match(text))
    tail = _relative_tail(native) if absolute else native
    prefix = os.curdir + os.sep
    while tail.startswith(prefix):
        tail = tail[len(prefix) :]
    basename = os.path.basename(tail)
    stem = os.path.splitext(basename)[0]
    return tail, basename, stem


def _texture_subdirectories(directory: str) -> list[str]:
    """Immediate texture folders of ``directory``, name ordered."""
    found: list[str] = []
    try:
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda entry: (entry.name.casefold(), entry.name))
    except OSError:
        return found
    for entry in ordered:
        if entry.name.casefold() not in _TEXTURE_SUBDIRECTORY_FOLDS:
            continue
        try:
            if entry.is_dir():
                found.append(entry.path)
        except OSError:
            continue
    return found


def _iter_files_breadth_first(root: str, max_depth: int) -> list[str]:
    """Files under ``root``, shallow level first, each level name sorted."""
    found: list[str] = []
    visited: set[str] = set()
    level: list[tuple[str, int]] = [(os.path.abspath(root), 0)]
    while level:
        next_level: list[tuple[str, int]] = []
        for directory, depth in level:
            try:
                real = os.path.realpath(directory)
            except OSError:
                real = directory
            if real in visited:
                continue
            visited.add(real)
            try:
                with os.scandir(directory) as entries:
                    ordered = sorted(
                        entries, key=lambda entry: (entry.name.casefold(), entry.name)
                    )
            except OSError:
                continue
            for entry in ordered:
                try:
                    if entry.is_dir():
                        if depth < max_depth:
                            next_level.append((entry.path, depth + 1))
                        continue
                    if entry.is_file():
                        found.append(entry.path)
                except OSError:
                    continue
        level = next_level
    return found


class _TextureDirIndex:
    """Deterministic, shallow-first index of the images shipped with a model."""

    __slots__ = ("roots", "per_root", "by_name", "by_stem", "files", "resolved")

    def __init__(self) -> None:
        self.roots: list[str] = []
        self.per_root: dict[str, dict[str, str]] = {}
        self.by_name: dict[str, list[str]] = {}
        self.by_stem: dict[str, list[str]] = {}
        self.files: list[tuple[str, str, str, str]] = []
        self.resolved: dict[str, str] = {}

    def add_root(self, root: str, depth: int = _TEXTURE_INDEX_DEPTH) -> None:
        try:
            root = os.path.abspath(root)
        except (OSError, ValueError):
            return
        if not root or root in self.per_root:
            return
        self.roots.append(root)
        rel_map: dict[str, str] = {}
        self.per_root[root] = rel_map
        for path in _iter_files_breadth_first(root, depth):
            try:
                relative = os.path.relpath(path, root)
            except (OSError, ValueError):
                continue
            name = os.path.basename(path)
            rel_key = _fold_name(relative.replace(os.sep, "/"))
            name_key = _fold_name(name)
            stem_key = _fold_name(os.path.splitext(name)[0])
            rel_map.setdefault(rel_key, path)
            bucket = self.by_name.setdefault(name_key, [])
            if path not in bucket:
                bucket.append(path)
            stem_bucket = self.by_stem.setdefault(stem_key, [])
            if path not in stem_bucket:
                stem_bucket.append(path)
            self.files.append((rel_key, name_key, stem_key, path))


_DIR_INDEX_CACHE: dict[tuple, _TextureDirIndex] = {}


def _dir_stamp(directory: str) -> tuple[int, int]:
    """``(entry count, newest mtime ns)`` so a cached index can be invalidated."""
    try:
        with os.scandir(directory) as entries:
            count = 0
            newest = 0
            for entry in entries:
                count += 1
                try:
                    newest = max(newest, entry.stat(follow_symlinks=False).st_mtime_ns)
                except OSError:
                    continue
        return count, newest
    except OSError:
        return 0, 0


def _texture_index_roots(base_abs: str) -> tuple[tuple[str, int], ...]:
    """``(root, depth)`` pairs the resolver searches, in priority order."""
    planned: list[tuple[str, int]] = []

    def plan(root: str, depth: int) -> None:
        if not root:
            return
        try:
            root = os.path.abspath(root)
        except (OSError, ValueError):
            return
        if not root or any(existing == root for existing, _depth in planned):
            return
        if not os.path.isdir(root):
            return
        planned.append((root, depth))

    plan(base_abs, _TEXTURE_INDEX_DEPTH)
    parent = os.path.dirname(base_abs) if base_abs else ""
    if parent:
        plan(parent, 0)
        for subdirectory in _texture_subdirectories(parent):
            plan(subdirectory, _TEXTURE_INDEX_DEPTH)
    grandparent = os.path.dirname(parent) if parent else ""
    if grandparent:
        plan(grandparent, 0)
    return tuple(planned)


def _get_texture_dir_index(base_abs: str) -> _TextureDirIndex:
    """Cached index of ``base_abs`` plus the texture folders around it."""
    roots = _texture_index_roots(base_abs)
    signature = (roots, tuple((root,) + _dir_stamp(root) for root, _depth in roots))
    cached = _DIR_INDEX_CACHE.get(signature)
    if cached is not None:
        return cached
    index = _TextureDirIndex()
    for root, depth in roots:
        index.add_root(root, depth)
    if len(_DIR_INDEX_CACHE) >= _TEXTURE_INDEX_CACHE_LIMIT:
        _DIR_INDEX_CACHE.pop(next(iter(_DIR_INDEX_CACHE)))
    _DIR_INDEX_CACHE[signature] = index
    return index


def _exact_lookup_directories(base_abs: str) -> tuple[str, ...]:
    """Directories an exact relative reference may be joined against."""
    directories: list[str] = []
    for root in (base_abs, os.path.dirname(base_abs), os.path.dirname(os.path.dirname(base_abs))):
        if not root:
            continue
        try:
            root = os.path.abspath(root)
        except (OSError, ValueError):
            continue
        if root in directories or not os.path.isdir(root):
            continue
        directories.append(root)
        for subdirectory in _texture_subdirectories(root):
            if subdirectory not in directories:
                directories.append(subdirectory)
    return tuple(directories)


def _lookup_relative(index: _TextureDirIndex, tail: str) -> str:
    """Case/Unicode/mojibake insensitive relative path suffix match."""
    normalized = tail.replace("\\", "/").replace(os.sep, "/")
    keys = _suffix_keys(normalized)
    if not keys:
        return ""
    # Spellings are ranked before files: an exact reference always wins over
    # an unrelated file that happens to match a mojibake repair.
    for key in keys:
        for rel_key, _name_key, _stem_key, path in index.files:
            if rel_key == key or rel_key.endswith("/" + key):
                return path
    return ""


def _lookup_basename(index: _TextureDirIndex, basename: str) -> str:
    """Case/Unicode/mojibake insensitive file name match."""
    for key in _suffix_keys(basename):
        bucket = index.by_name.get(key)
        if bucket:
            return bucket[0]
    return ""


def _lookup_stem(index: _TextureDirIndex, stem: str) -> str:
    """Same stem under another image extension, preferred extension first."""
    if not stem:
        return ""
    for key in _suffix_keys(stem):
        bucket = index.by_stem.get(key)
        if not bucket:
            continue
        for extension in _BASE_IMAGE_PREFERENCE:
            for path in bucket:
                if os.path.splitext(path)[1].casefold() == extension:
                    return path
    return ""


def _canonical_disk_spelling(path: str) -> str:
    """Return ``path`` spelled with the names the filesystem actually stores.

    A case or Unicode-normalisation insensitive filesystem (APFS, NTFS, HFS+)
    reports a reference whose spelling differs from the stored entry as an
    existing file. The writers, the inspector and the tests compare resolved
    texture paths literally, so every hit is mapped back onto the on-disk
    entry names instead of the spelling the reference used.
    """
    try:
        absolute = os.path.abspath(path)
    except (OSError, ValueError):
        return path
    drive, rest = os.path.splitdrive(absolute)
    if drive:
        current = drive + os.sep
    elif absolute.startswith(os.sep):
        current = os.sep
    else:
        current = ""
    for part in [segment for segment in rest.split(os.sep) if segment]:
        try:
            names = [entry.name for entry in os.scandir(current or os.curdir)]
        except OSError:
            return absolute
        if part in names:
            current = os.path.join(current, part) if current else part
            continue
        folded = _fold_name(part)
        match = next((name for name in names if _fold_name(name) == folded), None)
        if match is None:
            return absolute
        current = os.path.join(current, match) if current else match
    return current or absolute


def _resolve_source_path(
    raw: str, base_dir: str, *, _dir_index: Optional[_TextureDirIndex] = None
) -> str:
    """Resolve a texture reference as written by a .mtl, .pmx, .pmd or Blender.

    ``raw`` is cleaned first (quotes, NUL padding, ``~`` and environment vars,
    PMD's ``face.bmp*toon.sph`` sphere syntax) and an absolute spelling that
    does not exist is reduced to its relative tail, so a ``C:\\Users\\...``
    reference still lands on the ``face.png`` shipped next to the model.
    Lookups run shallow first: exact relative path, case/Unicode-insensitive
    suffix, basename, CP932 mojibake repair for Japanese zips unzipped without
    ``-O cp932``, and finally the same stem under another image extension.
    """
    text = _clean_texture_reference(raw)
    if not text:
        return ""
    try:
        # An empty base directory must never turn into the process CWD: a
        # stray image in the working directory is not part of the model.
        base_abs = os.path.abspath(base_dir) if base_dir else ""
    except (OSError, ValueError):
        base_abs = ""

    index = _dir_index if _dir_index is not None else _get_texture_dir_index(base_abs)
    cached = index.resolved.get(text)
    if cached is not None:
        return cached

    # An absolute path that really exists (Blender exports and hand written
    # .mtl files carry them) is used as written. When it does not exist, the
    # path is reduced to its relative tail below instead of giving up: a
    # Windows drive or UNC reference authored on another machine still lands
    # on the image shipped beside the model.
    native = text.replace("\\", os.sep).replace("/", os.sep)
    if os.path.isabs(native) or _WINDOWS_ABSOLUTE_RE.match(text):
        try:
            if os.path.isfile(native):
                hit = _canonical_disk_spelling(native)
                index.resolved[text] = hit
                return hit
        except (OSError, ValueError):
            pass

    tail, basename, stem = _split_reference(text)

    hit = ""
    for directory in _exact_lookup_directories(base_abs):
        for relative in (tail, basename):
            if not relative:
                continue
            candidate = os.path.join(directory, relative)
            try:
                if os.path.isfile(candidate):
                    hit = _canonical_disk_spelling(candidate)
                    break
            except (OSError, ValueError):
                continue
        if hit:
            break

    if not hit:
        hit = _lookup_relative(index, tail)
    if not hit:
        hit = _lookup_basename(index, basename)
    if not hit:
        hit = _lookup_stem(index, stem)

    index.resolved[text] = hit
    return hit


def _run_blender_extraction(blender_path: str, input_path: str, work_dir: str) -> dict:
    """Run the headless Blender extractor and return its MeshData payload."""
    # A packaged engine carries the extractor as ``blender_script.src``; it is
    # materialised into ``work_dir`` (removed with it) so Blender always runs a
    # real ``.py`` file.
    script = materialize_blender_script(work_dir)
    if not os.path.isfile(script):
        raise RwConvertError(f"Blender extractor script is missing: {script}")

    out_json = os.path.join(work_dir, "mesh.json")
    tex_dir = os.path.join(work_dir, "textures")
    argv = [
        blender_path,
        "--background",
        "--factory-startup",
        "--python",
        script,
        "--",
        "--input",
        input_path,
        "--out-json",
        out_json,
        "--tex-dir",
        tex_dir,
    ]
    code, stdout, stderr = run_subprocess_binary(argv, timeout=BLENDER_EXTRACT_TIMEOUT)
    if code != 0:
        detail = [line for line in (stderr or stdout).splitlines() if line.strip()]
        raise RwConvertError(
            f"Blender exited {code}" + (f": {detail[-1].strip()}" if detail else "")
        )
    if not os.path.isfile(out_json):
        raise RwConvertError("Blender produced no mesh JSON")
    try:
        with open(out_json, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise RwConvertError(f"Blender mesh JSON is unreadable: {exc}") from exc


# --- texture handling -----------------------------------------------------


def _alloc_texture_name(source: str, used: set[str]) -> str:
    """Sanitized, collision free RenderWare texture name registered in ``used``.

    The name is written back onto the material so the ``.dff`` material and the
    ``.txd`` entry always agree, which is what stops SA rendering the surface
    untextured.
    """
    base = sanitize_rw_name(source)
    candidate = base
    counter = 1
    while candidate.lower() in used:
        suffix = f"_{counter}"
        candidate = base[: max(1, MAX_TEX_NAME_LEN - 1 - len(suffix))] + suffix
        counter += 1
    candidate = candidate[: MAX_TEX_NAME_LEN - 1]
    used.add(candidate.lower())
    return candidate


_WIDE_MODES = frozenset({"I;16", "I;16L", "I;16B", "I;16N", "I", "F"})


def _samples_to_grey(size: tuple[int, int], values, scale: float) -> Image.Image:
    """Scale integer or float samples into an 8 bit grey image, clipped."""
    scaled = bytearray()
    for value in values:
        sample = value * scale
        if sample != sample or sample <= 0.0:
            scaled.append(0)
        elif sample >= 255.0:
            scaled.append(255)
        else:
            scaled.append(int(sample + 0.5))
    return Image.frombytes("L", size, bytes(scaled))


def _float_image_to_grey(handle: Image.Image, scale: float) -> Image.Image:
    """Scale a 32 bit float image to 8 bit grey, clipping at the ends."""
    values = array.array("f")
    values.frombytes(handle.tobytes())
    if sys.byteorder == "big":
        values.byteswap()
    return _samples_to_grey(handle.size, values, scale)


def _integer_image_to_grey(handle: Image.Image, scale: float) -> Image.Image:
    """Scale an integer image whose samples overflow the 16 bit point table."""
    values = array.array("i")
    values.frombytes(handle.tobytes())
    if sys.byteorder == "big":
        values.byteswap()
    return _samples_to_grey(handle.size, values, scale)


def _wide_to_rgba(handle: Image.Image) -> Image.Image:
    """Scale 16 bit or float grey samples to 8 bit instead of clipping white."""
    source_mode = handle.mode
    wide = handle
    if source_mode != "F":
        try:
            wide = handle.convert("I")
        except (OSError, ValueError):
            wide = handle
    low = 0.0
    high = 0.0
    try:
        extrema = wide.getextrema()
        low = float(extrema[0])
        high = float(extrema[1])
    except (AttributeError, TypeError, ValueError, IndexError):
        low = 0.0
        high = 0.0
    if not high or high != high:
        scale = 1.0
    elif source_mode == "F":
        scale = 255.0 if high <= 1.0 else (1.0 if high <= 255.0 else 255.0 / high)
    elif high <= 255.0:
        scale = 1.0
    else:
        # A 16 bit sample range maps onto the full 8 bit range; only a value
        # beyond 65535 proves a wider integer container and needs normalising
        # against its own maximum instead.
        denominator = 65535.0 if high <= 65535.0 else high
        scale = 255.0 / denominator
    if source_mode == "F":
        return _float_image_to_grey(wide, scale).convert("RGBA")
    if scale != 1.0:
        if low >= 0.0 and high <= 65535.0:
            table = [min(255, max(0, int(round(index * scale)))) for index in range(65536)]
            return wide.point(table, "L").convert("RGBA")
        return _integer_image_to_grey(wide, scale).convert("RGBA")
    return wide.convert("L").convert("RGBA")


def _image_to_rgba(handle: Image.Image) -> Image.Image:
    """Convert a decoded texture to 8 bit RGBA without clipping wide samples."""
    if handle.mode in _WIDE_MODES:
        return _wide_to_rgba(handle)
    return handle.convert("RGBA")


def _load_texture_image_with_reason(path: str) -> tuple[Optional[Image.Image], str]:
    """Decode ``path`` to RGBA, returning ``(image, reason)`` on failure.

    A truncated PNG or JPEG still carries a usable image, so a failed decode is
    retried once with Pillow's truncated-image tolerance switched on. When both
    attempts fail the reason carries the exception a caller can report.
    """
    if not path or not os.path.isfile(path):
        return None, ""
    try:
        with Image.open(path) as handle:
            return _image_to_rgba(handle), ""
    except _TEXTURE_DECODE_ERRORS:
        pass

    previous = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        with Image.open(path) as handle:
            return _image_to_rgba(handle), ""
    except _TEXTURE_DECODE_ERRORS as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous


def _load_texture_image(path: str) -> Optional[Image.Image]:
    """Decode ``path`` to RGBA, or ``None`` when it cannot be read."""
    return _load_texture_image_with_reason(path)[0]


def _material_color_key(material: MeshMaterial) -> tuple[int, int, int, int]:
    """Normalised RGBA tuple matching what the DFF material struct stores."""
    color = material.color or (255, 255, 255, 255)
    red = _clamp_byte(color[0])
    green = _clamp_byte(color[1])
    blue = _clamp_byte(color[2])
    alpha = _clamp_byte(color[3]) if len(color) > 3 else 255
    return (red, green, blue, alpha)


def _swatch_image(color) -> Image.Image:
    """Solid 64x64 RGBA swatch standing in for a material with no image."""
    values: list[int] = []
    try:
        numbers = [float(component) for component in (color or ())][:4]
    except (TypeError, ValueError):
        numbers = []
    if len(numbers) == 3:
        numbers.append(255.0)
    if len(numbers) == 4:
        values = [_clamp_byte(component) for component in numbers]
    if len(values) != 4:
        values = [255, 255, 255, 255]
    red, green, blue, alpha = values
    return Image.new("RGBA", (SWATCH_SIZE, SWATCH_SIZE), (red, green, blue, alpha))


def _missing_texture_directory(reference: str) -> str:
    """Leading relative folder of a missing reference, or ``""`` when it has none.

    ``tex/Face.png`` reports ``tex``, which is the folder a user has to place
    next to the model. An absolute spelling carries no reusable folder name
    because the drive or root differs per machine, and ``.``/``..`` prefixes
    point at the current or parent directory rather than a shippable folder.
    """
    text = _clean_texture_reference(reference)
    if not text:
        return ""
    posix = text.replace("\\", "/")
    if posix.startswith("/") or _WINDOWS_ABSOLUTE_RE.match(text):
        return ""
    parts = [part for part in posix.split("/") if part not in ("", ".")]
    if len(parts) < 2:
        return ""
    head = parts[0]
    if head == ".." or head.startswith("../"):
        return ""
    return head


def _referenced_material_slots(mesh: MeshData) -> Optional[set[int]]:
    """Material slots ``mesh.faces`` uses, or ``None`` when nothing is culled."""
    if not mesh.faces:
        return None
    slots: set[int] = set()
    for face in mesh.faces:
        if not isinstance(face, (list, tuple)) or len(face) < 4:
            continue
        try:
            slot = int(face[3])
        except (TypeError, ValueError):
            continue
        if 0 <= slot < len(mesh.materials):
            slots.add(slot)
    # A mesh whose faces reference no valid slot keeps every material rather
    # than emitting a dictionary with no texture at all.
    return slots or None


def _build_texture_set(
    mesh: MeshData, base_dir: str
) -> tuple[list[tuple[str, Image.Image]], list[str]]:
    """Pair every material slot with an image and a matching RenderWare name.

    Materials that resolve to the same source image file share one texture
    entry, and untextured materials with the same diffuse colour share one
    synthesized 64x64 swatch, so the dictionary never carries duplicates.
    Slots no face references are dropped from the dictionary and from the
    downscale budget: they would cost a texture entry and a ladder rung that
    nothing in the model can ever sample.
    """
    warnings: list[str] = []
    textures: list[tuple[str, Image.Image]] = []
    used_names: set[str] = set()
    name_by_source: dict[str, str] = {}
    name_by_swatch: dict[tuple[int, int, int, int], str] = {}
    synthesized = 0
    # Distinct references no image resolved for, in insertion order, plus the
    # relative folders they point into. Both feed the summary warning a user
    # needs first: a model whose ``tex/`` folder was never copied next to it
    # converts "successfully" into a dictionary of 64x64 colour swatches.
    missing_refs: list[str] = []
    missing_ref_folds: set[str] = set()
    missing_dirs: list[str] = []
    missing_dir_folds: set[str] = set()

    def _note_missing(reference: str) -> None:
        text = str(reference or "").strip()
        if not text:
            return
        fold = _fold_name(text.replace("\\", "/"))
        if fold not in missing_ref_folds:
            missing_ref_folds.add(fold)
            missing_refs.append(text)
        directory = _missing_texture_directory(text)
        if directory:
            dir_fold = _fold_name(directory)
            if dir_fold not in missing_dir_folds:
                missing_dir_folds.add(dir_fold)
                missing_dirs.append(directory)

    if not mesh.materials:
        fallback = sanitize_rw_name(mesh.name or "model")
        mesh.materials = [MeshMaterial(name="material_0", texture_name=fallback)]

    try:
        base_abs = os.path.abspath(base_dir) if base_dir else ""
    except (OSError, ValueError):
        base_abs = ""
    # One index per call: every material lookup is then a dictionary hit.
    dir_index = _get_texture_dir_index(base_abs)
    referenced = _referenced_material_slots(mesh)
    unreferenced: list[MeshMaterial] = []

    for slot, material in enumerate(mesh.materials):
        if referenced is not None and slot not in referenced:
            unreferenced.append(material)
            continue

        source_hint = (
            material.texture_name or material.texture_path or material.name or "texture"
        )
        resolved = _resolve_source_path(material.texture_path, base_abs, _dir_index=dir_index)
        if not resolved and material.texture_name:
            # A .pmx/.pmd material names its image without a path, and a .mtl
            # may only carry the stem, so retry against the declared name.
            resolved = _resolve_source_path(
                material.texture_name, base_abs, _dir_index=dir_index
            )

        decode_error = ""
        if resolved:
            key = os.path.normcase(os.path.abspath(resolved))
            name = name_by_source.get(key)
            if name is not None:
                # Already decoded for an earlier material: reuse it untouched.
                material.texture_name = name
                continue
            image, decode_error = _load_texture_image_with_reason(resolved)
            if image is not None:
                name = _alloc_texture_name(source_hint, used_names)
                name_by_source[key] = name
                textures.append((name, image))
                material.texture_name = name
                continue

        color = _material_color_key(material)
        if not resolved:
            # Only an unresolvable reference is a missing file: an image that
            # exists but will not decode is reported as a decode failure below.
            missing_ref = material.texture_path or material.texture_name
            if missing_ref:
                _note_missing(missing_ref)
        name = name_by_swatch.get(color)
        if name is None:
            name = _alloc_texture_name(source_hint, used_names)
            name_by_swatch[color] = name
            textures.append((name, _swatch_image(color)))
            synthesized += 1
            if decode_error:
                warnings.append(
                    f"material {material.name!r} has a texture image at {resolved!r} "
                    f"that could not be decoded ({decode_error}); wrote a "
                    f"{SWATCH_SIZE}x{SWATCH_SIZE} colour swatch named {name!r}"
                )
            elif material.texture_path or material.texture_name:
                attempted = material.texture_path or material.texture_name
                warnings.append(
                    f"material {material.name!r} has no texture image on disk for "
                    f"{attempted!r}; wrote a {SWATCH_SIZE}x{SWATCH_SIZE} "
                    f"colour swatch named {name!r}"
                )
            else:
                warnings.append(
                    f"material {material.name!r} has no texture image on disk; "
                    f"wrote a {SWATCH_SIZE}x{SWATCH_SIZE} colour swatch named {name!r}"
                )
        material.texture_name = name

    if unreferenced:
        # Dead slots still need a name the dictionary carries, otherwise the
        # .dff material references a texture the .txd does not hold.
        fallback_name = textures[0][0] if textures else ""
        for material in unreferenced:
            material.texture_name = fallback_name

    if missing_refs:
        examples = ", ".join(repr(path) for path in missing_refs[:3])
        if missing_dirs:
            folders = ", ".join(repr(directory + "/") for directory in missing_dirs)
            warnings.insert(
                0,
                f"Missing texture folder(s): {folders} "
                f"({len(missing_refs)} referenced texture file(s) not found next to the "
                f"model, e.g. {examples}). Place the model's texture folder next to the "
                f"source file and reconvert, or the .txd will only contain "
                f"{SWATCH_SIZE}x{SWATCH_SIZE} fallback colour swatches.",
            )
        else:
            warnings.insert(
                0,
                f"Missing texture file(s) on disk: {len(missing_refs)} referenced "
                f"image(s) not found next to the model (e.g. {examples}). Copy the "
                f"texture files next to the source file and reconvert, or the .txd "
                f"will only contain {SWATCH_SIZE}x{SWATCH_SIZE} fallback colour swatches.",
            )

    if synthesized and synthesized == len(textures):
        warnings.append(
            "every texture was synthesized from material colour; the source asset "
            "carried no texture images"
        )
    return textures, warnings


def _consolidate_materials(mesh: MeshData) -> None:
    """Collapse materials that share texture name and colour into one slot.

    Every face that referenced a collapsed slot is remapped to the surviving
    slot, so the DFF carries one material per unique ``(texture_name, color)``
    pair and BinMeshPLG emits one split per surviving material.
    """
    if not mesh.materials:
        return
    canonical: dict[tuple[str, tuple[int, int, int, int]], int] = {}
    remap: list[int] = []
    kept: list[MeshMaterial] = []
    for material in mesh.materials:
        key = (material.texture_name or "", _material_color_key(material))
        index = canonical.get(key)
        if index is None:
            index = len(kept)
            canonical[key] = index
            kept.append(material)
        remap.append(index)
    if len(kept) == len(mesh.materials):
        return
    mesh.materials = kept
    new_faces = []
    for face in mesh.faces:
        if len(face) < 4:
            new_faces.append(face)
            continue
        material_index = int(face[3])
        if material_index < 0 or material_index >= len(remap):
            material_index = 0
        new_faces.append((face[0], face[1], face[2], remap[material_index]))
    mesh.faces = new_faces


# --- backend selection ----------------------------------------------------


def _extract_mesh(
    input_path: str,
    extension: str,
    blender_path: Optional[str],
    blender_info: Optional[dict],
    prefer_blender: bool,
    work_dir: str,
    warnings: list[str],
    needs_rig: bool = False,
) -> tuple[MeshData, str]:
    """Pick a backend, cascade on failure, and return ``(mesh, backend_name)``.

    ``needs_rig`` marks a rigged target (``samp_skin``). The Blender extractor
    payload carries no bone channel at all, so for MMD sources it would drop
    the whole skeleton. Those sources therefore go straight to the native
    readers, which do decode the bone table and per-vertex weights.
    """
    wants_blender = False

    if extension in BLENDER_REQUIRED_EXTENSIONS:
        if not blender_path:
            raise RwConvertError(
                f"{extension} needs headless Blender, which is not installed. "
                f"Set JANECONVERTER_BLENDER_PATH or --rw-blender-path to a Blender executable."
            )
        wants_blender = True
    elif extension in MMD_EXTENSIONS:
        # mmd_tools gives a far better rigless import, but the native readers
        # are always available as the fallback. A rigged target must not take
        # the Blender route, because its payload has no weights.
        if needs_rig:
            wants_blender = False
        elif blender_path and blender_info and blender_info.get("addons", {}).get("mmd_tools"):
            wants_blender = True
    elif extension in NATIVE_PARSE_EXTENSIONS:
        wants_blender = bool(blender_path) and prefer_blender
    elif extension not in SUPPORTED_3D_INPUT_EXTENSIONS:
        raise RwConvertError(
            f"{extension or '(no extension)'} is not a supported 3D input; "
            f"supported: {', '.join(SUPPORTED_3D_INPUT_EXTENSIONS)}"
        )
    else:
        wants_blender = bool(blender_path)

    if wants_blender and blender_path:
        try:
            payload = _run_blender_extraction(blender_path, input_path, work_dir)
            return mesh_from_payload(payload, os.path.splitext(os.path.basename(input_path))[0]), "blender"
        except (RwConvertError, OSError) as exc:
            if extension in BLENDER_REQUIRED_EXTENSIONS:
                raise
            warnings.append(f"Blender backend failed ({exc}); falling back to the native parser")

    try:
        mesh = parse_3d_file_native(input_path)
    except MeshParseError as exc:
        if extension in BLENDER_REQUIRED_EXTENSIONS:
            raise RwConvertError(str(exc)) from exc
        raise RwConvertError(
            f"no backend could read {os.path.basename(input_path)}: {exc}"
        ) from exc
    return mesh, "native"


# --- public entry point ---------------------------------------------------


def blender_info_payload(info: Optional[dict]) -> dict:
    """JSON payload matching the desktop bridge's ``RwBlenderInfo`` struct."""
    info = info or {}
    addons = info.get("addons") or {}
    return {
        "available": bool(info.get("available", False)),
        "path": str(info.get("path") or ""),
        "version": str(info.get("version") or ""),
        "mmdTools": bool(addons.get("mmd_tools", False)),
        "dragonff": bool(addons.get("dragonff", False)),
    }


def _plan_txd_reserve(
    textures: list[tuple[str, Image.Image]],
    budget_bytes: int,
    mesh: MeshData,
    rw_version: int,
    rigged: bool,
) -> int:
    """Bytes to hold back for the dictionary, from the rung it will really write.

    The pair shares one budget, so the mesh may only claim what the textures
    will not need. Estimating the dictionary at the top rung (1024) and then
    clamping that estimate to a flat 45 percent over-reserves whenever the
    ladder is going to stop far lower: nine MMD textures are ~9.8 MB at 1024
    but ~2.3 MB at 512, so a 45 percent clamp hands the dictionary 1.3 MB it
    can never spend and forces the mesh to decimate for no reason.

    The reserve therefore comes from the highest ladder rung whose estimate
    actually fits the dictionary share, with the mip chain preferred and
    dropped only when the chain itself is what breaks the share. When the
    un-decimated mesh still fits beside a larger rung, that rung is taken too:
    the textures get it for free instead of the share dictating a smaller one.
    """
    if not textures:
        return 0
    # Reserve enough that at least half the minimum file floor stays with the
    # mesh, which is what makes a tiny budget still emit a usable pair.
    ceiling = max(0, budget_bytes - MIN_SIZE_BYTES // 2)
    share = int(budget_bytes * TXD_BUDGET_SHARE)
    has_alpha_flags = [_meaningful_alpha(image) for _raw_name, image in textures]

    def _estimate(dim: int, mipmaps: bool) -> int:
        return estimate_txd_size_bytes(
            textures,
            max_dim=dim,
            compress=True,
            generate_mipmaps=mipmaps,
            has_alpha_flags=has_alpha_flags,
        )

    def _highest_fitting(limit: int) -> Optional[tuple[int, int, bool]]:
        """Highest ladder rung whose estimate fits ``limit``, mips first."""
        for dim in TXD_LADDER:
            for mipmaps in (True, False):
                try:
                    estimate = _estimate(dim, mipmaps)
                except (TypeError, ValueError):
                    continue
                if estimate <= limit:
                    return estimate, dim, mipmaps
        return None

    smallest: Optional[tuple[int, int, bool]] = None
    for dim in TXD_LADDER:
        for mipmaps in (True, False):
            try:
                estimate = _estimate(dim, mipmaps)
            except (TypeError, ValueError):
                continue
            if smallest is None or estimate < smallest[0]:
                smallest = estimate, dim, mipmaps

    feasible = _highest_fitting(share)
    if feasible is not None:
        try:
            full_dff = estimate_dff_size_bytes(mesh, rw_version, rigged=rigged)
        except (TypeError, ValueError):
            full_dff = 0
        if full_dff > 0:
            # A larger rung is only free if the un-decimated mesh still fits
            # beside it *with* the headroom this reserve adds back, otherwise
            # the upgrade itself would cost the mesh the geometry it protects.
            upgraded = _highest_fitting(
                max(0, budget_bytes - full_dff - TXD_RESERVE_HEADROOM)
            )
            if upgraded is not None and upgraded[1] > feasible[1]:
                feasible = upgraded
    if feasible is None:
        feasible = smallest
    if feasible is None:
        return 0

    reserve = feasible[0] + TXD_RESERVE_HEADROOM
    reserve = max(reserve, min(feasible[0], MIN_SIZE_BYTES // 2))
    return min(reserve, ceiling)


def _default_output_dir(input_path: str) -> str:
    """Directory the pair is written into when the caller names none."""
    parent = os.path.dirname(os.path.abspath(input_path))
    try:
        if parent and os.access(parent, os.W_OK):
            return parent
    except OSError:
        pass
    return os.path.join(DEFAULT_CONVERTED_DIR, "3D", "RenderWare")


def _writable_dir_or_fallback(directory: str) -> str:
    """``directory`` when it is writable, else the converted-assets fallback."""
    try:
        if directory and os.access(directory, os.W_OK):
            return directory
    except OSError:
        pass
    return os.path.join(DEFAULT_CONVERTED_DIR, "3D", "RenderWare")


# --- folder and archive container resolution ------------------------------
# A downloaded MMD model usually arrives as a folder or a .zip of a folder,
# not as a bare .pmx. Both containers are resolved down to one model file
# before any backend is chosen, so everything downstream still sees a file.

# Deterministic primary model preference. MMD comes first because that is what
# the archives ship, then the interchange formats roughly by rigging fidelity.
_PRIMARY_MODEL_PRIORITY = (
    ".pmx",
    ".pmd",
    ".fbx",
    ".glb",
    ".gltf",
    ".obj",
    ".blend",
    ".dae",
    ".ply",
    ".stl",
    ".x3d",
)
_PRIMARY_MODEL_RANK = {
    extension: index for index, extension in enumerate(_PRIMARY_MODEL_PRIORITY)
}
_MODEL_SCAN_DEPTH = 5
# macOS archive metadata folders carry no model and only add noise.
_SKIP_SCAN_DIRECTORIES = frozenset({"__macosx"})
# ZIP headers without the UTF-8 flag hold the raw bytes the archiver wrote.
# Japanese Windows archives store CP932 there, so decode attempts run in
# preference order and the first clean decode wins.
_ZIP_NAME_ENCODINGS = ("utf-8", "cp932", "gb18030", "cp437")


def _is_skipped_scan_directory(name: str) -> bool:
    """True for archive metadata and hidden directories the scan ignores."""
    return name.startswith(".") or name.casefold() in _SKIP_SCAN_DIRECTORIES


def _scan_model_files(root: str) -> list[tuple[str, int]]:
    """Non-archive 3D model files under ``root`` as ``(path, depth)`` pairs."""
    found: list[tuple[str, int]] = []
    visited: set[str] = set()
    level: list[tuple[str, int]] = []
    try:
        level = [(os.path.abspath(root), 0)]
    except (OSError, ValueError):
        return found
    while level:
        next_level: list[tuple[str, int]] = []
        for directory, depth in level:
            try:
                real = os.path.realpath(directory)
            except OSError:
                real = directory
            if real in visited:
                continue
            visited.add(real)
            try:
                with os.scandir(directory) as entries:
                    ordered = sorted(
                        entries, key=lambda entry: (entry.name.casefold(), entry.name)
                    )
            except OSError:
                continue
            for entry in ordered:
                try:
                    if entry.is_dir():
                        if depth < _MODEL_SCAN_DEPTH and not _is_skipped_scan_directory(
                            entry.name
                        ):
                            next_level.append((entry.path, depth + 1))
                        continue
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                if os.path.splitext(entry.name)[1].lower() in _PRIMARY_MODEL_RANK:
                    found.append((entry.path, depth))
        level = next_level
    return found


def _select_primary_model(root: str) -> tuple[str, list[str]]:
    """Pick the primary model under ``root``, returning ``(path, other_paths)``.

    The winner is chosen by format priority, then the shallowest depth, then
    the largest file, then the casefolded relative path, so the same folder or
    archive always converts to the same model regardless of enumeration order.
    """
    candidates = _scan_model_files(root)
    if not candidates:
        return "", []

    def key(candidate: tuple[str, int]) -> tuple:
        path, depth = candidate
        name = os.path.basename(path)
        extension = os.path.splitext(name)[1].lower()
        rank = _PRIMARY_MODEL_RANK.get(extension, len(_PRIMARY_MODEL_RANK))
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        try:
            relative = os.path.relpath(path, root)
        except (OSError, ValueError):
            relative = name
        return (rank, depth, -size, relative.casefold(), relative)

    ordered = sorted(candidates, key=key)
    return ordered[0][0], [path for path, _depth in ordered[1:]]


def _model_selection_notes(primary: str, others: list[str], container: str) -> list[str]:
    """Warning naming the model that won over its siblings, or nothing."""
    if not others:
        return []
    examples = ", ".join(repr(os.path.basename(path)) for path in others[:4])
    remainder = len(others) - 4
    more = f" and {remainder} more" if remainder > 0 else ""
    return [
        f"{container} holds {len(others) + 1} 3D models; selected "
        f"{os.path.basename(primary)!r} by format priority, then folder depth, "
        f"then file size (also found: {examples}{more})"
    ]


def _resolve_folder_model(folder: str) -> tuple[str, list[str]]:
    """Resolve a model folder to its primary model file, with selection notes."""
    primary, others = _select_primary_model(folder)
    if not primary:
        raise RwConvertError(
            f"no 3D model found in {folder!r} (searched {_MODEL_SCAN_DEPTH} folder "
            f"levels); supported: {', '.join(MODEL_3D_INPUT_EXTENSIONS)}"
        )
    return primary, _model_selection_notes(primary, others, os.path.basename(folder) or folder)


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """Member name with the CP932 repair Japanese Windows archives need.

    ``zipfile`` decodes a name without the UTF-8 flag (bit 0x800) as CP437, so
    re-encoding to CP437 recovers the stored bytes and the real encoding can
    then be guessed. UTF-8 archives store CP932 payloads for legacy Shift-JIS
    tools, so ``utf-8`` is tried before ``cp932`` and ``gb18030`` covers the
    CJK archives written on Chinese Windows.
    """
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except (UnicodeEncodeError, LookupError):
        return name
    for encoding in _ZIP_NAME_ENCODINGS:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return name


def _zip_member_target(archive_dir: str, name: str) -> str:
    """Safe absolute extraction path for member ``name``, or ``""`` to skip it.

    Absolute names, drive letters, UNC roots, ``__MACOSX`` metadata and any
    entry that normalises above the archive root (``../`` zip-slip) are all
    rejected, so extraction can never write outside ``archive_dir``.
    """
    posix = str(name or "").replace("\\", "/")
    if not posix or posix.startswith("/") or _WINDOWS_ABSOLUTE_RE.match(posix):
        return ""
    parts: list[str] = []
    for part in posix.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return ""
            parts.pop()
            continue
        parts.append(part)
    if not parts or _is_skipped_scan_directory(parts[0]):
        return ""
    archive_root = os.path.normpath(archive_dir)
    target = os.path.normpath(os.path.join(archive_root, *parts))
    if target == archive_root:
        return ""
    try:
        if os.path.commonpath([archive_root, target]) != archive_root:
            return ""
    except ValueError:
        return ""
    return target


def _extract_zip_archive(source: str, archive_dir: str) -> None:
    """Extract every safe member of ``source`` into ``archive_dir``."""
    basename = os.path.basename(source)
    try:
        with zipfile.ZipFile(source) as archive:
            os.makedirs(archive_dir, exist_ok=True)
            for info in archive.infolist():
                if info.is_dir():
                    continue
                target = _zip_member_target(archive_dir, _decode_zip_member_name(info))
                if not target:
                    continue
                try:
                    os.makedirs(os.path.dirname(target) or archive_dir, exist_ok=True)
                    with archive.open(info) as member, open(target, "wb") as handle:
                        shutil.copyfileobj(member, handle)
                except Exception as exc:
                    raise RwConvertError(
                        f"cannot extract {os.path.basename(target)!r} from "
                        f"{basename}: {exc}"
                    ) from exc
    except zipfile.BadZipFile as exc:
        raise RwConvertError(
            f"{basename} is not a readable .zip archive: {exc}"
        ) from exc
    except RwConvertError:
        raise
    except (OSError, RuntimeError, NotImplementedError) as exc:
        raise RwConvertError(f"cannot read {basename}: {exc}") from exc


def _resolve_archive_model(source: str, work_dir: str) -> tuple[str, list[str]]:
    """Extract a ``.zip`` and resolve the primary model inside it."""
    archive_dir = os.path.join(work_dir, "archive")
    _extract_zip_archive(source, archive_dir)
    primary, others = _select_primary_model(archive_dir)
    if not primary:
        raise RwConvertError(
            f"no 3D model found inside {os.path.basename(source)} (searched "
            f"{_MODEL_SCAN_DEPTH} folder levels); supported: "
            f"{', '.join(MODEL_3D_INPUT_EXTENSIONS)}"
        )
    return primary, _model_selection_notes(primary, others, os.path.basename(source))


def _output_stem(model_path: str) -> str:
    """IMG ``CDirectory`` safe stem for the model the pair is written from.

    A GTA SA ``CDirectory`` entry is a 24 byte null terminated buffer: 19 ASCII
    characters of stem plus ``.dff``/``.txd`` and a NUL. The stem comes from the
    resolved model, so ``Remielle-White.zip`` holding
    ``Remielle-White-NoHandChestCollision.pmx`` writes ``Remielle-White-NoHa``.
    """
    raw_stem = os.path.splitext(os.path.basename(model_path))[0]
    if not any(
        char.isascii() and (char.isalnum() or char in "._-") for char in raw_stem
    ):
        return "model"
    return sanitize_rw_name(raw_stem)[:19].rstrip("._-") or "model"


def convert_3d_to_renderware(
    input_path: str,
    output_dir: Optional[str] = None,
    max_size_mb: Optional[float] = None,
    blender_path: Optional[str] = None,
    verify_preview: bool = False,
    prefer_blender: bool = True,
    preset: str = "gtasa",
) -> RwConvertResult:
    """Convert a 3D asset into an installable ``.dff`` + ``.txd`` pair.

    ``input_path`` may be a 3D model file, a folder holding one, or a ``.zip``
    archive of such a folder. A container is resolved to its primary model by
    format priority (``.pmx`` first), then shallowest depth, then largest file,
    and the pair takes that model's stem. Archives are extracted into a scratch
    directory with zip-slip protection and a CP932 repair for Japanese member
    names, and the scratch directory is removed with the work directory.

    ``preset`` selects the engine target (``gtasa``, ``gtavc``, ``gta3``,
    ``samp_skin`` or ``rw36``); it fixes the RenderWare chunk stamp, the native
    texture platform and device ids, and provides the default size budget when
    ``max_size_mb`` is not given. ``samp_skin`` also enables the rigged
    33-frame HAnimPLG / SkinPLG ped writer.

    Never raises for an asset problem: a bad input, a missing backend, or a
    failed verification returns ``success=False`` with a populated ``error``.
    """
    target = get_rw_preset(preset)
    rw_version = int(target["rw_version"])
    platform_id = int(target["platform_id"])
    device_id = int(target["device_id"])
    rigged = bool(target.get("rigged", False))
    if max_size_mb is None:
        max_size_mb = float(target["default_max_size_mb"])

    source = os.path.abspath(os.path.expanduser(str(input_path or "")))
    extension = os.path.splitext(source)[1].lower()
    budget_bytes = max(MIN_SIZE_BYTES, int(max(float(max_size_mb), 0.0) * 1024 * 1024))
    # Folders and archives are containers: the stem is only knowable once the
    # primary model inside has been resolved, so it is computed after that.
    is_folder = os.path.isdir(source)
    is_archive = extension in ARCHIVE_3D_INPUT_EXTENSIONS
    stem = "" if (is_folder or is_archive) else _output_stem(source)

    warnings: list[str] = []
    work_dir = ""
    backend = ""

    def _failure(message: str, backend: str = "") -> RwConvertResult:
        return RwConvertResult(
            success=False,
            input_path=source,
            dff_path="",
            txd_path="",
            dff_size_bytes=0,
            txd_size_bytes=0,
            max_size_bytes=budget_bytes,
            within_size_budget=False,
            vertex_count=0,
            triangle_count=0,
            texture_count=0,
            decimation_ratio=0.0,
            texture_max_dim=0,
            backend_used=backend,
            verified=False,
            preview_verified=False,
            preset=str(target["id"]),
            warnings=warnings,
            error=message,
        )

    if not source or not os.path.exists(source):
        return _failure(f"input file does not exist: {input_path}")
    if not is_folder and not is_archive and not os.path.isfile(source):
        return _failure(f"input file does not exist: {input_path}")
    if not is_folder and not is_archive and extension not in SUPPORTED_3D_INPUT_EXTENSIONS:
        return _failure(
            f"{extension or '(no extension)'} is not a supported 3D input; "
            f"supported: {', '.join(SUPPORTED_3D_INPUT_EXTENSIONS)}"
        )

    try:
        work_dir = tempfile.mkdtemp(prefix="janeconverter-rw-")
    except OSError as exc:
        return _failure(f"cannot create a work directory: {exc}")

    try:
        # --- container resolution -----------------------------------------
        # Everything below this block works on a real model file, so the
        # backend selection, texture resolution and budget planning stay
        # exactly as they are for a bare .pmx/.obj input.
        if is_folder:
            try:
                model_path, notes = _resolve_folder_model(source)
            except (RwConvertError, OSError) as exc:
                return _failure(str(exc))
            warnings.extend(notes)
            model_dir = os.path.dirname(model_path)
        elif is_archive:
            try:
                model_path, notes = _resolve_archive_model(source, work_dir)
            except (RwConvertError, OSError) as exc:
                return _failure(str(exc))
            warnings.extend(notes)
            model_dir = os.path.dirname(model_path)
        else:
            model_path = source
            model_dir = os.path.dirname(source)

        model_extension = os.path.splitext(model_path)[1].lower()
        if not stem:
            stem = _output_stem(model_path)

        if output_dir:
            target_dir = os.path.abspath(os.path.expanduser(str(output_dir)))
        elif is_folder:
            # A folder converts into itself, which is where the user already
            # looks for the model.
            target_dir = _writable_dir_or_fallback(source)
        elif is_archive:
            # A .zip converts right next to the archive.
            target_dir = _writable_dir_or_fallback(os.path.dirname(source))
        else:
            target_dir = _default_output_dir(source)

        dff_path = os.path.join(target_dir, f"{stem}.dff")
        txd_path = os.path.join(target_dir, f"{stem}.txd")

        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError as exc:
            return _failure(f"cannot create output directory {target_dir}: {exc}")

        resolved_blender = None
        blender_info: Optional[dict] = None
        try:
            resolved_blender = get_blender_binary(blender_path)
        except OSError as exc:
            warnings.append(f"Blender detection failed: {exc}")
        if resolved_blender and (
            model_extension in BLENDER_REQUIRED_EXTENSIONS
            or model_extension in MMD_EXTENSIONS
            or prefer_blender
        ):
            try:
                blender_info = detect_blender_info(blender_path)
            except OSError as exc:
                warnings.append(f"Blender addon probe failed: {exc}")
                blender_info = None

        try:
            mesh, backend = _extract_mesh(
                model_path,
                model_extension,
                resolved_blender,
                blender_info,
                prefer_blender,
                work_dir,
                warnings,
                needs_rig=rigged,
            )
        except (RwConvertError, MeshParseError, OSError) as exc:
            return _failure(str(exc), "blender" if resolved_blender else "native")

        textures, texture_warnings = _build_texture_set(mesh, model_dir)
        warnings.extend(texture_warnings)
        _consolidate_materials(mesh)

        # The .dff and .txd pair shares one budget, so the mesh only claims what
        # the textures will actually need. The reserve comes from the ladder
        # rung the dictionary can really be written at, never from a flat share
        # of the budget: a texture set that fits at 512 must not cost the mesh
        # the 1.3 MB a 45 percent clamp would hold back for a 1024 rung the
        # ladder never reaches.
        txd_reserve = _plan_txd_reserve(textures, budget_bytes, mesh, rw_version, rigged)
        dff_cap = max(MIN_SIZE_BYTES // 2, budget_bytes - txd_reserve)
        dff_size, decimation_ratio, vertex_count, triangle_count, dff_warnings = (
            write_dff_with_budget(
                mesh, dff_path, dff_cap, rw_version, rigged=rigged
            )
        )
        mesh = None
        warnings.extend(dff_warnings)

        texture_count = len(textures)
        txd_cap = max(MIN_SIZE_BYTES // 2, budget_bytes - dff_size)
        txd_size, texture_ladder_dim, txd_warnings = write_txd_with_budget(
            textures, txd_path, txd_cap, rw_version, platform_id, device_id
        )
        textures.clear()
        warnings.extend(txd_warnings)

        verdict = verify_rw_pair(
            dff_path,
            txd_path,
            budget_bytes,
            run_preview_check=verify_preview,
            rw_version=rw_version,
            platform_id=platform_id,
        )
        warnings.extend(verdict["warnings"])

        # Report the largest texture actually written, not the ladder rung the
        # budget search stopped on.
        written_dims = [
            max(texture.width, texture.height)
            for texture in verdict["txd_info"].textures
        ]
        texture_max_dim = max(written_dims) if written_dims else texture_ladder_dim

        within_budget = (dff_size + txd_size) <= budget_bytes
        error = None
        if verdict["errors"]:
            error = "; ".join(verdict["errors"])

        return RwConvertResult(
            success=bool(verdict["verified"]),
            input_path=source,
            dff_path=dff_path,
            txd_path=txd_path,
            dff_size_bytes=dff_size,
            txd_size_bytes=txd_size,
            max_size_bytes=budget_bytes,
            within_size_budget=within_budget,
            vertex_count=vertex_count,
            triangle_count=triangle_count,
            texture_count=texture_count,
            decimation_ratio=float(decimation_ratio),
            texture_max_dim=int(texture_max_dim),
            backend_used=backend,
            verified=bool(verdict["verified"]),
            preview_verified=bool(verdict["preview_verified"]),
            preset=str(target["id"]),
            warnings=warnings,
            error=error,
        )
    except (ValueError, OverflowError) as exc:
        # The decimator cannot shrink coincident or degenerate geometry, so a
        # mesh above the 65,535 vertex geometry limit reaches the writer's
        # guard intact and raises there. The texture ladder rejects malformed
        # images the same way. Both are asset problems, not crashes: report
        # them through the normal failure result instead of unwinding out of
        # the public entry point.
        return _failure(str(exc), backend)
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


# --- batch discovery and conversion --------------------------------------
# A download folder usually holds one item per model: some are still .zip
# archives, some were already unzipped into a model folder, and each of those
# folders may carry a tex/ tree that must never be mistaken for a second model.
# Discovery therefore answers "which entries are candidates" and leaves the
# single-model-folder case to the existing container resolution.

# Depth a candidate subfolder is searched for a model file or archive.
_BATCH_SCAN_DEPTH = 2
# Everything discovery treats as a convertible payload: model files plus the
# archive containers ``convert_3d_to_renderware`` can open.
_BATCH_MODEL_EXTENSIONS = frozenset(MODEL_3D_INPUT_EXTENSIONS)
_BATCH_ARCHIVE_EXTENSIONS = frozenset(ARCHIVE_3D_INPUT_EXTENSIONS)
# Folders that only ever hold material images, never a model of their own.
_PURE_ASSET_DIRECTORY_FOLDS = frozenset(
    name.casefold()
    for name in (
        "tex",
        "textures",
        "texture",
        "images",
        "img",
        "maps",
        "spa",
        "sph",
        "materials",
        "mat",
    )
)


def _folder_holds_batch_model(root: str, max_depth: int = _BATCH_SCAN_DEPTH) -> bool:
    """True when a model file or .zip lives within ``max_depth`` of ``root``."""
    try:
        level: list[tuple[str, int]] = [(os.path.abspath(root), 0)]
    except (OSError, ValueError):
        return False
    visited: set[str] = set()
    while level:
        next_level: list[tuple[str, int]] = []
        for directory, depth in level:
            try:
                real = os.path.realpath(directory)
            except OSError:
                real = directory
            if real in visited:
                continue
            visited.add(real)
            try:
                with os.scandir(directory) as entries:
                    ordered = sorted(
                        entries, key=lambda entry: (entry.name.casefold(), entry.name)
                    )
            except OSError:
                continue
            for entry in ordered:
                try:
                    if entry.is_dir():
                        # tex/ and __MACOSX/ never carry a model of their own,
                        # so descending into them only costs stat calls.
                        if (
                            depth < max_depth
                            and not _is_skipped_scan_directory(entry.name)
                            and entry.name.casefold() not in _PURE_ASSET_DIRECTORY_FOLDS
                        ):
                            next_level.append((entry.path, depth + 1))
                        continue
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                extension = os.path.splitext(entry.name)[1].lower()
                if (
                    extension in _BATCH_MODEL_EXTENSIONS
                    or extension in _BATCH_ARCHIVE_EXTENSIONS
                ):
                    return True
        level = next_level
    return False


def discover_3d_batch_sources(path: str) -> list[str]:
    """Expand one batch entry into the individual sources it stands for.

    * A file (model or ``.zip``) returns itself.
    * A folder that is *one* extracted model returns itself: a ``.pmx`` beside
      its ``tex/`` tree is a single model, not a batch of one texture folder.
    * Any other folder returns its direct ``.zip`` files, its direct model
      files and the subfolders that hold a model within
      :data:`_BATCH_SCAN_DEPTH` levels, all in casefolded name order. Asset
      folders (``tex``, ``textures``, ``images``, ...), ``__MACOSX`` and hidden
      folders are never candidates.
    * Anything else returns itself so the caller reports its own clean error
      instead of a silently empty batch.
    """
    raw = str(path or "").strip()
    if not raw:
        return []
    try:
        source = os.path.abspath(os.path.expanduser(raw))
    except (OSError, ValueError):
        return [raw]
    try:
        if os.path.isfile(source):
            return [source]
        if not os.path.isdir(source):
            return [source]
    except OSError:
        return [source]

    try:
        with os.scandir(source) as entries:
            ordered = sorted(entries, key=lambda entry: (entry.name.casefold(), entry.name))
    except OSError:
        return [source]

    candidates: list[tuple[str, str, str]] = []
    archives: list[str] = []
    models: list[str] = []
    subfolders: list[str] = []
    for entry in ordered:
        try:
            if entry.is_dir():
                if _is_skipped_scan_directory(entry.name):
                    continue
                if entry.name.casefold() in _PURE_ASSET_DIRECTORY_FOLDS:
                    continue
                if _folder_holds_batch_model(entry.path):
                    subfolders.append(entry.path)
                continue
            if not entry.is_file():
                continue
        except OSError:
            continue
        extension = os.path.splitext(entry.name)[1].lower()
        if extension in _BATCH_ARCHIVE_EXTENSIONS:
            archives.append(entry.path)
        elif extension in _BATCH_MODEL_EXTENSIONS:
            models.append(entry.path)

    # One model (or several siblings) and nothing else is a single extracted
    # model folder, which the container resolution already handles correctly.
    if models and not archives and not subfolders:
        return [source]
    if not archives and not subfolders:
        return [source]

    for candidate in archives + models + subfolders:
        candidates.append((os.path.basename(candidate).casefold(), os.path.basename(candidate), candidate))
    candidates.sort()
    ordered_paths: list[str] = []
    for _fold, _name, candidate in candidates:
        if candidate not in ordered_paths:
            ordered_paths.append(candidate)
    return ordered_paths or [source]


def _batch_target_budget(preset: str, max_size_mb: Optional[float]) -> tuple[dict, int]:
    """Preset table entry and byte budget a batch failure result reports."""
    target = get_rw_preset(preset)
    if max_size_mb is None:
        max_size_mb = float(target["default_max_size_mb"])
    try:
        budget = int(max(float(max_size_mb), 0.0) * 1024 * 1024)
    except (TypeError, ValueError):
        budget = int(float(target["default_max_size_mb"]) * 1024 * 1024)
    return target, max(MIN_SIZE_BYTES, budget)


def _batch_failure_result(
    item: str, error: str, preset: str, max_size_mb: Optional[float]
) -> RwConvertResult:
    """Failure result for an item that raised instead of returning one."""
    target, budget = _batch_target_budget(preset, max_size_mb)
    try:
        resolved = os.path.abspath(os.path.expanduser(str(item or "")))
    except (OSError, ValueError):
        resolved = str(item or "")
    return RwConvertResult(
        success=False,
        input_path=resolved,
        dff_path="",
        txd_path="",
        dff_size_bytes=0,
        txd_size_bytes=0,
        max_size_bytes=budget,
        within_size_budget=False,
        vertex_count=0,
        triangle_count=0,
        texture_count=0,
        decimation_ratio=0.0,
        texture_max_dim=0,
        backend_used="",
        verified=False,
        preview_verified=False,
        preset=str(target["id"]),
        warnings=[],
        error=error,
    )


def _relocate_pair_file(source: str, destination: str) -> str:
    """Move ``source`` to ``destination``, returning where it really landed."""
    if not source or not destination:
        return source
    try:
        if os.path.abspath(source) == os.path.abspath(destination):
            return source
    except (OSError, ValueError):
        pass
    try:
        os.makedirs(os.path.dirname(destination) or os.curdir, exist_ok=True)
    except OSError:
        return source
    try:
        os.replace(source, destination)
        return destination
    except OSError:
        pass
    try:
        # A cross-device move falls back to a copy so the pair survives the
        # staging directory being removed underneath it.
        shutil.copy2(source, destination)
        return destination
    except OSError:
        return source


def _place_batch_result(
    result: RwConvertResult, shared_dir: str, claimed: dict[str, str]
) -> RwConvertResult:
    """Move a staged pair into ``shared_dir`` without ever overwriting a sibling.

    ``claimed`` maps a casefolded output stem to the item that produced it, so
    the second item asking for the same stem lands in its own subfolder
    (``stem-2``, ``stem-3``, ...) instead of replacing the first pair.
    """
    dff_name = os.path.basename(result.dff_path or "")
    txd_name = os.path.basename(result.txd_path or "")
    stem = os.path.splitext(dff_name or txd_name)[0] or "model"
    key = stem.casefold()
    target_dir = shared_dir
    if key in claimed:
        folder = stem
        counter = 2
        while folder.casefold() in claimed:
            folder = f"{stem}-{counter}"
            counter += 1
        claimed[folder.casefold()] = result.input_path
        target_dir = os.path.join(shared_dir, folder)
    else:
        claimed[key] = result.input_path

    if result.dff_path:
        result.dff_path = _relocate_pair_file(
            result.dff_path, os.path.join(target_dir, dff_name)
        )
    if result.txd_path:
        result.txd_path = _relocate_pair_file(
            result.txd_path, os.path.join(target_dir, txd_name)
        )
    return result


def convert_3d_batch_to_renderware(
    sources: list[str],
    output_dir: Optional[str] = None,
    *,
    max_size_mb: Optional[float] = None,
    blender_path: Optional[str] = None,
    verify_preview: bool = False,
    prefer_blender: bool = True,
    preset: str = DEFAULT_RW_PRESET,
) -> dict:
    """Convert every model a list of files, archives or folders stands for.

    Each entry is expanded by :func:`discover_3d_batch_sources` and deduplicated
    on its canonical path, so passing a folder and one of the models inside it
    converts that model once. A single item failing (a truncated archive, an
    unsupported file, a mesh the writers reject) never aborts the run: the
    failure is reported in that item's result and the rest still convert.

    With a shared ``output_dir`` the pairs are written flat, but two models
    whose resolved stems collide are never allowed to overwrite each other: the
    later one is placed in its own ``stem-N`` subfolder. Items are staged in a
    temporary directory under ``output_dir`` first, so a collision is decided
    from the stem the conversion really produced rather than from a guess about
    the model inside an archive.

    The return value is a plain dict: ``success`` is true only when at least one
    item converted and nothing failed, alongside ``total``, ``succeeded``,
    ``failed`` and the per-item ``results``.
    """
    expanded: list[str] = []
    seen: set[str] = set()
    for entry in sources or []:
        for item in discover_3d_batch_sources(entry):
            try:
                key = os.path.normcase(os.path.realpath(item))
            except (OSError, ValueError):
                key = os.path.normcase(str(item))
            if key in seen:
                continue
            seen.add(key)
            expanded.append(item)

    results: list[RwConvertResult] = []
    shared_dir = ""
    staging_root = ""
    if output_dir:
        try:
            shared_dir = os.path.abspath(os.path.expanduser(str(output_dir)))
        except (OSError, ValueError):
            shared_dir = ""
    if shared_dir:
        try:
            os.makedirs(shared_dir, exist_ok=True)
            staging_root = tempfile.mkdtemp(prefix=".jc-rw-batch-", dir=shared_dir)
        except OSError:
            staging_root = ""

    claimed: dict[str, str] = {}
    try:
        for index, item in enumerate(expanded):
            stage = ""
            if staging_root:
                stage = os.path.join(staging_root, f"item-{index:04d}")
                try:
                    os.makedirs(stage, exist_ok=True)
                except OSError:
                    stage = ""
            try:
                result = convert_3d_to_renderware(
                    input_path=item,
                    output_dir=stage or (shared_dir or output_dir),
                    max_size_mb=max_size_mb,
                    blender_path=blender_path,
                    verify_preview=verify_preview,
                    prefer_blender=prefer_blender,
                    preset=preset,
                )
            except Exception as exc:  # one broken item must never abort a batch
                result = _batch_failure_result(
                    item, f"{type(exc).__name__}: {exc}", preset, max_size_mb
                )
            if stage and (result.dff_path or result.txd_path):                # A pair that was written but failed verification is still
                # reported at its real location, so the message names a file
                # the user can inspect.
                result = _place_batch_result(result, shared_dir, claimed)
            results.append(result)
    finally:
        if staging_root:
            shutil.rmtree(staging_root, ignore_errors=True)

    succeeded = sum(1 for result in results if result.success)
    failed = len(results) - succeeded
    return {
        "success": succeeded > 0 and failed == 0,
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "results": [result.to_dict() for result in results],
    }
