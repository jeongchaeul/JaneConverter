"""
Write GTA San Andreas PC RenderWare Clump (.dff) files.

Stream layout produced for one static mesh:

Clump
  Struct        (atomic count, light count, camera count)
  FrameList     (root frame + mesh frame, identity matrices)
    Extension -> FrameName x2
  GeometryList
    Geometry
      Struct    (flags, tri count, vert count, morph targets = 1,
                 [surface props, RW < 3.4 only], prelit colours, UVs,
                 triangles, bounding sphere, has_vertices/has_normals,
                 vertex positions, vertex normals)
      MaterialList -> Material (-> Texture), ...
      Extension -> BinMeshPLG (triangle list splits per material)
  Atomic        (frame 1 -> geometry 0, collision test | render)
  Extension     (empty)

The Geometry struct body follows the canonical order every RenderWare loader
implements (``aap/librw`` geometry.cpp, DragonFF gtaLib/dff.py, RenderWareIo
Structs/Dff/Geometry.cs): colours, UVs and triangles first, then the morph
target's bounding sphere, its presence flags, positions and normals. The
legacy surface property block is only emitted below RenderWare 3.4, so the
GTA III target (3.3) carries it and Vice City / San Andreas do not.
:mod:`janeconverter.renderware.geometry_layout` owns that layout.

Triangle corners are written as ``(v1, v0, material, v2)`` because that is the
fixed order of the RenderWare geometry struct, not the order the mesh stores
them in. Prelit colours default to opaque white so an unlit custom model is
still visible in game instead of rendering black.
"""

from __future__ import annotations

import math
import os
import struct
import sys
import tempfile
from array import array

from .constants import (
    MAX_VERTICES_PER_GEOMETRY,
    RPATOMIC_SA_DEFAULT,
    RPGEOMETRY_SA_STATIC,
    RW_ATOMIC,
    RW_BIN_MESH_PLG,
    RW_CLUMP,
    RW_EXTENSION,
    RW_FRAME_LIST,
    RW_FRAME_NAME,
    RW_GEOMETRY,
    RW_GEOMETRY_LIST,
    RW_MATERIAL,
    RW_MATERIAL_LIST,
    RW_STRUCT,
    RW_STRING,
    RW_TEXTURE,
    RW_TEXTURE_FILTER_FLAGS,
    RW_VERSION_GTASA,
)
from .geometry_layout import has_surface_properties
from .models import MeshData, MeshMaterial
from .txd_writer import sanitize_rw_name

# ASCII budget for a GTA node name before the "_mesh" suffix.
_MAX_FRAME_NAME_LEN = 20

_DEFAULT_MATERIAL = MeshMaterial(name="material", color=(255, 255, 255, 255))


def _chunk(chunk_type: int, payload: bytes, library: int) -> bytes:
    """Write a chunk header plus payload, padded to a 4 byte boundary."""
    padding = -len(payload) % 4
    return (
        struct.pack("<III", chunk_type, len(payload) + padding, library)
        + payload
        + b"\x00" * padding
    )


def _pack_floats(values) -> bytes:
    """Pack a flat iterable of floats as little endian float32."""
    packed = array("f", values)
    if sys.byteorder != "little":
        packed.byteswap()
    return packed.tobytes()


def _pack_u16(values) -> bytes:
    packed = array("H", values)
    if sys.byteorder != "little":
        packed.byteswap()
    return packed.tobytes()


def _pack_u32(values) -> bytes:
    packed = array("I", values)
    if sys.byteorder != "little":
        packed.byteswap()
    return packed.tobytes()


def _finite(value: float, fallback: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else fallback


def _clamp_byte(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 255
    if number < 0:
        return 0
    if number > 255:
        return 255
    return number


def _pack_colors(colors: list[tuple[int, int, int, int]]) -> bytes:
    out = bytearray(len(colors) * 4)
    offset = 0
    for color in colors:
        red, green, blue, alpha = color
        out[offset] = _clamp_byte(red)
        out[offset + 1] = _clamp_byte(green)
        out[offset + 2] = _clamp_byte(blue)
        out[offset + 3] = _clamp_byte(alpha)
        offset += 4
    return bytes(out)


def _compute_normals(vertices, faces) -> list[tuple[float, float, float]]:
    """Area weighted vertex normals for meshes that arrive without them."""
    accumulators = [[0.0, 0.0, 0.0] for _ in vertices]
    for face in faces:
        v0, v1, v2 = face[0], face[1], face[2]
        ax, ay, az = vertices[v0]
        bx, by, bz = vertices[v1]
        cx, cy, cz = vertices[v2]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        for index in (v0, v1, v2):
            target = accumulators[index]
            target[0] += nx
            target[1] += ny
            target[2] += nz

    normals: list[tuple[float, float, float]] = []
    for nx, ny, nz in accumulators:
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length > 1e-12:
            normals.append((nx / length, ny / length, nz / length))
        else:
            normals.append((0.0, 0.0, 1.0))
    return normals


def _sanitize_name(name: str, suffix: str = "") -> str:
    base = sanitize_rw_name(name) if name else "model"
    if suffix:
        room = max(1, _MAX_FRAME_NAME_LEN - len(suffix))
        base = base[:room] + suffix
    return base[:_MAX_FRAME_NAME_LEN]


def _build_geometry(mesh: MeshData, rw_version: int) -> bytes:
    vertex_count = len(mesh.vertices)
    if vertex_count == 0:
        raise ValueError("mesh has no vertices")
    if vertex_count > MAX_VERTICES_PER_GEOMETRY:
        raise ValueError(
            f"mesh has {vertex_count} vertices, RenderWare geometry structs hold at most "
            f"{MAX_VERTICES_PER_GEOMETRY}"
        )

    positions = [(_finite(v[0]), _finite(v[1]), _finite(v[2])) for v in mesh.vertices]

    if len(mesh.normals) == vertex_count:
        normals = [(_finite(n[0]), _finite(n[1]), _finite(n[2])) for n in mesh.normals]
    else:
        normals = []

    face_material_count = max(1, len(mesh.materials))
    triangles: list[tuple[int, int, int, int]] = []
    for face in mesh.faces:
        if len(face) < 4:
            continue
        v0, v1, v2, material = face[0], face[1], face[2], face[3]
        if not (0 <= v0 < vertex_count and 0 <= v1 < vertex_count and 0 <= v2 < vertex_count):
            continue
        if v0 == v1 or v1 == v2 or v0 == v2:
            continue
        material_index = int(material)
        if material_index < 0 or material_index >= face_material_count:
            material_index = 0
        triangles.append((v0, v1, v2, material_index))

    if not triangles:
        raise ValueError("mesh has no usable triangles")

    if not normals:
        normals = _compute_normals(positions, triangles)

    if len(mesh.uvs) == vertex_count:
        uvs = [(_finite(uv[0]), _finite(uv[1])) for uv in mesh.uvs]
    else:
        uvs = [(0.0, 0.0)] * vertex_count

    if mesh.vertex_colors and len(mesh.vertex_colors) == vertex_count:
        colors = list(mesh.vertex_colors)
    else:
        # Opaque white: SA multiplies prelit colour into the vertex, so black
        # here would render the model invisible.
        colors = [(255, 255, 255, 255)] * vertex_count

    # Bounding sphere from the bounding box centre.
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]
    cx = (min(xs) + max(xs)) * 0.5
    cy = (min(ys) + max(ys)) * 0.5
    cz = (min(zs) + max(zs)) * 0.5
    radius = 0.0
    for x, y, z in positions:
        distance = (x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2
        if distance > radius:
            radius = distance
    radius = math.sqrt(radius) if radius > 0.0 else 1e-4

    body = bytearray()
    body += struct.pack("<IIII", RPGEOMETRY_SA_STATIC, len(triangles), vertex_count, 1)
    # Surface properties (ambient, specular, diffuse) only exist below RW 3.4;
    # writing them for Vice City or San Andreas shifts every later field by 12
    # bytes and no third party parser can read the vertices any more.
    if has_surface_properties(rw_version):
        body += struct.pack("<fff", 1.0, 0.0, 1.0)
    body += _pack_colors(colors)

    # RenderWare stores V from the top left, the mesh side is OpenGL style.
    flat_uvs: list[float] = []
    for u, v in uvs:
        flat_uvs.append(u)
        flat_uvs.append(1.0 - v)
    body += _pack_floats(flat_uvs)

    corners: list[int] = []
    for v0, v1, v2, material_index in triangles:
        # Fixed RenderWare order: vertex2, vertex1, material, vertex3.
        corners.append(v1)
        corners.append(v0)
        corners.append(material_index)
        corners.append(v2)
    body += _pack_u16(corners)

    # Morph target 0: bounding sphere, presence flags, then the vertex data.
    body += struct.pack("<ffff", cx, cy, cz, radius)
    body += struct.pack("<II", 1, 1)  # has_vertices, has_normals

    flat_positions: list[float] = []
    for x, y, z in positions:
        flat_positions.append(x)
        flat_positions.append(y)
        flat_positions.append(z)
    body += _pack_floats(flat_positions)

    flat_normals: list[float] = []
    for nx, ny, nz in normals:
        flat_normals.append(nx)
        flat_normals.append(ny)
        flat_normals.append(nz)
    body += _pack_floats(flat_normals)

    parts = [
        _chunk(RW_STRUCT, bytes(body), rw_version),
        _build_material_list(mesh.materials or [_DEFAULT_MATERIAL], rw_version),
        _chunk(RW_EXTENSION, _build_bin_mesh_plg(triangles, rw_version), rw_version),
    ]
    return _chunk(RW_GEOMETRY, b"".join(parts), rw_version)


def _material_texture_name(material: MeshMaterial) -> str:
    if material.texture_name:
        return sanitize_rw_name(material.texture_name)
    if material.texture_path:
        return sanitize_rw_name(material.texture_path)
    return ""


def _build_material(material: MeshMaterial, rw_version: int) -> bytes:
    texture_name = _material_texture_name(material)
    color = material.color or (255, 255, 255, 255)
    red = _clamp_byte(color[0])
    green = _clamp_byte(color[1])
    blue = _clamp_byte(color[2])
    alpha = _clamp_byte(color[3]) if len(color) > 3 else 255

    body = bytearray()
    body += struct.pack("<I", 0)  # flags
    body += bytes((red, green, blue, alpha))
    body += struct.pack("<I", 0)  # unused
    body += struct.pack("<i", 1 if texture_name else 0)  # is_textured
    body += struct.pack("<fff", 1.0, 0.0, 1.0)  # ambient, specular, diffuse

    parts = [_chunk(RW_STRUCT, bytes(body), rw_version)]
    if texture_name:
        texture_body = bytearray()
        texture_body += _chunk(RW_STRUCT, struct.pack("<I", RW_TEXTURE_FILTER_FLAGS), 0)
        texture_body += _string_chunk(texture_name)
        texture_body += _string_chunk("")
        texture_body += _chunk(RW_EXTENSION, b"", rw_version)
        parts.append(_chunk(RW_TEXTURE, bytes(texture_body), rw_version))
    parts.append(_chunk(RW_EXTENSION, b"", rw_version))
    return _chunk(RW_MATERIAL, b"".join(parts), rw_version)


def _string_chunk(text: str) -> bytes:
    """RW string chunk: null terminated and padded, size counts the padding."""
    return _chunk(RW_STRING, text.encode("ascii", "replace") + b"\x00", 0)


def _build_material_list(materials: list[MeshMaterial], rw_version: int) -> bytes:
    count = len(materials)
    # Struct chunk: material count followed by the per-slot material index
    # table (-1 would mean "use the default material").
    struct_payload = struct.pack("<I", count) + _pack_u32(range(count))
    body = bytearray()
    body += _chunk(RW_STRUCT, struct_payload, rw_version)
    for material in materials:
        body += _build_material(material, rw_version)
    return _chunk(RW_MATERIAL_LIST, bytes(body), rw_version)


def _build_bin_mesh_plg(
    triangles: list[tuple[int, int, int, int]], rw_version: int
) -> bytes:
    """BinMeshPLG in triangle list mode, one split per material."""
    splits: dict[int, list[int]] = {}
    for v0, v1, v2, material_index in triangles:
        indices = splits.get(material_index)
        if indices is None:
            indices = []
            splits[material_index] = indices
        indices.append(v0)
        indices.append(v1)
        indices.append(v2)

    total_indices = sum(len(indices) for indices in splits.values())
    body = bytearray()
    body += struct.pack("<III", 0, len(splits), total_indices)
    for material_index in sorted(splits):
        indices = splits[material_index]
        body += struct.pack("<II", len(indices), material_index)
        body += _pack_u32(indices)
    return _chunk(RW_BIN_MESH_PLG, bytes(body), 0)


def _build_frame_list(frame_names: list[str], rw_version: int) -> bytes:
    frames = bytearray()
    for index, _name in enumerate(frame_names):
        # Identity 3x3 rotation (right, up, at) then zero translation.
        frames += _pack_floats((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
        frames += struct.pack("<i", -1 if index == 0 else index - 1)
        frames += struct.pack("<I", 0)  # matrix flags

    body = bytearray()
    body += _chunk(RW_STRUCT, struct.pack("<I", len(frame_names)) + bytes(frames), rw_version)
    for name in frame_names:
        body += _chunk(
            RW_EXTENSION,
            _chunk(RW_FRAME_NAME, name.encode("ascii", "replace") + b"\x00", 0),
            rw_version,
        )
    return _chunk(RW_FRAME_LIST, bytes(body), rw_version)


def _build_atomic(rw_version: int) -> bytes:
    body = _chunk(RW_STRUCT, struct.pack("<IIII", 1, 0, RPATOMIC_SA_DEFAULT, 0), rw_version)
    body += _chunk(RW_EXTENSION, b"", rw_version)
    return _chunk(RW_ATOMIC, body, rw_version)


def build_dff_bytes(mesh: MeshData, rw_version: int = RW_VERSION_GTASA) -> bytes:
    """Pack a single mesh into a complete SA PC Clump."""
    if mesh is None:
        raise ValueError("mesh is required")

    geometry_list = _chunk(
        RW_GEOMETRY_LIST,
        _chunk(RW_STRUCT, struct.pack("<I", 1), rw_version) + _build_geometry(mesh, rw_version),
        rw_version,
    )
    frame_names = [_sanitize_name(mesh.name, ""), _sanitize_name(mesh.name, "_mesh")]

    payload = bytearray()
    payload += _chunk(RW_STRUCT, struct.pack("<III", 1, 0, 0), rw_version)
    payload += _build_frame_list(frame_names, rw_version)
    payload += geometry_list
    payload += _build_atomic(rw_version)
    payload += _chunk(RW_EXTENSION, b"", rw_version)
    return _chunk(RW_CLUMP, bytes(payload), rw_version)


def decimate_mesh_simple(mesh: MeshData, ratio: float) -> MeshData:
    """Deterministic vertex-grid clustering used when Blender is unavailable.

    Vertices falling in the same cubic cell collapse into the first vertex seen
    in that cell, keeping its UV, normal, and colour. Faces that become
    degenerate or duplicated are dropped. Materials are preserved untouched.
    """
    if mesh is None:
        raise ValueError("mesh is required")
    ratio = float(ratio)
    if ratio <= 0.0:
        raise ValueError("ratio must be positive")
    if ratio >= 1.0 or len(mesh.vertices) < 4:
        return mesh

    target = max(3, int(len(mesh.vertices) * ratio))
    extents = [max(v[i] for v in mesh.vertices) - min(v[i] for v in mesh.vertices) for i in range(3)]
    extent = max(extents) if extents else 0.0
    if extent <= 0.0:
        return mesh

    cell = max(extent / max(math.sqrt(target), 1.0) * 0.5, 1e-6)
    best: tuple[float, dict, list] | None = None
    for _attempt in range(24):
        clusters: dict[tuple[int, int, int], int] = {}
        new_indices: list[int] = []
        for position in mesh.vertices:
            key = (
                math.floor(position[0] / cell),
                math.floor(position[1] / cell),
                math.floor(position[2] / cell),
            )
            index = clusters.get(key)
            if index is None:
                index = len(clusters)
                clusters[key] = index
            new_indices.append(index)
        if best is None or len(clusters) <= target:
            best = (cell, clusters, new_indices)
            if len(clusters) <= target:
                break
        cell *= 1.25

    if best is None:
        return mesh
    _cell, clusters, new_indices = best
    new_count = len(clusters)
    if new_count >= len(mesh.vertices):
        return mesh

    # Collapse the parallel arrays through the cluster representatives.
    new_vertices: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * new_count
    new_normals: list[tuple[float, float, float]] = [(0.0, 0.0, 1.0)] * new_count
    new_uvs: list[tuple[float, float]] = [(0.0, 0.0)] * new_count
    filled = [False] * new_count
    source_normals = mesh.normals if len(mesh.normals) == len(mesh.vertices) else None
    source_uvs = mesh.uvs if len(mesh.uvs) == len(mesh.vertices) else None

    for old_index, new_index in enumerate(new_indices):
        if filled[new_index]:
            continue
        filled[new_index] = True
        new_vertices[new_index] = mesh.vertices[old_index]
        if source_normals is not None:
            new_normals[new_index] = source_normals[old_index]
        if source_uvs is not None:
            new_uvs[new_index] = source_uvs[old_index]

    seen: set[tuple[int, int, int, int]] = set()
    new_faces: list[tuple[int, int, int, int]] = []
    for face in mesh.faces:
        if len(face) < 4:
            continue
        v0, v1, v2, material = face[0], face[1], face[2], face[3]
        if not (0 <= v0 < len(new_indices) and 0 <= v1 < len(new_indices) and 0 <= v2 < len(new_indices)):
            continue
        a, b, c = new_indices[v0], new_indices[v1], new_indices[v2]
        if a == b or b == c or a == c:
            continue
        key = (a, b, c, int(material))
        if key in seen:
            continue
        seen.add(key)
        new_faces.append((a, b, c, int(material)))

    if not new_faces:
        return mesh

    colors = None
    if mesh.vertex_colors and len(mesh.vertex_colors) == len(mesh.vertices):
        colors = [(0, 0, 0, 255)] * new_count
        for old_index, new_index in enumerate(new_indices):
            if new_index < new_count and filled[new_index]:
                colors[new_index] = mesh.vertex_colors[old_index]

    return MeshData(
        name=mesh.name,
        vertices=new_vertices,
        normals=new_normals,
        uvs=new_uvs,
        faces=new_faces,
        materials=list(mesh.materials),
        vertex_colors=colors,
    )


def _write_atomic(output_path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(output_path)) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb", dir=directory, prefix=".janeconverter-dff-", suffix=".tmp", delete=False
    )
    temp_path = handle.name
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, output_path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def write_dff_with_budget(
    mesh: MeshData,
    output_path: str,
    max_size_bytes: int,
    rw_version: int = RW_VERSION_GTASA,
) -> tuple[int, float, int, int, list[str]]:
    """Write the largest Clump that fits the vertex cap and the byte budget.

    ``rw_version`` is the chunk stamp of the target engine (SA 3.6.0.3 by
    default). Returns ``(size_bytes, decimation_ratio, vertex_count,
    triangle_count, warnings)`` where the ratio is the achieved vertex ratio.
    """
    if max_size_bytes <= 0:
        raise ValueError("max_size_bytes must be positive")
    if mesh is None:
        raise ValueError("mesh is required")

    warnings: list[str] = []
    original_count = max(1, len(mesh.vertices))
    ratio = 1.0
    current = mesh

    if len(current.vertices) > MAX_VERTICES_PER_GEOMETRY:
        ratio = (MAX_VERTICES_PER_GEOMETRY * 0.98) / len(current.vertices)
        current = decimate_mesh_simple(mesh, ratio)
        warnings.append(
            f"mesh decimated to {len(current.vertices)} vertices to fit the "
            f"{MAX_VERTICES_PER_GEOMETRY} vertex geometry limit"
        )

    data = build_dff_bytes(current, rw_version)
    attempts = 0
    while len(data) > max_size_bytes and attempts < 12:
        # DFF size tracks the vertex and triangle counts, so scale the budget
        # ratio by how far over the limit the last attempt landed.
        shortfall = max_size_bytes / float(len(data))
        ratio *= min(max(shortfall * 0.92, 0.25), 0.95)
        if ratio * original_count < 3:
            break
        candidate = decimate_mesh_simple(mesh, ratio)
        if len(candidate.vertices) >= len(current.vertices):
            break
        current = candidate
        data = build_dff_bytes(current, rw_version)
        attempts += 1

    if len(data) > max_size_bytes:
        warnings.append(
            f"Clump is {len(data)} bytes, above the {max_size_bytes} byte budget"
        )

    _write_atomic(output_path, data)
    achieved = len(current.vertices) / float(original_count)
    return len(data), achieved, len(current.vertices), len(current.faces), warnings
