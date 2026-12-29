"""
General 3D-to-3D mesh interchange converter.

Two backends feed one result schema:

* **Native** pure-Python fast path (:mod:`janeconverter.mesh3d.native`) for
  ``.obj``, ``.stl``, ``.ply`` and ``.glb`` when no Blender-only feature
  (decimation, texture packing, forced Blender) is requested. Runs in
  milliseconds with no external dependencies.
* **Blender** headless backend (:mod:`janeconverter.mesh3d.blender_interchange`)
  for every other input/output combination (``.fbx``, ``.dae``, ``.usd``,
  ``.abc``, ``.pmx``, decimation, texture packing, etc.).

:func:`convert_mesh` converts one file and returns a camelCase result dict.
:func:`batch_convert_meshes` converts several files and collects per-item
results without aborting the whole batch when one item fails.
"""

from __future__ import annotations

import os

from . import blender_interchange
from .blender_interchange import BlenderInterchangeError
from .native import Mesh3DError, load_mesh, save_mesh

SUPPORTED_3D_INPUT_FORMATS = {
    "obj",
    "fbx",
    "glb",
    "gltf",
    "dae",
    "stl",
    "ply",
    "abc",
    "usd",
    "usda",
    "usdc",
    "usdz",
    "x3d",
    "wrl",
    "blend",
    "pmx",
    "pmd",
}

SUPPORTED_3D_OUTPUT_FORMATS = {
    "glb",
    "gltf",
    "fbx",
    "obj",
    "stl",
    "ply",
    "dae",
    "usdz",
    "abc",
}

NATIVE_3D_FORMATS = {"obj", "stl", "ply", "glb"}


def _normalize_format(value) -> str:
    return str(value or "").strip().lower().lstrip(".")


def _source_format_from_path(path) -> str:
    return os.path.splitext(str(path or ""))[1].lower().lstrip(".")


def _resolve_output_dir(source_path: str, output_dir) -> str:
    if output_dir:
        directory = os.path.abspath(os.path.expanduser(str(output_dir)))
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as exc:
            raise Mesh3DError(
                f"Cannot create output directory {directory}: {exc}"
            ) from exc
        return directory
    parent = os.path.dirname(os.path.abspath(source_path))
    return parent or os.getcwd()


def _output_path_for(source_path: str, output_dir, target_format: str) -> str:
    directory = _resolve_output_dir(source_path, output_dir)
    stem = os.path.splitext(os.path.basename(source_path))[0] or "mesh"
    candidate = os.path.join(directory, f"{stem}.{target_format}")
    if os.path.normcase(os.path.abspath(candidate)) == os.path.normcase(
        os.path.abspath(source_path)
    ):
        candidate = os.path.join(directory, f"{stem}_converted.{target_format}")
    return candidate


def _can_use_native(
    source_format: str,
    target_format: str,
    decimate_ratio,
    pack_textures: bool,
    prefer_blender: bool,
) -> bool:
    if prefer_blender or pack_textures:
        return False
    if decimate_ratio is not None:
        return False
    return (
        source_format in NATIVE_3D_FORMATS and target_format in NATIVE_3D_FORMATS
    )


def convert_mesh(
    source_path,
    target_format: str,
    output_dir=None,
    decimate_ratio=None,
    pack_textures: bool = False,
    blender_path=None,
    prefer_blender: bool = False,
) -> dict:
    """Convert one 3D mesh file to *target_format*.

    Returns a camelCase result dict::

        {
          "success": True,
          "sourcePath": str,
          "outputPath": str,
          "sourceFormat": str,
          "targetFormat": str,
          "backend": "native" | "blender",
          "vertexCount": int,
          "triangleCount": int,
          "outputSizeBytes": int,
        }

    Raises :class:`Mesh3DError` for invalid inputs/formats and malformed
    native files, and :class:`BlenderInterchangeError` when a Blender-only
    conversion is requested but Blender is unavailable or fails.
    """
    if not source_path:
        raise Mesh3DError("No source mesh path supplied")
    source = os.path.abspath(os.path.expanduser(str(source_path)))
    if not os.path.isfile(source):
        raise Mesh3DError(f"Source mesh file not found: {source_path}")

    source_format = _source_format_from_path(source)
    if source_format not in SUPPORTED_3D_INPUT_FORMATS:
        raise Mesh3DError(
            f"Unsupported 3D input format: {source_format or '(none)'}; "
            f"supported: {', '.join(sorted(SUPPORTED_3D_INPUT_FORMATS))}"
        )
    target = _normalize_format(target_format)
    if target not in SUPPORTED_3D_OUTPUT_FORMATS:
        raise Mesh3DError(
            f"Unsupported 3D output format: {target or '(none)'}; "
            f"supported: {', '.join(sorted(SUPPORTED_3D_OUTPUT_FORMATS))}"
        )

    output_path = _output_path_for(source, output_dir, target)

    if _can_use_native(
        source_format, target, decimate_ratio, pack_textures, prefer_blender
    ):
        mesh = load_mesh(source)
        save_mesh(output_path, mesh, target)
        try:
            output_size = os.path.getsize(output_path)
        except OSError as exc:
            raise Mesh3DError(
                f"Native conversion produced no output file at {output_path}: {exc}"
            ) from exc
        return {
            "success": True,
            "sourcePath": source,
            "outputPath": output_path,
            "sourceFormat": source_format,
            "targetFormat": target,
            "backend": "native",
            "vertexCount": int(mesh.vertex_count),
            "triangleCount": int(mesh.triangle_count),
            "outputSizeBytes": int(output_size),
        }

    result = blender_interchange.run_blender_interchange(
        source,
        target,
        output_path,
        decimate_ratio=decimate_ratio,
        pack_textures=pack_textures,
        blender_path=blender_path,
    )
    return {
        "success": True,
        "sourcePath": source,
        "outputPath": result.get("output_path") or output_path,
        "sourceFormat": source_format,
        "targetFormat": target,
        "backend": "blender",
        "vertexCount": int(result.get("vertex_count", 0)),
        "triangleCount": int(result.get("triangle_count", 0)),
        "outputSizeBytes": int(result.get("output_size_bytes", 0)),
    }


def batch_convert_meshes(
    source_paths,
    target_format: str,
    output_dir=None,
    decimate_ratio=None,
    pack_textures: bool = False,
    blender_path=None,
    prefer_blender: bool = False,
) -> dict:
    """Convert multiple mesh files, collecting per-item results.

    A single failure never aborts the batch: failed items carry
    ``"success": False`` and an ``"error"`` message while remaining items
    continue converting.

    Returns::

        {
          "success": bool,        # True when every item converted
          "targetFormat": str,
          "total": int,
          "succeeded": int,
          "failed": int,
          "results": [ ...per-item result dicts... ],
        }
    """
    target = _normalize_format(target_format)
    results: list[dict] = []
    succeeded = 0
    failed = 0

    for source_path in list(source_paths or []):
        try:
            item = convert_mesh(
                source_path,
                target,
                output_dir=output_dir,
                decimate_ratio=decimate_ratio,
                pack_textures=pack_textures,
                blender_path=blender_path,
                prefer_blender=prefer_blender,
            )
            results.append(item)
            succeeded += 1
        except Exception as exc:
            source = ""
            if source_path:
                try:
                    source = os.path.abspath(
                        os.path.expanduser(str(source_path))
                    )
                except (OSError, ValueError):
                    source = str(source_path)
            results.append(
                {
                    "success": False,
                    "sourcePath": source,
                    "outputPath": "",
                    "sourceFormat": _source_format_from_path(source),
                    "targetFormat": target,
                    "backend": "",
                    "vertexCount": 0,
                    "triangleCount": 0,
                    "outputSizeBytes": 0,
                    "error": str(exc),
                }
            )
            failed += 1

    total = len(results)
    return {
        "success": failed == 0,
        "targetFormat": target,
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }


__all__ = [
    "SUPPORTED_3D_INPUT_FORMATS",
    "SUPPORTED_3D_OUTPUT_FORMATS",
    "NATIVE_3D_FORMATS",
    "BlenderInterchangeError",
    "convert_mesh",
    "batch_convert_meshes",
]
