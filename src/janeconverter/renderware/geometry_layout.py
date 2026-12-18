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

import math
import struct

# Unpacked RenderWare versions that matter for this struct, in the
# ``0x<major><minor><build><revision>`` form the labels use (3.3.0.2 ->
# 0x33002). Surface properties were dropped in 3.4.0.0.
RW_VERSION_NUMBER_3_4_0_0 = 0x34000

# Geometry flag bits that change the struct body length.
RPGEOMETRY_PRELIT = 0x00000008
RPGEOMETRY_TEXTURED = 0x00000004
RPGEOMETRY_TEXTURED2 = 0x00000080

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


def geometry_struct_size(version: int, vertex_count: int, triangle_count: int) -> int:
    """Exact byte count of a one-morph-target, prelit, textured struct."""
    return geometry_struct_header_size(version) + 36 * vertex_count + 8 * triangle_count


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

    # Exact canonical size for the layout this writer produces: one morph
    # target, prelit colours and texture coordinates present.
    if (
        morph_targets == 1
        and flags & RPGEOMETRY_PRELIT
        and flags & (RPGEOMETRY_TEXTURED | RPGEOMETRY_TEXTURED2)
    ):
        expected = geometry_struct_size(version, vertices, triangles)
        info["expected_size"] = expected
        if size != expected:
            problems.append(
                f"Geometry struct holds {size} bytes, the "
                f"{unpacked_rw_version(version):X} layout for {vertices} vertices "
                f"and {triangles} triangles needs exactly {expected}"
            )

    cursor = start + GEOMETRY_HEADER_SIZE
    if has_surface_properties(version):
        if cursor + SURFACE_PROPERTIES_SIZE > end:
            problems.append(
                _truncated("the surface properties", cursor, end, SURFACE_PROPERTIES_SIZE)
            )
            return info, problems, notes
        info["surface_properties"] = struct.unpack_from("<fff", data, cursor)
        cursor += SURFACE_PROPERTIES_SIZE

    if flags & RPGEOMETRY_PRELIT:
        colors_end = cursor + 4 * vertices
        if colors_end > end:
            problems.append(
                _truncated("the prelit colours", cursor, end, 4 * vertices)
            )
            return info, problems, notes
        cursor = colors_end

    if flags & (RPGEOMETRY_TEXTURED | RPGEOMETRY_TEXTURED2):
        uv_end = cursor + 8 * vertices
        if uv_end > end:
            problems.append(_truncated("the texture coordinates", cursor, end, 8 * vertices))
            return info, problems, notes
        cursor = uv_end

    triangles_end = cursor + TRIANGLE_SIZE * triangles
    if triangles_end > end:
        problems.append(
            _truncated("the triangle list", cursor, end, TRIANGLE_SIZE * triangles)
        )
        return info, problems, notes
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
