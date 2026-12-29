"""
Headless Blender 3D-to-3D interchange backend.

``BLENDER_INTERCHANGE_SCRIPT`` is executed *by Blender*, never imported for
its side effects::

    blender --background -noaudio --python mesh3d_interchange.py -- \
        --input model.fbx --output model.glb --target-format glb \
        [--decimate-ratio 0.5] [--pack-textures]

Import/export operators mirror the Blender 4.x/5.x compatibility table used by
the RenderWare extractor (``wm.*`` operators with legacy ``import_scene.*`` /
``export_scene.*`` / ``import_mesh.*`` / ``export_mesh.*`` fallbacks).

The script prints a single marked summary line::

    JCN_MESH3D_JSON:{"vertex_count": ..., "triangle_count": ...,
                     "output_path": ..., "output_size_bytes": ...}
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile

from ..binaries import get_blender_binary, run_subprocess_binary

SUMMARY_MARKER = "JCN_MESH3D_JSON:"
INTERCHANGE_TIMEOUT = 600.0
MIN_DECIMATE_RATIO = 0.05
MAX_DECIMATE_RATIO = 1.0


class BlenderInterchangeError(RuntimeError):
    """Raised when the headless Blender interchange backend cannot run or fails."""


BLENDER_INTERCHANGE_SCRIPT = r'''"""Headless Blender 3D-to-3D interchange script for JaneConverter mesh3d.

Run by Blender:
    blender --background -noaudio --python mesh3d_interchange.py -- \
        --input source.fbx --output target.glb --target-format glb \
        [--decimate-ratio 0.5] [--pack-textures]
"""

import argparse
import json
import os
import sys
import traceback

SCRIPT_VERSION = "1.0"
SUMMARY_MARKER = "JCN_MESH3D_JSON:"

# Import operators per extension, in try order. Blender moved several importers
# to ``wm.*`` in 4.0, so both spellings are attempted.
IMPORT_PLAN = {
    ".obj": ("wm.obj_import", "import_scene.obj"),
    ".fbx": ("import_scene.fbx",),
    ".glb": ("import_scene.gltf",),
    ".gltf": ("import_scene.gltf",),
    ".dae": ("wm.collada_import", "import_scene.collada_import"),
    ".stl": ("wm.stl_import", "import_mesh.stl"),
    ".ply": ("wm.ply_import", "import_mesh.ply"),
    ".abc": ("wm.alembic_import",),
    ".usd": ("wm.usd_import",),
    ".usda": ("wm.usd_import",),
    ".usdc": ("wm.usd_import",),
    ".usdz": ("wm.usd_import",),
    ".x3d": ("import_scene.x3d",),
    ".wrl": ("import_scene.x3d",),
    ".blend": (),
    ".pmx": (),
    ".pmd": (),
}

MMD_EXTENSIONS = (".pmx", ".pmd")

MMD_ADDON_MODULES = (
    "mmd_tools",
    "bl_ext.blender_org.mmd_tools",
    "bl_ext.user_default.mmd_tools",
    "cats_blender_plugin",
)

# Export operators per target format, in try order. The first entry is the
# modern Blender 4.x/5.x operator, later entries are legacy fallbacks.
EXPORT_PLAN = {
    "glb": (
        ("export_scene.gltf", {"export_format": "GLB"}),
    ),
    "gltf": (
        ("export_scene.gltf", {"export_format": "GLTF_SEPARATE"}),
    ),
    "fbx": (
        ("export_scene.fbx", {}),
    ),
    "obj": (
        ("wm.obj_export", {}),
        ("export_scene.obj", {}),
    ),
    "stl": (
        ("wm.stl_export", {}),
        ("export_mesh.stl", {}),
    ),
    "ply": (
        ("wm.ply_export", {}),
        ("export_mesh.ply", {}),
    ),
    "usd": (
        ("wm.usd_export", {}),
    ),
    "usdz": (
        ("wm.usd_export", {}),
    ),
    "abc": (
        ("wm.alembic_export", {}),
    ),
    "dae": (
        ("wm.collada_export", {}),
    ),
}


def _parse_args(argv):
    args = list(argv)
    if "--" in args:
        args = args[args.index("--") + 1:]
    elif args:
        args = args[1:]

    parser = argparse.ArgumentParser(
        prog="mesh3d_interchange.py",
        description="Convert one 3D asset between interchange formats via Blender.",
    )
    parser.add_argument("--input", required=True, help="Source 3D file to import.")
    parser.add_argument("--output", required=True, help="Destination file to export.")
    parser.add_argument("--target-format", required=True, help="Target format key.")
    parser.add_argument(
        "--decimate-ratio",
        type=float,
        default=None,
        help="Collapse decimation ratio clamped to 0.05..1.0 (1.0 keeps everything).",
    )
    parser.add_argument(
        "--pack-textures",
        action="store_true",
        help="Pack external textures into the blend data before export.",
    )
    return parser.parse_args(args)


def _get_operator(bpy, dotted):
    target = bpy.ops
    for part in dotted.split("."):
        target = getattr(target, part, None)
        if target is None:
            return None
    return target


def _enable_addon(bpy, modules):
    for module in modules:
        operator = getattr(bpy.ops.preferences, "addon_enable", None)
        if operator is None:
            return ""
        try:
            operator(module=module)
            return module
        except Exception:
            continue
    return ""


def _reset_scene(bpy):
    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        return
    except Exception:
        pass
    try:
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
    except Exception:
        pass


def _mesh_objects(bpy):
    objects = []
    try:
        objects = [obj for obj in bpy.context.view_layer.objects if obj.type == "MESH"]
    except Exception:
        objects = []
    if objects:
        return objects
    return [obj for obj in bpy.data.objects if obj.type == "MESH"]


def _import_mmd(bpy, source):
    module = _enable_addon(bpy, MMD_ADDON_MODULES)
    importer = _get_operator(bpy, "mmd_tools.import_model")
    if importer is None:
        raise RuntimeError(
            "MMD import requires the mmd_tools addon (or CATS blender plugin). "
            "Tried: " + ", ".join(MMD_ADDON_MODULES)
        )
    directory, filename = os.path.split(os.path.abspath(source))
    attempts = (
        {"directory": directory, "files": [{"name": filename}], "scale": 1.0},
        {"filepath": source, "scale": 1.0},
        {"filepath": source},
    )
    errors = []
    for kwargs in attempts:
        try:
            importer(**kwargs)
            if _mesh_objects(bpy):
                return
        except Exception as exc:
            errors.append(str(exc))
    detail = " | ".join(errors) if errors else "importer returned no mesh data"
    raise RuntimeError(
        "mmd_tools import failed for %r (%s): %s" % (source, module or "addon", detail)
    )


def _import_asset(bpy, source):
    extension = os.path.splitext(source)[1].lower()

    if extension == ".blend":
        bpy.ops.wm.open_mainfile(filepath=source)
        return

    if extension in MMD_EXTENSIONS:
        _import_mmd(bpy, source)
        return

    plan = IMPORT_PLAN.get(extension, ())
    if not plan:
        plan = ("wm.obj_import", "import_scene.gltf", "import_scene.fbx")

    errors = []
    for operator_name in plan:
        operator = _get_operator(bpy, operator_name)
        if operator is None:
            continue
        try:
            operator(filepath=source)
            if _mesh_objects(bpy):
                return
        except Exception as exc:
            errors.append("%s: %s" % (operator_name, exc))
    detail = " | ".join(errors) if errors else "no compatible importer found"
    raise RuntimeError("Cannot import %r: %s" % (source, detail))


def _select_only(bpy, objects):
    try:
        bpy.ops.object.select_all(action="DESELECT")
    except Exception:
        for obj in bpy.data.objects:
            try:
                obj.select_set(False)
            except Exception:
                continue
    for obj in objects:
        try:
            obj.select_set(True)
        except Exception:
            continue
    if objects:
        try:
            bpy.context.view_layer.objects.active = objects[0]
        except Exception:
            pass


def _apply_decimation(bpy, objects, ratio):
    """Attach and apply a collapse decimate modifier to every mesh object."""
    for obj in objects:
        try:
            modifier = obj.modifiers.new(name="JaneConverterDecimate", type="DECIMATE")
            modifier.decimate_type = "COLLAPSE"
            modifier.ratio = ratio
            modifier.use_collapse_triangulate = True
        except Exception:
            continue
        try:
            _select_only(bpy, [obj])
        except Exception:
            pass
        applied = False
        try:
            bpy.ops.object.modifier_apply(modifier=modifier.name)
            applied = True
        except Exception:
            applied = False
        if not applied:
            try:
                bpy.ops.object.convert(target="MESH")
            except Exception:
                pass


def _pack_textures(bpy):
    try:
        bpy.ops.file.pack_all()
    except Exception:
        pass


def _export_asset(bpy, target_format, output_path):
    plan = EXPORT_PLAN.get(target_format)
    if not plan:
        raise RuntimeError("Unsupported target format: %r" % (target_format,))
    folder = os.path.dirname(os.path.abspath(output_path))
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            pass
    errors = []
    for operator_name, kwargs in plan:
        operator = _get_operator(bpy, operator_name)
        if operator is None:
            continue
        attempts = []
        if kwargs:
            payload = dict(kwargs)
            payload["filepath"] = output_path
            attempts.append(payload)
        attempts.append({"filepath": output_path})
        for attempt in attempts:
            try:
                operator(**attempt)
            except Exception as exc:
                errors.append("%s: %s" % (operator_name, exc))
                continue
            if os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return output_path
            errors.append("%s: exporter produced no output" % (operator_name,))
    detail = " | ".join(errors) if errors else "no compatible exporter found"
    raise RuntimeError("Cannot export %r as %s: %s" % (output_path, target_format, detail))


def _mesh_statistics(bpy):
    vertex_count = 0
    triangle_count = 0
    for obj in _mesh_objects(bpy):
        mesh = getattr(obj, "data", None)
        if mesh is None:
            continue
        try:
            vertex_count += len(mesh.vertices)
        except Exception:
            pass
        try:
            for polygon in mesh.polygons:
                triangle_count += max(0, len(polygon.vertices) - 2)
        except Exception:
            pass
    return vertex_count, triangle_count


def main(argv=None):
    args = _parse_args(sys.argv if argv is None else argv)

    try:
        import bpy
    except ImportError:
        sys.stderr.write(
            "mesh3d_interchange.py must be run by Blender: "
            "blender --background -noaudio --python mesh3d_interchange.py -- ...\n"
        )
        return 2

    source = os.path.abspath(os.path.expanduser(args.input))
    if not os.path.isfile(source):
        sys.stderr.write("mesh3d_interchange.py: input not found: %s\n" % (source,))
        return 3

    output_path = os.path.abspath(os.path.expanduser(args.output))
    target_format = (args.target_format or "").strip().lower().lstrip(".")

    ratio = args.decimate_ratio
    if ratio is None:
        ratio = 1.0
    else:
        try:
            ratio = float(ratio)
        except (TypeError, ValueError):
            ratio = 1.0
        ratio = max(0.05, min(1.0, ratio))

    try:
        _reset_scene(bpy)
        _import_asset(bpy, source)
        objects = _mesh_objects(bpy)
        if ratio < 1.0 and objects:
            _apply_decimation(bpy, objects, ratio)
        if args.pack_textures:
            _pack_textures(bpy)
        _export_asset(bpy, target_format, output_path)
        vertex_count, triangle_count = _mesh_statistics(bpy)
        output_size = os.path.getsize(output_path) if os.path.isfile(output_path) else 0
        summary = {
            "vertex_count": int(vertex_count),
            "triangle_count": int(triangle_count),
            "output_path": output_path,
            "output_size_bytes": int(output_size),
        }
        print(SUMMARY_MARKER + json.dumps(summary))
        return 0
    except Exception:
        traceback.print_exc()
        sys.stderr.write("mesh3d_interchange.py: conversion failed\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
'''


def clamp_decimate_ratio(ratio):
    """Clamp a requested decimation ratio into ``0.05..1.0``.

    ``None`` means "no decimation requested" and is returned unchanged. Values
    at or above ``1.0`` collapse to ``1.0`` (keep everything); values below the
    floor clamp to ``0.05`` so a degenerate mesh is never requested.
    """
    if ratio is None:
        return None
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return None
    if value != value:  # NaN
        return None
    return max(MIN_DECIMATE_RATIO, min(MAX_DECIMATE_RATIO, value))


def parse_summary(text: str):
    """Extract the last ``JCN_MESH3D_JSON:`` payload from Blender output."""
    if not text:
        return None
    for line in reversed(text.splitlines()):
        marker_index = line.find(SUMMARY_MARKER)
        if marker_index == -1:
            continue
        payload = line[marker_index + len(SUMMARY_MARKER):].strip()
        if not payload:
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def run_blender_interchange(
    source_path: str,
    target_format: str,
    output_path: str,
    decimate_ratio=None,
    pack_textures: bool = False,
    blender_path=None,
    timeout: float = INTERCHANGE_TIMEOUT,
) -> dict:
    """Convert *source_path* to *target_format* at *output_path* via Blender.

    Returns ``{"vertex_count", "triangle_count", "output_path",
    "output_size_bytes"}`` parsed from the script's marked JSON summary.
    """
    source = os.path.abspath(str(source_path)) if source_path else ""
    if not source or not os.path.isfile(source):
        raise BlenderInterchangeError(f"Source mesh file not found: {source_path}")
    target = str(target_format or "").strip().lower().lstrip(".")
    if not target:
        raise BlenderInterchangeError("No target format supplied")
    output = os.path.abspath(str(output_path))
    folder = os.path.dirname(output)
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            raise BlenderInterchangeError(
                f"Cannot create output directory {folder}: {exc}"
            ) from exc

    blender = get_blender_binary(blender_path)
    if not blender:
        raise BlenderInterchangeError(
            f"Converting to {target.upper()} requires headless Blender, which is "
            "not installed. Install Blender or set JANECONVERTER_BLENDER_PATH "
            "(or pass blender_path) to a Blender executable."
        )

    work_dir = tempfile.mkdtemp(prefix="jcn_mesh3d_")
    script_path = os.path.join(work_dir, "mesh3d_interchange.py")
    try:
        try:
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write(BLENDER_INTERCHANGE_SCRIPT)
        except OSError as exc:
            raise BlenderInterchangeError(
                f"Cannot stage the Blender interchange script: {exc}"
            ) from exc

        argv = [
            blender,
            "--background",
            "-noaudio",
            "--python",
            script_path,
            "--",
            "--input",
            source,
            "--output",
            output,
            "--target-format",
            target,
        ]
        clamped = clamp_decimate_ratio(decimate_ratio)
        if clamped is not None:
            argv.extend(["--decimate-ratio", f"{clamped:g}"])
        if pack_textures:
            argv.append("--pack-textures")

        code, stdout, stderr = run_subprocess_binary(argv, timeout=timeout)
        summary = parse_summary(stdout) or parse_summary(stderr)
        if code != 0:
            detail = [
                line.strip()
                for line in (stderr or stdout).splitlines()
                if line.strip()
            ]
            tail = detail[-1] if detail else ""
            raise BlenderInterchangeError(
                f"Blender exited with code {code}" + (f": {tail}" if tail else "")
            )
        if not os.path.isfile(output):
            raise BlenderInterchangeError(
                f"Blender reported success but produced no output file at {output}"
            )
        output_size = os.path.getsize(output)
        vertex_count = 0
        triangle_count = 0
        if summary:
            try:
                vertex_count = int(summary.get("vertex_count", 0))
                triangle_count = int(summary.get("triangle_count", 0))
            except (TypeError, ValueError):
                vertex_count = 0
                triangle_count = 0
        return {
            "vertex_count": vertex_count,
            "triangle_count": triangle_count,
            "output_path": output,
            "output_size_bytes": int(output_size),
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
