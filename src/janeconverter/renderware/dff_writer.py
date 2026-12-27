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
from itertools import chain

from .constants import (
    MAX_VERTICES_PER_GEOMETRY,
    RPATOMIC_SA_DEFAULT,
    RPGEOMETRYLIGHT,
    RPGEOMETRYNORMALS,
    RPGEOMETRYPOSITIONS,
    RPGEOMETRYTEXTURED,
    RPGEOMETRY_SA_STATIC,
    RW_ATOMIC,
    RW_BIN_MESH_PLG,
    RW_CLUMP,
    RW_EXTENSION,
    RW_EXTRA_VERT_COLOUR,
    RW_FRAME_LIST,
    RW_FRAME_NAME,
    RW_GEOMETRY,
    RW_GEOMETRY_LIST,
    RW_HANIM_KEYFRAME_SIZE,
    RW_HANIM_PLG,
    RW_HANIM_VERSION,
    RW_MATERIAL,
    RW_MATERIAL_LIST,
    RW_RIGHT_TO_RENDER,
    RW_SKIN_PLG,
    RW_STRUCT,
    RW_STRING,
    RW_TEXTURE,
    RW_TEXTURE_FILTER_FLAGS,
    RW_VERSION_GTASA,
)
from .geometry_layout import has_surface_properties
from .models import MeshData, MeshMaterial
from .ped_rig import (
    SA_BONES,
    SA_BONE_COUNT,
    SA_SKELETON,
    PedRig,
    SaSkeleton,
    compute_ped_rig,
    count_used_sa_bones,
    serialize_inverse_bind_matrix,
)
from .txd_writer import sanitize_rw_name

# Frame the rigged Atomic points at: retail ped DFFs use the Pelvis (frame 2).
_SA_PED_ATOMIC_FRAME = 2

# Geometry flags used by stock SA ped skins: positions, textured, normals,
# light and one explicit UV set (bit 16), with no prelit colour block.
_RPGEOMETRY_SA_RIGGED = (
    RPGEOMETRYPOSITIONS
    | RPGEOMETRYTEXTURED
    | RPGEOMETRYNORMALS
    | RPGEOMETRYLIGHT
    | (1 << 16)
)

# ASCII budget for a GTA node name before the "_mesh" suffix.
_MAX_FRAME_NAME_LEN = 20

# Finest clustering lattice the decimator searches, in cells across the mesh's
# longest bounding axis and across the unit UV square. It resolves UV
# coordinates stored at MMD's 1/1024 precision, so the search saturates at the
# distinct (position, uv) pairs instead of merging them, which is as much
# detail as a vertex weld can preserve.
_MAX_DECIMATION_RESOLUTION = 8192.0

_DEFAULT_MATERIAL = MeshMaterial(name="material", color=(255, 255, 255, 255))


def _chunk(chunk_type: int, payload: bytes, library: int) -> bytes:
    """Write a chunk header plus payload, padded to a 4 byte boundary."""
    padding = -len(payload) % 4
    return (
        struct.pack("<III", chunk_type, len(payload) + padding, library)
        + payload
        + b"\x00" * padding
    )


def _raw_chunk(chunk_type: int, payload: bytes, library: int) -> bytes:
    """Write a byte-packed chunk with no 4 byte padding (rigged stream layout)."""
    return struct.pack("<III", chunk_type, len(payload), library) + payload


def _pack_floats(values) -> bytes:
    """Pack a flat iterable of floats as little endian float32."""
    packed = array("f", values)
    if sys.byteorder != "little":
        packed.byteswap()
    return packed.tobytes()


_IDENTITY_FRAME_BYTES = _pack_floats(
    (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
)


def _align4(value: int) -> int:
    return (value + 3) & ~3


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
        if (
            type(red) is int
            and type(green) is int
            and type(blue) is int
            and type(alpha) is int
            and 0 <= red <= 255
            and 0 <= green <= 255
            and 0 <= blue <= 255
            and 0 <= alpha <= 255
        ):
            out[offset] = red
            out[offset + 1] = green
            out[offset + 2] = blue
            out[offset + 3] = alpha
        else:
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
        target = accumulators[v0]
        target[0] += nx
        target[1] += ny
        target[2] += nz
        target = accumulators[v1]
        target[0] += nx
        target[1] += ny
        target[2] += nz
        target = accumulators[v2]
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

    isfinite = math.isfinite
    verts = mesh.vertices
    # Keep the caller's tuples when every coordinate is already finite; only
    # rebuild the list when a NaN or infinity actually needs a fallback.
    for vertex in verts:
        if not (isfinite(vertex[0]) and isfinite(vertex[1]) and isfinite(vertex[2])):
            positions = [
                (
                    v[0] if isfinite(v[0]) else 0.0,
                    v[1] if isfinite(v[1]) else 0.0,
                    v[2] if isfinite(v[2]) else 0.0,
                )
                for v in verts
            ]
            break
    else:
        positions = verts

    if len(mesh.normals) == vertex_count:
        raw_normals = mesh.normals
        for normal in raw_normals:
            if not (
                isfinite(normal[0])
                and isfinite(normal[1])
                and isfinite(normal[2])
            ):
                normals = [
                    (
                        n[0] if isfinite(n[0]) else 0.0,
                        n[1] if isfinite(n[1]) else 0.0,
                        n[2] if isfinite(n[2]) else 0.0,
                    )
                    for n in raw_normals
                ]
                break
        else:
            normals = raw_normals
    else:
        normals = []

    face_material_count = max(1, len(mesh.materials))
    triangles: list[tuple[int, int, int, int]] = []
    append_triangle = triangles.append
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
        append_triangle((v0, v1, v2, material_index))

    if not triangles:
        raise ValueError("mesh has no usable triangles")

    if not normals:
        normals = _compute_normals(positions, triangles)

    if len(mesh.uvs) == vertex_count:
        raw_uvs = mesh.uvs
        for uv in raw_uvs:
            if not (isfinite(uv[0]) and isfinite(uv[1])):
                uvs = [
                    (
                        pair[0] if isfinite(pair[0]) else 0.0,
                        pair[1] if isfinite(pair[1]) else 0.0,
                    )
                    for pair in raw_uvs
                ]
                break
        else:
            uvs = raw_uvs
    else:
        uvs = [(0.0, 0.0)] * vertex_count

    if mesh.vertex_colors and len(mesh.vertex_colors) == vertex_count:
        colors = list(mesh.vertex_colors)
    else:
        # Opaque white: SA multiplies prelit colour into the vertex, so black
        # here would render the model invisible.
        colors = None

    # Bounding sphere from the bounding box centre.
    first = positions[0]
    min_x = max_x = first[0]
    min_y = max_y = first[1]
    min_z = max_z = first[2]
    for x, y, z in positions:
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        elif y > max_y:
            max_y = y
        if z < min_z:
            min_z = z
        elif z > max_z:
            max_z = z
    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    cz = (min_z + max_z) * 0.5
    radius = 0.0
    for x, y, z in positions:
        dx = x - cx
        dy = y - cy
        dz = z - cz
        distance = dx * dx + dy * dy + dz * dz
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
    if colors is None:
        body += b"\xff" * (4 * vertex_count)
    else:
        body += _pack_colors(colors)

    # RenderWare stores V from the top left, the mesh side is OpenGL style.
    body += _pack_floats(chain.from_iterable((u, 1.0 - v) for u, v in uvs))

    corners = [0] * (len(triangles) * 4)
    offset = 0
    for v0, v1, v2, material_index in triangles:
        # Fixed RenderWare order: vertex2, vertex1, material, vertex3.
        corners[offset] = v1
        corners[offset + 1] = v0
        corners[offset + 2] = material_index
        corners[offset + 3] = v2
        offset += 4
    body += _pack_u16(corners)

    # Morph target 0: bounding sphere, presence flags, then the vertex data.
    body += struct.pack("<ffff", cx, cy, cz, radius)
    body += struct.pack("<II", 1, 1)  # has_vertices, has_normals
    body += _pack_floats(chain.from_iterable(positions))
    body += _pack_floats(chain.from_iterable(normals))

    parts = [
        _chunk(RW_STRUCT, bytes(body), rw_version),
        _build_material_list(mesh.materials or [_DEFAULT_MATERIAL], rw_version),
        _chunk(
            RW_EXTENSION,
            _build_bin_mesh_plg(triangles, rw_version, library=rw_version),
            rw_version,
        ),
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
        texture_body += _chunk(RW_STRUCT, struct.pack("<I", RW_TEXTURE_FILTER_FLAGS), rw_version)
        texture_body += _string_chunk(texture_name, rw_version)
        texture_body += _string_chunk("", rw_version)
        texture_body += _chunk(RW_EXTENSION, b"", rw_version)
        parts.append(_chunk(RW_TEXTURE, bytes(texture_body), rw_version))
    parts.append(_chunk(RW_EXTENSION, b"", rw_version))
    return _chunk(RW_MATERIAL, b"".join(parts), rw_version)


def _string_chunk(text: str, rw_version: int = RW_VERSION_GTASA) -> bytes:
    """RW string chunk: null terminated and padded, size counts the padding."""
    return _chunk(RW_STRING, text.encode("ascii", "replace") + b"\x00", rw_version)


def _build_material_list(materials: list[MeshMaterial], rw_version: int) -> bytes:
    count = len(materials)
    # Struct chunk: uint32 material count followed by int32 slot indices.
    # -1 (0xFFFFFFFF) instructs RenderWare to read a new RW_MATERIAL chunk for
    # that slot, while an index >= 0 aliases an already loaded material slot.
    struct_payload = struct.pack("<I", count) + _pack_u32([0xFFFFFFFF] * count)
    body = bytearray()
    body += _chunk(RW_STRUCT, struct_payload, rw_version)
    for material in materials:
        body += _build_material(material, rw_version)
    return _chunk(RW_MATERIAL_LIST, bytes(body), rw_version)


def _build_bin_mesh_plg(
    triangles: list[tuple[int, int, int, int]], rw_version: int, library: int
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
    return _chunk(RW_BIN_MESH_PLG, bytes(body), library)


def _build_skin_plg(rig: PedRig, rw_version: int) -> bytes:
    """SkinPLG 0x116 in the exact layout stock SA emmet.dff carries."""
    used_bones = rig.used_bone_indices
    payload = bytearray()
    payload += struct.pack(
        "<BBBB",
        SA_BONE_COUNT,
        len(used_bones),
        rig.max_weights_per_vertex,
        0,
    )
    payload += bytes(used_bones)
    try:
        payload += bytes(chain.from_iterable(rig.bone_indices))
    except ValueError:
        payload += bytes(int(bone) & 0xFF for bone in chain.from_iterable(rig.bone_indices))
    payload += _pack_floats(chain.from_iterable(rig.bone_weights))
    payload += _pack_floats(
        chain.from_iterable(
            serialize_inverse_bind_matrix(matrix)
            for matrix in rig.inverse_bind_matrices
        )
    )
    payload += struct.pack("<III", 0, 0, 0)  # boneLimit, numMeshes, rleSize
    return _raw_chunk(RW_SKIN_PLG, bytes(payload), rw_version)


def _build_rigged_geometry(mesh: MeshData, rw_version: int, rig: PedRig) -> bytes:
    """Geometry with rigged flags (no prelit) and BinMesh/Skin/ExtraVertColour."""
    vertex_count = len(rig.vertices)
    if vertex_count == 0:
        raise ValueError("mesh has no vertices")
    if vertex_count > MAX_VERTICES_PER_GEOMETRY:
        raise ValueError(
            f"mesh has {vertex_count} vertices, RenderWare geometry structs hold at most "
            f"{MAX_VERTICES_PER_GEOMETRY}"
        )

    isfinite = math.isfinite
    verts = rig.vertices
    for vertex in verts:
        if not (isfinite(vertex[0]) and isfinite(vertex[1]) and isfinite(vertex[2])):
            positions = [
                (
                    v[0] if isfinite(v[0]) else 0.0,
                    v[1] if isfinite(v[1]) else 0.0,
                    v[2] if isfinite(v[2]) else 0.0,
                )
                for v in verts
            ]
            break
    else:
        positions = verts

    if len(rig.normals) == vertex_count:
        raw_normals = rig.normals
        for normal in raw_normals:
            if not (
                isfinite(normal[0])
                and isfinite(normal[1])
                and isfinite(normal[2])
            ):
                normals = [
                    (
                        n[0] if isfinite(n[0]) else 0.0,
                        n[1] if isfinite(n[1]) else 0.0,
                        n[2] if isfinite(n[2]) else 0.0,
                    )
                    for n in raw_normals
                ]
                break
        else:
            normals = raw_normals
    else:
        normals = []

    face_material_count = max(1, len(mesh.materials))
    triangles: list[tuple[int, int, int, int]] = []
    append_triangle = triangles.append
    # The fit may have reversed the winding when it mirrored the source axes, so
    # the rig's face list is authoritative for rigged geometry.
    source_faces = rig.faces if rig.faces is not None else mesh.faces
    for face in source_faces:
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
        append_triangle((v0, v1, v2, material_index))
    if not triangles:
        raise ValueError("mesh has no usable triangles")

    if not normals:
        normals = _compute_normals(positions, triangles)

    if len(mesh.uvs) == vertex_count:
        raw_uvs = mesh.uvs
        for uv in raw_uvs:
            if not (isfinite(uv[0]) and isfinite(uv[1])):
                uvs = [
                    (
                        pair[0] if isfinite(pair[0]) else 0.0,
                        pair[1] if isfinite(pair[1]) else 0.0,
                    )
                    for pair in raw_uvs
                ]
                break
        else:
            uvs = raw_uvs
    else:
        uvs = [(0.0, 0.0)] * vertex_count

    first = positions[0]
    min_x = max_x = first[0]
    min_y = max_y = first[1]
    min_z = max_z = first[2]
    for x, y, z in positions:
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        elif y > max_y:
            max_y = y
        if z < min_z:
            min_z = z
        elif z > max_z:
            max_z = z
    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    cz = (min_z + max_z) * 0.5
    radius = 0.0
    for x, y, z in positions:
        dx = x - cx
        dy = y - cy
        dz = z - cz
        distance = dx * dx + dy * dy + dz * dz
        if distance > radius:
            radius = distance
    radius = math.sqrt(radius) if radius > 0.0 else 1e-4

    body = bytearray()
    body += struct.pack("<IIII", _RPGEOMETRY_SA_RIGGED, len(triangles), vertex_count, 1)
    if has_surface_properties(rw_version):
        body += struct.pack("<fff", 1.0, 0.0, 1.0)
    # Rigged ped geometry carries no prelit colour block.

    body += _pack_floats(chain.from_iterable((u, 1.0 - v) for u, v in uvs))

    corners = [0] * (len(triangles) * 4)
    offset = 0
    for v0, v1, v2, material_index in triangles:
        corners[offset] = v1
        corners[offset + 1] = v0
        corners[offset + 2] = material_index
        corners[offset + 3] = v2
        offset += 4
    body += _pack_u16(corners)

    body += struct.pack("<ffff", cx, cy, cz, radius)
    body += struct.pack("<II", 1, 1)
    body += _pack_floats(chain.from_iterable(positions))
    body += _pack_floats(chain.from_iterable(normals))

    extension = (
        _build_bin_mesh_plg(triangles, rw_version, library=rw_version)
        + _build_skin_plg(rig, rw_version)
        + _raw_chunk(RW_EXTRA_VERT_COLOUR, b"\x00\x00\x00\x00", rw_version)
    )
    parts = [
        _chunk(RW_STRUCT, bytes(body), rw_version),
        _build_material_list(mesh.materials or [_DEFAULT_MATERIAL], rw_version),
        _raw_chunk(RW_EXTENSION, extension, rw_version),
    ]
    return _raw_chunk(RW_GEOMETRY, b"".join(parts), rw_version)


def _build_rigged_frame_list(
    rw_version: int, skeleton: SaSkeleton = SA_SKELETON
) -> bytes:
    """33-frame hierarchy: unnamed root plus the 32 HAnim bones.

    Every bone frame carries the real local rest matrix (rotation and offset)
    from *skeleton* rather than an identity 3x3, because ``.ifp`` quaternions
    compose against the bone-local rest rotation and identity frames lay the ped
    out sideways. A fitted rig passes its own skeleton so the FrameList and the
    ``SkinPLG`` matrices describe the same body.
    """
    frames = bytearray()
    # Frame 0: unnamed scene root at origin, parent -1, matflag 0x00020003.
    frames += _pack_floats((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
    frames += struct.pack("<iI", -1, 0x00020003)
    for index, bone in enumerate(SA_BONES):
        local = skeleton.local_matrices[index]
        frames += _pack_floats(
            (
                local[0], local[1], local[2],
                local[4], local[5], local[6],
                local[8], local[9], local[10],
                local[12], local[13], local[14],
            )
        )
        frames += struct.pack("<iI", bone.parent_frame, 0x00000003)

    struct_payload = struct.pack("<I", len(SA_BONES) + 1) + bytes(frames)
    body = bytearray()
    body += _raw_chunk(RW_STRUCT, struct_payload, rw_version)
    # Frame 0 has an empty Extension.
    body += _raw_chunk(RW_EXTENSION, b"", rw_version)
    for index, bone in enumerate(SA_BONES):
        if index == 0:
            hanim_payload = bytearray()
            hanim_payload += struct.pack(
                "<IIIII",
                RW_HANIM_VERSION,
                0,
                SA_BONE_COUNT,
                0,
                RW_HANIM_KEYFRAME_SIZE,
            )
            for node_index, node_bone in enumerate(SA_BONES):
                hanim_payload += struct.pack(
                    "<iii",
                    node_bone.bone_id,
                    node_index,
                    node_bone.hanim_flags,
                )
            hanim_chunk = _raw_chunk(RW_HANIM_PLG, bytes(hanim_payload), rw_version)
        else:
            hanim_chunk = _raw_chunk(
                RW_HANIM_PLG,
                struct.pack("<III", RW_HANIM_VERSION, bone.bone_id, 0),
                rw_version,
            )
        frame_name_chunk = _raw_chunk(
            RW_FRAME_NAME, bone.name.encode("ascii", "replace"), rw_version
        )
        body += _raw_chunk(
            RW_EXTENSION, hanim_chunk + frame_name_chunk, rw_version
        )
    return _raw_chunk(RW_FRAME_LIST, bytes(body), rw_version)


def _build_rigged_atomic(rw_version: int) -> bytes:
    """Atomic pointing at the Pelvis frame, exactly like retail ``ballas1.dff``.

    Stock ped DFFs set ``atomic.frame == 2``. Their ``SkinPLG`` matrices are then
    ``world_atomic @ inverse(FrameList world k)``, which is ``inverse(bind world
    k)`` because the Pelvis bind world is the identity.
    """
    struct_chunk = _raw_chunk(
        RW_STRUCT,
        struct.pack("<IIII", _SA_PED_ATOMIC_FRAME, 0, RPATOMIC_SA_DEFAULT, 0),
        rw_version,
    )
    right_to_render = _raw_chunk(
        RW_RIGHT_TO_RENDER, struct.pack("<II", RW_SKIN_PLG, 1), rw_version
    )
    extension = _raw_chunk(RW_EXTENSION, right_to_render, rw_version)
    return _raw_chunk(RW_ATOMIC, struct_chunk + extension, rw_version)


def _build_frame_list(frame_names: list[str], rw_version: int) -> bytes:
    frames = bytearray()
    for index, _name in enumerate(frame_names):
        # Identity 3x3 rotation (right, up, at) then zero translation.
        frames += _IDENTITY_FRAME_BYTES
        frames += struct.pack("<i", -1 if index == 0 else index - 1)
        frames += struct.pack("<I", 0)  # matrix flags

    body = bytearray()
    body += _chunk(RW_STRUCT, struct.pack("<I", len(frame_names)) + bytes(frames), rw_version)
    for name in frame_names:
        body += _chunk(
            RW_EXTENSION,
            _chunk(RW_FRAME_NAME, name.encode("ascii", "replace") + b"\x00", rw_version),
            rw_version,
        )
    return _chunk(RW_FRAME_LIST, bytes(body), rw_version)


def _build_atomic(rw_version: int) -> bytes:
    body = _chunk(RW_STRUCT, struct.pack("<IIII", 1, 0, RPATOMIC_SA_DEFAULT, 0), rw_version)
    body += _chunk(RW_EXTENSION, b"", rw_version)
    return _chunk(RW_ATOMIC, body, rw_version)


def _string_chunk_size(text: str) -> int:
    """Byte length ``_string_chunk`` produces for ``text``."""
    return 12 + _align4(len(text.encode("ascii", "replace")) + 1)


def _material_total_size(material: MeshMaterial) -> int:
    """Byte length ``_build_material`` produces for one material."""
    # Material chunk header (12) + struct chunk (40) + extension chunk (12).
    total = 64
    texture_name = _material_texture_name(material)
    if texture_name:
        # Texture chunk: header (12) + struct chunk (16) + name string chunk +
        # empty mask string chunk (16) + extension chunk (12).
        total += 56 + _string_chunk_size(texture_name)
    return total


def estimate_dff_size_bytes(
    mesh: MeshData, rw_version: int = RW_VERSION_GTASA, rigged: bool = False
) -> int:
    """Return the exact byte length ``build_dff_bytes`` produces for ``mesh``.

    Linear in the mesh counts (vertices, triangles, materials, frame names and
    BinMeshPLG splits), so the size budget ladder can reject an oversized
    decimation without packing floats, colours or triangle indices. Mirrors the
    chunk overhead and 4 byte alignment of the writer byte for byte.
    """
    if mesh is None:
        raise ValueError("mesh is required")
    vertex_count = len(mesh.vertices)
    if vertex_count == 0:
        raise ValueError("mesh has no vertices")
    if vertex_count > MAX_VERTICES_PER_GEOMETRY:
        raise ValueError(
            f"mesh has {vertex_count} vertices, RenderWare geometry structs hold at most "
            f"{MAX_VERTICES_PER_GEOMETRY}"
        )

    face_material_count = max(1, len(mesh.materials))
    triangle_count = 0
    split_materials: set[int] = set()
    for face in mesh.faces:
        if len(face) < 4:
            continue
        v0, v1, v2, material = face[0], face[1], face[2], face[3]
        if not (0 <= v0 < vertex_count and 0 <= v1 < vertex_count and 0 <= v2 < vertex_count):
            continue
        if v0 == v1 or v1 == v2 or v0 == v2:
            continue
        triangle_count += 1
        material_index = int(material)
        if material_index < 0 or material_index >= face_material_count:
            material_index = 0
        split_materials.add(material_index)
    if triangle_count == 0:
        raise ValueError("mesh has no usable triangles")

    materials = mesh.materials or [_DEFAULT_MATERIAL]
    material_list = 28 + 4 * len(materials)
    for material in materials:
        material_list += _material_total_size(material)

    if rigged:
        used_count = count_used_sa_bones(mesh)
        # Rigged Geometry struct: header + surface props (legacy only) +
        # UVs + triangles + sphere + morph flags + positions + normals.
        # No prelit block, so vertices cost 32 bytes (UV + pos + normal).
        geometry_struct = 12 + 40 + (12 if has_surface_properties(rw_version) else 0)
        geometry_struct += 32 * vertex_count + 8 * triangle_count

        bin_mesh = 12 + (12 + 8 * len(split_materials) + 12 * triangle_count)
        skin_payload = (
            4
            + used_count
            + 4 * vertex_count
            + 16 * vertex_count
            + SA_BONE_COUNT * 64
            + 12
        )
        skin_chunk = 12 + skin_payload
        extra_vert_colour = 12 + 4
        geometry_extension = 12 + bin_mesh + skin_chunk + extra_vert_colour
        geometry = 12 + geometry_struct + material_list + geometry_extension
        geometry_list = 28 + geometry

        frame_struct = 12 + 4 + 33 * 56
        frame_extensions = 12  # frame 0 empty extension
        root_hanim = 12 + 20 + SA_BONE_COUNT * 12
        frame_extensions += 12 + root_hanim + (12 + len(SA_BONES[0].name.encode("ascii")))
        for bone in SA_BONES[1:]:
            hanim = 12 + 12
            frame_name = 12 + len(bone.name.encode("ascii"))
            frame_extensions += 12 + hanim + frame_name
        frame_list = 12 + frame_struct + frame_extensions

        atomic = 12 + (12 + 16) + (12 + (12 + 8))
        payload = 24 + frame_list + geometry_list + atomic + 12
        return 12 + payload

    # Geometry struct chunk: header + fixed body + surface properties (RW < 3.4)
    # + colours, UVs, triangles, morph target and vertices.
    geometry_struct = 12 + 40 + (12 if has_surface_properties(rw_version) else 0)
    geometry_struct += 36 * vertex_count + 8 * triangle_count

    # BinMeshPLG chunk plus the Geometry extension chunk that wraps it.
    bin_mesh = 24 + 8 * len(split_materials) + 12 * triangle_count
    geometry_extension = 12 + bin_mesh
    geometry = 12 + geometry_struct + material_list + geometry_extension
    geometry_list = 28 + geometry

    frame_names = [_sanitize_name(mesh.name, ""), _sanitize_name(mesh.name, "_mesh")]
    frame_list = 140
    for name in frame_names:
        frame_list += 12 + _string_chunk_size(name)

    # Clump payload: struct chunk (24) + frame list + geometry list + atomic
    # chunk (52) + top level extension (12). Every member is 4 byte aligned.
    payload = 24 + frame_list + geometry_list + 52 + 12
    return 12 + payload


def build_dff_bytes(
    mesh: MeshData, rw_version: int = RW_VERSION_GTASA, rigged: bool = False
) -> bytes:
    """Pack a single mesh into a complete SA PC Clump."""
    if mesh is None:
        raise ValueError("mesh is required")

    if rigged:
        # compute_ped_rig returns normalised weights and fitted geometry without
        # touching the caller's MeshData, so build_dff_bytes stays pure and a
        # repeat call (or a post-hoc inspection) sees the same input lists.
        rig = compute_ped_rig(mesh)
        geometry_list = _raw_chunk(
            RW_GEOMETRY_LIST,
            _raw_chunk(RW_STRUCT, struct.pack("<I", 1), rw_version)
            + _build_rigged_geometry(mesh, rw_version, rig),
            rw_version,
        )
        payload = bytearray()
        payload += _raw_chunk(RW_STRUCT, struct.pack("<III", 1, 0, 0), rw_version)
        payload += _build_rigged_frame_list(rw_version, rig.skeleton)
        payload += geometry_list
        payload += _build_rigged_atomic(rw_version)
        payload += _raw_chunk(RW_EXTENSION, b"", rw_version)
        return _raw_chunk(RW_CLUMP, bytes(payload), rw_version)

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
    """Deterministic vertex clustering used when Blender is unavailable.

    Vertices falling in the same cell collapse into the first vertex seen in
    that cell, keeping its UV, normal, and colour. Faces that become degenerate
    or duplicated are dropped. Materials are preserved untouched.

    A mesh with UV seams carries one vertex per ``(position, uv)`` pair, so its
    vertex count is often twice the number of distinct positions: MMD ped skins
    ship ~62k vertices over ~30k positions. Welding by position alone cannot
    express any ratio between 100 percent and the position count, so a request
    for 90 percent snapped straight down to ~49 percent and smeared every
    texture seam on the way. Clustering therefore runs on one shared lattice
    over normalised positions *and* quantised UVs: raising the lattice
    resolution refines both axes together, so the delivered count moves
    smoothly from one cluster up to the distinct ``(position, uv)`` pairs and
    a UV seam only collapses once the requested ratio actually requires it.
    """
    if mesh is None:
        raise ValueError("mesh is required")
    ratio = float(ratio)
    if ratio <= 0.0:
        raise ValueError("ratio must be positive")
    if ratio >= 1.0 or len(mesh.vertices) < 4:
        return mesh

    target = max(3, int(len(mesh.vertices) * ratio))
    floor = math.floor
    isfinite = math.isfinite
    verts = mesh.vertices
    if not all(
        isfinite(vertex[0]) and isfinite(vertex[1]) and isfinite(vertex[2])
        for vertex in verts
    ):
        verts = [
            (
                vertex[0] if isfinite(vertex[0]) else 0.0,
                vertex[1] if isfinite(vertex[1]) else 0.0,
                vertex[2] if isfinite(vertex[2]) else 0.0,
            )
            for vertex in verts
        ]
    source_uvs = mesh.uvs if mesh.uvs and len(mesh.uvs) == len(verts) else None
    if source_uvs is not None and not all(
        isfinite(uv[0]) and isfinite(uv[1]) for uv in source_uvs
    ):
        source_uvs = [
            (uv[0] if isfinite(uv[0]) else 0.0, uv[1] if isfinite(uv[1]) else 0.0)
            for uv in source_uvs
        ]
    vert_iter = iter(verts)
    first = next(vert_iter)
    min_x = max_x = first[0]
    min_y = max_y = first[1]
    min_z = max_z = first[2]
    for vertex in vert_iter:
        x, y, z = vertex[0], vertex[1], vertex[2]
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        elif y > max_y:
            max_y = y
        if z < min_z:
            min_z = z
        elif z > max_z:
            max_z = z
    extent = max(max_x - min_x, max_y - min_y, max_z - min_z)
    if extent <= 0.0:
        return mesh

    # One resolution drives the whole lattice: that many cells across the
    # bounding cube's longest axis and across the unit UV square. Refining it
    # only ever subdivides existing cells, so the cluster count is monotone
    # non-decreasing and a bisection lands on the finest lattice that still
    # meets the target. The finest rung resolves UVs stored at MMD's 1/1024
    # precision and saturates at the distinct ``(position, uv)`` pairs, which is
    # as much detail as a vertex weld can preserve.
    def _count_clusters(resolution: float, limit: int) -> int:
        inv_cell = resolution / extent
        seen: set = set()
        add = seen.add
        if source_uvs is not None:
            uv_scale = float(resolution)
            for position, uv in zip(verts, source_uvs):
                qx = floor((position[0] - min_x) * inv_cell)
                qy = floor((position[1] - min_y) * inv_cell)
                qz = floor((position[2] - min_z) * inv_cell)
                key = (
                    floor(uv[0] * uv_scale),
                    floor(uv[1] * uv_scale),
                    (qx << 28) | (qy << 14) | qz,
                )
                if key not in seen:
                    add(key)
                    if len(seen) > limit:
                        return len(seen)
            return len(seen)
        for position in verts:
            qx = floor((position[0] - min_x) * inv_cell)
            qy = floor((position[1] - min_y) * inv_cell)
            qz = floor((position[2] - min_z) * inv_cell)
            key = (qx << 28) | (qy << 14) | qz
            if key not in seen:
                add(key)
                if len(seen) > limit:
                    return len(seen)
        return len(seen)

    def _build_clusters(resolution: float):
        inv_cell = resolution / extent
        clusters: dict = {}
        indices: list[int] = []
        append = indices.append
        get = clusters.get
        if source_uvs is not None:
            uv_scale = float(resolution)
            for position, uv in zip(verts, source_uvs):
                qx = floor((position[0] - min_x) * inv_cell)
                qy = floor((position[1] - min_y) * inv_cell)
                qz = floor((position[2] - min_z) * inv_cell)
                key = (
                    floor(uv[0] * uv_scale),
                    floor(uv[1] * uv_scale),
                    (qx << 28) | (qy << 14) | qz,
                )
                index = get(key)
                if index is None:
                    index = len(clusters)
                    clusters[key] = index
                append(index)
            return clusters, indices
        for position in verts:
            qx = floor((position[0] - min_x) * inv_cell)
            qy = floor((position[1] - min_y) * inv_cell)
            qz = floor((position[2] - min_z) * inv_cell)
            key = (qx << 28) | (qy << 14) | qz
            index = get(key)
            if index is None:
                index = len(clusters)
                clusters[key] = index
            append(index)
        return clusters, indices

    coarsest_count = _count_clusters(1.0, target)
    if coarsest_count > target:
        # A single cell holds the whole mesh, so this can only happen with a
        # three vertex target and it is already the coarsest lattice there is.
        best_res = 1.0
    elif _count_clusters(_MAX_DECIMATION_RESOLUTION, target) <= target:
        best_res = _MAX_DECIMATION_RESOLUTION
    else:
        # The count only rises as the lattice refines, so bisect the
        # resolution for the finest one that still meets the target. The
        # bracket closes on a ratio, not an integer step, so the delivered
        # count tracks the request closely instead of snapping to whichever
        # power of two happens to straddle it.
        best_res = 1.0
        low = 1.0  # coarsest resolution, known to fit the target
        high = _MAX_DECIMATION_RESOLUTION  # finest, known to miss
        for _attempt in range(24):
            if high <= low * 1.01:
                break
            middle = (low + high) * 0.5
            if _count_clusters(middle, target) <= target:
                low = middle
                best_res = middle
            else:
                high = middle

    clusters, new_indices = _build_clusters(best_res)
    new_count = len(clusters)
    if new_count >= len(verts):
        return mesh

    # Collapse the parallel arrays through the cluster representatives.
    new_vertices: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * new_count
    new_normals: list[tuple[float, float, float]] = [(0.0, 0.0, 1.0)] * new_count
    new_uvs: list[tuple[float, float]] = [(0.0, 0.0)] * new_count
    filled = [False] * new_count
    source_normals = mesh.normals if len(mesh.normals) == len(verts) else None
    source_colors = (
        mesh.vertex_colors
        if mesh.vertex_colors and len(mesh.vertex_colors) == len(verts)
        else None
    )
    colors = [(0, 0, 0, 255)] * new_count if source_colors is not None else None
    source_bone_indices = (
        mesh.bone_indices
        if mesh.bone_indices and len(mesh.bone_indices) == len(verts)
        else None
    )
    source_bone_weights = (
        mesh.bone_weights
        if mesh.bone_weights and len(mesh.bone_weights) == len(verts)
        else None
    )
    new_bone_indices = (
        [None] * new_count if source_bone_indices is not None else None
    )
    new_bone_weights = (
        [None] * new_count if source_bone_weights is not None else None
    )

    for old_index, new_index in enumerate(new_indices):
        if filled[new_index]:
            continue
        filled[new_index] = True
        new_vertices[new_index] = verts[old_index]
        if source_normals is not None:
            new_normals[new_index] = source_normals[old_index]
        if source_uvs is not None:
            new_uvs[new_index] = source_uvs[old_index]
        if colors is not None:
            colors[new_index] = source_colors[old_index]
        if new_bone_indices is not None:
            new_bone_indices[new_index] = source_bone_indices[old_index]
        if new_bone_weights is not None:
            new_bone_weights[new_index] = source_bone_weights[old_index]

    old_count = len(new_indices)
    seen: set[tuple[int, int, int, int]] = set()
    add_seen = seen.add
    new_faces: list[tuple[int, int, int, int]] = []
    append_face = new_faces.append
    for face in mesh.faces:
        if len(face) < 4:
            continue
        v0, v1, v2, material = face[0], face[1], face[2], face[3]
        if not (0 <= v0 < old_count and 0 <= v1 < old_count and 0 <= v2 < old_count):
            continue
        a, b, c = new_indices[v0], new_indices[v1], new_indices[v2]
        if a == b or b == c or a == c:
            continue
        material_index = int(material)
        key = (a, b, c, material_index)
        if key in seen:
            continue
        add_seen(key)
        append_face((a, b, c, material_index))

    if not new_faces:
        return mesh

    return MeshData(
        name=mesh.name,
        vertices=new_vertices,
        normals=new_normals,
        uvs=new_uvs,
        faces=new_faces,
        materials=list(mesh.materials),
        vertex_colors=colors,
        bone_names=list(mesh.bone_names) if mesh.bone_names is not None else None,
        bone_alt_names=(
            list(mesh.bone_alt_names) if mesh.bone_alt_names is not None else None
        ),
        bone_parents=(
            list(mesh.bone_parents) if mesh.bone_parents is not None else None
        ),
        bone_positions=(
            list(mesh.bone_positions) if mesh.bone_positions is not None else None
        ),
        bone_indices=new_bone_indices,
        bone_weights=new_bone_weights,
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
    rigged: bool = False,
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
        previous_count = len(current.vertices)
        for _attempt in range(6):
            current = decimate_mesh_simple(mesh, ratio)
            if len(current.vertices) <= MAX_VERTICES_PER_GEOMETRY:
                break
            if len(current.vertices) >= previous_count:
                break
            previous_count = len(current.vertices)
            # The decimator saturated above the cap; request a smaller ratio.
            ratio *= max(
                0.1, min(0.95, (MAX_VERTICES_PER_GEOMETRY * 0.98) / previous_count)
            )
        warnings.append(
            f"mesh decimated to {len(current.vertices)} vertices to fit the "
            f"{MAX_VERTICES_PER_GEOMETRY} vertex geometry limit"
        )

    def _estimate(candidate: MeshData) -> int:
        if rigged:
            return estimate_dff_size_bytes(candidate, rw_version, rigged=True)
        return estimate_dff_size_bytes(candidate, rw_version)

    def _build(candidate: MeshData) -> bytes:
        if rigged:
            return build_dff_bytes(candidate, rw_version, rigged=True)
        return build_dff_bytes(candidate, rw_version)

    estimated = _estimate(current)
    over_ratio = None
    attempts = 0
    while estimated > max_size_bytes and attempts < 12:
        # DFF size tracks the vertex and triangle counts, so scale the budget
        # ratio by how far over the limit the last attempt landed. The estimate
        # mirrors the serialized size exactly, so rejected decimations never
        # need to pack bytes.
        over_ratio = ratio
        shortfall = max_size_bytes / float(estimated)
        ratio *= min(max(shortfall * 0.92, 0.25), 0.95)
        if ratio * original_count < 3:
            break
        candidate = decimate_mesh_simple(mesh, ratio)
        if len(candidate.vertices) >= len(current.vertices):
            break
        current = candidate
        attempts += 1
        estimated = _estimate(current)

    # One pass can land well under the ceiling when the size/vertex curve is
    # steep, which throws away mesh quality for nothing. Climb back toward the
    # budget with estimate-only bisection: no packing and no disk writes until
    # the best ratio is known.
    if (
        over_ratio is not None
        and estimated <= max_size_bytes
        and estimated < max_size_bytes * 0.78
        and over_ratio > ratio
    ):
        for _attempt in range(3):
            if over_ratio - ratio <= 1e-6:
                break
            middle = (ratio + over_ratio) * 0.5
            candidate = decimate_mesh_simple(mesh, middle)
            if len(candidate.vertices) <= len(current.vertices):
                break
            candidate_estimate = _estimate(candidate)
            if candidate_estimate <= max_size_bytes:
                ratio, current, estimated = middle, candidate, candidate_estimate
            else:
                over_ratio = middle

    data = _build(current)

    if len(data) > max_size_bytes:
        warnings.append(
            f"Clump is {len(data)} bytes, above the {max_size_bytes} byte budget"
        )

    _write_atomic(output_path, data)
    achieved = len(current.vertices) / float(original_count)
    return len(data), achieved, len(current.vertices), len(current.faces), warnings
