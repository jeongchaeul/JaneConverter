"""
Canonical RenderWare Geometry struct layout for the GTA-era PC stream.

The Geometry ``Struct`` payload is one of the few RenderWare structures whose
field order is not what a reader would guess. The canonical order, which
``aap/librw`` (``src/geometry.cpp``, ``Geometry::streamRead``), DragonFF
(``gtaLib/dff.py``) and NanoBob RenderWareIo
(``Structs/Dff/Geometry.cs``) all implement, is:

    flags, num_triangles, num_vertices, num_morph_targets      (16 bytes)
    ambient, specular, diffuse                                 (12 bytes, RW < 3.4 only)
    prelit vertex colours                                      (4 * V)
    texture coordinates                                        (8 * V)
    triangles                                                  (8 * T)
    bounding sphere                                            (16 bytes)
    has_vertices, has_normals                                  (8 bytes)
    vertex positions                                           (12 * V)
    vertex normals                                             (12 * V)

Two facts that trip up hand written stream writers:

* the spherical bounds and the two presence flags sit *after* the triangle
  list, not before the vertex data, and they belong to the morph target;
* the legacy surface property block only exists in RenderWare below 3.4.0.0.
  GTA III (3.3.0.2) carries it, Vice City (3.4.0.3) and San Andreas (3.6.0.3)
  do not, so writing it for 3.4+ shifts every following field by 12 bytes.

Hence the total struct size is ``40 + 36 * V + 8 * T`` from RenderWare 3.4 on
and ``52 + 36 * V + 8 * T`` below it.

:func:`validate_geometry_struct` re-walks one struct with the real field order
and returns the structural problems it finds, so the writer, the inspector and
the verifier all measure the same thing instead of trusting a byte count that
was derived from their own (possibly wrong) writer.
"""

from __future__ import annotations

from array import array
import math
import struct
import sys

# Unpacked RenderWare versions that matter for this struct, in the
# ``0x<major><minor><build><revision>`` form the labels use (3.3.0.2 ->
# 0x33002). Surface properties were dropped in 3.4.0.0.
RW_VERSION_NUMBER_3_4_0_0 = 0x34000

# Geometry flag bits that change the struct body length.
RPGEOMETRY_PRELIT = 0x00000008
RPGEOMETRY_TEXTURED = 0x00000004
RPGEOMETRY_TEXTURED2 = 0x00000080
RPGEOMETRY_NATIVE = 0x01000000
# Bits 16..23 of the flags word hold an explicit texture coordinate set count.
RPGEOMETRY_UV_COUNT_MASK = 0x00FF0000

GEOMETRY_HEADER_SIZE = 16
SURFACE_PROPERTIES_SIZE = 12
TRIANGLE_SIZE = 8
BOUNDING_SPHERE_SIZE = 16
MORPH_FLAGS_SIZE = 8


def unpacked_rw_version(version: int) -> int:
    """Decode a chunk stamp into the ``0x33002`` style version number.

    ``0x0C02FFFF`` (GTA III) becomes ``0x33002``, ``0x1003FFFF`` (Vice City)
    ``0x34003`` and ``0x1803FFFF`` (San Andreas) ``0x36003``.
    """
    high = (int(version) >> 16) & 0xFFFF
    minor = (high >> 10) & 0x3F
    build = (high >> 4) & 0x3F
    revision = high & 0xF
    return 0x30000 | (minor << 12) | (build << 8) | revision


def has_surface_properties(version: int) -> bool:
    """True when the target stream predates RenderWare 3.4 (GTA III)."""
    return unpacked_rw_version(version) < RW_VERSION_NUMBER_3_4_0_0


def geometry_struct_header_size(version: int) -> int:
    """Fixed bytes before the vertex colours: 52 below 3.4, 40 from 3.4 on."""
    return 52 if has_surface_properties(version) else 40


def geometry_uv_set_count(flags: int) -> int:
    """Number of texture coordinate sets stored in a Geometry struct.

    RenderWare 3.6 supports up to 8 UV channels. An explicit count in bits
    16..23 wins; otherwise ``RPGEOMETRYTEXTURED2`` means two sets and
    ``RPGEOMETRYTEXTURED`` means one.
    """
    num = (flags & RPGEOMETRY_UV_COUNT_MASK) >> 16
    if num > 0:
        return num
    if flags & RPGEOMETRY_TEXTURED2:
        return 2
    if flags & RPGEOMETRY_TEXTURED:
        return 1
    return 0


def geometry_struct_size(
    version: int,
    vertex_count: int,
    triangle_count: int,
    *,
    uv_sets: int = 1,
    has_prelit: bool = True,
    has_vertices: bool = True,
    has_normals: bool = True,
) -> int:
    """Exact byte count of a non-native, single-morph-target struct."""
    total = GEOMETRY_HEADER_SIZE
    if has_surface_properties(version):
        total += SURFACE_PROPERTIES_SIZE
    if has_prelit:
        total += 4 * vertex_count
    if uv_sets > 0:
        total += 8 * vertex_count * uv_sets
    total += TRIANGLE_SIZE * triangle_count
    total += BOUNDING_SPHERE_SIZE + MORPH_FLAGS_SIZE
    if has_vertices:
        total += 12 * vertex_count
    if has_normals:
        total += 12 * vertex_count
    return total


def _truncated(label: str, at: int, end: int, needed: int) -> str:
    return (
        f"Geometry struct is truncated in {label}: needs {needed} bytes at offset "
        f"{at} but the struct ends at {end}"
    )


def validate_geometry_struct(
    data: bytes, start: int, end: int, version: int
) -> tuple[dict, list[str], list[str]]:
    """Walk one Geometry ``Struct`` payload in canonical field order.

    Returns ``(info, problems, notes)``. ``problems`` are structural errors a
    RenderWare loader would choke on, ``notes`` are deviations that still parse
    but make the geometry useless or suspicious (a morph target that claims no
    vertices, an odd bounding sphere).
    """
    info: dict = {
        "flags": 0,
        "triangles": 0,
        "vertices": 0,
        "morph_targets": 0,
        "surface_properties": None,
        "sphere": None,
        "has_vertices": 0,
        "has_normals": 0,
        "max_triangle_index": -1,
        "triangle_index_violations": 0,
        "struct_size": end - start,
        "expected_size": None,
        "is_native": False,
        "uv_set_count": 0,
    }
    problems: list[str] = []
    notes: list[str] = []

    size = end - start
    if size < GEOMETRY_HEADER_SIZE:
        problems.append(
            f"Geometry struct is {size} bytes, shorter than its "
            f"{GEOMETRY_HEADER_SIZE} byte header"
        )
        return info, problems, notes

    flags, triangles, vertices, morph_targets = struct.unpack_from("<IIII", data, start)
    info["flags"] = flags
    info["triangles"] = triangles
    info["vertices"] = vertices
    info["morph_targets"] = morph_targets

    is_native = bool(flags & RPGEOMETRY_NATIVE)
    uv_sets = geometry_uv_set_count(flags)
    info["is_native"] = is_native
    info["uv_set_count"] = uv_sets

    cursor = start + GEOMETRY_HEADER_SIZE
    if has_surface_properties(version):
        if cursor + SURFACE_PROPERTIES_SIZE > end:
            problems.append(
                _truncated("the surface properties", cursor, end, SURFACE_PROPERTIES_SIZE)
            )
            return info, problems, notes
        info["surface_properties"] = struct.unpack_from("<fff", data, cursor)
        cursor += SURFACE_PROPERTIES_SIZE

    # Native geometries store prelit colours, UVs, triangles and the vertex
    # bodies inside the NativeDataPLG extension chunk instead of this Struct.
    if not is_native:
        if flags & RPGEOMETRY_PRELIT:
            colors_end = cursor + 4 * vertices
            if colors_end > end:
                problems.append(
                    _truncated("the prelit colours", cursor, end, 4 * vertices)
                )
                return info, problems, notes
            cursor = colors_end

        if uv_sets > 0:
            uv_bytes = 8 * vertices * uv_sets
            uv_end = cursor + uv_bytes
            if uv_end > end:
                problems.append(
                    _truncated("the texture coordinates", cursor, end, uv_bytes)
                )
                return info, problems, notes
            cursor = uv_end

        triangles_end = cursor + TRIANGLE_SIZE * triangles
        if triangles_end > end:
            problems.append(
                _truncated("the triangle list", cursor, end, TRIANGLE_SIZE * triangles)
            )
            return info, problems, notes
        if triangles > 0:
            tri_arr = array("H")
            tri_arr.frombytes(data[cursor:triangles_end])
            if sys.byteorder != "little":
                tri_arr.byteswap()
            max_idx = max(max(tri_arr[0::4]), max(tri_arr[1::4]), max(tri_arr[3::4]))
            if max_idx < vertices:
                info["max_triangle_index"] = max_idx
            else:
                for index in range(triangles):
                    corner0, corner1, _material, corner2 = struct.unpack_from(
                        "<HHHH", data, cursor + TRIANGLE_SIZE * index
                    )
                    for vertex_index in (corner0, corner1, corner2):
                        if vertex_index > info["max_triangle_index"]:
                            info["max_triangle_index"] = vertex_index
                        if vertex_index >= vertices:
                            info["triangle_index_violations"] += 1
                if info["triangle_index_violations"]:
                    problems.append(
                        f"{info['triangle_index_violations']} triangle corner index(es) point past "
                        f"the {vertices} vertices (highest index "
                        f"{info['max_triangle_index']})"
                    )
        cursor = triangles_end

    morph_count = morph_targets if morph_targets > 0 else 1
    for morph_index in range(morph_count):
        needed = BOUNDING_SPHERE_SIZE + MORPH_FLAGS_SIZE
        if cursor + needed > end:
            problems.append(
                _truncated(f"morph target {morph_index}", cursor, end, needed)
            )
            return info, problems, notes
        sphere = struct.unpack_from("<ffff", data, cursor)
        cursor += BOUNDING_SPHERE_SIZE
        has_vertices, has_normals = struct.unpack_from("<II", data, cursor)
        cursor += MORPH_FLAGS_SIZE
        if morph_index == 0:
            info["sphere"] = sphere
            info["has_vertices"] = has_vertices
            info["has_normals"] = has_normals
        if not is_native:
            if has_vertices:
                if cursor + 12 * vertices > end:
                    problems.append(
                        _truncated("the vertex positions", cursor, end, 12 * vertices)
                    )
                    return info, problems, notes
                cursor += 12 * vertices
            elif vertices:
                notes.append(
                    f"morph target {morph_index} declares has_vertices=0, so a loader "
                    f"finds no positions for its {vertices} vertices"
                )
            if has_normals:
                if cursor + 12 * vertices > end:
                    problems.append(
                        _truncated("the vertex normals", cursor, end, 12 * vertices)
                    )
                    return info, problems, notes
                cursor += 12 * vertices
            elif vertices:
                notes.append(
                    f"morph target {morph_index} declares has_normals=0, so the mesh "
                    f"has no lighting normals"
                )

    # Compare against the exact layout inferred from the actual flags once the
    # walk has read them. A single-UV prelit mesh with positions and normals
    # still reports the canonical size wording; custom layouts (extra UV sets,
    # omitted normals or positions) compute their own expected byte count.
    if not is_native and morph_targets == 1:
        expected = geometry_struct_size(
            version,
            vertices,
            triangles,
            uv_sets=uv_sets,
            has_prelit=bool(flags & RPGEOMETRY_PRELIT),
            has_vertices=bool(info["has_vertices"]),
            has_normals=bool(info["has_normals"]),
        )
        info["expected_size"] = expected
        if size != expected:
            problems.append(
                f"Geometry struct holds {size} bytes, the "
                f"{unpacked_rw_version(version):X} layout for {vertices} vertices "
                f"and {triangles} triangles needs exactly {expected}"
            )

    trailing = end - cursor
    if trailing > 0:
        problems.append(
            f"Geometry struct holds {trailing} unexpected trailing bytes after "
            f"morph target {morph_count - 1}"
        )

    sphere = info["sphere"]
    if sphere is not None:
        cx, cy, cz, radius = sphere
        if not all(math.isfinite(value) for value in (cx, cy, cz, radius)):
            problems.append(
                f"Geometry bounding sphere is not finite ({cx}, {cy}, {cz}, r={radius})"
            )
        elif radius < 0.0:
            problems.append(f"Geometry bounding sphere radius {radius} is negative")
        elif radius == 0.0 and vertices > 1:
            notes.append(
                "Geometry bounding sphere radius is zero, so the clump can be "
                "streamed out before it is drawn"
            )

    return info, problems, notes
