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

import json
import os
import shutil
import tempfile
from typing import Optional

from PIL import Image

from ..binaries import detect_blender_info, get_blender_binary, run_subprocess_binary
from ..paths import DEFAULT_CONVERTED_DIR
from .blender_script import get_blender_script_path
from .constants import (
    MAX_TEX_NAME_LEN,
    NATIVE_PARSE_EXTENSIONS,
    SUPPORTED_3D_INPUT_EXTENSIONS,
    get_rw_preset,
)
from .dff_writer import write_dff_with_budget
from .mesh_parsers import MeshParseError, parse_3d_file_native
from .models import MeshData, MeshMaterial, RwConvertResult
from .txd_writer import sanitize_rw_name, write_txd_with_budget
from .verifier import verify_rw_pair

# Hard floor for a budget so a tiny max_size_mb still emits a writable pair.
MIN_SIZE_BYTES = 65536
# Side length of the solid swatch synthesised for an untextured material.
SWATCH_SIZE = 64
# Blender's importer can take a while on dense scans and 4K texture sets.
BLENDER_EXTRACT_TIMEOUT = 900.0

MMD_EXTENSIONS = (".pmx", ".pmd")
BLENDER_REQUIRED_EXTENSIONS = (".fbx", ".glb", ".gltf", ".dae", ".ply", ".blend", ".x3d")

_IMAGE_OPEN_ERRORS = (OSError, ValueError, getattr(Image, "DecompressionBombError", OSError))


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


# Texture folders converted models commonly keep their images in.
_TEXTURE_SUBDIRECTORIES = ("tex", "textures", "texture", "images", "img", "Textures")


def _resolve_source_path(raw: str, base_dir: str) -> str:
    """Resolve a texture reference as written by a .mtl, .pmx or Blender."""
    text = str(raw or "").strip().strip('"')
    if not text:
        return ""
    text = text.replace("\\", os.sep).replace("/", os.sep)
    if os.path.isabs(text):
        return text if os.path.isfile(text) else ""
    candidate = os.path.join(base_dir, text)
    if os.path.isfile(candidate):
        return candidate
    # PMX archives commonly keep textures in a sibling "tex" folder.
    for parent in (base_dir, os.path.dirname(os.path.dirname(base_dir))):
        candidate = os.path.join(parent, text)
        if os.path.isfile(candidate):
            return candidate

    # Converted models keep their images in tex/, textures/, images/ and friends.
    for subdirectory in _TEXTURE_SUBDIRECTORIES:
        folder = os.path.join(base_dir, subdirectory)
        if not os.path.isdir(folder):
            continue
        candidate = os.path.join(folder, text)
        if os.path.isfile(candidate):
            return candidate

    # Filename case differs from what the source declared (common on Windows
    # authored assets moved from case-sensitive systems): match the basename.
    basename = os.path.basename(text)
    if basename:
        match = _case_insensitive_file(base_dir, basename)
        if match:
            return match
        try:
            with os.scandir(base_dir) as entries:
                for entry in entries:
                    if not entry.is_dir():
                        continue
                    match = _case_insensitive_file(entry.path, basename)
                    if match:
                        return match
        except OSError:
            return ""
    return ""


def _run_blender_extraction(blender_path: str, input_path: str, work_dir: str) -> dict:
    """Run the headless Blender extractor and return its MeshData payload."""
    script = get_blender_script_path()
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


def _load_texture_image(path: str) -> Optional[Image.Image]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with Image.open(path) as handle:
            return handle.convert("RGBA")
    except _IMAGE_OPEN_ERRORS:
        return None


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
    red, green, blue, alpha = color if color else (255, 255, 255, 255)
    return Image.new("RGBA", (SWATCH_SIZE, SWATCH_SIZE), (red, green, blue, alpha))


def _build_texture_set(
    mesh: MeshData, base_dir: str
) -> tuple[list[tuple[str, Image.Image]], list[str]]:
    """Pair every material slot with an image and a matching RenderWare name.

    Materials that resolve to the same source image file share one texture
    entry, and untextured materials with the same diffuse colour share one
    synthesized 64x64 swatch, so the dictionary never carries duplicates.
    """
    warnings: list[str] = []
    textures: list[tuple[str, Image.Image]] = []
    used_names: set[str] = set()
    name_by_source: dict[str, str] = {}
    name_by_swatch: dict[tuple[int, int, int, int], str] = {}
    synthesized = 0

    if not mesh.materials:
        fallback = sanitize_rw_name(mesh.name or "model")
        mesh.materials = [MeshMaterial(name="material_0", texture_name=fallback)]

    for material in mesh.materials:
        source_hint = (
            material.texture_name or material.texture_path or material.name or "texture"
        )
        resolved = _resolve_source_path(material.texture_path, base_dir)
        image = _load_texture_image(resolved)
        if image is not None:
            key = os.path.normcase(os.path.abspath(resolved))
            name = name_by_source.get(key)
            if name is None:
                name = _alloc_texture_name(source_hint, used_names)
                name_by_source[key] = name
                textures.append((name, image))
            material.texture_name = name
            continue

        color = _material_color_key(material)
        name = name_by_swatch.get(color)
        if name is None:
            name = _alloc_texture_name(source_hint, used_names)
            name_by_swatch[color] = name
            textures.append((name, _swatch_image(color)))
            synthesized += 1
            warnings.append(
                f"material {material.name!r} has no texture image on disk; "
                f"wrote a {SWATCH_SIZE}x{SWATCH_SIZE} colour swatch named {name!r}"
            )
        material.texture_name = name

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
) -> tuple[MeshData, str]:
    """Pick a backend, cascade on failure, and return ``(mesh, backend_name)``."""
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
        # are always available as the fallback.
        if blender_path and blender_info and blender_info.get("addons", {}).get("mmd_tools"):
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


def _default_output_dir(input_path: str) -> str:
    """Directory the pair is written into when the caller names none."""
    parent = os.path.dirname(os.path.abspath(input_path))
    try:
        if parent and os.access(parent, os.W_OK):
            return parent
    except OSError:
        pass
    return os.path.join(DEFAULT_CONVERTED_DIR, "3D", "RenderWare")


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
    # GTA SA IMG CDirectory entries are 24 byte null terminated buffers: 19
    # ASCII characters of stem plus the ".dff"/".txd" extension and a NUL.
    stem = (
        sanitize_rw_name(os.path.splitext(os.path.basename(source))[0] or "model")[:19]
        .rstrip("._-")
        or "model"
    )

    warnings: list[str] = []
    work_dir = ""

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

    if not source or not os.path.isfile(source):
        return _failure(f"input file does not exist: {input_path}")
    if extension not in SUPPORTED_3D_INPUT_EXTENSIONS:
        return _failure(
            f"{extension or '(no extension)'} is not a supported 3D input; "
            f"supported: {', '.join(SUPPORTED_3D_INPUT_EXTENSIONS)}"
        )

    target_dir = output_dir or _default_output_dir(source)
    target_dir = os.path.abspath(os.path.expanduser(str(target_dir)))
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
        extension in BLENDER_REQUIRED_EXTENSIONS
        or extension in MMD_EXTENSIONS
        or prefer_blender
    ):
        try:
            blender_info = detect_blender_info(blender_path)
        except OSError as exc:
            warnings.append(f"Blender addon probe failed: {exc}")
            blender_info = None

    try:
        work_dir = tempfile.mkdtemp(prefix="janeconverter-rw-")
        try:
            mesh, backend = _extract_mesh(
                source,
                extension,
                resolved_blender,
                blender_info,
                prefer_blender,
                work_dir,
                warnings,
            )
        except (RwConvertError, MeshParseError, OSError) as exc:
            return _failure(str(exc), "blender" if resolved_blender else "native")

        textures, texture_warnings = _build_texture_set(
            mesh, os.path.dirname(source)
        )
        warnings.extend(texture_warnings)
        _consolidate_materials(mesh)

        # The .dff and .txd pair shares one budget: the mesh may take at most
        # 55 percent of it, never eating into a 25 percent reserve for the
        # texture dictionary. Whatever the mesh leaves is available to the .txd.
        dff_cap = max(
            MIN_SIZE_BYTES // 2,
            min(
                int(budget_bytes * 0.55),
                budget_bytes - int(budget_bytes * 0.25),
            ),
        )
        dff_size, decimation_ratio, vertex_count, triangle_count, dff_warnings = (
            write_dff_with_budget(
                mesh, dff_path, dff_cap, rw_version, rigged=rigged
            )
        )
        warnings.extend(dff_warnings)

        txd_cap = max(MIN_SIZE_BYTES // 2, budget_bytes - dff_size)
        txd_size, texture_ladder_dim, txd_warnings = write_txd_with_budget(
            textures, txd_path, txd_cap, rw_version, platform_id, device_id
        )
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
            texture_count=len(textures),
            decimation_ratio=float(decimation_ratio),
            texture_max_dim=int(texture_max_dim),
            backend_used=backend,
            verified=bool(verdict["verified"]),
            preview_verified=bool(verdict["preview_verified"]),
            preset=str(target["id"]),
            warnings=warnings,
            error=error,
        )
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
