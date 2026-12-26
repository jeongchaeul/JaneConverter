"""Headless Blender mesh extractor for the JaneConverter RenderWare pipeline.

This file is executed *by Blender*, never imported for its side effects::

    blender --background --factory-startup --python blender_script.py -- \
        --input model.fbx --out-json mesh.json --tex-dir textures \
        [--decimate-ratio 1.0] [--export-dff model.dff]

``bpy`` is imported inside :func:`main` so the module can be imported (and its
path helper used) from a regular CPython interpreter where Blender is absent.

Output JSON matches the ``MeshData`` schema used by the Python engine::

    {
      "name": str,
      "vertices": [[x, y, z], ...],
      "normals": [[nx, ny, nz], ...],
      "uvs": [[u, v], ...],
      "faces": [[v0, v1, v2, material_index], ...],
      "materials": [
        {"name": str, "texture_name": str, "texture_path": str,
         "color": [r, g, b, a]}, ...
      ]
    }
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import traceback

SCRIPT_VERSION = "1.0"

# Import operators per extension, in try order. Blender moved several importers
# to ``wm.*`` in 4.0, so both spellings are attempted.
IMPORT_PLAN = {
    ".obj": ("wm.obj_import", "import_scene.obj"),
    ".fbx": ("import_scene.fbx",),
    ".glb": ("import_scene.gltf",),
    ".gltf": ("import_scene.gltf",),
    ".dae": ("wm.collada_import",),
    ".stl": ("wm.stl_import", "import_mesh.stl"),
    ".ply": ("wm.ply_import", "import_mesh.ply"),
    ".abc": ("wm.alembic_import",),
    ".usd": ("wm.usd_import",),
    ".usda": ("wm.usd_import",),
    ".usdc": ("wm.usd_import",),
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

DFF_ADDON_MODULES = (
    "DragonFF",
    "io_scene_dragonff",
    "bl_ext.blender_org.io_scene_dragonff",
    "bl_ext.user_default.io_scene_dragonff",
)

INVALID_FILENAME_CHARS = '<>:"/\\|?*'

# Socket names that carry a surface colour. ``mmd_tools`` shader groups expose
# ``Base Color``/``Base Tex``, older MMD trees expose ``Diffuse``.
COLOR_INPUT_NAMES = (
    "base color",
    "basecolor",
    "base color tex",
    "base tex",
    "base_tex",
    "diffuse",
    "albedo",
    "color",
    "colour",
)

# Sockets that carry data rather than colour: an image wired into one of these
# is a normal/bump/roughness/sphere map, never the diffuse texture.
NON_COLOR_NAMES = (
    "normal",
    "bump",
    "tangent",
    "roughness",
    "metallic",
    "metalness",
    "specular",
    "glossiness",
    "gloss",
    "displacement",
    "height",
    "alpha",
    "transmission",
    "refraction",
    "subsurface",
    "clearcoat",
    "sheen",
    "occlusion",
    "toon",
    "outline",
    "mask",
    "emission",
    "emit",
    "sphere",
    "spa",
    "spy",
    "sph",
)

NON_COLOR_NODE_IDS = frozenset(
    {"ShaderNodeNormalMap", "ShaderNodeBump", "ShaderNodeTangent"}
)

# Guard against pathological (or cyclic) node graphs while walking upstream.
MAX_NODE_DEPTH = 24


# ---------------------------------------------------------------------------
# Path helper (importable outside Blender)
# ---------------------------------------------------------------------------

# A packaged runtime may not ship Python sources, so a frozen build carries the
# extractor as this data file. Blender can only be pointed at a ``.py`` path, so
# :func:`materialize_blender_script` copies it into the conversion work
# directory, which the caller deletes when the conversion ends.
SCRIPT_SOURCE_NAME = "blender_script.src"
SCRIPT_RUNTIME_NAME = "blender_script.py"

# Directory layouts an extractor may sit in, most specific first.
_FROZEN_SCRIPT_LAYOUTS = (
    ("janeconverter", "renderware"),
    ("renderware",),
    (),
)


def _frozen_script_roots() -> list:
    """Directories a frozen (PyInstaller) build keeps the extractor in."""
    roots = []
    bundle_dir = getattr(sys, "_MEIPASS", "")
    if bundle_dir:
        roots.append(os.path.abspath(bundle_dir))
    executable = getattr(sys, "executable", "")
    if executable:
        root = os.path.dirname(os.path.abspath(executable))
        if root not in roots:
            roots.append(root)
    return roots


def get_blender_script_path() -> str:
    """Absolute path to this script, including inside PyInstaller bundles.

    A source checkout and an editable install carry ``blender_script.py``; a
    frozen build carries ``blender_script.src``, because its runtime rejects
    every ``*.py`` file. Whichever exists on disk is returned, so a caller that
    needs something Blender can execute goes through
    :func:`materialize_blender_script`.
    """
    frozen = getattr(sys, "frozen", False)
    if frozen:
        for root in _frozen_script_roots():
            for layout in _FROZEN_SCRIPT_LAYOUTS:
                for name in (SCRIPT_RUNTIME_NAME, SCRIPT_SOURCE_NAME):
                    candidate = os.path.join(root, *layout, name)
                    if os.path.isfile(candidate):
                        return candidate
    module_file = globals().get("__file__")
    if module_file:
        return os.path.abspath(module_file)
    # ``__main__`` executed without a real file: probe next to the package.
    here = os.path.dirname(os.path.abspath(sys.argv[0])) if sys.argv and sys.argv[0] else os.getcwd()
    for name in (SCRIPT_RUNTIME_NAME, SCRIPT_SOURCE_NAME):
        for relative in (
            ("renderware", name),
            (name,),
        ):
            candidate = os.path.join(here, *relative)
            if os.path.isfile(candidate):
                return os.path.abspath(candidate)
    return os.path.abspath(os.path.join(here, SCRIPT_RUNTIME_NAME))


def materialize_blender_script(work_dir: str) -> str:
    """Return a runnable ``.py`` extractor, staging it into *work_dir* if needed.

    A frozen build ships ``blender_script.src`` and an editable checkout already
    has the real ``blender_script.py``. The data file is copied to
    ``work_dir/blender_script.py`` so Blender is always handed Python source,
    and the caller's work directory cleanup removes it again. A path that is
    neither an existing source nor a staged data file is returned unchanged, so
    the caller reports the same missing-script error it always did.
    """
    script = get_blender_script_path()
    if script.lower().endswith(SCRIPT_RUNTIME_NAME):
        return script
    if not script.lower().endswith(SCRIPT_SOURCE_NAME) or not os.path.isfile(script):
        return script
    staged = os.path.join(work_dir, SCRIPT_RUNTIME_NAME)
    if not os.path.isfile(staged):
        shutil.copyfile(script, staged)
    return staged


# ---------------------------------------------------------------------------
# Argument handling
# ---------------------------------------------------------------------------

def _parse_args(argv) -> argparse.Namespace:
    """Parse arguments, ignoring Blender's own flags before ``--``."""
    args = list(argv)
    if "--" in args:
        args = args[args.index("--") + 1:]
    elif args:
        args = args[1:]

    parser = argparse.ArgumentParser(
        prog="blender_script.py",
        description="Extract JaneConverter MeshData JSON from a 3D asset via Blender.",
    )
    parser.add_argument("--input", required=True, help="Source model file to import.")
    parser.add_argument("--out-json", required=True, help="Destination MeshData JSON path.")
    parser.add_argument(
        "--tex-dir",
        default="",
        help="Folder that receives the extracted PNG textures (default: next to the JSON).",
    )
    parser.add_argument(
        "--decimate-ratio",
        type=float,
        default=1.0,
        help="Triangles to keep after collapse decimation (1.0 keeps everything).",
    )
    parser.add_argument(
        "--export-dff",
        default="",
        help="Optional path for a DragonFF (.dff) export of the joined mesh.",
    )
    return parser.parse_args(args)


# ---------------------------------------------------------------------------
# Blender helpers
# ---------------------------------------------------------------------------

def _safe_filename(name: str) -> str:
    """Filesystem-safe texture stem, with Windows reserved names neutralised."""
    stem = os.path.basename(name or "")
    stem = "".join("_" if ch in INVALID_FILENAME_CHARS or ord(ch) < 32 else ch for ch in stem)
    stem = stem.rstrip(". ").strip()
    if not stem:
        stem = "texture"
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"COM{i}" for i in range(1, 10))
    reserved.update(f"LPT{i}" for i in range(1, 10))
    if stem.split(".")[0].upper() in reserved:
        stem = f"_{stem}"
    return stem[:180]


def _get_operator(bpy, dotted: str):
    """Return ``bpy.ops.<dotted>`` or None when the operator does not exist."""
    target = bpy.ops
    for part in dotted.split("."):
        target = getattr(target, part, None)
        if target is None:
            return None
    return target


def _enable_addon(bpy, modules) -> str:
    """Enable the first importable addon from *modules*; returns its module name."""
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


def _reset_scene(bpy) -> None:
    """Start from an empty scene so only the imported asset is extracted."""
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
    """Mesh objects in the current scene, falling back to all mesh datablocks."""
    objects = []
    try:
        objects = [obj for obj in bpy.context.view_layer.objects if obj.type == "MESH"]
    except Exception:
        objects = []
    if objects:
        return objects
    return [obj for obj in bpy.data.objects if obj.type == "MESH"]


def _import_asset(bpy, source: str) -> None:
    """Import *source* with the appropriate Blender importer."""
    extension = os.path.splitext(source)[1].lower()

    if extension == ".blend":
        bpy.ops.wm.open_mainfile(filepath=source)
        return

    if extension in MMD_EXTENSIONS:
        _import_mmd(bpy, source)
        return

    plan = IMPORT_PLAN.get(extension, ())
    if not plan:
        # Unknown extension: let Blender sniff it as a generic mesh.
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
        except Exception as exc:  # keep trying the remaining importers
            errors.append(f"{operator_name}: {exc}")
    detail = " | ".join(errors) if errors else "no compatible importer found"
    raise RuntimeError(f"Cannot import {source!r}: {detail}")


def _import_mmd(bpy, source: str) -> None:
    """Import a MikuMikuDance model through the mmd_tools addon."""
    module = _enable_addon(bpy, MMD_ADDON_MODULES)
    importer = _get_operator(bpy, "mmd_tools.import_model")
    if importer is None:
        raise RuntimeError(
            "MMD import requires the mmd_tools addon (or CATS blender plugin). "
            f"Tried: {', '.join(MMD_ADDON_MODULES)}"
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
    raise RuntimeError(f"mmd_tools import failed for {source!r} ({module or 'addon'}): {detail}")


def _select_only(bpy, objects) -> None:
    """Select exactly *objects* and make the first one active."""
    try:
        bpy.ops.object.select_all(action="DESELECT")
    except Exception:
        for obj in bpy.data.objects:
            obj.select_set(False)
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


def _join_meshes(bpy, objects):
    """Apply transforms, join every mesh object, and return the merged object."""
    if not objects:
        return None
    _select_only(bpy, objects)
    try:
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    except Exception:
        pass

    joined = objects[0]
    if len(objects) > 1:
        try:
            bpy.ops.object.join()
            joined = bpy.context.view_layer.objects.active or joined
        except Exception:
            # Join can fail when objects live in different collections; the
            # eponymous object is still extracted below.
            joined = bpy.context.view_layer.objects.active or joined
    return joined


def _apply_decimation(bpy, obj, ratio: float) -> None:
    """Attach a collapse-decimate modifier that triangulates as it collapses."""
    if not (0.0 < ratio < 1.0):
        return
    modifier = obj.modifiers.new(name="JaneConverterDecimate", type="DECIMATE")
    modifier.decimate_type = "COLLAPSE"
    modifier.ratio = ratio
    modifier.use_collapse_triangulate = True


def _evaluated_mesh(bpy, obj):
    """Bake modifiers and return a fresh mesh datablock in object space."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = bpy.data.meshes.new_from_object(
        evaluated, preserve_all_data_layers=True, depsgraph=depsgraph
    )
    if mesh is None:
        mesh = obj.to_mesh()
    return mesh


def _triangulate(mesh) -> None:
    """Convert every polygon to triangles while preserving UVs and materials."""
    import bmesh

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bmesh.ops.triangulate(
            bm,
            faces=bm.faces[:],
            quad_method="BEAUTY",
            ngon_method="BEAUTY",
        )
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def _node_key(node) -> int:
    """Stable identity for a node or node tree, so cycles are detectable."""
    try:
        pointer = node.as_pointer()
        if pointer:
            return pointer
    except Exception:
        pass
    return id(node)


def _socket_name(socket) -> str:
    try:
        return (getattr(socket, "name", "") or "").strip().lower()
    except Exception:
        return ""


def _is_color_socket(socket) -> bool:
    """True for a socket that feeds a diffuse/base colour, not data maps."""
    name = _socket_name(socket)
    if not name:
        return False
    if any(key in name for key in NON_COLOR_NAMES):
        return False
    return any(key in name for key in COLOR_INPUT_NAMES)


def _is_principled(node) -> bool:
    """True for a Principled BSDF across Blender naming schemes.

    ``bl_idname`` is ``ShaderNodeBsdfPrincipled``; ``type`` is
    ``BSDF_PRINCIPLED``. Older code compared ``bl_idname`` to the type string.
    """
    return (
        getattr(node, "bl_idname", "") == "ShaderNodeBsdfPrincipled"
        or getattr(node, "type", "") == "BSDF_PRINCIPLED"
    )


def _is_image_node(node) -> bool:
    return (
        getattr(node, "bl_idname", "") == "ShaderNodeTexImage"
        and getattr(node, "image", None) is not None
    )


def _is_group_node(node) -> bool:
    return getattr(node, "bl_idname", "") == "ShaderNodeGroup"


def _image_feeds_non_color(node) -> bool:
    """True when *node* is wired into a normal/bump/roughness/metallic socket."""
    for output in getattr(node, "outputs", ()) or ():
        for link in getattr(output, "links", ()) or ():
            name = _socket_name(getattr(link, "to_socket", None))
            if name and any(key in name for key in NON_COLOR_NAMES):
                return True
            to_node = getattr(link, "to_node", None)
            if getattr(to_node, "bl_idname", "") in NON_COLOR_NODE_IDS:
                return True
    return False


def _fallback_image_node(nodes):
    """First image node not wired into a data map, else the first image node."""
    fallback = None
    for node in nodes:
        if not _is_image_node(node):
            continue
        if _image_feeds_non_color(node):
            if fallback is None:
                fallback = node
            continue
        return node
    return fallback


def _image_upstream_of_socket(socket, visited, trees, depth=0):
    """First image node reachable upstream of *socket*."""
    if socket is None or depth > MAX_NODE_DEPTH:
        return None
    for link in getattr(socket, "links", ()) or ():
        found = _image_upstream_of_node(
            getattr(link, "from_node", None), visited, trees, depth + 1
        )
        if found is not None:
            return found
    return None


def _image_upstream_of_node(node, visited, trees, depth=0):
    """Walk upstream from *node*, descending into shader group node trees."""
    if node is None or depth > MAX_NODE_DEPTH:
        return None
    key = _node_key(node)
    if key in visited:
        return None
    visited.add(key)
    if _is_image_node(node):
        return node
    if _is_group_node(node):
        subtree = getattr(node, "node_tree", None)
        if subtree is not None:
            found = _image_in_tree(subtree, visited, trees, depth + 1)
            if found is not None:
                return found
    for socket in getattr(node, "inputs", ()) or ():
        if not _is_color_socket(socket):
            continue
        found = _image_upstream_of_socket(socket, visited, trees, depth + 1)
        if found is not None:
            return found
    return None


def _image_in_tree(tree, visited, trees, depth=0):
    """First colour-feeding image node inside *tree* (group recursion target)."""
    if tree is None or depth > MAX_NODE_DEPTH:
        return None
    tree_key = _node_key(tree)
    if tree_key in trees:
        return None
    trees.add(tree_key)
    nodes = list(getattr(tree, "nodes", None) or ())

    for node in nodes:
        if not (_is_principled(node) or _is_group_node(node)):
            continue
        for socket in getattr(node, "inputs", ()) or ():
            if not _is_color_socket(socket):
                continue
            found = _image_upstream_of_socket(socket, visited, trees, depth + 1)
            if found is not None:
                return found

    for node in nodes:
        if _is_image_node(node):
            continue
        for socket in getattr(node, "inputs", ()) or ():
            if not _is_color_socket(socket):
                continue
            found = _image_upstream_of_socket(socket, visited, trees, depth + 1)
            if found is not None:
                return found

    return _fallback_image_node(nodes)


def _find_texture_node(material):
    """Return the image node feeding the material's base colour, if any.

    Walks upstream from the Base Color / Base Tex / Diffuse sockets so Mix,
    ColorRamp and ``mmd_tools`` shader-group setups resolve to the real diffuse
    texture instead of a toon or normal map. Falls back to the first image node
    that is not wired into a normal/bump/roughness/metallic socket.
    """
    node_tree = getattr(material, "node_tree", None)
    if node_tree is None:
        return None
    nodes = list(getattr(node_tree, "nodes", None) or ())
    if not nodes:
        return None

    visited = set()
    trees = {_node_key(node_tree)}

    # Shader nodes first: Principled BSDF (any naming scheme) and groups.
    for node in nodes:
        if not (_is_principled(node) or _is_group_node(node)):
            continue
        for socket in getattr(node, "inputs", ()) or ():
            if not _is_color_socket(socket):
                continue
            found = _image_upstream_of_socket(socket, visited, trees, 0)
            if found is not None:
                return found

    # Then any other node with a colour socket (Diffuse BSDF, Emission, Mix).
    for node in nodes:
        if _is_image_node(node):
            continue
        for socket in getattr(node, "inputs", ()) or ():
            if not _is_color_socket(socket):
                continue
            found = _image_upstream_of_socket(socket, visited, trees, 0)
            if found is not None:
                return found

    # Group nodes not reached through an input socket still hide textures.
    for node in nodes:
        if not _is_group_node(node):
            continue
        subtree = getattr(node, "node_tree", None)
        if subtree is None:
            continue
        found = _image_in_tree(subtree, visited, trees, 0)
        if found is not None:
            return found

    return _fallback_image_node(nodes)


def _material_color(material) -> list:
    """RGBA base colour of a material, defaulting to opaque white."""
    node_tree = getattr(material, "node_tree", None)
    if node_tree is not None:
        for node in getattr(node_tree, "nodes", ()) or ():
            if not _is_principled(node):
                continue
            socket = node.inputs.get("Base Color")
            if socket is not None:
                for link in getattr(socket, "links", ()):
                    if getattr(link, "from_node", None) is not None:
                        socket = None
                        break
                if socket is not None:
                    try:
                        value = socket.default_value
                        return [float(value[0]), float(value[1]), float(value[2]), float(value[3])]
                    except (IndexError, TypeError, AttributeError):
                        break
            break
    diffuse = getattr(material, "diffuse_color", None)
    if diffuse is not None:
        try:
            return [float(diffuse[0]), float(diffuse[1]), float(diffuse[2]), float(diffuse[3])]
        except (IndexError, TypeError, AttributeError):
            pass
    return [1.0, 1.0, 1.0, 1.0]


def _texture_source_path(bpy, image) -> str:
    """Absolute on-disk path of *image*'s source file, or "" when absent."""
    try:
        filepath = getattr(image, "filepath", "") or ""
    except Exception:
        return ""
    if not filepath:
        return ""
    try:
        resolved = bpy.path.abspath(filepath)
    except Exception:
        resolved = filepath
    if not resolved:
        return ""
    try:
        if os.path.isfile(resolved):
            return os.path.abspath(resolved)
    except OSError:
        return ""
    return ""


def _image_identity(image) -> tuple:
    """Identity of an image datablock, used to detect texture stem collisions.

    The datablock pointer wins because it survives ``image.save()`` rewriting
    ``image.filepath``; the datablock name (unique inside ``bpy.data.images``)
    is the fallback.
    """
    try:
        pointer = int(image.as_pointer() or 0)
    except Exception:
        pointer = 0
    if pointer:
        return ("pointer", pointer)
    return ("name", getattr(image, "name", "") or "")


def _is_stale_copy(candidate: str, source: str) -> bool:
    """True when *candidate* looks like an identical earlier copy of *source*."""
    if not source or not os.path.isfile(candidate):
        return False
    try:
        if os.path.normcase(candidate) == os.path.normcase(source):
            return True
        return os.path.getsize(candidate) == os.path.getsize(source)
    except (OSError, ValueError):
        return False


def _texture_target(tex_dir: str, stem: str, identity, used: dict, source: str = "") -> str:
    """Collision-free PNG path for *identity* inside *tex_dir*.

    Distinct image datablocks sharing a stem never overwrite each other: the
    second one gets ``stem_1.png``, the third ``stem_2.png`` and so on.
    """
    counter = 0
    while counter < 10000:
        filename = f"{stem}.png" if counter == 0 else f"{stem}_{counter}.png"
        candidate = os.path.abspath(os.path.join(tex_dir, filename))
        key = os.path.normcase(candidate)
        owner = used.get(key)
        if owner is not None:
            if owner == identity:
                return candidate
            counter += 1
            continue
        if not os.path.exists(candidate):
            used[key] = identity
            return candidate
        # Left behind by an earlier run: reuse it when it holds the same bytes,
        # or when the image only lives inside Blender and cannot be compared.
        if _is_stale_copy(candidate, source) or (counter == 0 and not source):
            used[key] = identity
            return candidate
        counter += 1
    return os.path.abspath(os.path.join(tex_dir, f"{stem}_{os.getpid()}.png"))


def _save_texture(bpy, image, tex_dir: str, used_stems=None) -> str:
    """Write *image* into *tex_dir* as PNG and return the written path.

    ``used_stems`` maps normalised target paths to the image identity that
    claimed them so two distinct images with the same stem are kept apart.
    When the write cannot happen at all the resolved source file is returned
    instead of dropping the texture and reporting nothing.
    """
    source = _texture_source_path(bpy, image)
    if not tex_dir:
        return source
    try:
        os.makedirs(tex_dir, exist_ok=True)
    except (OSError, ValueError):
        return source

    used = {} if used_stems is None else used_stems
    identity = _image_identity(image)
    stem = _safe_filename(os.path.splitext(image.name or "texture")[0])
    target = _texture_target(tex_dir, stem, identity, used, source)

    if source and source.lower().endswith(".png"):
        try:
            if os.path.normcase(source) != os.path.normcase(target):
                shutil.copyfile(source, target)
            if os.path.isfile(target):
                return target
        except (OSError, ValueError):
            pass

    try:
        image.file_format = "PNG"
        image.filepath_raw = target
        image.save()
    except Exception:
        return source
    return target if os.path.isfile(target) else source


def _collect_materials(bpy, obj, tex_dir: str) -> list:
    """Material records in slot order so face indices stay valid."""
    materials = []
    used_stems: dict = {}
    slots = getattr(obj, "material_slots", None) or []
    for slot in slots:
        material = getattr(slot, "material", None)
        if material is None:
            materials.append(
                {"name": "Material_Default", "texture_name": "", "texture_path": "", "color": [1.0, 1.0, 1.0, 1.0]}
            )
            continue
        texture_name = ""
        texture_path = ""
        node = _find_texture_node(material)
        if node is not None and getattr(node, "image", None) is not None:
            image = node.image
            texture_name = image.name or ""
            texture_path = _save_texture(bpy, image, tex_dir, used_stems)
            if texture_path and not texture_name:
                texture_name = os.path.basename(texture_path)
        materials.append(
            {
                "name": material.name or "Material",
                "texture_name": texture_name,
                "texture_path": texture_path,
                "color": _material_color(material),
            }
        )

    if not materials:
        mesh_materials = getattr(obj.data, "materials", None) or []
        for material in mesh_materials:
            if material is None:
                continue
            materials.append(
                {
                    "name": material.name or "Material",
                    "texture_name": "",
                    "texture_path": "",
                    "color": _material_color(material),
                }
            )
    if not materials:
        materials.append(
            {"name": "Material_Default", "texture_name": "", "texture_path": "", "color": [1.0, 1.0, 1.0, 1.0]}
        )
    return materials


def _extract_geometry(mesh, material_count: int) -> dict:
    """Flatten a triangulated mesh into vertex/normal/uv/face arrays.

    Vertices are split per unique (position, normal, uv) tuple so ``uvs`` and
    ``normals`` stay parallel to ``vertices`` even across UV seams.
    """
    if not mesh.uv_layers:
        try:
            mesh.uv_layers.new(name="UVMap")
        except Exception:
            pass
    uv_data = mesh.uv_layers.active.data if mesh.uv_layers else None

    vertices: list = []
    normals: list = []
    uvs: list = []
    faces: list = []
    lookup: dict = {}
    max_index = max(0, material_count - 1)

    for polygon in mesh.polygons:
        loop_indices = list(polygon.loop_indices)
        vertex_indices = list(polygon.vertices)
        if len(vertex_indices) != 3:
            # Triangulation should have removed these; skip defensively.
            continue
        material_index = polygon.material_index
        if material_index > max_index:
            material_index = 0
        corner_ids = []
        for corner in range(3):
            vertex_index = vertex_indices[corner]
            vertex = mesh.vertices[vertex_index]
            normal = vertex.normal
            uv = (0.0, 0.0)
            if uv_data is not None and corner < len(loop_indices):
                try:
                    uv = tuple(uv_data[loop_indices[corner]].uv)
                except (IndexError, KeyError):
                    uv = (0.0, 0.0)
            key = (
                vertex_index,
                round(normal[0], 4),
                round(normal[1], 4),
                round(normal[2], 4),
                round(uv[0], 5),
                round(uv[1], 5),
            )
            corner_id = lookup.get(key)
            if corner_id is None:
                corner_id = len(vertices)
                lookup[key] = corner_id
                vertices.append([round(float(vertex.co[0]), 6), round(float(vertex.co[1]), 6), round(float(vertex.co[2]), 6)])
                normals.append([round(float(normal[0]), 6), round(float(normal[1]), 6), round(float(normal[2]), 6)])
                uvs.append([round(float(uv[0]), 6), round(float(uv[1]), 6)])
            corner_ids.append(corner_id)
        faces.append([corner_ids[0], corner_ids[1], corner_ids[2], int(material_index)])

    return {"vertices": vertices, "normals": normals, "uvs": uvs, "faces": faces}


def _export_dff(bpy, target: str) -> str:
    """Optional DragonFF export; returns the written path or an empty string."""
    if not target:
        return ""
    _enable_addon(bpy, DFF_ADDON_MODULES)
    exporter = _get_operator(bpy, "export_scene.dff")
    if exporter is None:
        sys.stderr.write(
            "blender_script.py: DragonFF export operator unavailable, skipping --export-dff\n"
        )
        return ""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    except OSError:
        pass
    try:
        exporter(filepath=target)
    except Exception as exc:
        sys.stderr.write(f"blender_script.py: DFF export failed ({exc})\n")
        return ""
    return os.path.abspath(target) if os.path.isfile(target) else ""


def _empty_payload(name: str) -> dict:
    return {
        "name": name,
        "vertices": [],
        "normals": [],
        "uvs": [],
        "faces": [],
        "materials": [
            {"name": "Material_Default", "texture_name": "", "texture_path": "", "color": [1.0, 1.0, 1.0, 1.0]}
        ],
    }


def _write_json(payload: dict, destination: str) -> None:
    folder = os.path.dirname(os.path.abspath(destination))
    if folder:
        os.makedirs(folder, exist_ok=True)
    temporary = destination + ".part"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(temporary, destination)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    """Import, join, decimate, and extract one asset inside Blender."""
    args = _parse_args(sys.argv if argv is None else argv)

    try:
        import bpy
    except ImportError:
        sys.stderr.write(
            "blender_script.py must be run by Blender: "
            "blender --background --factory-startup --python blender_script.py -- ...\n"
        )
        return 2

    source = os.path.abspath(os.path.expanduser(args.input))
    if not os.path.isfile(source):
        sys.stderr.write(f"blender_script.py: input not found: {source}\n")
        return 3

    name = os.path.splitext(os.path.basename(source))[0] or "mesh"
    tex_dir = args.tex_dir or os.path.join(
        os.path.dirname(os.path.abspath(args.out_json)), "textures"
    )
    decimate_ratio = args.decimate_ratio
    if decimate_ratio is None or decimate_ratio <= 0.0:
        decimate_ratio = 1.0
    decimate_ratio = min(1.0, float(decimate_ratio))

    try:
        _reset_scene(bpy)
        _import_asset(bpy, source)

        objects = _mesh_objects(bpy)
        if not objects:
            sys.stderr.write(
                f"blender_script.py: no mesh geometry in {source}, writing empty mesh\n"
            )
            _write_json(_empty_payload(name), args.out_json)
            return 0

        joined = _join_meshes(bpy, objects)
        if joined is None:
            _write_json(_empty_payload(name), args.out_json)
            return 0

        if decimate_ratio < 1.0:
            _apply_decimation(bpy, joined, decimate_ratio)

        mesh = _evaluated_mesh(bpy, joined)
        if mesh is None:
            _write_json(_empty_payload(name), args.out_json)
            return 0

        # Bake the world transform into the extracted geometry.
        try:
            mesh.transform(joined.matrix_world)
        except Exception:
            pass

        _triangulate(mesh)
        materials = _collect_materials(bpy, joined, tex_dir)
        geometry = _extract_geometry(mesh, len(materials))

        payload = {
            "name": name,
            "vertices": geometry["vertices"],
            "normals": geometry["normals"],
            "uvs": geometry["uvs"],
            "faces": geometry["faces"],
            "materials": materials,
        }
        _write_json(payload, args.out_json)

        if args.export_dff:
            _export_dff(bpy, args.export_dff)

        sys.stderr.write(
            "blender_script.py: extracted %d verts / %d tris / %d materials -> %s\n"
            % (len(payload["vertices"]), len(payload["faces"]), len(materials), args.out_json)
        )
        return 0
    except Exception:
        traceback.print_exc()
        sys.stderr.write("blender_script.py: extraction failed\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
