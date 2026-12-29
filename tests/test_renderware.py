"""
Hermetic tests for the RenderWare (.dff / .txd) pipeline.

Covers the binary writers and reader round-trip, DXT block compression, power of
two and mip handling, size-budget enforcement, every native mesh parser, the
corrupt-input paths, the CLI's camelCase bridge schema, and the Blender backend
with its subprocess mocked out. No Blender install and no network are required.
"""

from __future__ import annotations

import copy
import io
import json
import math
import os
import re
import struct
import sys
import zlib

import pytest
from PIL import Image

from janeconverter.renderware import (
    DEFAULT_RW_PRESET,
    MeshData,
    MeshMaterial,
    RW_PLATFORM_D3D8,
    RW_PRESETS,
    RwConvertResult,
    build_dff_bytes,
    build_txd_bytes,
    convert_3d_to_renderware,
    decimate_mesh_simple,
    encode_dxt1_rgba,
    encode_dxt5_rgba,
    estimate_dff_size_bytes,
    get_rw_preset,
    inspect_rw_file,
    nearest_power_of_two,
    parse_obj_file,
    parse_pmd_file,
    parse_pmx_bytes,
    parse_pmx_file,
    parse_stl_file,
    prepare_texture_mipmaps,
    sanitize_rw_name,
    verify_rw_pair,
    write_dff_with_budget,
    write_txd_with_budget,
)
from janeconverter.renderware import blender_setup
from janeconverter.renderware import converter as converter_module
from janeconverter.renderware.constants import (
    RPGEOMETRYLIGHT,
    RPGEOMETRYNATIVE,
    RPGEOMETRYNORMALS,
    RPGEOMETRYPOSITIONS,
    RPGEOMETRYPRELIT,
    RPGEOMETRYTEXTURED,
    RPGEOMETRYTEXTURED2,
    RPGEOMETRY_SA_STATIC,
    RASTER_4444,
    RASTER_565,
    RASTER_FORMAT_MIPMAP,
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
    RW_PLATFORM_D3D9,
    RW_RIGHT_TO_RENDER,
    RW_SKIN_PLG,
    RW_STRING,
    RW_STRUCT,
    RW_TEX_DICTIONARY,
    RW_TEXTURE,
    RW_TEXTURE_NATIVE,
    RW_TXD_DEVICE_D3D8,
    RW_VERSION_GTA3,
    RW_VERSION_GTASA,
    RW_VERSION_GTAVC,
    SUPPORTED_3D_INPUT_EXTENSIONS,
    is_gtasa_version,
    rw_version_label,
)
from janeconverter.renderware.geometry_layout import (
    geometry_uv_set_count,
    has_surface_properties,
)
from janeconverter.renderware.ped_rig import (
    BONE_HEAD,
    BONE_L_CALF,
    BONE_L_CLAVICLE,
    BONE_L_FINGER,
    BONE_L_FINGER01,
    BONE_L_FOOT,
    BONE_L_FOREARM,
    BONE_L_HAND,
    BONE_L_THIGH,
    BONE_L_TOE,
    BONE_L_UPPERARM,
    BONE_NECK,
    BONE_PELVIS,
    BONE_R_CALF,
    BONE_R_FINGER,
    BONE_R_FINGER01,
    BONE_R_FOOT,
    BONE_R_FOREARM,
    BONE_R_HAND,
    BONE_R_THIGH,
    BONE_R_TOE,
    BONE_R_UPPERARM,
    BONE_SPINE,
    BONE_SPINE1,
    SA_ARM_CHAINS,
    SA_BONES,
    SA_BONE_COUNT,
    SA_GROUND_X,
    SA_SKELETON,
    SA_STOCK_LOCAL_ROTATIONS,
    SA_TARGET_HEIGHT,
    build_sa_ped_rig,
    compute_ped_rig,
    invert_rigid_matrix,
    map_pmx_bones_to_sa,
    matmul4,
)
from janeconverter.renderware import ped_rig as ped_rig_module

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_RS = os.path.join(REPO_ROOT, "desktop-ui", "src-tauri", "src", "model.rs")


# --- fixtures and helpers -------------------------------------------------


@pytest.fixture
def no_blender(monkeypatch):
    """Force the native backend so unit tests never spawn Blender."""
    monkeypatch.setattr(converter_module, "get_blender_binary", lambda *_a, **_k: None)
    monkeypatch.setattr(converter_module, "detect_blender_info", lambda *_a, **_k: None)


def make_grid_mesh(name: str = "grid", size: int = 8, texture_name: str = "") -> MeshData:
    """Build a flat triangulated grid with ``size * size`` vertices."""
    vertices: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    normals: list[tuple[float, float, float]] = []
    for row in range(size):
        for column in range(size):
            u = column / (size - 1)
            v = row / (size - 1)
            vertices.append((u * 4.0 - 2.0, 0.0, v * 4.0 - 2.0))
            uvs.append((u, v))
            normals.append((0.0, 1.0, 0.0))

    faces: list[tuple[int, int, int, int]] = []
    for row in range(size - 1):
        for column in range(size - 1):
            a = row * size + column
            b = a + 1
            c = a + size
            d = c + 1
            faces.append((a, c, b, 0))
            faces.append((b, c, d, 0))

    return MeshData(
        name=name,
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=[MeshMaterial(name="Mat", texture_name=texture_name, color=(200, 60, 20, 255))],
    )


def write_png(path: str, width: int, height: int, color, mode: str = "RGBA") -> str:
    image = Image.new(mode, (width, height), color)
    if mode == "RGBA":
        # Break up the flat fill so the DXT encoder has real variation.
        pixels = image.load()
        for y in range(0, height, 2):
            for x in range(0, width, 2):
                pixels[x, y] = (color[0], min(255, color[1] + 40), color[2], color[3])
    image.save(path)
    return path


def write_obj_with_mtl(
    directory: str,
    stem: str,
    texture_path: str,
    texture_name: str = "Mat",
    triangles: int = 2,
    alpha: float = 1.0,
) -> str:
    """Write a quad .obj plus a .mtl that points at ``texture_path``."""
    obj_path = os.path.join(directory, f"{stem}.obj")
    mtl_path = os.path.join(directory, f"{stem}.mtl")
    with open(mtl_path, "w", encoding="utf-8") as handle:
        handle.write(f"newmtl {texture_name}\n")
        handle.write("Kd 0.80 0.24 0.08\n")
        handle.write(f"d {alpha}\n")
        handle.write(f"map_Kd {os.path.basename(texture_path)}\n")
    with open(obj_path, "w", encoding="utf-8") as handle:
        handle.write(f"mtllib {stem}.mtl\n")
        handle.write("v 0 0 0\nv 1 0 0\nv 1 0 1\nv 0 0 1\n")
        handle.write("vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n")
        handle.write("vn 0 1 0\n")
        handle.write(f"usemtl {texture_name}\n")
        handle.write("f 1/1/1 2/2/1 3/3/1\n")
        if triangles > 1:
            handle.write("f 1/1/1 3/3/1 4/4/1\n")
    return obj_path


def build_pmx_bytes(texture_path: str = "pmxtex.png") -> bytes:
    """A minimal PMX 2.0 model: 4 vertices, 2 triangles, 1 texture, 1 material."""
    out = bytearray()
    out += b"PMX "
    out += struct.pack("<f", 2.0)
    out += struct.pack("<B", 8)
    # encoding=utf8, no extra vec4, vertex=2, texture=1, material=1,
    # bone=1, morph=1, rigid=1
    out += bytes((1, 0, 2, 1, 1, 1, 1, 1))
    for text in ("pmx_model", "pmx_model", "comment", "comment"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw

    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 1.0), (0.0, 0.0, 1.0)]
    uvs = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    out += struct.pack("<i", len(positions))
    for index, position in enumerate(positions):
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", *uvs[index])
        out += struct.pack("<B", 0)  # BDEF1 weight type
        out += struct.pack("<B", 0)  # one bone index
        out += struct.pack("<f", 1.0)  # edge scale

    indices = [0, 1, 2, 0, 2, 3]
    out += struct.pack("<i", len(indices))
    for value in indices:
        out += struct.pack("<H", value)

    out += struct.pack("<i", 1)
    texture = texture_path.encode("utf-8")
    out += struct.pack("<i", len(texture)) + texture

    out += struct.pack("<i", 1)
    for text in ("mat_local", "mat_universal"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)  # diffuse
    out += struct.pack("<3f", 0.0, 0.0, 0.0)  # specular
    out += struct.pack("<f", 5.0)  # specularity
    out += struct.pack("<3f", 0.5, 0.5, 0.5)  # ambient
    out += struct.pack("<B", 0)  # draw flags
    out += struct.pack("<4f", 0.0, 0.0, 0.0, 1.0)  # edge colour
    out += struct.pack("<f", 1.0)  # edge size
    out += struct.pack("<b", 0)  # texture index
    out += struct.pack("<b", -1)  # environment texture
    out += struct.pack("<B", 0)  # environment blend mode
    out += struct.pack("<B", 1)  # shared toon reference
    out += struct.pack("<B", 0)  # shared toon slot
    memo = b"memo"
    out += struct.pack("<i", len(memo)) + memo
    out += struct.pack("<i", len(indices))  # this material owns every index
    return bytes(out)


def build_pmd_bytes() -> bytes:
    """A minimal PMD 1.0 model with 3 vertices and 1 triangle."""
    out = bytearray()
    out += b"Pmd"
    out += struct.pack("<f", 1.0)
    out += b"pmd_model".ljust(20, b"\x00")
    out += b"comment".ljust(256, b"\x00")

    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)]
    out += struct.pack("<I", len(positions))
    for position in positions:
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", 0.0, 0.0)
        out += b"\x00" * 6  # bone indices, weight, edge flag

    out += struct.pack("<I", 3)
    for value in (0, 1, 2):
        out += struct.pack("<H", value)

    out += struct.pack("<I", 1)
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)  # diffuse
    out += struct.pack("<3f", 0.0, 0.0, 0.0)  # specular
    out += struct.pack("<f", 5.0)  # specularity
    out += struct.pack("<3f", 0.5, 0.5, 0.5)  # ambient
    out += b"\x00"  # toon index
    out += b"\x00"  # edge flag
    out += struct.pack("<I", 3)  # face count
    out += b"pmdtex.png".ljust(20, b"\x00")
    return bytes(out)


def build_binary_stl() -> bytes:
    """A binary STL holding two triangles."""
    out = bytearray(b"\x00" * 80)
    out += struct.pack("<I", 2)
    triangles = (
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 1.0)),
        ((0.0, 0.0, 0.0), (1.0, 0.0, 1.0), (0.0, 0.0, 1.0)),
    )
    for triangle in triangles:
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        for corner in triangle:
            out += struct.pack("<3f", *corner)
        out += struct.pack("<H", 0)
    return bytes(out)


def rust_struct_fields(struct_name: str) -> set[str]:
    """camelCase field names of a ``pub struct`` in the Rust bridge model."""
    if not os.path.isfile(MODEL_RS):
        pytest.skip(f"Rust bridge model not present at {MODEL_RS}")
    with open(MODEL_RS, "r", encoding="utf-8") as handle:
        source = handle.read()
    match = re.search(
        rf"pub struct {struct_name} \{{(.*?)\n\}}", source, re.DOTALL
    )
    if match is None:
        pytest.skip(f"{struct_name} not declared in model.rs")
    body = match.group(1)
    fields = re.findall(r"pub (\w+):", body)
    return {to_camel_case(name) for name in fields}


def to_camel_case(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.capitalize() for part in rest)


def assert_matches_rust_struct(payload: dict, struct_name: str, optional=("preset",)) -> None:
    """Assert *payload* covers the Rust struct, allowing engine-only extras.

    ``optional`` names camelCase keys the Python engine serialises ahead of the
    desktop bridge (the Rust model may still be catching up); every Rust field
    must still be present in the payload.
    """
    rust_fields = rust_struct_fields(struct_name)
    assert rust_fields <= set(payload), sorted(rust_fields - set(payload))
    assert set(payload) - set(optional) <= rust_fields, sorted(set(payload) - rust_fields)


# --- 1. writer / inspector round-trip ------------------------------------


def iter_chunks(data: bytes, start: int, end: int):
    """Walk a RenderWare chunk list, yielding ``(type, data_start, data_end)``."""
    pos = start
    limit = min(end, len(data))
    while pos + 12 <= limit:
        chunk_type, chunk_size = struct.unpack_from("<II", data, pos)
        data_start = pos + 12
        data_end = data_start + chunk_size
        if data_end > limit:
            return
        yield chunk_type, data_start, data_end
        pos = (data_end + 3) & ~3


def first_chunk(data: bytes, chunk_type: int, start: int, end: int):
    for found_type, data_start, data_end in iter_chunks(data, start, end):
        if found_type == chunk_type:
            return data_start, data_end
    raise AssertionError(f"chunk 0x{chunk_type:02X} not found")


def geometry_struct_bounds(data: bytes):
    """Offsets of the first Geometry Struct payload in a Clump stream."""
    clump_end = struct.unpack_from("<I", data, 4)[0] + 12
    geo_start, geo_end = first_chunk(data, RW_GEOMETRY_LIST, 12, clump_end)
    geometry_start, geometry_end = first_chunk(data, RW_GEOMETRY, geo_start, geo_end)
    return first_chunk(data, RW_STRUCT, geometry_start, geometry_end)


def native_texture_struct_bounds(data: bytes):
    """Offsets of the first TextureNative Struct payload in a TexDictionary."""
    root_end = struct.unpack_from("<I", data, 4)[0] + 12
    native_start, native_end = first_chunk(data, 0x15, 12, root_end)
    return first_chunk(data, RW_STRUCT, native_start, native_end)


def test_dff_roundtrip_is_gtasa_compatible(tmp_path):
    mesh = make_grid_mesh("probe", size=6)
    dff_path = str(tmp_path / "probe.dff")
    size, ratio, vertices, triangles, warnings = write_dff_with_budget(
        mesh, dff_path, 3 * 1024 * 1024
    )

    assert os.path.isfile(dff_path)
    assert size == os.path.getsize(dff_path)
    assert ratio == pytest.approx(1.0)
    assert vertices == mesh.vertex_count
    assert triangles == mesh.triangle_count
    assert warnings == []

    info = inspect_rw_file(dff_path)
    assert info.file_type == "dff"
    assert info.rw_version_hex == f"0x{RW_VERSION_GTASA:08X}"
    assert info.rw_version_label == "3.6.0.3"
    assert rw_version_label(RW_VERSION_GTASA) == "3.6.0.3"
    assert info.is_gtasa_compatible is True
    assert info.errors == []
    assert info.clump_count == 1
    assert info.atomic_count == 1
    assert info.frame_count == 2
    assert info.geometry_count == 1
    assert info.vertex_count == mesh.vertex_count
    assert info.triangle_count == mesh.triangle_count


def material_list_struct_bounds(data: bytes):
    """Offsets of the first MaterialList Struct payload in a Clump stream."""
    clump_end = struct.unpack_from("<I", data, 4)[0] + 12

    def first_packed(start: int, end: int, chunk_type: int):
        for found_type, data_start, data_end in _packed_chunks(data, start, end):
            if found_type == chunk_type:
                return data_start, data_end
        raise AssertionError(f"chunk 0x{chunk_type:02X} not found")

    geo_start, geo_end = first_packed(12, clump_end, RW_GEOMETRY_LIST)
    geometry_start, geometry_end = first_packed(geo_start, geo_end, RW_GEOMETRY)
    list_start, list_end = first_packed(geometry_start, geometry_end, RW_MATERIAL_LIST)
    return first_packed(list_start, list_end, RW_STRUCT)


@pytest.mark.parametrize("rigged", [False, True])
def test_build_dff_writes_minus_one_material_list_slot_indices(rigged):
    mesh = make_grid_mesh("matlist", size=4, texture_name="matlist_tex")
    mesh.materials.append(MeshMaterial(name="Mat2", texture_name="matlist_tex2"))
    data = build_dff_bytes(mesh, RW_VERSION_GTASA, rigged=rigged)
    start, end = material_list_struct_bounds(data)
    count = struct.unpack_from("<I", data, start)[0]
    assert count == 2
    assert struct.unpack_from(f"<{count}i", data, start + 4) == (-1, -1)
    assert data[start + 4 : end] == b"\xff\xff\xff\xff" * 2


def test_inspect_rw_file_rejects_self_referencing_material_list_indices(tmp_path):
    mesh = make_grid_mesh("bad_matlist", size=4, texture_name="bad_tex")
    mesh.materials.append(MeshMaterial(name="Mat2", texture_name="bad_tex2"))
    data = bytearray(build_dff_bytes(mesh))
    start, _end = material_list_struct_bounds(data)
    count = struct.unpack_from("<I", data, start)[0]
    data[start + 4 : start + 4 + 4 * count] = struct.pack(f"<{count}i", *range(count))
    info, _path = write_and_inspect(tmp_path, "bad_matlist.dff", bytes(data))
    assert info.is_gtasa_compatible is False
    assert any(
        "MaterialList slot 0 has invalid index 0" in error for error in info.errors
    )
    assert any(
        "MaterialList slot 1 has invalid index 1" in error for error in info.errors
    )


def test_custom_dff_material_list_alias_slot_is_compatible(tmp_path):
    struct_bytes = build_geometry_struct_payload(
        flags=RPGEOMETRY_SA_STATIC, vertex_count=4, triangle_count=2
    )
    material_list = build_custom_material_list("alias_tex", indices=(-1, 0))
    info, _path = write_and_inspect(
        tmp_path,
        "alias.dff",
        build_custom_dff(struct_bytes, material_list=material_list),
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.material_names == ["alias_tex"]


# --- 1b. Geometry struct byte layout -------------------------------------


@pytest.mark.parametrize(
    "version,legacy",
    [
        (RW_VERSION_GTASA, False),
        (RW_VERSION_GTAVC, False),
        (RW_VERSION_GTA3, True),
    ],
)
def test_geometry_struct_matches_the_canonical_field_order(version, legacy):
    """Colours, UVs and triangles come first; the morph target follows."""
    mesh = make_grid_mesh("layout", size=4, texture_name="layout_tex")
    data = build_dff_bytes(mesh, version)
    start, end = geometry_struct_bounds(data)
    vertices = mesh.vertex_count
    triangles = mesh.triangle_count

    # Exact canonical size: surface properties only exist below RenderWare 3.4.
    fixed = 52 if legacy else 40
    assert end - start == fixed + 36 * vertices + 8 * triangles

    flags, tri_count, vert_count, morphs = struct.unpack_from("<IIII", data, start)
    assert flags & 0x08  # RPGEOMETRYPRELIT
    assert (tri_count, vert_count, morphs) == (triangles, vertices, 1)

    cursor = start + 16
    if legacy:
        assert struct.unpack_from("<fff", data, cursor) == pytest.approx((1.0, 0.0, 1.0))
        cursor += 12

    # 1. prelit colours: one RGBA quad per vertex, opaque white by default.
    colours = data[cursor : cursor + 4 * vertices]
    assert colours == b"\xff" * (4 * vertices)
    cursor += 4 * vertices

    # 2. UVs: u, 1 - v per vertex.
    uvs = struct.unpack_from(f"<{2 * vertices}f", data, cursor)
    assert uvs[0:2] == pytest.approx((0.0, 1.0))
    assert uvs[-2:] == pytest.approx((1.0, 0.0))
    cursor += 8 * vertices

    # 3. Triangles: (v1, v0, material, v2) and every index inside the mesh.
    for index, face in enumerate(mesh.faces):
        v0, v1, v2, material = face
        corners = struct.unpack_from("<HHHH", data, cursor + 8 * index)
        assert corners == (v1, v0, material, v2)
    cursor += 8 * triangles

    # 4. Morph target 0: bounding sphere, then both presence flags.
    xs = [vertex[0] for vertex in mesh.vertices]
    ys = [vertex[1] for vertex in mesh.vertices]
    zs = [vertex[2] for vertex in mesh.vertices]
    cx, cy, cz, radius = struct.unpack_from("<ffff", data, cursor)
    assert (cx, cy, cz) == pytest.approx(
        ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
    )
    assert radius > 0.0
    cursor += 16
    assert struct.unpack_from("<II", data, cursor) == (1, 1)
    cursor += 8

    # 5. Positions, then normals, element for element.
    positions = struct.unpack_from(f"<{3 * vertices}f", data, cursor)
    for index, vertex in enumerate(mesh.vertices):
        assert positions[3 * index : 3 * index + 3] == pytest.approx(vertex, abs=1e-5)
    cursor += 12 * vertices

    normals = struct.unpack_from(f"<{3 * vertices}f", data, cursor)
    for index, normal in enumerate(mesh.normals):
        assert normals[3 * index : 3 * index + 3] == pytest.approx(normal, abs=1e-5)
    cursor += 12 * vertices

    assert cursor == end


@pytest.mark.parametrize("mode,expected", [("RGB", 0x08), ("RGBA", 0x09)])
def test_d3d9_txd_writes_the_renderware_compression_flags(tmp_path, mode, expected):
    image = Image.new("RGB", (64, 64), (30, 90, 200))
    if mode == "RGBA":
        alpha = Image.new("L", (64, 64), 255)
        alpha.paste(40, (0, 0, 64, 32))
        image = image.convert("RGBA")
        image.putalpha(alpha)
    path = str(tmp_path / "d3d9.txd")
    write_txd_with_budget([("d3d9_tex", image)], path, 1 << 20)
    with open(path, "rb") as handle:
        data = handle.read()
    start, _end = native_texture_struct_bounds(data)
    assert data[start + 87] == expected


@pytest.mark.parametrize("mode,dxt_type", [("RGB", 1), ("RGBA", 5)])
def test_d3d8_txd_writes_the_dxt_type_byte(tmp_path, mode, dxt_type):
    """D3D8 stores 1 for DXT1 and 5 for DXT5, not the RW flag bitfield."""
    image = Image.new("RGB", (64, 64), (30, 90, 200))
    if mode == "RGBA":
        alpha = Image.new("L", (64, 64), 255)
        alpha.paste(40, (0, 0, 64, 32))
        image = image.convert("RGBA")
        image.putalpha(alpha)
    path = str(tmp_path / "d3d8.txd")
    write_txd_with_budget(
        [("d3d8_tex", image)],
        path,
        1 << 20,
        rw_version=RW_VERSION_GTA3,
        platform_id=RW_PLATFORM_D3D8,
        device_id=RW_TXD_DEVICE_D3D8,
    )
    with open(path, "rb") as handle:
        data = handle.read()
    start, _end = native_texture_struct_bounds(data)
    assert struct.unpack_from("<I", data, start)[0] == RW_PLATFORM_D3D8
    assert data[start + 87] == dxt_type


def _reorder_struct_the_broken_way(body: bytes, vertices: int, triangles: int, legacy: bool):
    """Rebuild a Geometry struct in the order the writer used before the fix."""
    cursor = 16
    header = body[:16]
    surface = b""
    if legacy:
        surface = body[cursor : cursor + 12]
        cursor += 12
    colours = body[cursor : cursor + 4 * vertices]
    cursor += 4 * vertices
    uvs = body[cursor : cursor + 8 * vertices]
    cursor += 8 * vertices
    corners = body[cursor : cursor + 8 * triangles]
    cursor += 8 * triangles
    sphere_and_flags = body[cursor : cursor + 24]
    cursor += 24
    positions = body[cursor : cursor + 12 * vertices]
    cursor += 12 * vertices
    normals = body[cursor : cursor + 12 * vertices]
    # sphere + flags moved ahead of the vertex data, triangles moved last.
    return header + surface + sphere_and_flags + colours + uvs + positions + normals + corners


@pytest.mark.parametrize("version,legacy", [(RW_VERSION_GTASA, False), (RW_VERSION_GTA3, True)])
def test_verifier_rejects_the_pre_fix_geometry_order(tmp_path, monkeypatch, version, legacy):
    mesh = make_grid_mesh("reorder", size=4, texture_name="reorder_tex")
    dff_path = str(tmp_path / "reorder.dff")
    txd_path = str(tmp_path / "reorder.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget, rw_version=version)
    write_txd_with_budget(
        [("reorder_tex", Image.new("RGB", (32, 32), (5, 6, 7)))],
        txd_path,
        budget,
        rw_version=version,
        platform_id=RW_PLATFORM_D3D8,
        device_id=RW_TXD_DEVICE_D3D8,
    )

    with open(dff_path, "rb") as handle:
        data = bytearray(handle.read())
    start, end = geometry_struct_bounds(data)
    data[start:end] = _reorder_struct_the_broken_way(
        bytes(data[start:end]), mesh.vertex_count, mesh.triangle_count, legacy
    )
    with open(dff_path, "wb") as handle:
        handle.write(data)

    info = inspect_rw_file(dff_path)
    assert info.errors

    monkeypatch.delenv("RENDERWARE_PREVIEW_BIN", raising=False)
    monkeypatch.setattr(
        "janeconverter.renderware.verifier._find_preview_binary", lambda: ""
    )
    verdict = verify_rw_pair(
        dff_path,
        txd_path,
        budget,
        run_preview_check=True,
        rw_version=version,
        platform_id=RW_PLATFORM_D3D8,
    )
    assert verdict["preview_verified"] is False
    assert any("deep stream validation" in note for note in verdict["warnings"])


# --- 1c. custom exporter DFF compatibility --------------------------------


def _raw_chunk(chunk_type: int, payload: bytes, library: int = 0) -> bytes:
    """Chunk header plus exact payload bytes, without alignment padding."""
    return struct.pack("<III", chunk_type, len(payload), library) + payload


def build_geometry_struct_payload(
    *,
    flags: int,
    vertex_count: int,
    triangle_count: int,
    rw_version: int = RW_VERSION_GTASA,
    morph_targets: int = 1,
    has_vertices: int = 1,
    has_normals: int = 1,
    uv_sets: int | None = None,
    surface_properties: tuple[float, float, float] = (1.0, 0.0, 1.0),
) -> bytes:
    """Pack a Geometry Struct body with the optional blocks selected by flags."""
    if uv_sets is None:
        uv_sets = geometry_uv_set_count(flags)
    body = bytearray()
    body += struct.pack("<IIII", flags, triangle_count, vertex_count, morph_targets)
    if has_surface_properties(rw_version):
        body += struct.pack("<fff", *surface_properties)
    is_native = bool(flags & RPGEOMETRYNATIVE)
    if not is_native:
        if flags & RPGEOMETRYPRELIT:
            body += b"\xff" * (4 * vertex_count)
        if uv_sets > 0:
            body += b"\x00" * (8 * vertex_count * uv_sets)
        for index in range(triangle_count):
            base = (index * 3) % max(vertex_count, 1)
            if vertex_count:
                corners = (
                    base % vertex_count,
                    (base + 1) % vertex_count,
                    index % 4,
                    (base + 2) % vertex_count,
                )
            else:
                corners = (0, 0, index % 4, 0)
            body += struct.pack("<HHHH", *corners)
    morph_count = morph_targets if morph_targets > 0 else 1
    for _morph_index in range(morph_count):
        body += struct.pack("<ffff", 0.0, 0.0, 0.0, 1.0)
        body += struct.pack("<II", has_vertices, has_normals)
        if not is_native:
            if has_vertices:
                body += b"\x00" * (12 * vertex_count)
            if has_normals:
                body += b"\x00" * (12 * vertex_count)
    return bytes(body)


def build_custom_material_list(
    texture_name: str,
    rw_version: int = RW_VERSION_GTASA,
    indices: tuple[int, ...] = (-1,),
) -> bytes:
    """A minimal MaterialList whose texture name string chunk is unaligned."""
    material_body = _raw_chunk(
        RW_STRUCT,
        struct.pack("<I", 0)
        + bytes((255, 255, 255, 255))
        + struct.pack("<Ii", 0, 1 if texture_name else 0)
        + struct.pack("<fff", 1.0, 0.0, 1.0),
        rw_version,
    )
    if texture_name:
        texture_body = _raw_chunk(RW_STRUCT, struct.pack("<I", 0), 0)
        texture_body += _raw_chunk(
            RW_STRING, texture_name.encode("ascii") + b"\x00", 0
        )
        texture_body += _raw_chunk(RW_STRING, b"\x00", 0)
        texture_body += _raw_chunk(RW_EXTENSION, b"", rw_version)
        material_body += _raw_chunk(RW_TEXTURE, texture_body, rw_version)
    material_body += _raw_chunk(RW_EXTENSION, b"", rw_version)
    material = _raw_chunk(RW_MATERIAL, material_body, rw_version)
    list_struct = _raw_chunk(
        RW_STRUCT,
        struct.pack("<I", len(indices))
        + struct.pack(f"<{len(indices)}i", *indices),
        rw_version,
    )
    return _raw_chunk(RW_MATERIAL_LIST, list_struct + material, rw_version)


def build_custom_dff(
    geometry_struct: bytes,
    *,
    rw_version: int = RW_VERSION_GTASA,
    geometry_tail: bytes = b"",
    material_list: bytes = b"",
    frame_list_tail: bytes = b"",
    atomic_count: int = 1,
) -> bytes:
    """Wrap one Geometry Struct in a minimal Clump the inspector can walk."""
    geometry_body = _raw_chunk(RW_STRUCT, geometry_struct, rw_version)
    if material_list:
        geometry_body += material_list
    geometry_body += geometry_tail
    geometry = _raw_chunk(RW_GEOMETRY, geometry_body, rw_version)

    geometry_list_body = _raw_chunk(RW_STRUCT, struct.pack("<I", 1), rw_version)
    geometry_list_body += geometry
    geometry_list = _raw_chunk(RW_GEOMETRY_LIST, geometry_list_body, rw_version)

    frame_entry = struct.pack(
        "<12fiI",
        1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1, 0,
    )
    frame_list_body = _raw_chunk(
        RW_STRUCT, struct.pack("<I", 1) + frame_entry, rw_version
    )
    frame_list_body += frame_list_tail
    frame_list = _raw_chunk(RW_FRAME_LIST, frame_list_body, rw_version)

    atomic_body = _raw_chunk(RW_STRUCT, struct.pack("<IIII", 1, 0, 6, 0), rw_version)
    atomic = _raw_chunk(RW_ATOMIC, atomic_body, rw_version)

    clump_body = _raw_chunk(
        RW_STRUCT, struct.pack("<III", atomic_count, 0, 0), rw_version
    )
    clump_body += frame_list + geometry_list + atomic
    clump_body += _raw_chunk(RW_EXTENSION, b"", rw_version)
    return _raw_chunk(RW_CLUMP, clump_body, rw_version)


def write_and_inspect(tmp_path, name: str, data: bytes):
    path = str(tmp_path / name)
    with open(path, "wb") as handle:
        handle.write(data)
    return inspect_rw_file(path), path


@pytest.mark.parametrize("stamp", [0x18030000, 0x18030003, 0x1803FF00])
def test_gtasa_version_accepts_alternate_writer_build_stamps(stamp):
    assert is_gtasa_version(RW_VERSION_GTASA)
    assert is_gtasa_version(stamp)
    assert not is_gtasa_version(RW_VERSION_GTAVC)
    assert not is_gtasa_version(RW_VERSION_GTA3)
    assert rw_version_label(stamp) == "3.6.0.3"


def test_geometry_uv_set_count_decodes_flag_bits():
    assert geometry_uv_set_count(0) == 0
    assert geometry_uv_set_count(RPGEOMETRYTEXTURED) == 1
    assert geometry_uv_set_count(RPGEOMETRYTEXTURED2) == 2
    assert geometry_uv_set_count(RPGEOMETRYTEXTURED | RPGEOMETRYTEXTURED2) == 2
    assert geometry_uv_set_count(2 << 16) == 2
    assert geometry_uv_set_count((4 << 16) | RPGEOMETRYTEXTURED) == 4


def test_custom_dff_with_textured2_two_uv_sets_is_compatible(tmp_path):
    flags = RPGEOMETRY_SA_STATIC | RPGEOMETRYTEXTURED2
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2, uv_sets=2
    )
    info, _path = write_and_inspect(
        tmp_path, "textured2.dff", build_custom_dff(struct_bytes)
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.vertex_count == 4
    assert info.triangle_count == 2


def test_custom_dff_with_explicit_num_texcoords_is_compatible(tmp_path):
    flags = (
        RPGEOMETRY_SA_STATIC & ~RPGEOMETRYTEXTURED & ~RPGEOMETRYTEXTURED2
    ) | (2 << 16)
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2
    )
    info, _path = write_and_inspect(
        tmp_path, "num_texcoords.dff", build_custom_dff(struct_bytes)
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True


def test_custom_dff_without_vertex_normals_is_compatible(tmp_path):
    flags = RPGEOMETRY_SA_STATIC & ~RPGEOMETRYNORMALS
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2, has_normals=0
    )
    info, _path = write_and_inspect(
        tmp_path, "no_normals.dff", build_custom_dff(struct_bytes)
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert any("has_normals=0" in warning for warning in info.warnings)


def test_custom_dff_without_prelit_is_compatible(tmp_path):
    flags = RPGEOMETRY_SA_STATIC & ~RPGEOMETRYPRELIT
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2
    )
    info, _path = write_and_inspect(
        tmp_path, "no_prelit.dff", build_custom_dff(struct_bytes)
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True


def test_custom_dff_with_native_geometry_is_compatible(tmp_path):
    flags = RPGEOMETRY_SA_STATIC | RPGEOMETRYNATIVE
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2
    )
    native_plugin = _raw_chunk(0x010E, struct.pack("<III", 1, 0, 0) + b"\x00" * 16)
    geometry_tail = _raw_chunk(
        RW_EXTENSION, native_plugin, RW_VERSION_GTASA
    )
    info, _path = write_and_inspect(
        tmp_path,
        "native.dff",
        build_custom_dff(struct_bytes, geometry_tail=geometry_tail),
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.vertex_count == 4
    assert info.triangle_count == 2


@pytest.mark.parametrize("stamp", [0x18030003, 0x1803FF00])
def test_custom_dff_with_alternate_gtasa_build_stamp_is_compatible(tmp_path, stamp):
    struct_bytes = build_geometry_struct_payload(
        flags=RPGEOMETRY_SA_STATIC,
        vertex_count=4,
        triangle_count=2,
        rw_version=stamp,
    )
    material_list = build_custom_material_list("custom_tex", stamp)
    info, _path = write_and_inspect(
        tmp_path,
        f"stamp_{stamp:08X}.dff",
        build_custom_dff(
            struct_bytes,
            rw_version=stamp,
            material_list=material_list,
        ),
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.rw_version_hex == f"0x{stamp:08X}"
    assert info.rw_version_label == "3.6.0.3"
    assert info.texture_names == ["custom_tex"]
    assert not any("is not 0x1803FFFF" in warning for warning in info.warnings)


def test_custom_dff_with_unaligned_extension_chunk_is_compatible(tmp_path):
    struct_bytes = build_geometry_struct_payload(
        flags=RPGEOMETRY_SA_STATIC, vertex_count=4, triangle_count=2
    )
    unaligned = _raw_chunk(RW_EXTENSION, b"\x01\x02\x03\x04\x05", RW_VERSION_GTASA)
    following = _raw_chunk(RW_EXTENSION, b"", RW_VERSION_GTASA)
    assert len(unaligned) % 4 != 0
    info, _path = write_and_inspect(
        tmp_path,
        "unaligned.dff",
        build_custom_dff(struct_bytes, geometry_tail=unaligned + following),
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.geometry_count == 1
    assert info.atomic_count == 1


def test_custom_dff_with_unaligned_frame_list_and_explicit_uv_count_is_compatible(tmp_path):
    """Frame names shift the FrameList end off a 4 byte boundary, as in many
    third-party ped exports, and the Geometry omits prelit colours while
    declaring its single UV set in flag bits 16..23."""
    flags = (
        RPGEOMETRYPOSITIONS
        | RPGEOMETRYTEXTURED
        | RPGEOMETRYNORMALS
        | RPGEOMETRYLIGHT
        | (1 << 16)
    )
    struct_bytes = build_geometry_struct_payload(
        flags=flags, vertex_count=4, triangle_count=2
    )
    frame_list_tail = _raw_chunk(
        RW_EXTENSION,
        _raw_chunk(RW_FRAME_NAME, b"bone\x00", 0),
        RW_VERSION_GTASA,
    )
    assert len(frame_list_tail) % 4 != 0
    info, _path = write_and_inspect(
        tmp_path,
        "unaligned_frames.dff",
        build_custom_dff(
            struct_bytes,
            material_list=build_custom_material_list("unaligned_tex"),
            frame_list_tail=frame_list_tail,
        ),
    )
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.frame_count == 1
    assert info.geometry_count == 1
    assert info.vertex_count == 4
    assert info.triangle_count == 2
    assert info.material_names == ["unaligned_tex"]


def test_verify_pair_ignores_inspector_default_budget_when_given_larger_budget(
    tmp_path, monkeypatch
):
    """The verifier enforces the caller's max_size_bytes, not the inspector's
    default 3.2 MiB cap, so that stale note must not leak into the verdict."""
    from janeconverter.renderware import inspector as inspector_module

    mesh = make_grid_mesh("budget", size=4, texture_name="budget_tex")
    dff_path = str(tmp_path / "budget.dff")
    txd_path = str(tmp_path / "budget.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget)
    write_txd_with_budget(
        [("budget_tex", Image.new("RGB", (32, 32), (1, 2, 3)))], txd_path, budget
    )

    monkeypatch.setattr(inspector_module, "DEFAULT_MAX_SIZE_BYTES", 64)
    assert any("SA budget" in note for note in inspect_rw_file(dff_path).warnings)
    verdict = verify_rw_pair(dff_path, txd_path, budget)
    assert verdict["verified"] is True
    assert verdict["errors"] == []
    assert not any("SA budget" in note for note in verdict["warnings"])


def test_custom_dff_zero_vertices_and_multiple_morph_targets_parse(tmp_path):
    empty_struct = build_geometry_struct_payload(
        flags=RPGEOMETRYTEXTURED, vertex_count=0, triangle_count=0
    )
    empty_info, _path = write_and_inspect(
        tmp_path, "empty.dff", build_custom_dff(empty_struct)
    )
    assert empty_info.errors == []
    assert empty_info.is_gtasa_compatible is True
    assert empty_info.vertex_count == 0
    assert empty_info.triangle_count == 0

    multi_struct = build_geometry_struct_payload(
        flags=RPGEOMETRY_SA_STATIC,
        vertex_count=4,
        triangle_count=2,
        morph_targets=2,
    )
    multi_info, _path = write_and_inspect(
        tmp_path, "multi_morph.dff", build_custom_dff(multi_struct)
    )
    assert multi_info.errors == []
    assert multi_info.is_gtasa_compatible is True


def test_custom_dff_truncated_geometry_struct_still_fails(tmp_path):
    valid_struct = build_geometry_struct_payload(
        flags=RPGEOMETRY_SA_STATIC, vertex_count=4, triangle_count=2
    )
    truncated = valid_struct[:-20]
    info, _path = write_and_inspect(
        tmp_path, "truncated_struct.dff", build_custom_dff(truncated)
    )
    assert info.errors
    assert info.is_gtasa_compatible is False


def test_custom_dff_wrong_field_order_still_fails(tmp_path):
    mesh = make_grid_mesh("wrong_order", size=4, texture_name="wrong_order_tex")
    data = bytearray(build_dff_bytes(mesh))
    start, end = geometry_struct_bounds(data)
    data[start:end] = _reorder_struct_the_broken_way(
        bytes(data[start:end]), mesh.vertex_count, mesh.triangle_count, False
    )
    path = str(tmp_path / "wrong_order.dff")
    with open(path, "wb") as handle:
        handle.write(data)
    info = inspect_rw_file(path)
    assert info.errors
    assert info.is_gtasa_compatible is False


def test_txd_roundtrip_platform_and_format(tmp_path):
    opaque = Image.new("RGB", (128, 128), (200, 40, 10))
    txd_path = str(tmp_path / "probe.txd")
    size, max_dim, warnings = write_txd_with_budget(
        [("probe_tex", opaque)], txd_path, 3 * 1024 * 1024
    )

    assert os.path.isfile(txd_path)
    assert size == os.path.getsize(txd_path)
    assert max_dim in (1024, 512, 256, 128, 64)
    assert warnings == []

    info = inspect_rw_file(txd_path)
    assert info.file_type == "txd"
    assert info.is_gtasa_compatible is True
    assert info.platform_id == RW_PLATFORM_D3D9
    assert info.errors == []
    assert info.texture_names == ["probe_tex"]
    assert len(info.textures) == 1

    texture = info.textures[0]
    assert texture.width == 128
    assert texture.height == 128
    assert texture.d3d_format == "DXT1"
    assert texture.has_alpha is False
    assert texture.is_power_of_two is True
    assert texture.mipmap_count == 8  # 128 -> 1 inclusive


def test_pair_verification_links_materials_to_textures(tmp_path):
    mesh = make_grid_mesh("pair", size=4, texture_name="pair_tex")
    dff_path = str(tmp_path / "pair.dff")
    txd_path = str(tmp_path / "pair.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget)
    write_txd_with_budget(
        [("pair_tex", Image.new("RGB", (64, 64), (10, 120, 240)))], txd_path, budget
    )

    verdict = verify_rw_pair(dff_path, txd_path, budget)
    assert verdict["errors"] == []
    assert verdict["verified"] is True
    assert verdict["preview_verified"] is False
    assert verdict["dff_info"].texture_names == ["pair_tex"]
    assert verdict["txd_info"].texture_names == ["pair_tex"]


def test_pair_verification_flags_missing_texture(tmp_path):
    mesh = make_grid_mesh("orphan", size=4, texture_name="wanted_tex")
    dff_path = str(tmp_path / "orphan.dff")
    txd_path = str(tmp_path / "orphan.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget)
    write_txd_with_budget(
        [("other_tex", Image.new("RGB", (64, 64), (0, 200, 0)))], txd_path, budget
    )

    verdict = verify_rw_pair(dff_path, txd_path, budget)
    assert verdict["verified"] is False
    assert any("wanted_tex" in error for error in verdict["errors"])


def test_size_budget_is_enforced(tmp_path):
    """A 128 KB budget must shrink both the mesh and the texture."""
    mesh = make_grid_mesh("dense", size=180)
    assert mesh.vertex_count > 20000

    budget = 128 * 1024
    dff_cap = int(budget * 0.55)
    dff_path = str(tmp_path / "dense.dff")
    txd_path = str(tmp_path / "dense.txd")
    dff_size, ratio, vertices, _triangles, dff_warnings = write_dff_with_budget(
        mesh, dff_path, dff_cap
    )
    txd_size, max_dim, txd_warnings = write_txd_with_budget(
        [("dense_tex", Image.new("RGB", (1024, 1024), (90, 90, 90)))],
        txd_path,
        budget - dff_size,
    )

    assert dff_size <= dff_cap
    assert dff_size + txd_size <= budget
    assert ratio < 1.0
    assert vertices < mesh.vertex_count
    assert max_dim < 1024
    assert any("downscaled" in note for note in txd_warnings)
    assert inspect_rw_file(dff_path).is_gtasa_compatible is True
    assert inspect_rw_file(txd_path).is_gtasa_compatible is True


def test_vertex_cap_decimation(tmp_path):
    """Above 65,535 vertices the writer decimates before packing."""
    vertices = [((i % 300) * 0.01, (i // 300) * 0.01, (i % 7) * 0.02) for i in range(70000)]
    faces = [(i, i + 1, i + 2, 0) for i in range(0, len(vertices) - 3, 3)]
    mesh = MeshData(
        name="huge",
        vertices=vertices,
        normals=[],
        uvs=[],
        faces=faces,
        materials=[MeshMaterial(name="Mat")],
    )

    dff_path = str(tmp_path / "huge.dff")
    size, ratio, achieved, _triangles, warnings = write_dff_with_budget(
        mesh, dff_path, 3 * 1024 * 1024
    )
    assert achieved <= 65535
    assert ratio < 1.0
    assert size == os.path.getsize(dff_path)
    assert any("decimated" in note for note in warnings)
    info = inspect_rw_file(dff_path)
    assert info.vertex_count <= 65535
    assert info.errors == []


@pytest.mark.usefixtures("no_blender")
def test_convert_un_decimatable_mesh_above_vertex_limit_fails_cleanly(tmp_path):
    """Coincident geometry over 65,535 vertices must fail, not raise ValueError.

    Every vertex sits at the origin, so the grid decimator cannot cluster it
    and the writer's geometry limit still applies at packing time.
    """
    obj_path = str(tmp_path / "coincident.obj")
    with open(obj_path, "w", encoding="utf-8") as handle:
        for _ in range(70000):
            handle.write("v 0.0 0.0 0.0\n")
        for index in range(0, 69999, 3):
            handle.write(f"f {index + 1} {index + 2} {index + 3}\n")

    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))

    assert isinstance(result, RwConvertResult)
    assert result.success is False
    assert result.verified is False
    assert "65535" in (result.error or "")
    assert result.dff_path == ""
    assert result.txd_path == ""


# --- 2. DXT compression ---------------------------------------------------


def test_nearest_power_of_two_snaps_geometrically():
    assert nearest_power_of_two(100) == 128
    assert nearest_power_of_two(300) == 256
    assert nearest_power_of_two(4096, 1024) == 1024
    assert nearest_power_of_two(1) == 16
    assert nearest_power_of_two(64) == 64


def test_dxt1_encodes_opaque_blocks():
    rgba = bytes((255, 0, 0, 255)) * 16  # solid red 4x4
    block = encode_dxt1_rgba(rgba, 4, 4)
    assert len(block) == 8
    c0, c1, bits = struct.unpack("<HHI", block)
    assert c0 == 0xF800  # 5:6:5 red
    assert c1 == 0xF800
    assert bits == 0


def test_dxt5_encodes_alpha_blocks():
    rgba = bytes((255, 0, 0, 0)) * 8 + bytes((255, 0, 0, 255)) * 8
    block = encode_dxt5_rgba(rgba, 4, 4)
    assert len(block) == 16
    a0, a1 = struct.unpack("<BB", block[:2])
    assert a0 == 255 and a1 == 0


def test_prepare_texture_mipmaps_detects_alpha_and_levels():
    opaque = Image.new("RGB", (64, 64), (10, 20, 30))
    width, height, has_alpha, levels = prepare_texture_mipmaps(opaque, 512, True)
    assert (width, height) == (64, 64)
    assert has_alpha is False
    assert len(levels) == 7  # 64,32,16,8,4,2,1
    assert all(len(level) == max(1, width >> i) * max(1, height >> i) * 4 for i, level in enumerate(levels))

    clear = Image.new("RGBA", (32, 32), (255, 0, 0, 0))
    _w, _h, alpha_present, _levels = prepare_texture_mipmaps(clear, 512, False)
    assert alpha_present is True


def test_txd_picks_dxt5_for_translucent_source(tmp_path):
    translucent = Image.new("RGBA", (64, 64), (255, 0, 0, 90))
    txd_path = str(tmp_path / "alpha.txd")
    write_txd_with_budget([("glass_tex", translucent)], txd_path, 3 * 1024 * 1024)
    info = inspect_rw_file(txd_path)
    assert info.textures[0].d3d_format == "DXT5"
    assert info.textures[0].has_alpha is True


def test_txd_resizes_non_power_of_two_source(tmp_path):
    odd = Image.new("RGB", (300, 300), (7, 90, 200))
    txd_path = str(tmp_path / "odd.txd")
    write_txd_with_budget([("odd_tex", odd)], txd_path, 3 * 1024 * 1024)
    info = inspect_rw_file(txd_path)
    assert (info.textures[0].width, info.textures[0].height) == (256, 256)
    assert info.textures[0].is_power_of_two is True


def txd_dxt_payload(txd: bytes) -> tuple[bytes, int, int, bytes]:
    """Return ``(payload, width, height, fourCC)`` of the first DXT texture.

    Reads the level data straight out of the TexDictionary the writer produced,
    so the decode below proves the real shipped bytes, not a re-encoded copy.
    """
    struct_start, struct_end = native_texture_struct_bounds(txd)
    fourcc = txd[struct_start + 76:struct_start + 80]
    width, height = struct.unpack_from("<HH", txd, struct_start + 80)
    level_size = struct.unpack_from("<I", txd, struct_start + 88)[0]
    payload = txd[struct_start + 92:struct_start + 92 + level_size]
    assert struct_start + 92 + level_size <= struct_end
    assert len(payload) == level_size
    return payload, width, height, fourcc


def dds_from_dxt(payload: bytes, width: int, height: int, fourcc: bytes) -> bytes:
    """Wrap one DXT mip level in a minimal DDS container for Pillow to decode."""
    header = bytearray(b"DDS ")
    header += struct.pack("<I", 124)
    # CAPS | HEIGHT | WIDTH | PIXELFORMAT | LINEARSIZE
    header += struct.pack("<I", 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000)
    header += struct.pack("<II", height, width)
    header += struct.pack("<I", len(payload))
    header += struct.pack("<I", 0)  # depth
    header += struct.pack("<I", 0)  # mip map count
    header += b"\x00" * 44
    header += struct.pack("<II", 32, 0x4)  # dwSize, DDPF_FOURCC
    header += fourcc
    header += b"\x00" * 20
    header += struct.pack("<I", 0x1000)  # DDSCAPS_TEXTURE
    header += b"\x00" * 16
    assert len(header) == 128
    return bytes(header) + payload


def decode_dxt_texture(txd: bytes) -> tuple[Image.Image, bytes]:
    """Decode the first DXT texture of a TXD through Pillow's DDS reader."""
    payload, width, height, fourcc = txd_dxt_payload(txd)
    image = Image.open(io.BytesIO(dds_from_dxt(payload, width, height, fourcc)))
    return image.convert("RGBA"), fourcc


def test_dxt5_alpha_cutout_decodes_to_exact_alpha():
    """A cutout keeps alpha 0 on top and 255 below, never inverted."""
    cutout = Image.new("RGBA", (16, 16), (200, 30, 40, 0))
    cutout.paste(Image.new("RGBA", (16, 8), (200, 30, 40, 255)), (0, 8))
    txd = build_txd_bytes(
        [("cutout", cutout)], max_dim=512, compress=True, generate_mipmaps=False
    )

    decoded, fourcc = decode_dxt_texture(txd)
    assert fourcc == b"DXT5"
    assert decoded.size == (16, 16)
    pixels = decoded.load()
    top = {pixels[x, y][3] for x in range(16) for y in range(8)}
    bottom = {pixels[x, y][3] for x in range(16) for y in range(8, 16)}
    assert top == {0}
    assert bottom == {255}


def test_dxt1_red_and_blue_blocks_decode_to_true_colours():
    """Solid red and blue blocks survive DXT1 as (255, 0, 0) and (0, 0, 255)."""
    blocks = Image.new("RGB", (16, 16), (255, 0, 0))
    blocks.paste(Image.new("RGB", (8, 16), (0, 0, 255)), (8, 0))
    txd = build_txd_bytes(
        [("blocks", blocks)], max_dim=512, compress=True, generate_mipmaps=False
    )

    decoded, fourcc = decode_dxt_texture(txd)
    assert fourcc == b"DXT1"
    assert decoded.size == (16, 16)
    pixels = decoded.load()
    left = {pixels[x, y][:3] for x in range(8) for y in range(16)}
    right = {pixels[x, y][:3] for x in range(8, 16) for y in range(16)}
    assert left == {(255, 0, 0)}
    assert right == {(0, 0, 255)}


def test_texture_names_are_sanitized():
    assert sanitize_rw_name("C:\\some\\dir\\My Texture.PNG") == "My_Texture"
    assert sanitize_rw_name("") == "texture"
    assert len(sanitize_rw_name("x" * 80)) == 31


# --- 2b. TXD size estimation and budget ladder ---------------------------


def test_estimate_txd_size_bytes_matches_build_exactly():
    from janeconverter.renderware.txd_writer import estimate_txd_size_bytes

    cases = (
        (
            "opaque_square",
            [("opaque", Image.new("RGB", (64, 64), (30, 90, 200)))],
            512,
            True,
            True,
        ),
        (
            "alpha_square",
            [("alpha", Image.new("RGBA", (64, 64), (200, 40, 10, 80)))],
            512,
            True,
            True,
        ),
        (
            "opaque_nonsquare",
            [("wide", Image.new("RGB", (128, 64), (10, 20, 30)))],
            512,
            True,
            True,
        ),
        (
            "alpha_nonsquare",
            [("tall", Image.new("RGBA", (50, 100), (10, 20, 30, 90)))],
            512,
            True,
            True,
        ),
        (
            "small_odd",
            [("odd", Image.new("RGB", (9, 5), (5, 6, 7)))],
            512,
            True,
            True,
        ),
        (
            "small_odd_alpha",
            [("odd_alpha", Image.new("RGBA", (5, 9), (5, 6, 7, 120)))],
            512,
            True,
            True,
        ),
        (
            "downscaled_no_mipmaps",
            [("big", Image.new("RGB", (256, 192), (90, 90, 90)))],
            128,
            True,
            False,
        ),
        (
            "uncompressed",
            [("raw", Image.new("RGB", (32, 16), (1, 2, 3)))],
            512,
            False,
            True,
        ),
        (
            "multi_texture",
            [
                ("wide_opaque", Image.new("RGB", (96, 48), (10, 20, 30))),
                ("alpha", Image.new("RGBA", (64, 64), (200, 40, 10, 80))),
                ("opaque_rgba", Image.new("RGBA", (32, 32), (10, 10, 10, 255))),
                ("odd_alpha", Image.new("RGBA", (9, 5), (5, 6, 7, 120))),
            ],
            256,
            True,
            True,
        ),
    )

    for label, textures, max_dim, compress, generate_mipmaps in cases:
        estimated = estimate_txd_size_bytes(
            textures, max_dim, compress=compress, generate_mipmaps=generate_mipmaps
        )
        built = len(
            build_txd_bytes(
                textures,
                max_dim=max_dim,
                compress=compress,
                generate_mipmaps=generate_mipmaps,
            )
        )
        assert estimated == built, label


def test_write_txd_with_budget_skips_wasted_dxt_passes(tmp_path, monkeypatch):
    from janeconverter.renderware import txd_writer as txd_writer_module

    # 41 x 512 textures (21 opaque, 20 translucent) with a 3.2 MiB budget:
    # the 1024/512 rungs estimate far above the budget, so only 256 compresses.
    textures = []
    for index in range(41):
        if index % 2 == 0:
            textures.append(
                (f"opaque_{index}", Image.new("RGB", (512, 512), (30, 90 + index % 5, 200)))
            )
        else:
            textures.append(
                (f"alpha_{index}", Image.new("RGBA", (512, 512), (200, 40, 10, 80)))
            )

    dxt1_calls: list[tuple[int, int]] = []
    dxt5_calls: list[tuple[int, int]] = []
    original_dxt1 = txd_writer_module.encode_dxt1_rgba
    original_dxt5 = txd_writer_module.encode_dxt5_rgba

    def spy_dxt1(rgba, width, height):
        dxt1_calls.append((width, height))
        return original_dxt1(rgba, width, height)

    def spy_dxt5(rgba, width, height):
        dxt5_calls.append((width, height))
        return original_dxt5(rgba, width, height)

    monkeypatch.setattr(txd_writer_module, "encode_dxt1_rgba", spy_dxt1)
    monkeypatch.setattr(txd_writer_module, "encode_dxt5_rgba", spy_dxt5)

    budget = int(3.2 * 1024 * 1024)
    txd_path = str(tmp_path / "budget.txd")
    size, max_dim, warnings = write_txd_with_budget(textures, txd_path, budget)

    assert max_dim == 256
    assert size <= budget
    assert warnings == ["textures downscaled to 256x256 to fit the size budget"]
    # The winning 256 rung with mipmaps encodes 9 levels per texture, and no
    # higher-resolution pass (1024 or 512) ever runs through DXT compression.
    assert len(dxt1_calls) == 21 * 9
    assert len(dxt5_calls) == 20 * 9
    assert all(width <= 256 and height <= 256 for width, height in dxt1_calls + dxt5_calls)
    assert not any(width > 256 or height > 256 for width, height in dxt1_calls + dxt5_calls)

    with open(txd_path, "rb") as handle:
        written = handle.read()
    expected = build_txd_bytes(
        textures, max_dim=256, compress=True, generate_mipmaps=True
    )
    assert written == expected
    assert size == len(expected)


def test_write_txd_with_budget_output_matches_direct_build(tmp_path):
    opaque = Image.new("RGB", (600, 600), (7, 90, 200))
    translucent = Image.new("RGBA", (400, 300), (120, 200, 255, 80))
    textures = [("opaque", opaque), ("glass", translucent)]

    # Between the 256 and 512 estimates, so 512 must be skipped entirely.
    from janeconverter.renderware.txd_writer import estimate_txd_size_bytes

    budget = estimate_txd_size_bytes(textures, 256, True, True) + 123
    txd_path = str(tmp_path / "direct.txd")
    size, max_dim, warnings = write_txd_with_budget(textures, txd_path, budget)

    assert max_dim == 256
    assert warnings == ["textures downscaled to 256x256 to fit the size budget"]
    with open(txd_path, "rb") as handle:
        written = handle.read()
    expected = build_txd_bytes(textures, max_dim=256, compress=True, generate_mipmaps=True)
    assert written == expected
    assert size == len(expected)


# --- 2c. DFF size estimation, decimation and flat DXT blocks -------------


def test_estimate_dff_size_bytes_matches_build_exactly():
    legacy = RW_VERSION_GTA3
    textured = make_grid_mesh("probe", size=6, texture_name="probe_tex")
    plain = make_grid_mesh("plain", size=5, texture_name="")
    colored = make_grid_mesh("colored", size=5, texture_name="col")
    colored.vertex_colors = [
        (index % 256, (index * 2) % 256, (index * 3) % 256, 255)
        for index in range(colored.vertex_count)
    ]
    bare = MeshData(
        name="bare",
        vertices=[(float(i), float(i % 3), float(i % 5)) for i in range(30)],
        normals=[],
        uvs=[],
        # Degenerate, out-of-range and short faces must be ignored by both.
        faces=[(0, 1, 2, 0), (1, 2, 3, 2), (0, 0, 2, 0), (1, 2, 40, 0), (2, 3)],
        materials=[],
    )
    multi = make_grid_mesh("multi", size=5, texture_name="t0")
    multi.materials = [
        MeshMaterial(name="a", texture_name="t0"),
        MeshMaterial(name="b", texture_path="dir/b_tex.png"),
        MeshMaterial(name="c"),
    ]
    multi.faces = [
        (a, b, c, (a + b) % 5) for a, b, c, _material in multi.faces
    ]

    for version in (RW_VERSION_GTASA, RW_VERSION_GTAVC, legacy):
        for mesh in (textured, plain, colored, bare, multi):
            assert estimate_dff_size_bytes(mesh, version) == len(
                build_dff_bytes(mesh, version)
            ), (mesh.name, version)


def test_decimate_mesh_simple_is_deterministic_and_keeps_first_vertex_color():
    mesh = make_grid_mesh("dense", size=9)
    mesh.vertex_colors = [
        (index, (index * 2) % 256, (index * 3) % 256, 255)
        for index in range(mesh.vertex_count)
    ]
    original_colors = dict(zip(mesh.vertices, mesh.vertex_colors))

    first = decimate_mesh_simple(mesh, 0.4)
    second = decimate_mesh_simple(mesh, 0.4)
    assert first == second
    assert 3 <= first.vertex_count < mesh.vertex_count
    assert first.triangle_count > 0
    assert first.vertex_colors is not None
    assert len(first.vertex_colors) == first.vertex_count
    for vertex, color in zip(first.vertices, first.vertex_colors):
        # The colour belongs to the representative vertex of the cluster.
        assert color == original_colors[vertex]
    for face in first.faces:
        assert all(0 <= face[index] < first.vertex_count for index in range(3))


def test_write_dff_with_budget_uses_estimator_and_stays_valid(tmp_path, monkeypatch):
    from janeconverter.renderware import dff_writer

    mesh = make_grid_mesh("dense", size=120, texture_name="dense_tex")
    dff_path = str(tmp_path / "estimated.dff")
    budget = 96 * 1024

    calls: list[int] = []
    original_build = dff_writer.build_dff_bytes

    def spy_build(candidate, rw_version=RW_VERSION_GTASA):
        calls.append(len(candidate.vertices))
        return original_build(candidate, rw_version)

    monkeypatch.setattr(dff_writer, "build_dff_bytes", spy_build)
    size, ratio, vertices, triangles, warnings = write_dff_with_budget(
        mesh, dff_path, budget
    )

    assert size == os.path.getsize(dff_path)
    assert size <= budget
    assert ratio < 1.0
    assert vertices < mesh.vertex_count
    assert triangles > 0
    assert warnings == []
    # Rejected intermediate decimations are measured, not serialized.
    assert calls == [vertices]
    info = inspect_rw_file(dff_path)
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.vertex_count == vertices
    assert info.triangle_count == triangles


def _reference_dxt_encode(rgba: bytes, width: int, height: int, has_alpha: bool) -> bytes:
    """Straightforward per-pixel DXT encoder used to pin the block output.

    States the block contract the way it reads on paper (uniform fast path,
    brightest pixel to furthest pixel endpoints, exact integer projection,
    interpolated alpha) so the byte-slicing implementation is checked against
    an independent expression of the same rules rather than a copy of it.
    """
    from janeconverter.renderware.dxt import (
        _ALPHA_HEAD_STRUCT,
        _ALPHA_INDEX,
        _BLOCK_STRUCT,
        _COLOR_INDEX,
        _EXPAND5,
        _EXPAND6,
        _TO5,
        _TO6,
    )

    stride = width * 4
    out = bytearray()
    for by in range((height + 3) // 4):
        for bx in range((width + 3) // 4):
            pixels = []
            for dy in range(4):
                y = min(by * 4 + dy, height - 1)
                for dx in range(4):
                    x = min(bx * 4 + dx, width - 1)
                    offset = y * stride + x * 4
                    pixels.append(rgba[offset : offset + 4])

            if has_alpha:
                alphas = [pixel[3] for pixel in pixels]
                amax = max(alphas)
                amin = min(alphas)
                if amax == amin:
                    out += _ALPHA_HEAD_STRUCT.pack(amax, amax) + b"\x00" * 6
                else:
                    scale = (7 << 16) // (amax - amin)
                    bits = 0
                    for index, value in enumerate(alphas):
                        q = (((value - amin) * scale) + 0x8000) >> 16
                        q = 7 if q > 7 else 0 if q < 0 else q
                        bits |= _ALPHA_INDEX[q] << (3 * index)
                    out += _ALPHA_HEAD_STRUCT.pack(amax, amin) + bits.to_bytes(6, "little")

            reds = [pixel[0] for pixel in pixels]
            greens = [pixel[1] for pixel in pixels]
            blues = [pixel[2] for pixel in pixels]

            if len(set(pixels)) == 1:
                # Uniform block: c0 == c1 selects the exact colour at index 0.
                c = (_TO5[reds[0]] << 11) | (_TO6[greens[0]] << 5) | _TO5[blues[0]]
                out += _BLOCK_STRUCT.pack(c, c, 0)
                continue

            luma = [reds[i] * 77 + greens[i] * 150 + blues[i] * 29 for i in range(16)]
            first = luma.index(max(luma))
            far_r, far_g, far_b = reds[first], greens[first], blues[first]
            second = max(
                range(16),
                key=lambda i: (reds[i] - far_r) ** 2
                + (greens[i] - far_g) ** 2
                + (blues[i] - far_b) ** 2,
            )
            c0 = (_TO5[far_r] << 11) | (_TO6[far_g] << 5) | _TO5[far_b]
            c1 = (
                (_TO5[reds[second]] << 11)
                | (_TO6[greens[second]] << 5)
                | _TO5[blues[second]]
            )
            if c0 < c1:
                c0, c1 = c1, c0
            if c0 == c1:
                out += _BLOCK_STRUCT.pack(c0, c1, 0)
                continue

            er0 = _EXPAND5[c0 >> 11]
            eg0 = _EXPAND6[(c0 >> 5) & 0x3F]
            eb0 = _EXPAND5[c0 & 0x1F]
            er1 = _EXPAND5[c1 >> 11]
            eg1 = _EXPAND6[(c1 >> 5) & 0x3F]
            eb1 = _EXPAND5[c1 & 0x1F]
            dr = er0 - er1
            dg = eg0 - eg1
            db = eb0 - eb1
            denom = dr * dr + dg * dg + db * db
            bits = 0
            for index in range(16):
                dot = (
                    (reds[index] - er1) * dr
                    + (greens[index] - eg1) * dg
                    + (blues[index] - eb1) * db
                )
                if dot <= 0:
                    t = 0
                elif dot >= denom:
                    t = 3
                else:
                    t = (3 * dot + (denom >> 1)) // denom
                bits |= _COLOR_INDEX[t] << (2 * index)
            out += _BLOCK_STRUCT.pack(c0, c1, bits)
    return bytes(out)


def test_flat_dxt_block_fast_path_is_bit_identical():
    solid = Image.new("RGBA", (32, 32), (37, 129, 211, 255))
    translucent = Image.new("RGBA", (32, 32), (200, 40, 10, 80))

    gradient = Image.new("RGBA", (32, 32))
    gradient_pixels = gradient.load()
    for y in range(32):
        for x in range(32):
            gradient_pixels[x, y] = (
                (x * 8) % 256,
                (y * 8) % 256,
                (x + y) * 4 % 256,
                (x * 7) % 256,
            )

    mixed = Image.new("RGBA", (24, 24), (245, 235, 220, 255))
    mixed_pixels = mixed.load()
    for y in range(24):
        for x in range(24):
            if 8 <= x < 20 and 8 <= y < 16:
                mixed_pixels[x, y] = (40, 60, 120, 255)
            elif x >= 16 and y >= 16:
                mixed_pixels[x, y] = (x * 9 % 256, y * 11 % 256, 30, (x + y) * 5 % 256)

    for image in (solid, translucent, gradient, mixed):
        rgba = image.tobytes()
        width, height = image.size
        assert encode_dxt1_rgba(rgba, width, height) == _reference_dxt_encode(
            rgba, width, height, False
        )
        assert encode_dxt5_rgba(rgba, width, height) == _reference_dxt_encode(
            rgba, width, height, True
        )

    # Solid 4x4 block takes the uniform fast path exactly.
    flat = bytes((37, 129, 211, 255)) * 16
    c0, c1, bits = struct.unpack("<HHI", encode_dxt1_rgba(flat, 4, 4))
    assert c0 == c1
    assert bits == 0


# --- 3. native parsers ----------------------------------------------------


def test_parse_obj_with_mtl(tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 32, 32, (10, 200, 30), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "quad", texture)

    mesh = parse_obj_file(obj_path)
    assert mesh.name == "quad"
    assert mesh.vertex_count == 4
    assert mesh.triangle_count == 2
    assert len(mesh.materials) == 1
    assert mesh.materials[0].name == "Mat"
    assert mesh.materials[0].texture_name == "tex"
    assert mesh.materials[0].color[:3] == (204, 61, 20)


def test_parse_obj_with_shift_jis_mtl(tmp_path):
    """MMD OBJ exports are Shift-JIS; a UTF-8 read garbles 丁 and 髪D."""
    png_path = write_png(str(tmp_path / "丁.png"), 16, 16, (200, 100, 40), mode="RGB")
    obj_path = os.path.join(str(tmp_path), "skin.obj")
    mtl_path = os.path.join(str(tmp_path), "skin.mtl")
    with open(mtl_path, "wb") as handle:
        handle.write("newmtl 丁\n".encode("cp932"))
        handle.write("Kd 1 1 1\n".encode("cp932"))
        handle.write("map_Kd 丁.png\n".encode("cp932"))
    with open(obj_path, "wb") as handle:
        handle.write("mtllib skin.mtl\n".encode("cp932"))
        handle.write(b"v 0 0 0\nv 1 0 0\nv 0 1 0\n")
        handle.write(b"vt 0 0\nvt 1 0\nvt 0 1\n")
        handle.write("usemtl 丁\n".encode("cp932"))
        handle.write("f 1/1 2/2 3/3\n".encode("cp932"))

    mesh = parse_obj_file(obj_path)
    assert mesh.vertex_count == 3
    assert len(mesh.materials) == 1
    assert mesh.materials[0].name == "丁"
    assert mesh.materials[0].texture_path == "丁.png"
    assert mesh.materials[0].texture_name == "丁"


def test_parse_stl_binary(tmp_path):
    stl_path = str(tmp_path / "tri.stl")
    with open(stl_path, "wb") as handle:
        handle.write(build_binary_stl())
    mesh = parse_stl_file(stl_path)
    assert mesh.vertex_count == 4
    assert mesh.triangle_count == 2
    assert mesh.materials[0].name == "tri"


def test_parse_pmx_and_pmd(tmp_path):
    pmx_path = str(tmp_path / "model.pmx")
    with open(pmx_path, "wb") as handle:
        handle.write(build_pmx_bytes())
    mesh = parse_pmx_file(pmx_path)
    assert mesh.vertex_count == 4
    assert mesh.triangle_count == 2
    assert mesh.materials[0].texture_name == "pmxtex"

    pmd_path = str(tmp_path / "model.pmd")
    with open(pmd_path, "wb") as handle:
        handle.write(build_pmd_bytes())
    pmd = parse_pmd_file(pmd_path)
    assert pmd.vertex_count == 3
    assert pmd.triangle_count == 1
    assert pmd.materials[0].texture_name == "pmdtex"


# --- 4. end-to-end native conversion -------------------------------------


def _write_grid_obj_with_mtl(
    directory: str, stem: str, texture_path: str, size: int = 64
) -> str:
    """Write a dense grid .obj plus a .mtl that points at ``texture_path``."""
    obj_path = os.path.join(directory, f"{stem}.obj")
    mtl_path = os.path.join(directory, f"{stem}.mtl")
    with open(mtl_path, "w", encoding="utf-8") as handle:
        handle.write("newmtl Mat\n")
        handle.write("Kd 0.50 0.50 0.50\n")
        handle.write(f"map_Kd {os.path.basename(texture_path)}\n")
    with open(obj_path, "w", encoding="utf-8") as handle:
        handle.write(f"mtllib {stem}.mtl\n")
        for row in range(size):
            for column in range(size):
                u = column / (size - 1)
                v = row / (size - 1)
                handle.write(f"v {u * 4.0 - 2.0:.4f} 0.0 {v * 4.0 - 2.0:.4f}\n")
        for row in range(size):
            for column in range(size):
                u = column / (size - 1)
                v = row / (size - 1)
                handle.write(f"vt {u:.4f} {v:.4f}\n")
        handle.write("vn 0.0 1.0 0.0\n")
        handle.write("usemtl Mat\n")
        for row in range(size - 1):
            for column in range(size - 1):
                a = row * size + column + 1
                b = a + 1
                c = a + size
                d = c + 1
                handle.write(f"f {a}/{a}/1 {c}/{c}/1 {b}/{b}/1\n")
                handle.write(f"f {b}/{b}/1 {c}/{c}/1 {d}/{d}/1\n")
    return obj_path


def _assert_conversion(result: RwConvertResult) -> None:
    assert result.success is True, result.error
    assert result.verified is True
    assert result.error is None
    assert result.backend_used == "native"
    assert result.within_size_budget is True
    assert os.path.isfile(result.dff_path)
    assert os.path.isfile(result.txd_path)
    assert os.path.getsize(result.dff_path) == result.dff_size_bytes
    assert os.path.getsize(result.txd_path) == result.txd_size_bytes
    assert result.dff_size_bytes + result.txd_size_bytes <= result.max_size_bytes
    assert result.vertex_count > 0
    assert result.triangle_count > 0
    assert result.texture_count >= 1

    dff_info = inspect_rw_file(result.dff_path)
    txd_info = inspect_rw_file(result.txd_path)
    assert dff_info.is_gtasa_compatible is True
    assert txd_info.is_gtasa_compatible is True
    assert dff_info.errors == []
    assert txd_info.errors == []


@pytest.mark.usefixtures("no_blender")
def test_convert_obj_with_texture(tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 64, 64, (180, 40, 90), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "prop", texture)
    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    _assert_conversion(result)
    assert result.decimation_ratio == pytest.approx(1.0)
    assert inspect_rw_file(result.txd_path).textures[0].d3d_format == "DXT1"


@pytest.mark.usefixtures("no_blender")
def test_convert_obj_with_translucent_texture(tmp_path):
    texture = write_png(str(tmp_path / "glass.png"), 64, 64, (120, 200, 255, 80), mode="RGBA")
    obj_path = write_obj_with_mtl(str(tmp_path), "glass", texture, alpha=0.4)
    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    _assert_conversion(result)
    assert inspect_rw_file(result.txd_path).textures[0].d3d_format == "DXT5"


@pytest.mark.usefixtures("no_blender")
def test_convert_stl_synthesizes_swatch(tmp_path):
    stl_path = str(tmp_path / "solid.stl")
    with open(stl_path, "wb") as handle:
        handle.write(build_binary_stl())
    result = convert_3d_to_renderware(stl_path, output_dir=str(tmp_path / "out"))
    _assert_conversion(result)
    assert result.texture_count == 1
    assert any("swatch" in note for note in result.warnings)


@pytest.mark.usefixtures("no_blender")
def test_convert_pmx_and_pmd(tmp_path):
    for name, payload in (("pmx_model.pmx", build_pmx_bytes()), ("pmd_model.pmd", build_pmd_bytes())):
        source = str(tmp_path / name)
        with open(source, "wb") as handle:
            handle.write(payload)
        # The material names a texture that does not exist on disk, so the
        # pipeline has to synthesise the swatch and still match the names.
        result = convert_3d_to_renderware(source, output_dir=str(tmp_path / f"out_{name[:3]}"))
        _assert_conversion(result)
        assert result.texture_count >= 1


@pytest.mark.usefixtures("no_blender")
def test_convert_high_res_texture_downscales(tmp_path):
    texture = write_png(str(tmp_path / "big.png"), 1024, 1024, (40, 90, 200), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "big", texture)
    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), max_size_mb=0.5
    )
    _assert_conversion(result)
    assert result.texture_max_dim <= 512
    assert result.txd_size_bytes <= 512 * 1024


@pytest.mark.usefixtures("no_blender")
def test_convert_enforces_combined_dff_txd_budget(tmp_path):
    """A tight cap must be split between the mesh and its texture dictionary."""
    texture = write_png(str(tmp_path / "dense_tex.png"), 512, 512, (20, 140, 210), mode="RGB")
    obj_path = _write_grid_obj_with_mtl(str(tmp_path), "combined", texture)

    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), max_size_mb=0.2
    )
    _assert_conversion(result)

    budget = int(0.2 * 1024 * 1024)
    assert result.max_size_bytes == budget
    assert result.dff_size_bytes + result.txd_size_bytes <= budget
    assert result.within_size_budget is True
    assert result.decimation_ratio < 1.0
    assert result.texture_max_dim < 512


def test_verify_pair_flags_combined_size_over_budget(tmp_path):
    """Each file may be under the cap while their combined total is over it."""
    mesh = make_grid_mesh("split", size=90, texture_name="split_tex")
    dff_path = str(tmp_path / "split.dff")
    txd_path = str(tmp_path / "split.txd")
    individual_budget = 1024 * 1024
    dff_size, _ratio, _vertices, _triangles, _dff_warnings = write_dff_with_budget(
        mesh, dff_path, individual_budget
    )
    txd_size, _max_dim, _txd_warnings = write_txd_with_budget(
        [("split_tex", Image.new("RGB", (256, 256), (9, 9, 9)))],
        txd_path,
        individual_budget,
    )
    assert dff_size <= individual_budget
    assert txd_size <= individual_budget

    combined_budget = max(dff_size, txd_size) + 1
    assert dff_size <= combined_budget
    assert txd_size <= combined_budget
    assert dff_size + txd_size > combined_budget

    verdict = verify_rw_pair(dff_path, txd_path, combined_budget)
    assert verdict["verified"] is False
    errors = verdict["errors"]
    assert any("combined output size" in error for error in errors)
    assert any(str(dff_size + txd_size) in error for error in errors)


@pytest.mark.usefixtures("no_blender")
def test_convert_unsupported_extension(tmp_path):
    source = str(tmp_path / "notes.txt")
    with open(source, "w", encoding="utf-8") as handle:
        handle.write("not a model")
    result = convert_3d_to_renderware(source, output_dir=str(tmp_path / "out"))
    assert result.success is False
    assert "not a supported 3D input" in result.error


@pytest.mark.usefixtures("no_blender")
def test_convert_missing_file(tmp_path):
    result = convert_3d_to_renderware(str(tmp_path / "ghost.obj"), output_dir=str(tmp_path))
    assert result.success is False
    assert "does not exist" in result.error


@pytest.mark.usefixtures("no_blender")
def test_convert_blender_only_format_without_blender(tmp_path):
    source = str(tmp_path / "model.fbx")
    with open(source, "wb") as handle:
        handle.write(b"\x00" * 64)
    result = convert_3d_to_renderware(source, output_dir=str(tmp_path / "out"))
    assert result.success is False
    assert "Blender" in result.error


# --- 5. corrupt input handling -------------------------------------------


def test_inspect_truncated_dff(tmp_path):
    mesh = make_grid_mesh("trunc", size=4)
    data = build_dff_bytes(mesh)
    truncated = str(tmp_path / "trunc.dff")
    with open(truncated, "wb") as handle:
        handle.write(data[:40])

    info = inspect_rw_file(truncated)
    assert info.file_type == "dff"
    assert info.errors
    assert info.is_gtasa_compatible is False


def test_inspect_garbage_txd(tmp_path):
    garbage = str(tmp_path / "junk.txd")
    with open(garbage, "wb") as handle:
        handle.write(b"NOTARENDERWAREFILE" * 8)

    info = inspect_rw_file(garbage)
    assert info.errors
    assert info.is_gtasa_compatible is False


def test_inspect_missing_file(tmp_path):
    info = inspect_rw_file(str(tmp_path / "absent.dff"))
    assert info.errors
    assert info.is_gtasa_compatible is False


def test_verify_pair_rejects_corrupt_members(tmp_path):
    good = make_grid_mesh("good", size=4, texture_name="good_tex")
    dff_path = str(tmp_path / "good.dff")
    txd_path = str(tmp_path / "good.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(good, dff_path, budget)
    write_txd_with_budget(
        [("good_tex", Image.new("RGB", (32, 32), (1, 2, 3)))], txd_path, budget
    )

    broken = str(tmp_path / "broken.txd")
    with open(broken, "wb") as handle:
        handle.write(b"\x16\x00\x00\x00")
    verdict = verify_rw_pair(dff_path, broken, budget)
    assert verdict["verified"] is False
    assert verdict["errors"]


def test_verify_pair_rejects_oversized_members(tmp_path):
    mesh = make_grid_mesh("fat", size=90, texture_name="fat_tex")
    dff_path = str(tmp_path / "fat.dff")
    txd_path = str(tmp_path / "fat.txd")
    write_dff_with_budget(mesh, dff_path, 3 * 1024 * 1024)
    write_txd_with_budget(
        [("fat_tex", Image.new("RGB", (256, 256), (9, 9, 9)))], txd_path, 3 * 1024 * 1024
    )

    verdict = verify_rw_pair(dff_path, txd_path, 4096)
    assert verdict["verified"] is False
    assert any("above the" in error for error in verdict["errors"])


def test_preview_check_runs_deep_validation(tmp_path, monkeypatch):
    mesh = make_grid_mesh("deep", size=5, texture_name="deep_tex")
    dff_path = str(tmp_path / "deep.dff")
    txd_path = str(tmp_path / "deep.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget)
    write_txd_with_budget(
        [("deep_tex", Image.new("RGB", (64, 64), (40, 40, 40)))], txd_path, budget
    )

    monkeypatch.delenv("RENDERWARE_PREVIEW_BIN", raising=False)
    monkeypatch.setattr(
        "janeconverter.renderware.verifier._find_preview_binary", lambda: ""
    )
    verdict = verify_rw_pair(dff_path, txd_path, budget, run_preview_check=True)
    assert verdict["verified"] is True
    assert verdict["preview_verified"] is True
    assert any("deep stream validation matched" in note for note in verdict["warnings"])


# --- 6. Blender backend (subprocess mocked) ------------------------------


def _fake_blender_runner(payload: dict, calls: list):
    """Build a ``run_subprocess_binary`` stand-in that writes the mesh JSON."""

    def _runner(argv, timeout=None):
        calls.append(list(argv))
        if "--out-json" in argv:
            out_json = argv[argv.index("--out-json") + 1]
            os.makedirs(os.path.dirname(out_json), exist_ok=True)
            with open(out_json, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            return 0, "", "blender_script.py: extracted 4 verts / 2 tris"
        return 0, "Blender 5.2.3 LTS\n", ""

    return _runner


def test_blender_backend_is_used_when_available(tmp_path, monkeypatch):
    source = str(tmp_path / "scene.glb")
    with open(source, "wb") as handle:
        handle.write(b"glTF\x02\x00\x00\x00" + b"\x00" * 32)
    texture = write_png(str(tmp_path / "scene_tex.png"), 32, 32, (12, 220, 90), mode="RGB")

    payload = {
        "name": "scene",
        "vertices": [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]],
        "normals": [[0, 1, 0]] * 4,
        "uvs": [[0, 0], [1, 0], [1, 1], [0, 1]],
        "faces": [[0, 1, 2, 0], [0, 2, 3, 0]],
        "materials": [
            {
                "name": "SceneMat",
                "texture_name": "scene_tex",
                "texture_path": texture,
                "color": [0.8, 0.2, 0.1, 1.0],
            }
        ],
    }
    calls: list = []
    monkeypatch.setattr(
        converter_module, "run_subprocess_binary", _fake_blender_runner(payload, calls)
    )
    monkeypatch.setattr(
        converter_module, "get_blender_binary", lambda *_a, **_k: "blender"
    )
    monkeypatch.setattr(
        converter_module,
        "detect_blender_info",
        lambda *_a, **_k: {"available": True, "path": "blender", "version": "5.2.3", "addons": {"mmd_tools": False, "dragonff": False}},
    )

    result = convert_3d_to_renderware(source, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.backend_used == "blender"
    assert result.vertex_count == 4
    assert result.triangle_count == 2
    assert calls and "--background" in calls[0]
    assert "--factory-startup" in calls[0]
    assert os.path.isfile(result.dff_path)
    assert os.path.isfile(result.txd_path)
    # The float 0..1 colour from Blender must land as 8 bit on the material.
    info = inspect_rw_file(result.txd_path)
    assert info.textures[0].width == 32


def test_blender_failure_falls_back_to_native(tmp_path, monkeypatch):
    texture = write_png(str(tmp_path / "tex.png"), 32, 32, (10, 10, 200), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "fallback", texture)

    def _failing(argv, timeout=None):
        return 1, "", "blender_script.py: extraction failed"

    monkeypatch.setattr(converter_module, "run_subprocess_binary", _failing)
    monkeypatch.setattr(
        converter_module, "get_blender_binary", lambda *_a, **_k: "blender"
    )
    monkeypatch.setattr(
        converter_module,
        "detect_blender_info",
        lambda *_a, **_k: {"available": True, "path": "blender", "version": "5.2.3", "addons": {"mmd_tools": False, "dragonff": False}},
    )

    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.backend_used == "native"
    assert any("falling back to the native parser" in note for note in result.warnings)


def test_mesh_from_payload_rejects_empty():
    from janeconverter.renderware import RwConvertError, mesh_from_payload

    with pytest.raises(RwConvertError):
        mesh_from_payload({"vertices": [], "faces": []})


def test_samp_skin_mmd_source_ignores_blender_when_rig_is_needed(tmp_path, monkeypatch):
    """A rigged target must not take the Blender route, which carries no bones."""
    source = tmp_path / "rigged.pmx"
    source.write_bytes(build_pmx_rigged_bytes())
    write_png(str(tmp_path / "skin.png"), 32, 32, (180, 130, 100), mode="RGB")

    calls: list = []

    def _fake_blender(argv, timeout=None):
        calls.append(argv)
        return 0, "", ""

    monkeypatch.setattr(converter_module, "run_subprocess_binary", _fake_blender)
    monkeypatch.setattr(
        converter_module, "get_blender_binary", lambda *_a, **_k: "blender"
    )
    monkeypatch.setattr(
        converter_module,
        "detect_blender_info",
        lambda *_a, **_k: {
            "available": True,
            "path": "blender",
            "version": "5.2.3",
            "addons": {"mmd_tools": True, "dragonff": False},
        },
    )

    result = convert_3d_to_renderware(
        str(source), output_dir=str(tmp_path / "out"), preset="samp_skin"
    )
    assert result.success is True, result.error
    # The rig survives only on the native reader, so Blender must not run.
    assert result.backend_used == "native"
    assert calls == []
    info = inspect_rw_file(result.dff_path)
    assert info.frame_count == 33
    assert info.errors == []

    # The same source on a rigless preset still prefers mmd_tools.
    rigless = convert_3d_to_renderware(
        str(source), output_dir=str(tmp_path / "out_rigless"), preset="gtasa"
    )
    assert rigless.success is True, rigless.error
    assert calls, "rigless MMD conversion should still consider mmd_tools"


def test_detect_blender_info_uses_single_combined_probe(monkeypatch):
    from janeconverter import binaries

    calls: list = []
    marker_line = binaries.BLENDER_COMBINED_PROBE_MARKER + json.dumps(
        {"version": "5.2.3", "addons": ["mmd_tools", "io_scene_dragonff"]}
    )

    def _runner(argv, timeout=None):
        calls.append(list(argv))
        return 0, "Blender 5.2.3 LTS\n" + marker_line + "\n", ""

    def _fail_scan():
        raise AssertionError("folder scan must not run when probe reported addons")

    monkeypatch.setattr(binaries, "get_blender_binary", lambda *_a, **_k: "blender")
    monkeypatch.setattr(binaries, "run_subprocess_binary", _runner)
    monkeypatch.setattr(binaries, "_scan_blender_addon_folders", _fail_scan)

    info = binaries.detect_blender_info()

    assert len(calls) == 1
    argv = calls[0]
    assert argv[0] == "blender"
    assert "--background" in argv
    assert "-noaudio" in argv
    assert "--python-expr" in argv
    assert "--version" not in argv
    assert info == {
        "available": True,
        "path": "blender",
        "version": "5.2.3",
        "addons": {"mmd_tools": True, "dragonff": True},
    }


def test_detect_blender_info_falls_back_to_version_and_folder_scan(monkeypatch):
    from janeconverter import binaries

    calls: list = []

    def _runner(argv, timeout=None):
        calls.append(list(argv))
        if "--version" in argv:
            return 0, "Blender 4.2.1 LTS\n", ""
        return 1, "", "Error: background probe failed\n"

    monkeypatch.setattr(binaries, "get_blender_binary", lambda *_a, **_k: "blender")
    monkeypatch.setattr(binaries, "run_subprocess_binary", _runner)
    monkeypatch.setattr(binaries, "_scan_blender_addon_folders", lambda: ["mmd_tools"])

    info = binaries.detect_blender_info()

    assert len(calls) == 2
    assert "--background" in calls[0] and "-noaudio" in calls[0]
    assert "--python-expr" in calls[0]
    assert "--version" in calls[1]
    assert "-noaudio" not in calls[1]
    assert info == {
        "available": True,
        "path": "blender",
        "version": "4.2.1",
        "addons": {"mmd_tools": True, "dragonff": False},
    }


# --- 7. CLI bridge schema ------------------------------------------------


def test_cli_rw_blender_detect_schema(monkeypatch, capsys):
    from janeconverter import binaries
    from janeconverter.cli import main

    monkeypatch.setattr(
        binaries,
        "detect_blender_info",
        lambda *_a, **_k: {
            "available": True,
            "path": "D:\\Programs\\Blender\\blender.exe",
            "version": "5.2.3",
            "addons": {"mmd_tools": False, "dragonff": True},
        },
    )
    argv = sys.argv
    try:
        sys.argv = ["janeconverter", "--rw-blender-detect"]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert set(payload) == {"available", "path", "version", "mmdTools", "dragonff"}
    assert payload["mmdTools"] is False
    assert payload["dragonff"] is True
    assert set(payload) == rust_struct_fields("RwBlenderInfo")


def test_cli_rw_inspect_schema(tmp_path, capsys):
    from janeconverter.cli import main

    mesh = make_grid_mesh("cli", size=5, texture_name="cli_tex")
    dff_path = str(tmp_path / "cli.dff")
    txd_path = str(tmp_path / "cli.txd")
    budget = 3 * 1024 * 1024
    write_dff_with_budget(mesh, dff_path, budget)
    write_txd_with_budget(
        [("cli_tex", Image.new("RGB", (64, 64), (5, 90, 190)))], txd_path, budget
    )

    for path, struct_name in ((dff_path, "RwInspectResult"), (txd_path, "RwInspectResult")):
        argv = sys.argv
        try:
            sys.argv = ["janeconverter", "--rw-inspect", path]
            main()
        finally:
            sys.argv = argv
        payload = json.loads(capsys.readouterr().out.strip())

        expected = {
            "path",
            "fileType",
            "sizeBytes",
            "rwVersionHex",
            "rwVersionLabel",
            "isGtasaCompatible",
            "platformId",
            "clumpCount",
            "frameCount",
            "geometryCount",
            "atomicCount",
            "vertexCount",
            "triangleCount",
            "materialNames",
            "textureNames",
            "textures",
            "warnings",
            "errors",
        }
        assert set(payload) == expected
        assert set(payload) == rust_struct_fields(struct_name)
        assert payload["isGtasaCompatible"] is True
        assert payload["rwVersionLabel"] == "3.6.0.3"
        assert payload["errors"] == []
        # platformId is a plain u32 on the Rust side, never null.
        assert isinstance(payload["platformId"], int)
        for texture in payload["textures"]:
            assert set(texture) == {
                "name",
                "maskName",
                "width",
                "height",
                "depth",
                "mipmapCount",
                "d3dFormat",
                "hasAlpha",
                "isPowerOfTwo",
            }
            assert set(texture) == rust_struct_fields("RwTextureInfo")


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_convert_schema(tmp_path, capsys):
    from janeconverter.cli import main

    texture = write_png(str(tmp_path / "tex.png"), 32, 32, (70, 30, 210), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "cliconv", texture)

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-convert",
            obj_path,
            "--rw-output-dir",
            str(tmp_path / "out"),
            "--rw-max-size-mb",
            "3.2",
            "--rw-verify-preview",
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    expected = {
        "success",
        "inputPath",
        "dffPath",
        "txdPath",
        "dffSizeBytes",
        "txdSizeBytes",
        "maxSizeBytes",
        "withinSizeBudget",
        "vertexCount",
        "triangleCount",
        "textureCount",
        "decimationRatio",
        "textureMaxDim",
        "backendUsed",
        "verified",
        "previewVerified",
        "preset",
        "warnings",
        "error",
    }
    assert set(payload) == expected
    assert_matches_rust_struct(payload, "RwConvertResult")
    assert payload["success"] is True
    assert payload["verified"] is True
    assert payload["withinSizeBudget"] is True
    assert payload["preset"] == "gtasa"
    assert os.path.isfile(payload["dffPath"])
    assert os.path.isfile(payload["txdPath"])


def test_cli_rw_convert_rejects_unsupported_input(tmp_path, capsys):
    from janeconverter.cli import main

    source = tmp_path / "thing.txt"
    source.write_text("nope", encoding="utf-8")
    argv = sys.argv
    try:
        sys.argv = ["janeconverter", "--rw-convert", str(source)]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv

    assert excinfo.value.code == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["success"] is False
    assert "not a supported 3D input" in payload["error"]


def test_cli_rw_flags_are_registered():
    from janeconverter.cli import main

    argv = sys.argv
    try:
        sys.argv = ["janeconverter", "--help"]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv
    assert excinfo.value.code == 0


def test_cli_renderware_extension_lists_match_constants():
    from janeconverter.cli import _RW_3D_INPUT_EXTENSIONS, _RW_ASSET_EXTENSIONS

    assert _RW_3D_INPUT_EXTENSIONS == SUPPORTED_3D_INPUT_EXTENSIONS
    assert _RW_ASSET_EXTENSIONS == (".dff", ".txd")


def test_cli_rejects_3d_model_passed_to_source_with_rw_output_dir(monkeypatch, capsys):
    from janeconverter import cli as cli_module

    invoked = []
    dependencies_loaded = []
    monkeypatch.setattr(
        cli_module,
        "convert_media",
        lambda *a, **k: invoked.append(True),
        raising=False,
    )
    monkeypatch.setattr(
        cli_module,
        "_load_runtime_dependencies",
        lambda: dependencies_loaded.append(True),
    )

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-output-dir",
            "rw_out",
            "--source",
            "Remielle-White.pmx",
        ]
        with pytest.raises(SystemExit) as excinfo:
            cli_module.main()
    finally:
        sys.argv = argv

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert "Wrong converter mode" in captured.err
    assert "--rw-convert" in captured.err
    assert "Remielle-White.pmx" in captured.err
    assert "--rw-output-dir rw_out" in captured.err
    assert "JANECONVERTER PIPELINE" not in captured.out
    assert "AutoUpdate" not in captured.out
    assert invoked == []
    assert dependencies_loaded == []


@pytest.mark.parametrize(
    "source, expected_hint",
    [
        ("model.obj", "--rw-convert"),
        ("emmet.dff", "--rw-inspect"),
        ("emmet.txd", "--rw-inspect"),
    ],
)
def test_cli_rejects_3d_or_renderware_local_source(source, expected_hint, capsys):
    from janeconverter.cli import main

    argv = sys.argv
    try:
        sys.argv = ["janeconverter", "--source", source]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert "Wrong converter mode" in captured.err
    assert expected_hint in captured.err
    assert "JANECONVERTER PIPELINE" not in captured.out


def test_cli_rejects_rw_output_dir_with_media_source(capsys):
    from janeconverter.cli import main

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-output-dir",
            "rw_out",
            "--source",
            "song.mp3",
        ]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert "Wrong converter mode" in captured.err
    assert "--rw-output-dir" in captured.err
    assert "--rw-convert" in captured.err
    assert "JANECONVERTER PIPELINE" not in captured.out


def test_cli_rejects_rw_only_flags_with_media_source(capsys):
    from janeconverter.cli import main

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-preset",
            "gta3",
            "--rw-max-size-mb",
            "4",
            "--rw-verify-preview",
            "--rw-blender-path",
            "blender.exe",
            "--source",
            "song.mp3",
        ]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert "Wrong converter mode" in captured.err
    for flag in (
        "--rw-preset",
        "--rw-max-size-mb",
        "--rw-verify-preview",
        "--rw-blender-path",
    ):
        assert flag in captured.err


def test_cli_renderware_source_guardrail_ignores_urls_and_defaults():
    import argparse
    from janeconverter.cli import _reject_renderware_source_misuse

    parser = argparse.ArgumentParser()
    for source in (
        "https://example.com/model.obj",
        "http://example.com/emmet.dff",
        "song.mp3",
    ):
        args = argparse.Namespace(
            source=source,
            rw_output_dir=None,
            rw_preset="gtasa",
            rw_max_size_mb=None,
            rw_verify_preview=False,
            rw_blender_path=None,
        )
        assert _reject_renderware_source_misuse(args, parser) is None


def test_convert_result_serializes_camel_case(tmp_path):
    result = RwConvertResult(
        success=True,
        input_path="in.obj",
        dff_path="in.dff",
        txd_path="in.txd",
        dff_size_bytes=10,
        txd_size_bytes=20,
        max_size_bytes=30,
        within_size_budget=True,
        vertex_count=4,
        triangle_count=2,
        texture_count=1,
        decimation_ratio=1.0,
        texture_max_dim=64,
        backend_used="native",
        verified=True,
        preview_verified=False,
    )
    payload = result.to_camel_dict()
    assert payload["previewVerified"] is False
    assert payload["backendUsed"] == "native"
    assert payload["preset"] == "gtasa"
    assert_matches_rust_struct(payload, "RwConvertResult")


# --- 8. target presets ----------------------------------------------------


def test_rw_presets_table_is_complete():
    assert DEFAULT_RW_PRESET == "gtasa"
    assert set(RW_PRESETS) == {"gtasa", "gtavc", "gta3", "rw36", "samp_skin"}

    expected = {
        "gtasa": ("GTA: San Andreas", RW_VERSION_GTASA, "3.6.0.3", 9, 2, 3.2),
        "gtavc": ("GTA: Vice City", RW_VERSION_GTAVC, "3.4.0.3", 8, 1, 3.2),
        "gta3": ("GTA III", RW_VERSION_GTA3, "3.3.0.2", 8, 1, 3.2),
        "rw36": ("Generic RenderWare 3.6", RW_VERSION_GTASA, "3.6.0.3", 9, 2, 8.0),
        "samp_skin": ("GTA SA / SA-MP Ped Skin", RW_VERSION_GTASA, "3.6.0.3", 9, 2, 8.0),
    }
    for preset_id, (label, version, version_label, platform, device, budget) in expected.items():
        preset = get_rw_preset(preset_id)
        assert preset["id"] == preset_id
        assert preset["label"] == label
        assert preset["rw_version"] == version
        assert preset["rw_version_label"] == version_label
        assert preset["platform_id"] == platform
        assert preset["device_id"] == device
        assert preset["default_max_size_mb"] == pytest.approx(budget)
        if preset_id == "samp_skin":
            assert preset["rigged"] is True
        else:
            assert not preset.get("rigged")


def test_get_rw_preset_defaults_and_copies():
    assert get_rw_preset()["id"] == "gtasa"
    assert get_rw_preset(None)["id"] == "gtasa"
    assert get_rw_preset("GTASA")["id"] == "gtasa"
    assert get_rw_preset("nonsense")["id"] == "gtasa"

    # A caller may mutate the returned preset without poisoning the table.
    preset = get_rw_preset("gta3")
    preset["platform_id"] = 99
    assert RW_PRESETS["gta3"]["platform_id"] == RW_PLATFORM_D3D8


def _txd_device_id(path: str) -> int:
    with open(path, "rb") as handle:
        data = handle.read()
    # root chunk header (12), then the TexDictionary struct chunk header (12).
    _count, device_id = struct.unpack_from("<HH", data, 24)
    return device_id


@pytest.mark.usefixtures("no_blender")
@pytest.mark.parametrize(
    "preset_id, version, platform, device, budget_mb",
    [
        ("gtasa", RW_VERSION_GTASA, RW_PLATFORM_D3D9, 2, 3.2),
        ("gtavc", RW_VERSION_GTAVC, RW_PLATFORM_D3D8, 1, 3.2),
        ("gta3", RW_VERSION_GTA3, RW_PLATFORM_D3D8, 1, 3.2),
        ("rw36", RW_VERSION_GTASA, RW_PLATFORM_D3D9, 2, 8.0),
    ],
)
def test_convert_with_preset_stamps_target(preset_id, version, platform, device, budget_mb, tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 32, 32, (140, 60, 200), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), f"prop_{preset_id}", texture)

    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), preset=preset_id
    )
    assert result.success is True, result.error
    assert result.preset == preset_id
    assert result.max_size_bytes == int(budget_mb * 1024 * 1024)

    dff_info = inspect_rw_file(result.dff_path)
    txd_info = inspect_rw_file(result.txd_path)
    assert dff_info.rw_version_hex == f"0x{version:08X}"
    assert txd_info.rw_version_hex == f"0x{version:08X}"
    assert txd_info.platform_id == platform
    assert dff_info.errors == []
    assert txd_info.errors == []
    assert _txd_device_id(result.txd_path) == device
    # The target version is the gate, not SA specifically.
    assert dff_info.is_gtasa_compatible is (preset_id in ("gtasa", "rw36"))
    assert not any("is not GTA SA compatible" in note for note in result.warnings)


@pytest.mark.usefixtures("no_blender")
def test_convert_unknown_preset_falls_back_to_gtasa(tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 16, 16, (10, 90, 220), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "fallback_preset", texture)
    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), preset="gtav"
    )
    assert result.success is True, result.error
    assert result.preset == "gtasa"
    assert inspect_rw_file(result.dff_path).rw_version_hex == f"0x{RW_VERSION_GTASA:08X}"


@pytest.mark.usefixtures("no_blender")
def test_verify_rw_pair_rejects_wrong_target_version(tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 16, 16, (90, 10, 120), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "mismatch", texture)
    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), preset="gta3"
    )
    assert result.success is True, result.error

    # The default gate is the SA D3D9 target, so a GTA III pair must fail it.
    verdict = verify_rw_pair(result.dff_path, result.txd_path, 3 * 1024 * 1024)
    assert verdict["verified"] is False
    assert any("target requires" in error for error in verdict["errors"])

    accepted = verify_rw_pair(
        result.dff_path,
        result.txd_path,
        3 * 1024 * 1024,
        rw_version=RW_VERSION_GTA3,
        platform_id=RW_PLATFORM_D3D8,
    )
    assert accepted["verified"] is True, accepted["errors"]
    assert not any("is not GTA SA compatible" in note for note in accepted["warnings"])


def test_write_txd_with_budget_accepts_platform_and_device(tmp_path):
    txd_path = str(tmp_path / "target.txd")
    write_txd_with_budget(
        [("target_tex", Image.new("RGB", (16, 16), (5, 5, 5)))],
        txd_path,
        3 * 1024 * 1024,
        RW_VERSION_GTAVC,
        RW_PLATFORM_D3D8,
        1,
    )
    info = inspect_rw_file(txd_path)
    assert info.rw_version_hex == f"0x{RW_VERSION_GTAVC:08X}"
    assert info.platform_id == RW_PLATFORM_D3D8
    assert info.errors == []
    assert _txd_device_id(txd_path) == 1


def test_write_dff_with_budget_accepts_version(tmp_path):
    dff_path = str(tmp_path / "target.dff")
    write_dff_with_budget(make_grid_mesh("target", size=4), dff_path, 3 * 1024 * 1024, RW_VERSION_GTA3)
    info = inspect_rw_file(dff_path)
    assert info.rw_version_hex == f"0x{RW_VERSION_GTA3:08X}"
    assert info.errors == []


# --- 9. Blender add-on setup ---------------------------------------------


def _blender_info(available: bool = True, mmd: bool = True, dragonff: bool = True) -> dict:
    return {
        "available": available,
        "path": "blender" if available else "",
        "version": "5.2.3" if available else "",
        "addons": {"mmd_tools": mmd, "dragonff": dragonff},
    }


def test_setup_blender_addons_without_blender(monkeypatch):
    monkeypatch.setattr(blender_setup, "get_blender_binary", lambda *_a, **_k: None)
    monkeypatch.setattr(
        blender_setup,
        "detect_blender_info",
        lambda *_a, **_k: _blender_info(available=False, mmd=False, dragonff=False),
    )

    payload = blender_setup.setup_blender_addons()
    assert payload["success"] is False
    assert payload["installed"] == []
    assert payload["errors"] == ["Blender executable not found."]
    assert payload["message"] == "Blender executable not found."
    assert set(payload["blender"]) == rust_struct_fields("RwBlenderInfo")
    assert payload["blender"]["available"] is False


def test_setup_blender_addons_installs_both(monkeypatch, tmp_path):
    fake_zip = tmp_path / "addon.zip"
    fake_zip.write_bytes(b"PK\x03\x04")
    monkeypatch.setattr(blender_setup, "get_blender_binary", lambda *_a, **_k: "blender")
    monkeypatch.setattr(
        blender_setup, "_prepare_addon_zip", lambda _spec, _work: str(fake_zip)
    )
    calls: list = []

    def _runner(argv, timeout=None):
        calls.append(list(argv))
        report = {
            "module": argv[-1],
            "installed": True,
            "enabled": True,
            "notes": ["saved user preferences"],
        }
        return 0, blender_setup.ADDON_RESULT_MARKER + json.dumps(report), ""

    monkeypatch.setattr(blender_setup, "run_subprocess_binary", _runner)
    monkeypatch.setattr(blender_setup, "detect_blender_info", lambda *_a, **_k: _blender_info())

    payload = blender_setup.setup_blender_addons()
    assert payload["success"] is True, payload["errors"]
    assert payload["installed"] == ["mmd_tools", "DragonFF"]
    assert payload["errors"] == []
    assert payload["blender"]["mmdTools"] is True
    assert payload["blender"]["dragonff"] is True
    assert [argv[-1] for argv in calls] == ["mmd_tools", "DragonFF"]
    for argv in calls:
        assert "--background" in argv
        assert "--python" in argv
        assert argv[-3] == "--"


def test_setup_blender_addons_reports_refusals(monkeypatch, tmp_path):
    fake_zip = tmp_path / "addon.zip"
    fake_zip.write_bytes(b"PK\x03\x04")
    monkeypatch.setattr(blender_setup, "get_blender_binary", lambda *_a, **_k: "blender")
    monkeypatch.setattr(
        blender_setup, "_prepare_addon_zip", lambda _spec, _work: str(fake_zip)
    )

    def _runner(argv, timeout=None):
        report = {
            "module": argv[-1],
            "installed": False,
            "enabled": False,
            "notes": ["addon_enable failed: no module named DragonFF"],
        }
        return 0, blender_setup.ADDON_RESULT_MARKER + json.dumps(report), ""

    monkeypatch.setattr(blender_setup, "run_subprocess_binary", _runner)
    monkeypatch.setattr(
        blender_setup,
        "detect_blender_info",
        lambda *_a, **_k: _blender_info(mmd=False, dragonff=False),
    )

    payload = blender_setup.setup_blender_addons(addons=("dragonff",))
    assert payload["success"] is False
    assert payload["installed"] == []
    assert any("DragonFF" in error for error in payload["errors"])


def test_setup_blender_addons_rejects_unknown_names(monkeypatch):
    monkeypatch.setattr(blender_setup, "get_blender_binary", lambda *_a, **_k: "blender")
    monkeypatch.setattr(blender_setup, "detect_blender_info", lambda *_a, **_k: _blender_info())
    payload = blender_setup.setup_blender_addons(addons=("nope",))
    assert payload["success"] is False
    assert any("unknown add-on" in error for error in payload["errors"])


def test_prepare_addon_zip_repacks_github_layouts(tmp_path):
    import zipfile

    mmd_source = tmp_path / "blender_mmd_tools-main.zip"
    with zipfile.ZipFile(mmd_source, "w") as archive:
        archive.writestr("blender_mmd_tools-main/README.md", "readme")
        archive.writestr("blender_mmd_tools-main/mmd_tools/__init__.py", "bl_info = {}\n")
        archive.writestr("blender_mmd_tools-main/mmd_tools/core/__init__.py", "")
        archive.writestr(
            "blender_mmd_tools-main/mmd_tools/blender_manifest.toml", 'id = "mmd_tools"\n'
        )
        archive.writestr("blender_mmd_tools-main/__pycache__/junk.pyc", "junk")

    mmd_spec = {"module": "mmd_tools", "package": "mmd_tools", "urls": (mmd_source.as_uri(),)}
    mmd_zip = blender_setup._prepare_addon_zip(mmd_spec, str(tmp_path / "work_mmd"))
    with zipfile.ZipFile(mmd_zip) as archive:
        names = archive.namelist()
    assert "mmd_tools/__init__.py" in names
    assert "mmd_tools/core/__init__.py" in names
    assert "mmd_tools/blender_manifest.toml" in names
    assert not any(name.startswith("blender_mmd_tools-main") for name in names)
    assert not any("__pycache__" in name for name in names)

    # DragonFF keeps the add-on at the repository root, so the archive wrapper
    # folder itself has to become the packaged module.
    dff_source = tmp_path / "DragonFF-master.zip"
    with zipfile.ZipFile(dff_source, "w") as archive:
        archive.writestr("DragonFF-master/__init__.py", "bl_info = {}\n")
        archive.writestr("DragonFF-master/ops/__init__.py", "")
        archive.writestr("DragonFF-master/README.md", "readme")

    dff_spec = {"module": "DragonFF", "package": "DragonFF", "urls": (dff_source.as_uri(),)}
    dff_zip = blender_setup._prepare_addon_zip(dff_spec, str(tmp_path / "work_dff"))
    with zipfile.ZipFile(dff_zip) as archive:
        names = archive.namelist()
    assert "DragonFF/__init__.py" in names
    assert "DragonFF/ops/__init__.py" in names
    assert not any(name.startswith("DragonFF-master") for name in names)


def test_cli_rw_setup_addons_payload(monkeypatch, capsys):
    from janeconverter import renderware
    from janeconverter.cli import main

    expected = {
        "success": True,
        "installed": ["mmd_tools", "DragonFF"],
        "errors": [],
        "message": "Installed and enabled mmd_tools, DragonFF in blender.exe.",
        "blender": {
            "available": True,
            "path": "D:\\Programs\\Blender\\blender.exe",
            "version": "5.2.3",
            "mmdTools": True,
            "dragonff": True,
        },
    }
    seen: dict = {}

    def _fake_setup(blender_path=None, addons=("mmd_tools", "dragonff")):
        seen["blender_path"] = blender_path
        seen["addons"] = addons
        return expected

    monkeypatch.setattr(renderware, "setup_blender_addons", _fake_setup)

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-setup-addons",
            "--rw-blender-path",
            "D:\\Programs\\Blender\\blender.exe",
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload == expected
    assert seen["blender_path"] == "D:\\Programs\\Blender\\blender.exe"


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_preset_selects_target(tmp_path, capsys):
    from janeconverter.cli import main

    texture = write_png(str(tmp_path / "tex.png"), 32, 32, (200, 20, 120), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "preset_cli", texture)

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-convert",
            obj_path,
            "--rw-output-dir",
            str(tmp_path / "out"),
            "--rw-preset",
            "gta3",
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["preset"] == "gta3"
    assert payload["success"] is True, payload["error"]
    assert payload["maxSizeBytes"] == int(3.2 * 1024 * 1024)
    info = inspect_rw_file(payload["dffPath"])
    assert info.rw_version_hex == f"0x{RW_VERSION_GTA3:08X}"
    assert info.platform_id is None  # a Clump carries no native texture struct
    assert inspect_rw_file(payload["txdPath"]).platform_id == RW_PLATFORM_D3D8


# --- 10. GTA SA / SA-MP rigged ped skin ----------------------------------


def build_pmx_rigged_bytes() -> bytes:
    """Minimal PMX 2.0 with BDEF1/2/4/SDEF/QDEF weights and a JP/EN bone table."""
    out = bytearray()
    out += b"PMX "
    out += struct.pack("<f", 2.0)
    out += struct.pack("<B", 8)
    # utf8, no extra vec4, vertex=1, texture=1, material=1,
    # bone=1, morph=1, rigid=1
    out += bytes((1, 0, 1, 1, 1, 1, 1, 1))
    for text in ("rigged_ped", "rigged_ped", "comment", "comment"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw

    def add_vertex(position, uv, weight_type, payload):
        out.extend(struct.pack("<3f", *position))
        out.extend(struct.pack("<3f", 0.0, 0.0, 1.0))
        out.extend(struct.pack("<2f", *uv))
        out.append(weight_type)
        out.extend(payload)
        out.extend(struct.pack("<f", 1.0))

    out += struct.pack("<i", 6)
    # v0 BDEF1 -> Spine (2)
    add_vertex((0.0, 0.02, 0.0), (0.0, 0.0), 0, struct.pack("<b", 2))
    # v1 BDEF2 -> Pelvis 0.25, Spine1 0.75
    add_vertex((0.12, 0.0, 0.0), (1.0, 0.0), 1, struct.pack("<bbf", 1, 3, 0.25))
    # v2 BDEF4 -> Root .1, Pelvis .2, Spine .3, Spine1 .4
    add_vertex(
        (-0.12, 0.0, 0.0), (0.0, 1.0), 2,
        struct.pack("<4b4f", 0, 1, 2, 3, 0.1, 0.2, 0.3, 0.4),
    )
    # v3 SDEF -> Neck .6, Head .4
    add_vertex(
        (0.0, 0.5, 0.05), (1.0, 1.0), 3,
        struct.pack("<bbf", 4, 5, 0.6) + b"\x00" * 36,
    )
    # v4 QDEF -> Spine .2 + .3 merged, Neck .25, Hair->Head .25
    add_vertex(
        (0.2, 0.95, 0.0), (0.5, 0.5), 4,
        struct.pack("<4b4f", 2, 2, 4, 6, 0.2, 0.3, 0.25, 0.25),
    )
    # v5 BDEF1 with a negative index, clamped safely by the parser
    add_vertex((0.0, 1.0, 0.0), (0.25, 0.75), 0, struct.pack("<b", -1))

    indices = [0, 1, 2, 2, 3, 4]
    out += struct.pack("<i", len(indices))
    out += bytes(indices)

    out += struct.pack("<i", 1)
    texture = "skin.png".encode("utf-8")
    out += struct.pack("<i", len(texture)) + texture

    out += struct.pack("<i", 1)
    for text in ("mat_local", "mat_universal"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)
    out += struct.pack("<3f", 0.0, 0.0, 0.0)
    out += struct.pack("<f", 5.0)
    out += struct.pack("<3f", 0.5, 0.5, 0.5)
    out += struct.pack("<B", 0)
    out += struct.pack("<4f", 0.0, 0.0, 0.0, 1.0)
    out += struct.pack("<f", 1.0)
    out += struct.pack("<b", 0)
    out += struct.pack("<b", -1)
    out += struct.pack("<B", 0)
    out += struct.pack("<B", 1)
    out += struct.pack("<B", 0)
    memo = b"memo"
    out += struct.pack("<i", len(memo)) + memo
    out += struct.pack("<i", len(indices))

    bones = [
        ("全ての親", "Root", (0.0, 0.0, 0.0), -1),
        ("センター", "Center", (0.0, 0.0, 0.0), 0),
        ("上半身", "Spine", (0.0, 0.10, 0.0), 1),
        ("上半身2", "Spine1", (0.0, 0.26, 0.0), 2),
        ("首", "Neck", (0.0, 0.52, 0.0), 3),
        ("頭", "Head", (0.0, 0.68, 0.0), 4),
        ("髪01", "Hair01", (0.0, 0.80, 0.0), 5),
    ]
    out += struct.pack("<i", len(bones))
    for slot, (local_name, alt_name, position, parent) in enumerate(bones):
        for text in (local_name, alt_name):
            raw = text.encode("utf-8")
            out += struct.pack("<i", len(raw)) + raw
        out += struct.pack("<3f", *position)
        out += struct.pack("<b", parent)
        out += struct.pack("<i", 0)  # deform layer
        if slot % 2 == 0:
            # 0x0001 set: the connection target is a bone index.
            out += struct.pack("<H", 0x0001)
            out += struct.pack("<b", -1)  # tail bone index
        else:
            # 0x0001 clear: the connection target is a 12 byte Vec3 offset.
            out += struct.pack("<H", 0x0000)
            out += struct.pack("<3f", 0.0, 1.0, 0.0)  # tail position offset
    return bytes(out)


def test_parse_pmx_weights_and_bone_section(tmp_path):
    pmx_path = str(tmp_path / "rigged.pmx")
    with open(pmx_path, "wb") as handle:
        handle.write(build_pmx_rigged_bytes())
    mesh = parse_pmx_file(pmx_path)

    assert mesh.vertex_count == 6
    assert mesh.triangle_count == 2
    assert mesh.bone_names == [
        "全ての親",
        "センター",
        "上半身",
        "上半身2",
        "首",
        "頭",
        "髪01",
    ]
    assert mesh.bone_alt_names == ["Root", "Center", "Spine", "Spine1", "Neck", "Head", "Hair01"]
    assert mesh.bone_parents == [-1, 0, 1, 2, 3, 4, 5]
    assert mesh.bone_positions[5] == pytest.approx((0.0, 0.68, 0.0))
    assert mesh.bone_positions[6] == pytest.approx((0.0, 0.80, 0.0))

    assert mesh.bone_indices[0] == (2, 0, 0, 0)
    assert mesh.bone_weights[0] == pytest.approx((1.0, 0.0, 0.0, 0.0))
    assert mesh.bone_indices[1] == (1, 3, 0, 0)
    assert mesh.bone_weights[1] == pytest.approx((0.25, 0.75, 0.0, 0.0))
    assert mesh.bone_indices[2] == (0, 1, 2, 3)
    assert mesh.bone_weights[2] == pytest.approx((0.1, 0.2, 0.3, 0.4))
    assert mesh.bone_indices[3] == (4, 5, 0, 0)
    assert mesh.bone_weights[3] == pytest.approx((0.6, 0.4, 0.0, 0.0))
    assert mesh.bone_indices[4] == (2, 2, 4, 6)
    assert mesh.bone_weights[4] == pytest.approx((0.2, 0.3, 0.25, 0.25))
    # Negative index from BDEF1 is clamped to a zero-weight slot.
    assert mesh.bone_indices[5] == (0, 0, 0, 0)
    assert mesh.bone_weights[5] == pytest.approx((0.0, 0.0, 0.0, 0.0))


def test_parse_pmx_minimal_fixture_without_bones_still_works():
    mesh = parse_pmx_bytes(build_pmx_bytes())
    assert mesh.vertex_count == 4
    assert mesh.bone_names is None
    assert mesh.bone_parents is None
    assert mesh.bone_indices is not None
    assert mesh.bone_weights[0] == pytest.approx((1.0, 0.0, 0.0, 0.0))


def test_map_pmx_bones_to_sa_jp_and_en():
    pairs = [
        ("全ての親", 0),
        ("センター", 1),
        ("下半身", 1),
        ("上半身", 2),
        ("上半身2", 3),
        ("首", 4),
        ("頭", 5),
        ("あご", 6),
        ("左肩", 9),
        ("右肩", 15),
        ("左腕", 10),
        ("右腕", 16),
        ("左ひじ", 11),
        ("右ひじ", 17),
        ("左手首", 12),
        ("右手首", 18),
        ("左親指0", 13),
        ("左中指2", 14),
        ("左中指２", 14),
        ("右小指０", 19),
        ("右薬指2", 20),
        ("左足", 24),
        ("右足", 28),
        ("左ひざ", 25),
        ("右ひざ", 29),
        ("左足首", 26),
        ("右足首", 30),
        ("左つま先", 27),
        ("右つま先", 31),
        ("左胸", 21),
        ("右胸", 22),
        ("Root", 0),
        ("Center", 1),
        ("Pelvis", 1),
        ("Spine", 2),
        ("Spine1", 3),
        ("Neck", 4),
        ("Head", 5),
        ("Jaw", 6),
        # A side-less limb name no longer defaults to the left side: the ladder
        # refuses to guess, the bone has no mapped ancestor, and the keyword
        # fallback lands on Spine1. Guessing LEFT welded right-side bones to the
        # left arm on retail rigs, so the ambiguity is now explicit.
        ("Clavicle", 3),
        ("UpperArm", 3),
        ("Hand", 3),
        ("L Clavicle", 9),
        ("R Clavicle", 15),
        ("L UpperArm", 10),
        ("R UpperArm", 16),
        ("Left Forearm", 11),
        ("R Forearm", 17),
        ("L Hand", 12),
        ("Right Hand", 18),
        ("L Finger", 13),
        ("L Finger01", 14),
        ("R Finger", 19),
        ("R Finger01", 20),
        ("L breast", 21),
        ("R breast", 22),
        ("Belly", 23),
        ("L Thigh", 24),
        ("R Thigh", 28),
        ("L Calf", 25),
        ("R Calf", 29),
        ("L Foot", 26),
        ("R Foot", 30),
        ("L Toe0", 27),
        ("R Toe0", 31),
        ("L Brow", 7),
        ("R Brow", 8),
        ("Left Upper Arm", 10),
        ("UpperArm_R", 16),
        ("LeftUpperArm", 10),
        ("mixamorig:RightArm", 16),
    ]
    for name, expected in pairs:
        assert map_pmx_bones_to_sa([name]) == [expected], name


# The toe box must never be read as a thigh. 足先 / つま先 / 爪先 / 足指 all mean
# "toe tip", and every one of them is prefixed with (or contains) 足, so the bare
# 足 -> Thigh prefix used to win the match: 左足先EX was read as an upper-leg
# bone and 29.46% of the 鞋 / 鞋+ shoe material on the Remielle-White ped was
# welded to L/R Thigh, which stretched the feet into the knees the moment
# ped.ifp bent the ankle. The toe words are now resolved before 足.
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("左足先EX", BONE_L_TOE),
        ("右足先EX", BONE_R_TOE),
        ("左足先", BONE_L_TOE),
        ("右足先", BONE_R_TOE),
        ("左爪先", BONE_L_TOE),
        ("右足指", BONE_R_TOE),
        ("左足指", BONE_L_TOE),
        ("右爪先", BONE_R_TOE),
        # The already-supported spellings keep working.
        ("左つま先", BONE_L_TOE),
        ("右つま先", BONE_R_TOE),
        # Suffixed variants resolve through the same prefix.
        ("左足先EX先", BONE_L_TOE),
        ("右足先EX_02", BONE_R_TOE),
    ],
)
def test_jp_toe_names_never_map_to_a_thigh(name, expected):
    mapped = map_pmx_bones_to_sa([name])
    assert mapped == [expected], name
    assert BONE_L_THIGH not in mapped, name
    assert BONE_R_THIGH not in mapped, name


# 足首 / かかと / 踵 are the ankle and heel joint. On an MMD ped the boot heel
# rides 左足首D and 左足首補助, so these must also beat the 足 -> Thigh prefix.
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("左かかと", BONE_L_FOOT),
        ("右踵", BONE_R_FOOT),
        ("左踵", BONE_L_FOOT),
        ("右かかと", BONE_R_FOOT),
        ("左足首", BONE_L_FOOT),
        ("右足首", BONE_R_FOOT),
        ("左足首D", BONE_L_FOOT),
        ("右足首補助", BONE_R_FOOT),
    ],
)
def test_jp_heel_and_ankle_names_never_map_to_a_thigh(name, expected):
    mapped = map_pmx_bones_to_sa([name])
    assert mapped == [expected], name
    assert BONE_L_THIGH not in mapped, name
    assert BONE_R_THIGH not in mapped, name
    # And the ankle/heel is never mangled onto the toe either.
    assert BONE_L_TOE not in mapped, name
    assert BONE_R_TOE not in mapped, name


def test_foottie_child_of_a_toe_bone_inherits_the_toe_slot():
    """An unnamed skirt-style child rides its parent: toe, never thigh.

    ``Skn_Ori_L_FootTie_02`` carries no bone word the ladder recognises, so it
    falls through to the parent walk. With ``左足先EX`` now mapping to the toe
    slot the shoe's tie bone follows it there instead of being dragged onto the
    hip bone with it.
    """
    names = [
        "センター",
        "左足",
        "左足首",
        "左足先EX",
        "Skn_Ori_L_FootTie_02",
        "右足",
        "右足首",
        "右足先EX",
        "Skn_Ori_R_FootTie_02",
    ]
    parents = [-1, 0, 1, 2, 3, 0, 5, 6, 7]
    mapped = map_pmx_bones_to_sa(names, None, parents)
    assert mapped == [
        BONE_PELVIS,
        BONE_L_THIGH,
        BONE_L_FOOT,
        BONE_L_TOE,
        BONE_L_TOE,
        BONE_R_THIGH,
        BONE_R_FOOT,
        BONE_R_TOE,
        BONE_R_TOE,
    ]
    # The shoe tie bone is the regression: it used to land on the thigh.
    assert mapped[4] == BONE_L_TOE
    assert mapped[4] != BONE_L_THIGH
    assert mapped[8] == BONE_R_TOE
    assert mapped[8] != BONE_R_THIGH


def test_map_pmx_bones_walks_unmapped_children_to_sa_ancestors():
    names = ["全ての親", "上半身", "謎の補助", "髪飾り", "スカート", "その他パーツ"]
    parents = [-1, 0, 1, 2, -1, -1]
    mapped = map_pmx_bones_to_sa(names, None, parents)
    assert mapped == [0, 2, 2, 2, 1, 3]

    alt_mapped = map_pmx_bones_to_sa(
        ["ボーンA", "ボーンB", "ボーンC"],
        ["HairFront", "Skirt01", "UnknownPart"],
        [-1, -1, -1],
    )
    assert alt_mapped == [5, 1, 3]


# Back accessories ride the upper spine. A wing, cape or flutter ribbon used to
# fall through to a finger bone whenever the name happened to contain a finger
# word ("wing" + "_01_" + a side prefix), which welded an entire wing sheet to
# one hand and tore the model apart in SA-MP.
@pytest.mark.parametrize(
    "name",
    [
        "はばたき全親",
        "羽ばたき親",
        "fluttering master",
        "FlutterMaster",
        "Skn_L_WingA_01_1",
        "Skn_R_WingA_01_1",
        "WingA",
        "cape",
        "Cape_L",
        "feather",
        "Feather_R_02",
    ],
)
def test_back_accessories_map_to_the_upper_spine(name):
    mapped = map_pmx_bones_to_sa([name])
    assert mapped == [BONE_SPINE1], name
    assert BONE_L_FINGER not in mapped
    assert BONE_R_FINGER not in mapped
    assert BONE_L_FINGER01 not in mapped
    assert BONE_R_FINGER01 not in mapped


# Short limb and finger words ("arm", "leg", "ring") must not fire inside longer
# words that merely contain them.
@pytest.mark.parametrize(
    ("name", "expected"),
    [("garment", BONE_SPINE1), ("allegro", BONE_SPINE1), ("earring", BONE_HEAD)],
)
def test_accessory_names_never_match_limb_or_finger_bones(name, expected):
    mapped = map_pmx_bones_to_sa([name])
    assert mapped == [expected], name
    limb_or_finger = {
        BONE_L_UPPERARM,
        BONE_R_UPPERARM,
        BONE_L_FOREARM,
        BONE_R_FOREARM,
        BONE_L_HAND,
        BONE_R_HAND,
        BONE_L_FINGER,
        BONE_R_FINGER,
        BONE_L_FINGER01,
        BONE_R_FINGER01,
        BONE_L_THIGH,
        BONE_R_THIGH,
        BONE_L_CALF,
        BONE_R_CALF,
        BONE_L_FOOT,
        BONE_R_FOOT,
        BONE_L_TOE,
        BONE_R_TOE,
    }
    assert not limb_or_finger & set(mapped), name


def test_canonical_sa_bone_table_and_inverse_bind_matrices():
    expected = [
        (1, 0, 0, "Root", 0x00),
        (2, 1, 1, "Pelvis", 0x00),
        (3, 2, 2, "Spine", 0x02),
        (4, 3, 3, "Spine1", 0x02),
        (5, 4, 4, "Neck", 0x02),
        (6, 5, 5, "Head", 0x02),
        (7, 6, 8, "Jaw", 0x03),
        (8, 6, 6, "L Brow", 0x03),
        (9, 6, 7, "R Brow", 0x01),
        (10, 5, 31, "Bip01 L Clavicle", 0x02),
        (11, 10, 32, "L UpperArm", 0x00),
        (12, 11, 33, "L Forearm", 0x00),
        (13, 12, 34, "L Hand", 0x00),
        (14, 13, 35, "L Finger", 0x00),
        (15, 14, 36, "L Finger01", 0x01),
        (16, 5, 21, "Bip01 R Clavicle", 0x00),
        (17, 16, 22, "R UpperArm", 0x00),
        (18, 17, 23, "R Forearm", 0x00),
        (19, 18, 24, "R Hand", 0x00),
        (20, 19, 25, "R Finger", 0x00),
        (21, 20, 26, "R Finger01", 0x01),
        (22, 4, 302, "L breast", 0x03),
        (23, 4, 301, "R breast", 0x01),
        (24, 3, 201, "Belly", 0x01),
        # Retail ballas1.dff parents both thighs to the Pelvis (frame 2), not to
        # the Spine. Every stock ped folds the legs straight off the hips.
        (25, 2, 41, "L Thigh", 0x02),
        (26, 25, 42, "L Calf", 0x00),
        (27, 26, 43, "L Foot", 0x00),
        (28, 27, 44, "L Toe0", 0x01),
        (29, 2, 51, "R Thigh", 0x00),
        (30, 29, 52, "R Calf", 0x00),
        (31, 30, 53, "R Foot", 0x00),
        (32, 31, 54, "R Toe0", 0x01),
    ]
    assert SA_BONE_COUNT == 32
    assert [
        (bone.frame_index, bone.parent_frame, bone.bone_id, bone.name, bone.hanim_flags)
        for bone in SA_BONES
    ] == expected

    positions = {bone.name: SA_SKELETON.positions[index] for index, bone in enumerate(SA_BONES)}
    # Retail ballas1.dff rest pose in the Pelvis-bind space a stock ped uses:
    # +X Up, +Y Forward, +Z Left. The Pelvis is the bind anchor at the origin,
    # the head pivot sits above 0.6 on Up, and the sole plane is X = -0.999.
    assert positions["Root"] == pytest.approx((0.0, 0.0, 0.0))
    assert positions["Pelvis"] == pytest.approx((0.0, 0.0, 0.0))
    assert positions["Head"][0] > 0.6
    assert positions["L Toe0"][0] < -0.9
    assert positions["R Toe0"][0] < -0.9
    assert positions["L Foot"][0] < -0.8
    # The toe tip is in front of the ankle, which is what makes a ped walk
    # forward instead of skating backwards.
    assert positions["L Toe0"][1] > positions["L Foot"][1]
    assert positions["R Toe0"][1] > positions["R Foot"][1]
    # Left is +Z and right is -Z, so the two thighs sit on opposite sides of the
    # Pelvis instead of both straddling it.
    assert positions["L Thigh"][2] > 0.0
    assert positions["R Thigh"][2] < 0.0
    assert positions["L Thigh"][0] == pytest.approx(positions["R Thigh"][0], abs=1e-6)

    identity = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    # A stock ped bind pair is rigid to well under float32 noise: the worst
    # deviation over the whole 32 bone chain is ~9e-16.
    worst = 0.0
    for index in range(SA_BONE_COUNT):
        world = SA_SKELETON.world_matrices[index]
        inverse = SA_SKELETON.inverse_bind_matrices[index]
        product = matmul4(world, inverse)
        worst = max(
            worst,
            max(abs(actual - wanted) for actual, wanted in zip(product, identity)),
        )
    assert worst < 1e-12


def _is_identity_rotation(rotation) -> bool:
    """True when a 9 float row-major 3x3 is the identity within float32 noise."""
    identity = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    return all(abs(actual - wanted) < 1e-6 for actual, wanted in zip(rotation, identity))


def _rigged_frame_worlds(data: bytes):
    """Parse the 33 FrameList frames and compose their world matrices."""
    clump_children = list(_packed_chunks(data, 12, len(data)))
    assert clump_children[1][0] == RW_FRAME_LIST
    frame_children = list(_packed_chunks(data, clump_children[1][1], clump_children[1][2]))
    assert frame_children[0][0] == RW_STRUCT
    struct_start = frame_children[0][1]
    frame_count = struct.unpack_from("<I", data, struct_start)[0]
    assert frame_count == 33
    cursor = struct_start + 4
    parents: list[int] = []
    rotations: list[tuple[float, ...]] = []
    translations: list[tuple[float, float, float]] = []
    for _ in range(frame_count):
        matrix = struct.unpack_from("<12f", data, cursor)
        parents.append(struct.unpack_from("<i", data, cursor + 48)[0])
        cursor += 56
        rotations.append(tuple(matrix[0:9]))
        translations.append((matrix[9], matrix[10], matrix[11]))

    worlds: list[tuple[float, ...]] = [
        (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    ]
    for index in range(1, frame_count):
        rotation = rotations[index]
        translation = translations[index]
        local = [
            rotation[0], rotation[1], rotation[2], 0.0,
            rotation[3], rotation[4], rotation[5], 0.0,
            rotation[6], rotation[7], rotation[8], 0.0,
            translation[0], translation[1], translation[2], 1.0,
        ]
        worlds.append(tuple(matmul4(local, worlds[parents[index]])))
    return parents, rotations, translations, worlds


def _skin_plg_bind_matrices(data: bytes):
    """Return the 32 SkinPLG inverse bind matrices straight out of the DFF."""
    clump_children = list(_packed_chunks(data, 12, len(data)))
    assert clump_children[2][0] == RW_GEOMETRY_LIST
    geo_list = list(_packed_chunks(data, clump_children[2][1], clump_children[2][2]))
    geometry = list(_packed_chunks(data, geo_list[1][1], geo_list[1][2]))
    assert geometry[0][0] == RW_STRUCT
    vertex_count = struct.unpack_from("<IIII", data, geometry[0][1])[2]
    extension = list(_packed_chunks(data, geometry[2][1], geometry[2][2]))
    skin_start, skin_end = next(
        (start, end) for chunk_type, start, end in extension if chunk_type == RW_SKIN_PLG
    )
    payload = data[skin_start:skin_end]
    num_bones, num_used = struct.unpack_from("<BB", payload, 0)
    assert num_bones == SA_BONE_COUNT
    offset = 4 + num_used + vertex_count * 4 + vertex_count * 16
    matrices = struct.unpack_from(f"<{SA_BONE_COUNT * 16}f", payload, offset)
    return [matrices[index * 16 : (index + 1) * 16] for index in range(SA_BONE_COUNT)]


def test_rigged_frames_carry_gta_ped_bone_orientations():
    data = build_dff_bytes(make_grid_mesh("rigged_orient", size=5), RW_VERSION_GTASA, rigged=True)
    parents, rotations, translations, worlds = _rigged_frame_worlds(data)
    identity = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)

    # Frame 0 is the scene root and stays identity at the origin.
    assert rotations[0] == pytest.approx((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0))
    assert translations[0] == pytest.approx((0.0, 0.0, 0.0))

    # Every bone frame carries the exact retail ballas1.dff local rest rotation.
    # The frame is not identity rotated: .ifp animation quaternions compose
    # against the bone-local rest rotation, so a synthetic orientation lays the
    # ped out sideways in SA-MP no matter how correct the bind matrices are.
    for frame in range(1, 33):
        assert rotations[frame] == pytest.approx(
            SA_STOCK_LOCAL_ROTATIONS[frame - 1], abs=1e-5
        ), frame

    # Root and Pelvis both carry the retail cyclic permutation: local X along
    # world +Z, local Y along world +X, local Z along world +Y.
    cyclic = (0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    assert rotations[1] == pytest.approx(cyclic, abs=1e-5)
    assert rotations[2] == pytest.approx(cyclic, abs=1e-5)

    frames = {bone.name: index + 1 for index, bone in enumerate(SA_BONES)}
    retail = {
        bone.name: SA_STOCK_LOCAL_ROTATIONS[index]
        for index, bone in enumerate(SA_BONES)
    }

    # Spine1 is an exact identity in the retail file. Spine is the one frame
    # that is only near identity: ballas1.dff carries a 0.046 degree residual
    # tilt on it, so 7.96e-4 off the diagonal, not float noise.
    assert rotations[frames["Spine1"]] == pytest.approx(
        (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), abs=1e-9
    )
    assert rotations[frames["Spine"]] == pytest.approx(
        (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), abs=1e-3
    )

    # The head, neck, arms and legs all carry a real retail orientation: a neck
    # leaning 16.5 degrees, a head tilted back 13.8, arms hanging out and down,
    # thighs folded under the Pelvis and feet rolled to the sole plane.
    for name in (
        "Neck",
        "Head",
        "Jaw",
        "Bip01 L Clavicle",
        "Bip01 R Clavicle",
        "L UpperArm",
        "R UpperArm",
        "L Forearm",
        "R Forearm",
        "L Hand",
        "R Hand",
        "L Thigh",
        "R Thigh",
        "L Calf",
        "R Calf",
        "L Foot",
        "R Foot",
        "L Toe0",
        "R Toe0",
    ):
        assert rotations[frames[name]] == pytest.approx(retail[name], abs=1e-5), name
        assert not _is_identity_rotation(rotations[frames[name]]), name

    # Exactly one of the 32 frames is identity rotated (Spine1) and the other 31
    # carry a real orientation, which is the retail split.
    oriented = [
        frame for frame in range(1, 33) if not _is_identity_rotation(rotations[frame])
    ]
    assert oriented == [frame for frame in range(1, 33) if frame != frames["Spine1"]]

    # Every frame, anchored to the Atomic's frame (the Pelvis, frame 2), matches
    # the 4x4 the skeleton holds. The Atomic points at the Pelvis, so the engine
    # works in Pelvis-bind space and the raw FrameList worlds are not the bind
    # worlds: world_frame2 is a rigid transform of its own.
    pelvis_inverse = invert_rigid_matrix(worlds[2])
    for index in range(1, 33):
        anchored = matmul4(worlds[index], pelvis_inverse)
        expected = SA_SKELETON.world_matrices[index - 1]
        assert anchored == pytest.approx(expected, abs=1e-5), index

    # Stock ped bind matrices are never identity rotated except the Pelvis bind
    # that the Atomic anchors on: 31 of the 32 carry a real orientation, which is
    # what stops SA-MP laying the ped out sideways.
    bind_matrices = _skin_plg_bind_matrices(data)
    assert len(bind_matrices) == SA_BONE_COUNT
    rotated_binds = [
        index
        for index, matrix in enumerate(bind_matrices)
        if not _is_identity_rotation(
            (
                matrix[0], matrix[1], matrix[2],
                matrix[4], matrix[5], matrix[6],
                matrix[8], matrix[9], matrix[10],
            )
        )
    ]
    assert rotated_binds == [
        index for index in range(SA_BONE_COUNT) if index != BONE_PELVIS
    ]

    # Every written frame and its serialized bind matrix cancel out once the
    # frame is anchored to the Pelvis, which is the space SkinPLG is written in.
    for index in range(SA_BONE_COUNT):
        restored = list(bind_matrices[index])
        restored[15] = 1.0
        anchored = matmul4(worlds[index + 1], pelvis_inverse)
        assert matmul4(anchored, restored) == pytest.approx(identity, abs=1e-4), index

    # The bind anchor is the Pelvis frame itself, so its matrix is exactly the
    # identity and the Root slot carries the retail padding bind.
    pelvis_bind = list(bind_matrices[BONE_PELVIS])
    assert pelvis_bind[15] == 0.0  # the stock fourth column / homogeneous quirk
    pelvis_bind[15] = 1.0
    assert pelvis_bind == pytest.approx(identity, abs=1e-5)
    root_bind = list(bind_matrices[0])
    assert root_bind[15] == 0.0
    root_bind[15] = 1.0
    assert root_bind == pytest.approx(SA_SKELETON.local_matrices[BONE_PELVIS], abs=1e-5)


def test_compute_ped_rig_keeps_already_sa_scale_mesh_untouched():
    # Retail Pelvis-bind space: +X Up, +Y Forward, +Z Left. A mesh that already
    # sits there (soles on SA_GROUND_X, Pelvis on the origin, 1.87 m tall) must
    # come through byte for byte.
    vertices = [
        (SA_GROUND_X, -0.2, -0.2),
        (SA_GROUND_X, 0.2, -0.2),
        (SA_GROUND_X + SA_TARGET_HEIGHT, 0.2, 0.2),
        (SA_GROUND_X + SA_TARGET_HEIGHT, -0.2, 0.2),
    ]
    mesh = MeshData(
        name="sa_scale",
        vertices=list(vertices),
        normals=[(0.0, 1.0, 0.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (0, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat")],
    )
    rig = compute_ped_rig(mesh)
    assert rig.fitted is False
    assert rig.vertices == vertices
    assert rig.faces == mesh.faces
    # The retail skeleton is the bind anchor, so its Pelvis sits on the origin.
    assert rig.skeleton.positions[BONE_PELVIS] == pytest.approx((0.0, 0.0, 0.0))
    for indices_row, weights_row in zip(rig.bone_indices, rig.bone_weights):
        assert all(0 <= bone < 32 for bone in indices_row)
        assert sum(weights_row) == pytest.approx(1.0)
        assert rig.used_bone_indices == sorted(set(rig.used_bone_indices))


def test_compute_ped_rig_fits_tall_mmd_scale_mesh():
    mesh = MeshData(
        name="tall",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 20.0), (0.0, 0.0, 20.0)],
        normals=[(0.0, -1.0, 0.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (0, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat")],
    )
    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    # Up is X in retail Pelvis-bind space, so the 20 unit Z-up mesh is rescaled
    # onto the retail 1.87 m body with its soles on SA_GROUND_X.
    xs = [vertex[0] for vertex in rig.vertices]
    assert max(xs) - min(xs) == pytest.approx(SA_TARGET_HEIGHT, abs=1e-3)
    assert min(xs) == pytest.approx(SA_GROUND_X, abs=1e-3)
    assert rig.vertices[2][0] == pytest.approx(SA_GROUND_X + SA_TARGET_HEIGHT, abs=1e-3)
    assert len(rig.bone_indices) == mesh.vertex_count
    for weights_row in rig.bone_weights:
        assert sum(weights_row) == pytest.approx(1.0)


def test_compute_ped_rig_rotates_y_up_mmd_mesh_to_z_up():
    mesh = MeshData(
        name="y_up",
        vertices=[(0.0, -0.85, 0.0), (0.2, 0.0, 0.0), (-0.2, 0.0, 0.0), (0.0, 0.9, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (1, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat")],
    )
    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    # The Y-up source is mapped onto the retail frame: +Y Up becomes +X, so the
    # vertex at y = 0.9 is the crown and y = -0.85 the sole plane.
    xs = [vertex[0] for vertex in rig.vertices]
    assert max(xs) - min(xs) == pytest.approx(SA_TARGET_HEIGHT, abs=1e-3)
    assert min(xs) == pytest.approx(SA_GROUND_X, abs=1e-3)
    assert rig.vertices[3][0] == pytest.approx(max(xs))
    assert rig.vertices[0][0] == pytest.approx(min(xs))
    # Source +X is Left, so it becomes retail +Z and stays on its own side.
    assert rig.vertices[1][2] > 0.0
    assert rig.vertices[2][2] < 0.0


def _outward_fraction(vertices, normals, faces) -> float:
    """Share of triangles whose geometric normal agrees with their vertex normals."""
    if not faces:
        return 1.0
    agree = 0
    for face in faces:
        a, b, c = face[0], face[1], face[2]
        ax, ay, az = vertices[a]
        bx, by, bz = vertices[b]
        cx, cy, cz = vertices[c]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length < 1e-12:
            continue
        nx, ny, nz = nx / length, ny / length, nz / length
        total = 0.0
        for corner in (a, b, c):
            normal = normals[corner]
            total += nx * normal[0] + ny * normal[1] + nz * normal[2]
        if total > 0.0:
            agree += 1
    return agree / len(faces)


def _oriented_y_up_tetra():
    """Y-up convex tetra, outward wound, with exact per-face outward normals."""
    corners = [
        (0.4, 0.8, 0.4),
        (0.4, -0.8, -0.4),
        (-0.4, 0.8, -0.4),
        (-0.4, -0.8, 0.4),
    ]
    faces = [(0, 1, 2), (0, 3, 1), (0, 2, 3), (1, 3, 2)]
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int, int]] = []
    for a, b, c in faces:
        va, vb, vc = corners[a], corners[b], corners[c]
        u = (vb[0] - va[0], vb[1] - va[1], vb[2] - va[2])
        w = (vc[0] - va[0], vc[1] - va[1], vc[2] - va[2])
        n = (
            u[1] * w[2] - u[2] * w[1],
            u[2] * w[0] - u[0] * w[2],
            u[0] * w[1] - u[1] * w[0],
        )
        length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
        normal = (n[0] / length, n[1] / length, n[2] / length)
        base = len(vertices)
        vertices.extend([va, vb, vc])
        normals.extend([normal, normal, normal])
        triangles.append((base, base + 1, base + 2, 0))
    return vertices, normals, triangles


def test_ped_fit_flips_triangle_winding_when_it_mirrors_the_source_axes():
    vertices, normals, faces = _oriented_y_up_tetra()
    mesh = MeshData(
        name="tetra",
        vertices=list(vertices),
        normals=list(normals),
        uvs=[(0.0, 0.0)] * len(vertices),
        faces=list(faces),
        materials=[MeshMaterial(name="Mat")],
    )
    # The fixture is outward as authored in Y-up source space.
    assert _outward_fraction(vertices, normals, faces) == pytest.approx(1.0)

    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    # The Y-up map reflects the source (determinant -1), so every triangle has
    # to come back with its last two corners exchanged: (a, b, c) -> (a, c, b).
    assert rig.faces == [(a, c, b, material) for a, b, c, material in faces]
    # That swap is what keeps the surface facing outward after the mirror.
    assert _outward_fraction(rig.vertices, rig.normals, rig.faces) > 0.99
    # Without it the very same fit would be inside out.
    assert _outward_fraction(rig.vertices, rig.normals, faces) == pytest.approx(0.0)


def test_pmx_with_giant_back_wings_still_pins_the_pelvis_to_the_origin():
    # A Y-up MMD / PMX ped whose wings reach 5.8 m behind the back. Bounding box
    # or vertex-centre fitting would shove the whole body forward until the wing
    # span balanced out; the Pelvis bone has to stay the anchor instead.
    mesh = MeshData(
        name="winged",
        vertices=[
            (0.0, 0.0, 0.0),  # sole
            (0.0, 0.9, 0.0),  # exactly on the Pelvis pivot
            (0.0, 1.6, 0.0),  # crown
            (0.0, 1.2, 5.8),  # wing tip, 5.8 m behind the back
        ],
        normals=[(0.0, 0.0, 1.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (1, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat")],
        bone_names=[
            "全ての親",
            "センター",
            "上半身",
            "上半身2",
            "首",
            "頭",
            "左足",
            "右足",
            "はばたき全親",
        ],
        bone_parents=[-1, 0, 1, 2, 3, 4, 1, 1, 3],
        bone_positions=[
            (0.0, 0.9, 0.0),
            (0.0, 0.9, 0.0),
            (0.0, 1.05, 0.0),
            (0.0, 1.2, 0.0),
            (0.0, 1.4, 0.0),
            (0.0, 1.5, 0.0),
            (0.08, 0.9, 0.0),
            (-0.08, 0.9, 0.0),
            (0.0, 1.2, 5.8),
        ],
    )
    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    # The Pelvis is the bind anchor, so it stays on the origin and so does the
    # vertex sitting on it: zero forward shift, zero lateral shift.
    assert rig.skeleton.positions[BONE_PELVIS] == pytest.approx((0.0, 0.0, 0.0))
    assert rig.vertices[1] == pytest.approx((0.0, 0.0, 0.0), abs=1e-9)
    # The sole still lands on the retail sole plane, so the wings cannot stretch
    # the body to make room for themselves either.
    xs = [vertex[0] for vertex in rig.vertices]
    assert min(xs) == pytest.approx(SA_GROUND_X, abs=1e-6)
    # And the wing really is behind the body: source +Z (the MMD back direction)
    # becomes retail -Y, which is behind a ped because +Y is Forward.
    assert rig.vertices[3][1] < -5.0


# --- 10b. arm rest-pose retargeting ---------------------------------------


# Retail ballas1.dff hangs the upper arms this far below horizontal, read off
# SA_BONE_POSITIONS: 69.725 on the left, 68.825 on the right. An MMD / PMX ped is
# authored in an A-pose about 37 degrees, which is the flare that makes ped.ifp
# cross the forearms into an "O" in SA-MP.
RETAIL_ARM_DEGREES_L = 69.725
RETAIL_ARM_DEGREES_R = 68.825


def build_posed_ped_mesh(arm_degrees: float, name: str = "posed_ped") -> MeshData:
    """A Y-up MMD ped rigged in an A-pose (or T-pose) at ``arm_degrees``.

    The arms are straight chains of real bone pivots, so the retarget has genuine
    limb lengths to preserve. Every bone segment is a closed outward-wound tube, so
    the surface really does have a consistent outward side and the retarget can be
    held to it. Torso, head, legs and a wing anchor prove the non-arm parts stay
    untouched.
    """
    angle = math.radians(arm_degrees)

    def arm_direction(sign: float) -> tuple[float, float, float]:
        # MMD is Y-up with +X Left, so an arm hangs out and down from the shoulder.
        return (sign * math.cos(angle), -math.sin(angle), 0.0)

    def chain(sign: float, shoulder):
        direction = arm_direction(sign)
        points = [shoulder]
        for length in (0.28, 0.26, 0.09, 0.06):
            points.append(
                tuple(points[-1][axis] + direction[axis] * length for axis in range(3))
            )
        return points

    left = chain(1.0, (0.0, 1.42, 0.20))
    right = chain(-1.0, (0.0, 1.42, -0.20))

    bones = [
        ("全ての親", (0.0, 0.90, 0.0), -1),
        ("センター", (0.0, 0.90, 0.0), 0),
        ("上半身", (0.0, 1.05, 0.0), 1),
        ("上半身2", (0.0, 1.30, 0.0), 2),
        ("首", (0.0, 1.50, 0.0), 3),
        ("頭", (0.0, 1.60, 0.0), 4),
        ("左肩", (0.0, 1.40, 0.12), 3),
        ("左腕", left[0], 6),
        ("左ひじ", left[1], 7),
        ("左手首", left[2], 8),
        ("左人指1", left[3], 9),
        ("左人指2", left[4], 10),
        ("右肩", (0.0, 1.40, -0.12), 3),
        ("右腕", right[0], 12),
        ("右ひじ", right[1], 13),
        ("右手首", right[2], 14),
        ("右人指1", right[3], 15),
        ("右人指2", right[4], 16),
        ("左足", (0.10, 0.90, 0.10), 1),
        ("右足", (-0.10, 0.90, -0.10), 1),
        ("左ひざ", (0.10, 0.50, 0.10), 18),
        ("右ひざ", (-0.10, 0.50, -0.10), 19),
        ("はばたき全親", (0.0, 1.20, 0.0), 3),
    ]

    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[tuple[int, int, int, int]] = []
    weights: list[tuple[float, float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []

    def add(position, normal, bone: int) -> int:
        vertices.append(position)
        normals.append(normal)
        indices.append((bone, 0, 0, 0))
        weights.append((1.0, 0.0, 0.0, 0.0))
        return len(vertices) - 1

    def tube(start, end, radius: float, bone: int, segments: int = 8) -> None:
        """One closed outward-wound cylinder from ``start`` to ``end``."""
        axis = tuple(end[i] - start[i] for i in range(3))
        length = math.sqrt(sum(component * component for component in axis))
        unit = tuple(component / length for component in axis)
        # Any perpendicular pair gives the ring its basis.
        helper = (0.0, 1.0, 0.0) if abs(unit[1]) < 0.9 else (1.0, 0.0, 0.0)
        u = (
            unit[1] * helper[2] - unit[2] * helper[1],
            unit[2] * helper[0] - unit[0] * helper[2],
            unit[0] * helper[1] - unit[1] * helper[0],
        )
        norm_u = math.sqrt(sum(component * component for component in u))
        u = tuple(component / norm_u for component in u)
        v = (
            unit[1] * u[2] - unit[2] * u[1],
            unit[2] * u[0] - unit[0] * u[2],
            unit[0] * u[1] - unit[1] * u[0],
        )
        rings = []
        for centre in (start, end):
            ring = []
            for step in range(segments):
                theta = 2.0 * math.pi * step / segments
                cos_t, sin_t = math.cos(theta), math.sin(theta)
                normal = tuple(u[i] * cos_t + v[i] * sin_t for i in range(3))
                position = tuple(
                    centre[i] + normal[i] * radius for i in range(3)
                )
                ring.append(add(position, normal, bone))
            rings.append(ring)
        low, high = rings
        for step in range(segments):
            nxt = (step + 1) % segments
            # Outward winding: (low[step], high[nxt], high[step]) has its
            # geometric normal pointing away from the tube axis.
            faces.append((low[step], high[nxt], high[step], 0))
            faces.append((low[step], low[nxt], high[nxt], 0))

    def limb(points, radii, bone_start: int) -> None:
        for offset in range(len(points) - 1):
            tube(points[offset], points[offset + 1], radii[offset], bone_start + offset)

    limb(left[1:], (0.030, 0.024, 0.018, 0.014), 7)
    limb(right[1:], (0.030, 0.024, 0.018, 0.014), 13)
    # Torso, head, calf and clavicle blocks, each rigid to its own bone.
    tube((0.0, 0.90, 0.0), (0.0, 1.30, 0.0), 0.16, 2)
    tube((0.0, 1.30, 0.0), (0.0, 1.50, 0.0), 0.10, 3)
    tube((0.0, 1.50, 0.0), (0.0, 1.70, 0.0), 0.11, 5)
    tube((0.10, 0.90, 0.10), (0.10, 0.50, 0.10), 0.07, 20)
    tube((0.0, 1.40, 0.12), left[0], 0.055, 6)

    return MeshData(
        name=name,
        vertices=vertices,
        normals=normals,
        uvs=[(0.0, 0.0)] * len(vertices),
        faces=faces,
        materials=[MeshMaterial(name="Mat")],
        bone_names=[bone[0] for bone in bones],
        bone_parents=[bone[2] for bone in bones],
        bone_positions=[bone[1] for bone in bones],
        bone_indices=indices,
        bone_weights=weights,
    )


def _below_horizontal(positions, chain) -> float:
    """Degrees one upper arm hangs below horizontal, as retail measures it."""
    upper, fore = chain[0], chain[1]
    delta = tuple(positions[fore][axis] - positions[upper][axis] for axis in range(3))
    return math.degrees(math.atan2(-delta[0], math.hypot(delta[1], delta[2])))


def _retail_rig(mesh: MeshData):
    """Rig *mesh* with the arm retarget suppressed, for before/after comparisons."""
    original = ped_rig_module.retarget_arm_rest_pose
    ped_rig_module.retarget_arm_rest_pose = lambda *_a, **_k: None
    try:
        return compute_ped_rig(mesh)
    finally:
        ped_rig_module.retarget_arm_rest_pose = original


@pytest.mark.parametrize("arm_degrees", [36.9, 0.0])
def test_arm_rest_pose_is_retargeted_onto_the_retail_ballas_angle(arm_degrees):
    """An A-pose (36.9) or T-pose (0) rig lands on retail's 69.7 / 68.8.

    This is the "O" fix: the arms hang where ped.ifp expects them, so the idle
    animation no longer curls the forearms inward.
    """
    mesh = build_posed_ped_mesh(arm_degrees)
    rig = compute_ped_rig(mesh)

    assert rig.arm_retarget is not None
    assert rig.arm_retarget.source_degrees == pytest.approx((arm_degrees, arm_degrees), abs=1e-6)
    assert rig.arm_retarget.target_degrees == pytest.approx(
        (RETAIL_ARM_DEGREES_L, RETAIL_ARM_DEGREES_R), abs=1e-3
    )

    positions = rig.skeleton.positions
    assert _below_horizontal(positions, SA_ARM_CHAINS[0]) == pytest.approx(
        RETAIL_ARM_DEGREES_L, abs=1e-3
    )
    assert _below_horizontal(positions, SA_ARM_CHAINS[1]) == pytest.approx(
        RETAIL_ARM_DEGREES_R, abs=1e-3
    )

    # The elbow-to-wrist segment must be just as straight as the shoulder-to-elbow
    # one, which is what removes the "O" curve. Retail itself carries a 1e-3 degree
    # difference between the two segments, so the tolerance follows that.
    for chain in SA_ARM_CHAINS:
        fore, hand = chain[1], chain[2]
        delta = tuple(positions[hand][axis] - positions[fore][axis] for axis in range(3))
        below = math.degrees(math.atan2(-delta[0], math.hypot(delta[1], delta[2])))
        assert below == pytest.approx(_below_horizontal(positions, chain), abs=5e-3)


@pytest.mark.parametrize("arm_degrees", [36.9, 0.0])
def test_retargeted_arm_bones_carry_pure_plus_x_local_translations(arm_degrees):
    """Forearm and hand local translations become [+length, ~0, ~0] like retail."""
    rig = compute_ped_rig(build_posed_ped_mesh(arm_degrees))
    assert rig.arm_retarget is not None

    for chain in SA_ARM_CHAINS:
        for bone in chain[1:]:
            local = rig.skeleton.local_translations[bone]
            assert local[0] > 0.0, bone
            # Pure +X along the bone, as retail ballas1.dff stores it: the residual
            # is the transpose3 round-off in the parent-space projection, not skew.
            assert abs(local[1]) < 1e-6, bone
            assert abs(local[2]) < 1e-6, bone


def test_retargeted_arm_preserves_the_characters_own_limb_lengths():
    """The shoulder is anchored and every bone keeps its authored length."""
    mesh = build_posed_ped_mesh(36.9)
    before = _retail_rig(mesh)
    after = compute_ped_rig(mesh)
    assert after.arm_retarget is not None

    for chain in SA_ARM_CHAINS:
        # Shoulder pivot is the anchor: it must not move at all.
        upper = chain[0]
        assert after.skeleton.positions[upper] == pytest.approx(
            before.skeleton.positions[upper], abs=1e-12
        )
        for parent, child in zip(chain, chain[1:]):
            p0 = before.skeleton.positions
            p1 = after.skeleton.positions
            length_before = math.sqrt(
                sum((p0[child][axis] - p0[parent][axis]) ** 2 for axis in range(3))
            )
            length_after = math.sqrt(
                sum((p1[child][axis] - p1[parent][axis]) ** 2 for axis in range(3))
            )
            assert length_after == pytest.approx(length_before, abs=1e-12)


def test_retargeted_arm_keeps_exact_joint_continuity():
    """At every joint, the parent's delta lands exactly on the child's target.

    ``v -> (v - src) @ R + dst`` with ``R`` mapping the source bone vector onto
    the retail one makes the parent's map of the child pivot identical to the
    child's own target, so the skin cannot tear at the elbow, wrist or knuckle.
    """
    mesh = build_posed_ped_mesh(36.9)
    before = _retail_rig(mesh)
    after = compute_ped_rig(mesh)
    source = before.skeleton.positions
    target = after.skeleton.positions

    for chain in SA_ARM_CHAINS:
        for parent, child in zip(chain, chain[1:]):
            bone = tuple(
                source[child][axis] - source[parent][axis] for axis in range(3)
            )
            stock = tuple(
                target[child][axis] - target[parent][axis] for axis in range(3)
            )
            rotation = ped_rig_module.rotation_between(bone, stock)
            assert rotation is not None
            moved = ped_rig_module.rotate3(bone, rotation)
            landed = tuple(moved[axis] + target[parent][axis] for axis in range(3))
            assert landed == pytest.approx(target[child], abs=1e-12), (parent, child)


def test_retargeted_arm_leaves_every_non_arm_vertex_and_bone_untouched():
    """Torso, head, legs, clavicles and wings must come through bit-identical."""
    mesh = build_posed_ped_mesh(36.9)
    before = _retail_rig(mesh)
    after = compute_ped_rig(mesh)
    assert after.arm_retarget is not None

    arm_bones = {bone for chain in SA_ARM_CHAINS for bone in chain}
    for index in range(SA_BONE_COUNT):
        if index in arm_bones:
            continue
        assert after.skeleton.positions[index] == before.skeleton.positions[index], index

    touched = 0
    for index, (old, new) in enumerate(zip(before.vertices, after.vertices)):
        bones = {
            bone
            for bone, weight in zip(after.bone_indices[index], after.bone_weights[index])
            if weight > 0.0
        }
        if bones & arm_bones:
            continue
        assert new == old, index
        touched += 1
    assert touched > 0


def test_retargeted_arm_keeps_the_surface_facing_outward():
    """Smooth LBS must not turn the mesh inside out at the shoulder crease."""
    mesh = build_posed_ped_mesh(36.9)
    rig = compute_ped_rig(mesh)
    assert rig.arm_retarget is not None
    assert _outward_fraction(rig.vertices, rig.normals, rig.faces) > 0.99


def test_already_retail_posed_skeleton_is_left_completely_untouched():
    """A rig already at retail's arm angle must not be nudged by float noise."""
    for degrees in (69.725, 68.825, 70.0):
        mesh = build_posed_ped_mesh(degrees, name=f"retail_{degrees}")
        rig = compute_ped_rig(mesh)
        assert rig.arm_retarget is None, degrees
        baseline = _retail_rig(mesh)
        assert rig.vertices == baseline.vertices, degrees
        assert rig.skeleton.positions == baseline.skeleton.positions, degrees


def test_boneless_mesh_is_never_arm_retargeted():
    """The guard needs bone positions, so a boneless mesh keeps the retail rig."""
    mesh = make_grid_mesh("boneless", size=5)
    assert mesh.bone_positions is None
    rig = compute_ped_rig(mesh)
    assert rig.arm_retarget is None
    assert rig.skeleton is SA_SKELETON


def test_rotation_between_maps_one_direction_onto_another():
    """Rodrigues shortest arc is orthonormal, det +1, and actually rotates."""
    cases = (
        ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
        ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        ((0.3, -0.5, 0.81), (-0.7, 0.1, 0.7)),
    )
    for start, end in cases:
        rotation = ped_rig_module.rotation_between(start, end)
        assert rotation is not None
        # ``rotation_between`` normalises internally, so map the unit start onto
        # the unit end.
        unit_start = ped_rig_module._unit3(start)
        unit_end = ped_rig_module._unit3(end)
        rotated = ped_rig_module.rotate3(unit_start, rotation)
        assert rotated == pytest.approx(unit_end, abs=1e-12), (start, end)
        # Orthonormal with a positive determinant: a rotation, never a reflection.
        rows = [rotation[0:3], rotation[3:6], rotation[6:9]]
        for row in rows:
            assert math.sqrt(sum(value * value for value in row)) == pytest.approx(
                1.0, abs=1e-12
            )
        determinant = (
            rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
            - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
            + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
        )
        assert determinant == pytest.approx(1.0, abs=1e-12)


def test_retargeted_ped_still_builds_a_verified_dff(tmp_path):
    """The retargeted rig has to survive the real writer and inspector."""
    mesh = build_posed_ped_mesh(36.9, name="apose_ped")
    dff_path = str(tmp_path / "apose_ped.dff")
    budget = 3 * 1024 * 1024
    size, ratio, _vertices, _triangles, warnings = write_dff_with_budget(
        mesh, dff_path, budget, rigged=True
    )
    assert ratio == pytest.approx(1.0)
    assert warnings == []
    assert size == os.path.getsize(dff_path)
    info = inspect_rw_file(dff_path)
    assert info.errors == []
    assert info.is_gtasa_compatible is True
    assert info.frame_count == 33
    # The rigged writer must have carried the retargeted bind worlds through.
    assert info.vertex_count == mesh.vertex_count


def test_decimate_mesh_simple_preserves_bone_weights_and_metadata():
    mesh = make_grid_mesh("rigged_dense", size=9)
    original_indices = [(index % 32, (index + 1) % 32, 0, 0) for index in range(mesh.vertex_count)]
    original_weights = [(0.25, 0.75, 0.0, 0.0)] * mesh.vertex_count
    mesh.bone_names = ["Root", "Pelvis"]
    mesh.bone_alt_names = ["全ての親", "センター"]
    mesh.bone_parents = [-1, 0]
    mesh.bone_positions = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)]
    mesh.bone_indices = original_indices
    mesh.bone_weights = original_weights
    original_by_vertex = dict(zip(mesh.vertices, original_indices))

    decimated = decimate_mesh_simple(mesh, 0.4)
    assert decimated.vertex_count < mesh.vertex_count
    assert decimated.bone_names == ["Root", "Pelvis"]
    assert decimated.bone_alt_names == ["全ての親", "センター"]
    assert decimated.bone_parents == [-1, 0]
    assert decimated.bone_positions == [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)]
    assert decimated.bone_indices is not None
    assert len(decimated.bone_indices) == decimated.vertex_count
    assert decimated.bone_weights == original_weights[: decimated.vertex_count]
    for vertex, index_row, weight_row in zip(
        decimated.vertices, decimated.bone_indices, decimated.bone_weights
    ):
        assert index_row == original_by_vertex[vertex]
        assert weight_row == pytest.approx((0.25, 0.75, 0.0, 0.0))


def test_estimate_dff_size_bytes_matches_rigged_build_exactly():
    grid = make_grid_mesh("rigged_est", size=5, texture_name="rigged_tex")
    tall = MeshData(
        name="tall_est",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 10.0), (0.0, 0.0, 10.0)],
        normals=[(0.0, -1.0, 0.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (0, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat", texture_name="tall_tex")],
    )
    for mesh in (grid, tall):
        estimated = estimate_dff_size_bytes(mesh, RW_VERSION_GTASA, rigged=True)
        built = len(build_dff_bytes(mesh, RW_VERSION_GTASA, rigged=True))
        assert estimated == built, mesh.name


def _packed_chunks(data: bytes, start: int, end: int):
    pos = start
    limit = min(end, len(data))
    while pos + 12 <= limit:
        chunk_type, chunk_size = struct.unpack_from("<II", data, pos)
        data_start = pos + 12
        data_end = data_start + chunk_size
        if data_end > limit:
            break
        yield chunk_type, data_start, data_end
        pos = data_end


def _assert_samp_skin_layout(data: bytes):
    """Walk a rigged ped DFF and assert the emmet.dff binary contract."""
    root_type, root_size, root_library = struct.unpack_from("<III", data, 0)
    assert root_type == RW_CLUMP
    assert root_library == RW_VERSION_GTASA
    root_end = root_size + 12
    assert root_end == len(data)
    clump_children = list(_packed_chunks(data, 12, root_end))
    assert [entry[0] for entry in clump_children] == [
        RW_STRUCT,
        RW_FRAME_LIST,
        RW_GEOMETRY_LIST,
        RW_ATOMIC,
        RW_EXTENSION,
    ]

    # --- FrameList: 33 frames + HAnimPLG / FrameName extensions -------------
    frame_list_start, frame_list_end = clump_children[1][1], clump_children[1][2]
    frame_children = list(_packed_chunks(data, frame_list_start, frame_list_end))
    assert frame_children[0][0] == RW_STRUCT
    frame_struct_start = frame_children[0][1]
    assert struct.unpack_from("<I", data, frame_struct_start)[0] == 33
    cursor = frame_struct_start + 4
    frame_parents = []
    frame_flags = []
    frame_rotations = []
    local_positions = []
    for _ in range(33):
        matrix = struct.unpack_from("<12f", data, cursor)
        parent, flags = struct.unpack_from("<iI", data, cursor + 48)
        cursor += 56
        frame_parents.append(parent)
        frame_flags.append(flags)
        frame_rotations.append(tuple(matrix[0:9]))
        local_positions.append((matrix[9], matrix[10], matrix[11]))
    assert cursor == frame_children[0][2]
    assert frame_parents[0] == -1
    assert frame_flags[0] == 0x00020003
    assert frame_rotations[0] == pytest.approx(
        (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    )
    assert local_positions[0] == pytest.approx((0.0, 0.0, 0.0))
    frame_worlds = [
        (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    ]
    for index, bone in enumerate(SA_BONES, start=1):
        assert frame_parents[index] == bone.parent_frame
        assert frame_flags[index] == 0x00000003
        local = local_positions[index]
        rotation = frame_rotations[index]
        local_matrix = (
            rotation[0], rotation[1], rotation[2], 0.0,
            rotation[3], rotation[4], rotation[5], 0.0,
            rotation[6], rotation[7], rotation[8], 0.0,
            local[0], local[1], local[2], 1.0,
        )
        # Row vectors: local @ parent, so an offset reaches world space through
        # the parent rotation and the composition is not addition-only.
        frame_worlds.append(tuple(matmul4(local_matrix, frame_worlds[bone.parent_frame])))

    # Root and Pelvis carry the retail cyclic permutation, and the Pelvis local
    # matrix is offset inside it, so the raw frame worlds are not the bind
    # worlds: the Pelvis anchor (frame 2) is what every bind is written against.
    assert frame_rotations[1] == pytest.approx(SA_STOCK_LOCAL_ROTATIONS[0], abs=1e-5)
    assert frame_rotations[2] == pytest.approx(SA_STOCK_LOCAL_ROTATIONS[1], abs=1e-5)

    frame_extensions = frame_children[1:]
    assert len(frame_extensions) == 33
    assert all(entry[0] == RW_EXTENSION for entry in frame_extensions)
    assert frame_extensions[0][1] == frame_extensions[0][2]  # empty root extension

    root_ext = list(_packed_chunks(data, frame_extensions[1][1], frame_extensions[1][2]))
    assert [entry[0] for entry in root_ext] == [RW_HANIM_PLG, RW_FRAME_NAME]
    hanim_start, hanim_end = root_ext[0][1], root_ext[0][2]
    assert hanim_end - hanim_start == 404
    version, node_id, num_nodes, hierarchy_flags, key_frame_size = struct.unpack_from(
        "<IIIII", data, hanim_start
    )
    assert version == RW_HANIM_VERSION == 0x100
    assert node_id == 0
    assert num_nodes == SA_BONE_COUNT == 32
    assert hierarchy_flags == 0
    assert key_frame_size == RW_HANIM_KEYFRAME_SIZE == 36
    for index, bone in enumerate(SA_BONES):
        bone_id, bone_index, node_flags = struct.unpack_from(
            "<iii", data, hanim_start + 20 + 12 * index
        )
        assert bone_id == bone.bone_id
        assert bone_index == index
        assert node_flags == bone.hanim_flags
    root_name = data[root_ext[1][1] : root_ext[1][2]]
    assert root_name == b"Root"
    assert b"\x00" not in root_name

    for frame_index in range(2, 33):
        bone = SA_BONES[frame_index - 1]
        ext = list(
            _packed_chunks(
                data, frame_extensions[frame_index][1], frame_extensions[frame_index][2]
            )
        )
        assert [entry[0] for entry in ext] == [RW_HANIM_PLG, RW_FRAME_NAME]
        h_start, h_end = ext[0][1], ext[0][2]
        assert h_end - h_start == 12
        assert struct.unpack_from("<III", data, h_start) == (
            RW_HANIM_VERSION,
            bone.bone_id,
            0,
        )
        name_bytes = data[ext[1][1] : ext[1][2]]
        assert name_bytes == bone.name.encode("ascii")
        assert b"\x00" not in name_bytes

    # --- Geometry -----------------------------------------------------------
    geometry_list_start, geometry_list_end = clump_children[2][1], clump_children[2][2]
    geo_list_children = list(_packed_chunks(data, geometry_list_start, geometry_list_end))
    assert [entry[0] for entry in geo_list_children] == [RW_STRUCT, RW_GEOMETRY]
    geometry_children = list(
        _packed_chunks(data, geo_list_children[1][1], geo_list_children[1][2])
    )
    assert [entry[0] for entry in geometry_children] == [
        RW_STRUCT,
        RW_MATERIAL_LIST,
        RW_EXTENSION,
    ]
    struct_start, struct_end = geometry_children[0][1], geometry_children[0][2]
    flags, triangle_count, vertex_count, morph_targets = struct.unpack_from(
        "<IIII", data, struct_start
    )
    assert flags == 0x00010036
    assert flags & 0x08 == 0  # no RPGEOMETRYPRELIT
    assert morph_targets == 1
    assert triangle_count > 0
    assert vertex_count > 0
    # Canonical struct size: 40 fixed + 32 per vertex (UV + pos + normal) + 8 per tri.
    assert struct_end - struct_start == 40 + 32 * vertex_count + 8 * triangle_count

    ext_children = list(
        _packed_chunks(data, geometry_children[2][1], geometry_children[2][2])
    )
    assert [entry[0] for entry in ext_children] == [
        RW_BIN_MESH_PLG,
        RW_SKIN_PLG,
        RW_EXTRA_VERT_COLOUR,
    ]

    # --- SkinPLG 0x116 ------------------------------------------------------
    skin_start, skin_end = ext_children[1][1], ext_children[1][2]
    skin = data[skin_start:skin_end]
    num_bones, num_used_bones, max_weights, pad = struct.unpack_from("<BBBB", skin, 0)
    assert num_bones == 32
    assert pad == 0
    assert 1 <= max_weights <= 4
    used_bones = list(skin[4 : 4 + num_used_bones])
    assert used_bones == sorted(set(used_bones))
    position = 4 + num_used_bones
    indices_size = vertex_count * 4
    weights_size = vertex_count * 16
    matrices_size = 32 * 64
    assert position + indices_size + weights_size + matrices_size + 12 == len(skin)
    vertex_indices = skin[position : position + indices_size]
    position += indices_size
    assert all(index < 32 for index in vertex_indices)
    vertex_weights = struct.unpack_from(f"<{vertex_count * 4}f", skin, position)
    position += weights_size
    for vertex in range(vertex_count):
        row = vertex_weights[vertex * 4 : (vertex + 1) * 4]
        assert sum(row) == pytest.approx(1.0, abs=1e-4)
        assert all(weight >= 0.0 for weight in row)
    computed_used = sorted(
        {
            vertex_indices[slot]
            for slot in range(indices_size)
            if vertex_weights[slot] > 0.0
        }
    )
    assert used_bones == computed_used
    assert num_used_bones == len(used_bones)
    matrices = struct.unpack_from(f"<{32 * 16}f", skin, position)
    position += matrices_size
    identity = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    # The Atomic points at the Pelvis (frame 2, asserted below), so SkinPLG is
    # written in Pelvis-bind space and every bind is anchored to that frame, not
    # to the scene root. Frame 2 is therefore the identity anchor itself.
    pelvis_inverse = invert_rigid_matrix(frame_worlds[2])
    for bone_index in range(32):
        matrix = matrices[bone_index * 16 : (bone_index + 1) * 16]
        assert matrix[3] == 0.0
        assert matrix[7] == 0.0
        assert matrix[11] == 0.0
        assert matrix[15] == 0.0
        # Restoring the homogeneous element gives the true rigid inverse, so the
        # Pelvis-anchored frame world and its bind matrix have to cancel out.
        restored = list(matrix)
        restored[15] = 1.0
        anchored = matmul4(frame_worlds[bone_index + 1], pelvis_inverse)
        assert invert_rigid_matrix(restored) == pytest.approx(anchored, abs=1e-5), bone_index
        assert matmul4(anchored, restored) == pytest.approx(identity, abs=1e-4)
    # Root owns no geometry: its bind matrix is the retail padding bind and no
    # vertex may reference it.
    assert 0 not in used_bones
    for slot in range(indices_size):
        if vertex_weights[slot] > 0.0:
            assert vertex_indices[slot] != 0
    assert position + 12 == len(skin)
    assert skin[position:] == b"\x00" * 12

    assert data[ext_children[2][1] : ext_children[2][2]] == b"\x00\x00\x00\x00"

    # --- Atomic + RightToRender (0x116, 1) ----------------------------------
    atomic_children = list(
        _packed_chunks(data, clump_children[3][1], clump_children[3][2])
    )
    assert [entry[0] for entry in atomic_children] == [RW_STRUCT, RW_EXTENSION]
    # Retail ballas1.dff points its Atomic at frame 2, the Pelvis.
    assert struct.unpack_from("<IIII", data, atomic_children[0][1]) == (2, 0, 5, 0)
    right_children = list(
        _packed_chunks(data, atomic_children[1][1], atomic_children[1][2])
    )
    assert [entry[0] for entry in right_children] == [RW_RIGHT_TO_RENDER]
    payload = data[right_children[0][1] : right_children[0][2]]
    assert len(payload) == 8
    assert struct.unpack("<II", payload) == (RW_SKIN_PLG, 1) == (0x116, 1)

    return vertex_count, triangle_count, used_bones


@pytest.mark.usefixtures("no_blender")
def test_samp_skin_pmx_conversion_roundtrip(tmp_path):
    source = tmp_path / "rigged.pmx"
    source.write_bytes(build_pmx_rigged_bytes())
    write_png(str(tmp_path / "skin.png"), 32, 32, (180, 130, 100), mode="RGB")

    result = convert_3d_to_renderware(
        str(source), output_dir=str(tmp_path / "out"), preset="samp_skin"
    )
    assert result.success is True, result.error
    assert result.preset == "samp_skin"
    assert result.max_size_bytes == int(8.0 * 1024 * 1024)
    assert result.within_size_budget is True
    assert result.dff_size_bytes + result.txd_size_bytes <= int(8.0 * 1024 * 1024)

    info = inspect_rw_file(result.dff_path)
    assert info.is_gtasa_compatible is True
    assert info.frame_count == 33
    assert info.errors == []
    assert info.geometry_count == 1
    assert info.atomic_count == 1

    with open(result.dff_path, "rb") as handle:
        data = handle.read()
    vertex_count, triangle_count, used_bones = _assert_samp_skin_layout(data)
    assert vertex_count == 6
    assert triangle_count == 2
    # PMX bones mapped onto SA indices: Pelvis, Spine, Spine1, Neck, Head (the
    # hair bone walks to Head; the negative-index vertex falls back to Head).
    # Root is slot 0 and never weighted: its bind matrix is retail padding.
    assert used_bones == [1, 2, 3, 4, 5]


@pytest.mark.usefixtures("no_blender")
def test_samp_skin_obj_fallback_weights_and_budget(tmp_path):
    texture = write_png(str(tmp_path / "ped_tex.png"), 32, 32, (120, 90, 70), mode="RGB")
    obj_path = tmp_path / "tall_ped.obj"
    obj_path.write_text(
        "\n".join(
            [
                "mtllib tall_ped.mtl",
                "v 0.0 0.0 0.0",
                "v 1.0 0.0 0.0",
                "v 1.0 0.0 20.0",
                "v 0.0 0.0 20.0",
                "vt 0.0 0.0",
                "vt 1.0 0.0",
                "vt 1.0 1.0",
                "vt 0.0 1.0",
                "vn 0.0 -1.0 0.0",
                "usemtl Mat",
                "f 1/1/1 2/2/1 3/3/1",
                "f 1/1/1 3/3/1 4/4/1",
            ]
        ),
        encoding="utf-8",
    )
    with open(tmp_path / "tall_ped.mtl", "w", encoding="utf-8") as handle:
        handle.write("newmtl Mat\n")
        handle.write(f"map_Kd {os.path.basename(texture)}\n")

    result = convert_3d_to_renderware(
        str(obj_path), output_dir=str(tmp_path / "out"), preset="samp_skin"
    )
    assert result.success is True, result.error
    assert result.preset == "samp_skin"
    assert result.max_size_bytes == int(8.0 * 1024 * 1024)
    assert result.within_size_budget is True
    assert result.dff_size_bytes + result.txd_size_bytes <= int(8.0 * 1024 * 1024)
    info = inspect_rw_file(result.dff_path)
    assert info.is_gtasa_compatible is True
    assert info.frame_count == 33
    assert info.errors == []
    with open(result.dff_path, "rb") as handle:
        data = handle.read()
    vertex_count, _triangle_count, used_bones = _assert_samp_skin_layout(data)
    assert vertex_count == 4
    assert used_bones  # fallback weights always reference at least one SA bone

    mesh = parse_obj_file(str(obj_path))
    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    # Up is X in retail Pelvis-bind space, so the 20 unit Z-up OBJ is rescaled
    # onto the retail 1.87 m body with its soles on SA_GROUND_X.
    xs = [vertex[0] for vertex in rig.vertices]
    assert max(xs) - min(xs) == pytest.approx(SA_TARGET_HEIGHT, abs=1e-3)
    assert min(xs) == pytest.approx(SA_GROUND_X, abs=1e-3)
    for indices_row, weights_row in zip(rig.bone_indices, rig.bone_weights):
        assert all(0 <= bone < 32 for bone in indices_row)
        assert sum(weights_row) == pytest.approx(1.0)


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_preset_samp_skin(tmp_path, capsys):
    from janeconverter.cli import main

    source = tmp_path / "cli_ped.pmx"
    source.write_bytes(build_pmx_rigged_bytes())
    write_png(str(tmp_path / "skin.png"), 32, 32, (90, 140, 200), mode="RGB")

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-convert",
            str(source),
            "--rw-output-dir",
            str(tmp_path / "out"),
            "--rw-preset",
            "samp_skin",
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["preset"] == "samp_skin"
    assert payload["success"] is True, payload["error"]
    assert payload["maxSizeBytes"] == int(8.0 * 1024 * 1024)
    info = inspect_rw_file(payload["dffPath"])
    assert info.frame_count == 33
    assert info.errors == []


# --- 11. GTA SA / SA-MP chunk version and material dedup fixes -----------


_CONTAINER_CHUNK_TYPES = frozenset(
    {
        RW_CLUMP,
        RW_FRAME_LIST,
        RW_GEOMETRY_LIST,
        RW_ATOMIC,
        RW_GEOMETRY,
        RW_MATERIAL_LIST,
        RW_MATERIAL,
        RW_TEXTURE,
        RW_EXTENSION,
        RW_TEX_DICTIONARY,
        RW_TEXTURE_NATIVE,
    }
)


def _collect_chunk_headers(data: bytes, start: int, end: int, out: list) -> None:
    """Recursively collect ``(chunk_type, library)`` from every chunk header."""
    pos = start
    limit = min(end, len(data))
    while pos + 12 <= limit:
        chunk_type, chunk_size, library = struct.unpack_from("<III", data, pos)
        data_start = pos + 12
        data_end = data_start + chunk_size
        if data_end > limit:
            break
        out.append((chunk_type, library))
        if chunk_type in _CONTAINER_CHUNK_TYPES:
            _collect_chunk_headers(data, data_start, data_end, out)
        pos = data_end


@pytest.mark.usefixtures("no_blender")
def test_all_written_chunks_carry_a_nonzero_library_version(tmp_path):
    texture = write_png(str(tmp_path / "audit_tex.png"), 32, 32, (20, 40, 60), mode="RGB")
    obj_path = write_obj_with_mtl(str(tmp_path), "audit_static", texture)
    static_result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "static_out")
    )
    assert static_result.success is True, static_result.error

    pmx_path = tmp_path / "audit_rigged.pmx"
    pmx_path.write_bytes(build_pmx_rigged_bytes())
    write_png(str(tmp_path / "skin.png"), 32, 32, (180, 130, 100), mode="RGB")
    rigged_result = convert_3d_to_renderware(
        str(pmx_path), output_dir=str(tmp_path / "rigged_out"), preset="samp_skin"
    )
    assert rigged_result.success is True, rigged_result.error

    targets = {
        "static_dff": static_result.dff_path,
        "samp_skin_dff": rigged_result.dff_path,
        "static_txd": static_result.txd_path,
        "samp_skin_txd": rigged_result.txd_path,
    }
    for label, path in targets.items():
        with open(path, "rb") as handle:
            data = handle.read()
        headers: list[tuple[int, int]] = []
        _collect_chunk_headers(data, 0, len(data), headers)
        assert headers, label
        zero_chunks = [chunk_type for chunk_type, library in headers if library == 0]
        assert zero_chunks == [], f"{label} emitted zero library chunks: {zero_chunks}"


@pytest.mark.parametrize(
    "mode,expected",
    [("RGB", RASTER_565), ("RGBA", RASTER_4444)],
)
def test_compressed_txd_writes_the_dxt_raster_format(tmp_path, mode, expected):
    image = Image.new("RGB", (64, 64), (30, 90, 200))
    if mode == "RGBA":
        alpha = Image.new("L", (64, 64), 255)
        alpha.paste(40, (0, 0, 64, 32))
        image = image.convert("RGBA")
        image.putalpha(alpha)
    path = str(tmp_path / f"raster_{mode}.txd")
    write_txd_with_budget([(f"raster_{mode}", image)], path, 1 << 20)
    with open(path, "rb") as handle:
        data = handle.read()
    start, _end = native_texture_struct_bounds(data)
    raster_format = struct.unpack_from("<I", data, start + 72)[0]
    assert (raster_format & ~RASTER_FORMAT_MIPMAP) == expected
    assert data[start + 76 : start + 80] == (b"DXT5" if mode == "RGBA" else b"DXT1")


@pytest.mark.usefixtures("no_blender")
def test_output_stem_is_capped_for_img_directory_entries(tmp_path):
    texture = write_png(str(tmp_path / "tex.png"), 16, 16, (60, 120, 180), mode="RGB")
    long_stem = "Remielle-White-NoHandChestCollision"
    obj_path = write_obj_with_mtl(str(tmp_path), long_stem, texture)
    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    dff_name = os.path.basename(result.dff_path)
    txd_name = os.path.basename(result.txd_path)
    assert len(dff_name) <= 23
    assert len(txd_name) <= 23
    assert len(os.path.splitext(dff_name)[0]) <= 19
    assert len(os.path.splitext(txd_name)[0]) <= 19
    assert dff_name.endswith(".dff")
    assert txd_name.endswith(".txd")

    short_obj = write_obj_with_mtl(str(tmp_path), "short", texture)
    short_result = convert_3d_to_renderware(
        short_obj, output_dir=str(tmp_path / "short_out")
    )
    assert short_result.success is True, short_result.error
    assert os.path.basename(short_result.dff_path) == "short.dff"
    assert os.path.basename(short_result.txd_path) == "short.txd"


def _write_multi_material_obj(
    directory: str,
    stem: str,
    material_specs: list[tuple[str, str, str]],
) -> str:
    """Write a quad strip with one quad per ``(name, map_kd, kd)`` spec."""
    obj_path = os.path.join(directory, f"{stem}.obj")
    mtl_path = os.path.join(directory, f"{stem}.mtl")
    with open(mtl_path, "w", encoding="utf-8") as handle:
        for name, texture, kd in material_specs:
            handle.write(f"newmtl {name}\n")
            if kd:
                handle.write(f"Kd {kd}\n")
            if texture:
                handle.write(f"map_Kd {texture}\n")

    count = len(material_specs)
    lines = [f"mtllib {stem}.mtl"]
    for column in range(count + 1):
        u = column / float(max(count, 1))
        lines.append(f"v {column:.4f} 0.0 0.0")
        lines.append(f"v {column:.4f} 0.0 1.0")
        lines.append(f"vt {u:.4f} 0.0")
        lines.append(f"vt {u:.4f} 1.0")
    lines.append("vn 0.0 1.0 0.0")
    for index, (name, _texture, _kd) in enumerate(material_specs):
        bottom_left = 2 * index + 1
        top_left = bottom_left + 1
        bottom_right = bottom_left + 2
        top_right = bottom_left + 3
        lines.append(f"usemtl {name}")
        lines.append(
            f"f {bottom_left}/{bottom_left}/1 {top_left}/{top_left}/1 "
            f"{top_right}/{top_right}/1"
        )
        lines.append(
            f"f {bottom_left}/{bottom_left}/1 {top_right}/{top_right}/1 "
            f"{bottom_right}/{bottom_right}/1"
        )
    with open(obj_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return obj_path


def _find_bin_mesh_plg_payloads(data: bytes) -> list[bytes]:
    """Return the payload bytes of every BinMeshPLG chunk in a static DFF."""
    root_size = struct.unpack_from("<I", data, 4)[0]
    found: list[bytes] = []

    def walk(start: int, end: int) -> None:
        for chunk_type, data_start, data_end in _packed_chunks(data, start, end):
            if chunk_type == RW_BIN_MESH_PLG:
                found.append(data[data_start:data_end])
            elif chunk_type in (RW_GEOMETRY_LIST, RW_GEOMETRY, RW_EXTENSION):
                walk(data_start, data_end)

    walk(12, root_size + 12)
    return found


@pytest.mark.usefixtures("no_blender")
def test_shared_textures_and_identical_materials_are_deduplicated(tmp_path):
    tex_a = write_png(str(tmp_path / "shared_a.png"), 32, 32, (180, 40, 90), mode="RGB")
    tex_b = write_png(str(tmp_path / "shared_b.png"), 32, 32, (40, 90, 180), mode="RGB")
    specs = []
    for index in range(10):
        texture = tex_a if index % 2 == 0 else tex_b
        specs.append((f"Mat{index}", os.path.basename(texture), "0.80 0.80 0.80"))
    obj_path = _write_multi_material_obj(str(tmp_path), "shared", specs)

    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.verified is True
    assert result.texture_count == 2

    txd_info = inspect_rw_file(result.txd_path)
    assert txd_info.errors == []
    assert len(txd_info.textures) == 2
    assert len(set(txd_info.texture_names)) == 2

    dff_info = inspect_rw_file(result.dff_path)
    assert dff_info.errors == []
    assert dff_info.is_gtasa_compatible is True
    assert len(dff_info.material_names) == 2
    assert sorted(dff_info.material_names) == sorted(txd_info.texture_names)

    with open(result.dff_path, "rb") as handle:
        data = handle.read()
    start, _end = material_list_struct_bounds(data)
    assert struct.unpack_from("<I", data, start)[0] == 2
    split_counts = [
        struct.unpack_from("<I", payload, 4)[0]
        for payload in _find_bin_mesh_plg_payloads(data)
    ]
    assert split_counts == [2]

    verdict = verify_rw_pair(result.dff_path, result.txd_path, result.max_size_bytes)
    assert verdict["verified"] is True
    assert verdict["errors"] == []


@pytest.mark.usefixtures("no_blender")
def test_consolidation_keeps_distinct_colors_and_textures(tmp_path):
    write_png(str(tmp_path / "same.png"), 32, 32, (30, 120, 210), mode="RGB")
    specs = [
        ("MatA", "same.png", "0.20 0.40 0.60"),
        ("MatB", "same.png", "0.90 0.10 0.10"),
    ]
    obj_path = _write_multi_material_obj(str(tmp_path), "distinct", specs)
    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.texture_count == 1
    assert len(inspect_rw_file(result.txd_path).textures) == 1
    dff_info = inspect_rw_file(result.dff_path)
    assert dff_info.errors == []
    assert len(dff_info.material_names) == 2


@pytest.mark.usefixtures("no_blender")
def test_untextured_materials_share_one_swatch_per_color(tmp_path):
    specs = [
        ("RedA", "", "0.80 0.10 0.10"),
        ("RedB", "", "0.80 0.10 0.10"),
        ("BlueA", "", "0.10 0.10 0.80"),
        ("BlueB", "", "0.10 0.10 0.80"),
    ]
    obj_path = _write_multi_material_obj(str(tmp_path), "swatches", specs)
    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.texture_count == 2
    assert len(inspect_rw_file(result.txd_path).textures) == 2
    dff_info = inspect_rw_file(result.dff_path)
    assert dff_info.errors == []
    assert len(dff_info.material_names) == 2


# --- 12. OBJ / MTL encoding, comment and option regressions ---------------

_OBJ_TRIANGLE = "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\n"


def _write_text_file(path: str, text: str, encoding: str = "utf-8", bom: str = "") -> str:
    """Write ``text`` with an optional UTF-16 byte order mark."""
    payload = text.encode(encoding)
    if bom == "utf-16-le":
        payload = b"\xff\xfe" + payload
    elif bom == "utf-16-be":
        payload = b"\xfe\xff" + payload
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(payload)
    return path


def _write_obj_with_mtl_lines(
    directory: str, stem: str, mtl_text: str, material_name: str = "Mat"
) -> str:
    """Write a single-triangle .obj plus a .mtl whose body is ``mtl_text``."""
    obj_path = os.path.join(directory, f"{stem}.obj")
    _write_text_file(os.path.join(directory, f"{stem}.mtl"), mtl_text)
    _write_text_file(
        obj_path,
        f"mtllib {stem}.mtl\n{_OBJ_TRIANGLE}usemtl {material_name}\nf 1/1 2/2 3/3\n",
    )
    return obj_path


def _touch_file(path: str, payload: bytes = b"stub image bytes") -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(payload)
    return path


@pytest.mark.parametrize(
    "encoding,bom",
    [
        ("utf-16-le", "utf-16-le"),
        ("utf-16-be", "utf-16-be"),
        ("utf-16-le", ""),
    ],
    ids=["utf16le-bom", "utf16be-bom", "utf16le-bomless"],
)
def test_obj_and_mtl_utf16_encodings_parse(tmp_path, encoding, bom):
    """MMD tooling and text editors save OBJ/MTL as UTF-16, with or without a BOM."""
    obj_text = f"mtllib wide.mtl\n{_OBJ_TRIANGLE}usemtl Mat\nf 1/1 2/2 3/3\n"
    mtl_text = "newmtl Mat\nKd 0.50 0.25 0.10\nmap_Kd 丁.png\n"
    _write_text_file(str(tmp_path / "wide.obj"), obj_text, encoding=encoding, bom=bom)
    _write_text_file(str(tmp_path / "wide.mtl"), mtl_text, encoding=encoding, bom=bom)

    mesh = parse_obj_file(str(tmp_path / "wide.obj"))
    assert mesh.vertex_count == 3
    assert mesh.triangle_count == 1
    assert mesh.materials[0].name == "Mat"
    assert mesh.materials[0].texture_path == "丁.png"
    assert mesh.materials[0].texture_name == "丁"


def test_mtl_mixed_utf8_and_cp932_lines_decode_independently(tmp_path):
    """One file can carry UTF-8 Japanese names and CP932 texture names."""
    obj_path = tmp_path / "mixed.obj"
    obj_path.write_text(
        "mtllib mixed.mtl\n" + _OBJ_TRIANGLE + "usemtl マテリアル\nf 1/1 2/2 3/3\n",
        encoding="utf-8",
    )
    raw_mtl = (
        b"newmtl "
        + "マテリアル".encode("utf-8")
        + b"\nKd 0.50 0.25 0.10\nmap_Kd "
        + "顔.png".encode("cp932")
        + b"\n"
    )
    (tmp_path / "mixed.mtl").write_bytes(raw_mtl)

    mesh = parse_obj_file(str(obj_path))
    assert mesh.materials[0].name == "マテリアル"
    assert mesh.materials[0].texture_path == "顔.png"
    assert mesh.materials[0].texture_name == "顔"


def test_inline_comments_survive_and_hash_in_filenames_is_preserved(tmp_path):
    """A ``#`` opens a comment only at the head or after whitespace, never in a name."""
    mtl_text = (
        "newmtl MatA # trailing comment\n"
        "Kd 0.50 0.50 0.50 # colour comment\n"
        "map_Kd face#1.png # texture comment\n"
        "newmtl MatB # trailing comment\n"
        'map_Kd "face #1.png" # quoted name keeps its hash\n'
    )
    obj_text = (
        "# leading comment\n"
        "mtllib hash.mtl # library comment\n"
        + _OBJ_TRIANGLE
        + "usemtl MatA # material comment\n"
        + "f 1/1 2/2 3/3 # face comment\n"
        + "usemtl MatB # material comment\n"
        + "f 1/1 2/2 3/3\n"
    )
    _write_text_file(str(tmp_path / "hash.mtl"), mtl_text)
    obj_path = _write_text_file(str(tmp_path / "hash.obj"), obj_text)

    mesh = parse_obj_file(obj_path)
    assert [(m.name, m.texture_path) for m in mesh.materials] == [
        ("MatA", "face#1.png"),
        ("MatB", "face #1.png"),
    ]


@pytest.mark.parametrize(
    "map_line,expected",
    [
        ('map_Kd -o 0 0 0 "my face.png"', "my face.png"),
        ("map_Kd -s 1 1 1 my face.png", "my face.png"),
        ('map_Kd "my face.png"', "my face.png"),
        ("map_Kd my face.png", "my face.png"),
    ],
    ids=["offset-option", "scale-option", "quoted", "bare-spaces"],
)
def test_map_kd_skips_wavefront_options_and_keeps_spaces(tmp_path, map_line, expected):
    mtl_text = f"newmtl Mat\nKd 0.5 0.5 0.5\n{map_line}\n"
    obj_path = _write_obj_with_mtl_lines(str(tmp_path), "opts", mtl_text)
    mesh = parse_obj_file(obj_path)
    assert mesh.materials[0].texture_path == expected
    assert mesh.materials[0].texture_name == "my face"


def test_option_only_map_kd_is_ignored_and_map_ka_stands_in(tmp_path):
    mtl_text = (
        "newmtl Mat\n"
        "Kd 0.5 0.5 0.5\n"
        "map_Kd -o 0 0 0 # no filename after the options\n"
        "map_Ka ambient.png\n"
    )
    obj_path = _write_obj_with_mtl_lines(str(tmp_path), "opt_only", mtl_text)
    mesh = parse_obj_file(obj_path)
    assert mesh.materials[0].texture_path == "ambient.png"
    assert mesh.materials[0].texture_name == "ambient"


@pytest.mark.parametrize(
    "map_line", ["map_Ka ambient.png", "map_d mask.png"], ids=["map_ka", "map_d"]
)
def test_ambient_and_opacity_maps_fall_back_when_map_kd_is_absent(tmp_path, map_line):
    mtl_text = f"newmtl Mat\nKd 0.5 0.5 0.5\n{map_line}\n"
    obj_path = _write_obj_with_mtl_lines(str(tmp_path), "fallback", mtl_text)
    mesh = parse_obj_file(obj_path)
    expected = map_line.split()[-1]
    assert mesh.materials[0].texture_path == expected


@pytest.mark.parametrize(
    "opacity_line,expected_alpha",
    [("d -halo 0.5", 128), ("d 0.4", 102), ("Tr 0.25", 191)],
    ids=["d-halo", "d-plain", "tr"],
)
def test_opacity_from_d_halo_and_tr(tmp_path, opacity_line, expected_alpha):
    mtl_text = f"newmtl Mat\nKd 0.5 0.5 0.5\n{opacity_line}\n"
    obj_path = _write_obj_with_mtl_lines(str(tmp_path), "alpha", mtl_text)
    mesh = parse_obj_file(obj_path)
    assert mesh.materials[0].color[:3] == (128, 128, 128)
    assert mesh.materials[0].color[3] == expected_alpha


def test_mtllib_backslash_reference_and_mtl_relative_texture(tmp_path):
    """``mtllib sub\\char.mtl`` resolves and its ``map_Kd sub/tex.png`` follows the MTL."""
    model_dir = tmp_path / "model"
    (model_dir / "sub").mkdir(parents=True)
    _write_text_file(
        str(model_dir / "sub" / "char.mtl"),
        "newmtl Mat\nKd 0.5 0.5 0.5\nmap_Kd tex.png\n",
    )
    texture = _touch_file(str(model_dir / "sub" / "tex.png"))
    obj_path = str(model_dir / "char.obj")
    _write_text_file(
        obj_path,
        "mtllib sub\\char.mtl\n" + _OBJ_TRIANGLE + "usemtl Mat\nf 1/1 2/2 3/3\n",
    )

    mesh = parse_obj_file(obj_path)
    assert mesh.materials[0].texture_path == os.path.abspath(texture)
    assert mesh.materials[0].texture_name == "tex"


def test_mtllib_letter_case_mismatch_resolves(tmp_path):
    (tmp_path / "Materials").mkdir()
    _write_text_file(
        str(tmp_path / "Materials" / "Char.Mtl"),
        "newmtl Mat\nKd 0.5 0.5 0.5\nmap_Kd tex_case.png\n",
    )
    texture = _touch_file(str(tmp_path / "Materials" / "tex_case.png"))
    obj_path = str(tmp_path / "case.obj")
    _write_text_file(
        obj_path,
        "mtllib materials/char.mtl\n" + _OBJ_TRIANGLE + "usemtl Mat\nf 1/1 2/2 3/3\n",
    )

    mesh = parse_obj_file(obj_path)
    # The stored spelling wins over the reference spelling on case-insensitive
    # filesystems, where both spellings report as existing files.
    assert os.path.isfile(mesh.materials[0].texture_path)
    assert mesh.materials[0].texture_path == os.path.abspath(texture)


def test_obj_stem_mtl_is_the_fallback_when_mtllib_is_missing(tmp_path):
    _write_text_file(
        str(tmp_path / "stem.mtl"),
        "newmtl Mat\nKd 0.5 0.5 0.5\nmap_Kd stem_tex.png\n",
    )
    obj_path = str(tmp_path / "stem.obj")
    _write_text_file(
        obj_path,
        "mtllib missing_library.mtl\n" + _OBJ_TRIANGLE + "usemtl Mat\nf 1/1 2/2 3/3\n",
    )

    mesh = parse_obj_file(obj_path)
    assert mesh.materials[0].texture_path == "stem_tex.png"
    assert mesh.materials[0].texture_name == "stem_tex"


# --- 13. PMX / PMD texture reference regressions --------------------------


def _pmx_bytes(texture_raw: bytes, local_name: bytes, universal_name: bytes) -> bytes:
    """Minimal PMX 2.0 with parameterised texture path and material names."""
    out = bytearray()
    out += b"PMX "
    out += struct.pack("<f", 2.0)
    out += struct.pack("<B", 8)
    out += bytes((1, 0, 2, 1, 1, 1, 1, 1))
    for text in ("pmx_probe", "pmx_probe", "comment", "comment"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw

    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 1.0), (0.0, 0.0, 1.0)]
    out += struct.pack("<i", len(positions))
    for position in positions:
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", 0.0, 0.0)
        out += struct.pack("<B", 0)  # BDEF1
        out += struct.pack("<B", 0)  # bone index
        out += struct.pack("<f", 1.0)  # edge scale

    indices = [0, 1, 2, 0, 2, 3]
    out += struct.pack("<i", len(indices))
    out += struct.pack("<6H", *indices)

    out += struct.pack("<i", 1)
    out += struct.pack("<i", len(texture_raw)) + texture_raw

    out += struct.pack("<i", 1)
    for text in (local_name, universal_name):
        out += struct.pack("<i", len(text)) + text
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)  # diffuse
    out += struct.pack("<3f", 0.0, 0.0, 0.0)  # specular
    out += struct.pack("<f", 5.0)  # specularity
    out += struct.pack("<3f", 0.5, 0.5, 0.5)  # ambient
    out += struct.pack("<B", 0)  # draw flags
    out += struct.pack("<4f", 0.0, 0.0, 0.0, 1.0)  # edge colour
    out += struct.pack("<f", 1.0)  # edge size
    out += struct.pack("<b", 0)  # texture index
    out += struct.pack("<b", -1)  # environment texture
    out += struct.pack("<B", 0)  # environment blend mode
    out += struct.pack("<B", 1) + struct.pack("<B", 0)  # shared toon slot
    memo = b"memo"
    out += struct.pack("<i", len(memo)) + memo
    out += struct.pack("<i", len(indices))
    return bytes(out)


def _pmd_bytes(texture_field: bytes) -> bytes:
    """Minimal PMD 1.0 whose 20 byte texture field is ``texture_field``."""
    out = bytearray()
    out += b"Pmd"
    out += struct.pack("<f", 1.0)
    out += b"pmd_probe".ljust(20, b"\x00")
    out += b"comment".ljust(256, b"\x00")

    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)]
    out += struct.pack("<I", len(positions))
    for position in positions:
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", 0.0, 0.0)
        out += b"\x00" * 6

    out += struct.pack("<I", 3)
    out += struct.pack("<3H", 0, 1, 2)

    out += struct.pack("<I", 1)
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)  # diffuse
    out += struct.pack("<3f", 0.0, 0.0, 0.0)  # specular
    out += struct.pack("<f", 5.0)  # specularity
    out += struct.pack("<3f", 0.5, 0.5, 0.5)  # ambient
    out += b"\x00"  # toon index
    out += b"\x00"  # edge flag
    out += struct.pack("<I", 3)  # face count
    out += texture_field.ljust(20, b"\x00")
    return bytes(out)


def test_pmx_nul_padded_texture_path_is_stripped():
    mesh = parse_pmx_bytes(_pmx_bytes(b"face.png\x00\x00", b"local_mat", b"universal_mat"))
    material = mesh.materials[0]
    assert material.texture_path == "face.png"
    assert material.texture_name == "face"
    assert material.name == "local_mat"


def test_pmx_empty_local_name_falls_back_to_universal_name():
    mesh = parse_pmx_bytes(_pmx_bytes(b"face.png", b"", b"universal_mat"))
    assert mesh.materials[0].name == "universal_mat"


@pytest.mark.parametrize(
    "texture_field,expected_path",
    [
        (b"face.bmp*toon.sph", "face.bmp"),
        (b"toon.spa*face.bmp", "face.bmp"),
        (b"*toon.sph", ""),
    ],
    ids=["diffuse-first", "sphere-first", "sphere-only"],
)
def test_pmd_texture_field_splits_diffuse_from_sphere_map(tmp_path, texture_field, expected_path):
    pmd_path = str(tmp_path / "pmd_probe.pmd")
    with open(pmd_path, "wb") as handle:
        handle.write(_pmd_bytes(texture_field))

    mesh = parse_pmd_file(pmd_path)
    assert mesh.materials[0].texture_path == expected_path
    expected_name = os.path.splitext(expected_path)[0] if expected_path else ""
    assert mesh.materials[0].texture_name == expected_name


# --- 13b. PMX 2.0 bone tail and material toon reference spec --------------

_PMX_SIGNED_INDEX = {1: "<b", 2: "<h", 4: "<i"}


def _pmx_spec_bytes(
    texture_index_size: int,
    toon_refs: list[int],
    bone_tail_flags: list[int],
) -> bytes:
    """PMX 2.0 covering both legal encodings of the bone tail and material toon.

    ``bone_tail_flags`` drives the per-bone ``0x0001`` bit: set means the
    connection target is a bone index, clear means a 12 byte Vec3 offset.
    ``toon_refs`` drives each material's toon byte: ``0`` means a texture table
    index, ``1`` means a built-in shared toon read as a single byte.
    """
    pack_index = _PMX_SIGNED_INDEX[texture_index_size]
    out = bytearray()
    out += b"PMX "
    out += struct.pack("<f", 2.0)
    out += struct.pack("<B", 8)
    # encoding=utf8, no extra vec4, vertex=1, texture=N, material=1, bone=1
    out += bytes((1, 0, 1, texture_index_size, 1, 1, 1, 1))
    for text in ("spec_probe", "spec_probe", "comment", "comment"):
        raw = text.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw

    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)]
    out += struct.pack("<i", len(positions))
    for position in positions:
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", 0.0, 0.0)
        out += struct.pack("<B", 0)  # BDEF1
        out += struct.pack("<b", 0)  # bone index
        out += struct.pack("<f", 1.0)  # edge scale

    indices = [0, 1, 2]
    out += struct.pack("<i", len(indices))
    out += bytes(indices)  # vertex index width is 1 here

    textures = ("alpha.png", "beta.png")
    out += struct.pack("<i", len(textures))
    for texture in textures:
        raw = texture.encode("utf-8")
        out += struct.pack("<i", len(raw)) + raw

    out += struct.pack("<i", len(toon_refs))
    for slot, toon_reference in enumerate(toon_refs):
        for _ in range(2):  # local + universal material name
            raw = f"mat_{slot}".encode("utf-8")
            out += struct.pack("<i", len(raw)) + raw
        out += struct.pack("<4f", 1.0, 1.0, 1.0, 1.0)  # diffuse
        out += struct.pack("<3f", 0.0, 0.0, 0.0)  # specular
        out += struct.pack("<f", 0.0)  # specularity
        out += struct.pack("<3f", 0.0, 0.0, 0.0)  # ambient
        out += struct.pack("<B", 0)  # draw flags
        out += struct.pack("<4f", 0.0, 0.0, 0.0, 1.0)  # edge colour
        out += struct.pack("<f", 1.0)  # edge size
        # Alternate the diffuse texture so a width desync also breaks the path.
        out += struct.pack(pack_index, slot % len(textures))
        out += struct.pack(pack_index, -1)  # environment texture
        out += struct.pack("<B", 0)  # environment blend mode
        out += struct.pack("<b", toon_reference)
        if toon_reference == 0:
            out += struct.pack(pack_index, 1)  # toon texture table index
        else:
            out += struct.pack("<b", toon_reference)  # built-in shared toon
        memo = b"memo"
        out += struct.pack("<i", len(memo)) + memo
        out += struct.pack("<i", 0)  # this material owns no indices

    out += struct.pack("<i", len(bone_tail_flags))
    for slot, flags in enumerate(bone_tail_flags):
        for text in (f"bone_{slot}", f"Bone{slot}"):
            raw = text.encode("utf-8")
            out += struct.pack("<i", len(raw)) + raw
        out += struct.pack("<3f", 0.0, float(slot) * 0.25, 0.0)
        out += struct.pack("<b", slot - 1)  # parent index, -1 for the root
        out += struct.pack("<i", 0)  # deform layer
        out += struct.pack("<H", flags)
        if flags & 0x0001:
            out += struct.pack("<b", -1)  # tail bone index
        else:
            out += struct.pack("<3f", 0.0, 1.0, 0.0)  # 12 byte tail offset
    return bytes(out)


def test_pmx_bone_tail_flag_selects_index_or_vec3():
    """0x0001 set reads a bone index; clear reads a 12 byte Vec3 offset."""
    payload = _pmx_spec_bytes(
        texture_index_size=1,
        toon_refs=[1],
        bone_tail_flags=[0x0001, 0x0000, 0x0001, 0x0000, 0x0001],
    )
    mesh = parse_pmx_bytes(payload)

    assert mesh.bone_names == ["bone_0", "bone_1", "bone_2", "bone_3", "bone_4"]
    assert mesh.bone_alt_names == ["Bone0", "Bone1", "Bone2", "Bone3", "Bone4"]
    assert mesh.bone_parents == [-1, 0, 1, 2, 3]
    assert mesh.bone_positions == pytest.approx(
        [(0.0, 0.0, 0.0), (0.0, 0.25, 0.0), (0.0, 0.5, 0.0), (0.0, 0.75, 0.0), (0.0, 1.0, 0.0)]
    )


def test_pmx_material_toon_reference_width_keeps_bone_table_in_sync():
    """toon 0 is a full texture index; toon 1 is a single shared toon byte."""
    payload = _pmx_spec_bytes(
        texture_index_size=2,
        toon_refs=[0, 1, 0, 1],
        bone_tail_flags=[0x0001, 0x0000, 0x0001],
    )
    mesh = parse_pmx_bytes(payload)

    assert [material.name for material in mesh.materials] == [
        "mat_0",
        "mat_1",
        "mat_2",
        "mat_3",
    ]
    # Texture index width is honoured, so the alternating paths survive.
    assert [material.texture_path for material in mesh.materials] == [
        "alpha.png",
        "beta.png",
        "alpha.png",
        "beta.png",
    ]
    # Bones still read cleanly after the material block, proving no desync.
    assert mesh.bone_names == ["bone_0", "bone_1", "bone_2"]
    assert mesh.bone_parents == [-1, 0, 1]
    assert mesh.bone_positions[2] == pytest.approx((0.0, 0.5, 0.0))
    # And the geometry landed intact too.
    assert mesh.vertex_count == 3
    assert mesh.triangle_count == 1


def test_pmx_inherit_flag_reads_payload_but_modifier_0x0080_does_not():
    """0x0300 carries a bone index plus a weight; 0x0080 is payload-free."""
    def build(first_flags: int, second_flags: int) -> bytes:
        out = _pmx_spec_bytes(texture_index_size=1, toon_refs=[1], bone_tail_flags=[])
        out = bytearray(out)
        # Drop the empty bone count (4 bytes) and rewrite a two bone table.
        out = out[:-4]
        out += struct.pack("<i", 2)
        for slot, flags in enumerate((first_flags, second_flags)):
            for text in (f"bone_{slot}", f"Bone{slot}"):
                raw = text.encode("utf-8")
                out += struct.pack("<i", len(raw)) + raw
            out += struct.pack("<3f", 0.0, float(slot), 0.0)
            out += struct.pack("<b", slot - 1)
            out += struct.pack("<i", 0)
            out += struct.pack("<H", flags)
            if flags & 0x0001:
                out += struct.pack("<b", -1)
            else:
                out += struct.pack("<3f", 0.0, 1.0, 0.0)
            if flags & 0x0300:
                out += struct.pack("<b", -1) + struct.pack("<f", 0.5)
        return bytes(out)

    inherited = parse_pmx_bytes(build(0x0001 | 0x0100, 0x0000))
    assert inherited.bone_names == ["bone_0", "bone_1"]
    assert inherited.bone_parents == [-1, 0]

    modified = parse_pmx_bytes(build(0x0001 | 0x0080, 0x0000))
    assert modified.bone_names == ["bone_0", "bone_1"]
    assert modified.bone_parents == [-1, 0]


# --- 14. texture resolution and decoding regressions ----------------------


@pytest.mark.parametrize(
    "reference",
    [r"C:\Users\artist\model\Face.png", r"\\server\share\model\Face.png"],
    ids=["windows-drive", "windows-unc"],
)
def test_foreign_absolute_texture_reference_falls_back_to_local_image(tmp_path, reference):
    base = str(tmp_path / "model")
    os.makedirs(base)
    local = _touch_file(os.path.join(base, "Face.png"))

    resolved = converter_module._resolve_source_path(reference, base)
    assert resolved == os.path.abspath(local)


def test_parent_sibling_and_nested_texture_directories_resolve(tmp_path):
    model = str(tmp_path / "sib" / "model")
    os.makedirs(model)
    sibling = _touch_file(str(tmp_path / "sib" / "tex" / "Face.png"))
    assert converter_module._resolve_source_path("../tex/Face.png", model) == os.path.abspath(
        sibling
    )

    nested_model = str(tmp_path / "nested" / "model")
    os.makedirs(nested_model)
    nested = _touch_file(os.path.join(nested_model, "tex", "sub", "Face.png"))
    assert converter_module._resolve_source_path(
        "tex/sub/Face.png", nested_model
    ) == os.path.abspath(nested)


@pytest.mark.parametrize(
    "on_disk", ["cp437", "cp932", "latin1"], ids=["cp437-name", "cp932-name", "latin1-name"]
)
def test_mojibake_texture_filename_resolves_in_both_directions(tmp_path, on_disk):
    """A Japanese zip unzipped on Linux turns CP932 bytes into CP437/Latin-1 mojibake."""
    japanese = "顔"
    raw = japanese.encode("cp932")
    spellings = {
        "cp437": (raw.decode("cp437") + ".png", japanese + ".png"),
        "latin1": (raw.decode("latin-1") + ".png", japanese + ".png"),
        "cp932": (japanese + ".png", raw.decode("cp437") + ".png"),
    }
    on_disk_name, reference = spellings[on_disk]
    base = str(tmp_path / on_disk)
    os.makedirs(base)
    path = _touch_file(os.path.join(base, on_disk_name))

    assert converter_module._resolve_source_path(reference, base) == os.path.abspath(path)


def test_mojibake_variants_cover_latin1_and_cp437_repairs():
    raw = "顔.png".encode("cp932")
    variants = converter_module._mojibake_variants("顔.png")
    assert raw.decode("cp437") in variants
    assert raw.decode("latin-1") in variants


@pytest.mark.parametrize("on_disk", ["nfd", "nfc"], ids=["nfd-on-disk", "nfc-on-disk"])
def test_unicode_normalisation_mismatch_resolves(tmp_path, on_disk):
    import unicodedata

    nfc = "é.png"
    nfd = unicodedata.normalize("NFD", "é") + ".png"
    base = str(tmp_path / on_disk)
    os.makedirs(base)
    on_disk_name, reference = (nfd, nfc) if on_disk == "nfd" else (nfc, nfd)
    path = _touch_file(os.path.join(base, on_disk_name))

    assert converter_module._resolve_source_path(reference, base) == os.path.abspath(path)


def test_extension_fallback_resolves_images_but_never_sphere_or_text_files(tmp_path):
    good = str(tmp_path / "good")
    os.makedirs(good)
    png = _touch_file(os.path.join(good, "Face.png"))
    assert converter_module._resolve_source_path("Face.bmp", good) == os.path.abspath(png)

    other = str(tmp_path / "sphere_only")
    os.makedirs(other)
    _touch_file(os.path.join(other, "Face.sph"))
    _touch_file(os.path.join(other, "Face.txt"))
    assert converter_module._resolve_source_path("Face.bmp", other) == ""


def test_wide_16bit_png_scales_to_mid_grey(tmp_path):
    path = str(tmp_path / "wide.png")
    Image.new("I;16", (8, 8), 32768).save(path)

    image = converter_module._load_texture_image(path)
    assert image is not None
    assert image.mode == "RGBA"
    pixel = image.getpixel((0, 0))
    assert 120 <= pixel[0] <= 136
    assert pixel[:3] != (255, 255, 255)
    assert pixel[3] == 255


def _triangle_mesh(materials, used_slots=None):
    slots = range(len(materials)) if used_slots is None else used_slots
    return MeshData(
        name="probe",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2, slot) for slot in slots],
        materials=list(materials),
    )


def test_texture_decode_error_warning_differs_from_missing_file_warning(tmp_path):
    base = str(tmp_path)
    _touch_file(os.path.join(base, "broken.png"), b"definitely not a png" * 4)
    mesh = _triangle_mesh(
        [
            MeshMaterial(name="broken", texture_path="broken.png", color=(200, 10, 10, 255)),
            MeshMaterial(name="gone", texture_path="gone.png", color=(10, 200, 10, 255)),
        ]
    )

    textures, warnings = converter_module._build_texture_set(mesh, base)
    assert len(textures) == 2
    decode_notes = [note for note in warnings if "could not be decoded" in note]
    missing_notes = [note for note in warnings if "no texture image on disk for" in note]
    assert len(decode_notes) == 1
    assert len(missing_notes) == 1

    resolved = os.path.abspath(os.path.join(base, "broken.png"))
    assert repr(resolved) in decode_notes[0]
    assert "'gone.png'" in missing_notes[0]
    assert "no texture image on disk" not in decode_notes[0]
    assert "could not be decoded" not in missing_notes[0]


def test_unreferenced_material_slots_are_skipped_by_the_texture_set(tmp_path):
    base = str(tmp_path)
    live = write_png(os.path.join(base, "live.png"), 8, 8, (10, 120, 20), mode="RGB")
    mesh = _triangle_mesh(
        [
            MeshMaterial(name="live", texture_name="live", texture_path=live),
            MeshMaterial(name="dead", texture_name="dead", texture_path="dead.png"),
        ],
        used_slots=(0,),
    )

    textures, warnings = converter_module._build_texture_set(mesh, base)
    assert [name for name, _image in textures] == ["live"]
    # The dead slot still aliases a real dictionary entry, so the DFF cannot
    # reference a texture the TXD does not hold.
    assert mesh.materials[1].texture_name == "live"
    assert not any("dead" in note for note in warnings)


def test_missing_texture_folder_is_reported_first_with_a_count_and_examples(tmp_path):
    base = str(tmp_path)
    mesh = _triangle_mesh(
        [
            MeshMaterial(name="face", texture_path="tex/Face.png", color=(200, 10, 10, 255)),
            MeshMaterial(name="body", texture_path="tex/Body.png", color=(10, 200, 10, 255)),
        ]
    )

    textures, warnings = converter_module._build_texture_set(mesh, base)
    assert len(textures) == 2
    assert warnings[0].startswith("Missing texture folder(s): 'tex/'")
    assert "2 referenced texture file(s) not found" in warnings[0]
    assert "'tex/Face.png'" in warnings[0]
    assert "'tex/Body.png'" in warnings[0]
    assert "64x64 fallback colour swatches" in warnings[0]
    # The per-material swatch notes still follow the summary.
    assert any("no texture image on disk for" in note for note in warnings[1:])


def test_missing_bare_texture_file_is_reported_first(tmp_path):
    base = str(tmp_path)
    mesh = _triangle_mesh(
        [MeshMaterial(name="face", texture_path="Face.png", color=(120, 30, 200, 255))]
    )

    textures, warnings = converter_module._build_texture_set(mesh, base)
    assert len(textures) == 1
    assert warnings[0].startswith("Missing texture file(s) on disk:")
    assert "1 referenced image(s) not found" in warnings[0]
    assert "'Face.png'" in warnings[0]
    assert "fallback colour swatches" in warnings[0]
    assert not any(note.startswith("Missing texture folder") for note in warnings)


def test_present_textures_emit_no_missing_texture_warning(tmp_path):
    base = str(tmp_path)
    face = write_png(os.path.join(base, "Face.png"), 8, 8, (10, 120, 20), mode="RGB")
    body = write_png(os.path.join(base, "Body.png"), 8, 8, (20, 40, 200), mode="RGB")
    mesh = _triangle_mesh(
        [
            MeshMaterial(name="face", texture_path="Face.png", color=(200, 10, 10, 255)),
            MeshMaterial(name="body", texture_path=body, color=(10, 200, 10, 255)),
        ]
    )

    textures, warnings = converter_module._build_texture_set(mesh, base)
    assert len(textures) == 2
    assert not any(note.startswith("Missing texture folder") for note in warnings)
    assert not any(note.startswith("Missing texture file") for note in warnings)
    assert not any("every texture was synthesized" in note for note in warnings)
    assert face != body


def test_sanitize_rw_name_keeps_numeric_suffixes_and_strips_image_extensions():

    assert sanitize_rw_name("tex.001") == "tex.001"
    assert sanitize_rw_name("tex.002") == "tex.002"
    assert sanitize_rw_name("tex.0001") == "tex.0001"
    assert sanitize_rw_name("material.001.png") == "material.001"
    assert sanitize_rw_name("Face.PNG") == "Face"
    assert sanitize_rw_name("face.sph") == "face"
    assert sanitize_rw_name("face.spa") == "face"
    assert sanitize_rw_name(r"C:\models\face#1.png") == "face_1"


# --- 15. decimation and dynamic budget regressions ------------------------


def _lofted_humanoid(rings=220, segments=100, height=1.0, radius_ratio=0.056):
    """A tall lofted tube, the elongated surface class that used to undershoot."""
    vertices: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    normals: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []
    for ring in range(rings):
        z = height * ring / (rings - 1)
        radius = radius_ratio * height * (1.0 + 0.15 * math.sin(3.0 * z))
        for segment in range(segments):
            angle = 2.0 * math.pi * segment / segments
            vertices.append((radius * math.cos(angle), radius * math.sin(angle), z))
            uvs.append((segment / segments, ring / (rings - 1)))
            normals.append((math.cos(angle), math.sin(angle), 0.0))
    for ring in range(rings - 1):
        for segment in range(segments):
            a = ring * segments + segment
            b = ring * segments + (segment + 1) % segments
            c = a + segments
            d = b + segments
            faces.append((a, b, c, 0))
            faces.append((b, d, c, 0))
    return MeshData(
        name="body",
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=[MeshMaterial(name="skin", texture_name="skin")],
    )


def _mesh_surface_ratio(mesh: MeshData) -> float:
    """Triangle area divided by the squared bounding-box extent."""
    area = 0.0
    for v0, v1, v2, *_rest in mesh.faces:
        ax, ay, az = mesh.vertices[v0]
        bx, by, bz = mesh.vertices[v1]
        cx, cy, cz = mesh.vertices[v2]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        area += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
    xs = [vertex[0] for vertex in mesh.vertices]
    ys = [vertex[1] for vertex in mesh.vertices]
    zs = [vertex[2] for vertex in mesh.vertices]
    extent = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))
    return area / (extent * extent)


def test_tall_rigged_mesh_decimation_stays_near_the_byte_budget(tmp_path):
    """A tall humanoid must not collapse to a fraction of the requested geometry."""
    mesh = _lofted_humanoid()
    assert mesh.vertex_count >= 20000
    assert 0.30 <= _mesh_surface_ratio(mesh) <= 0.45

    full_size = estimate_dff_size_bytes(mesh, rigged=True)
    cap = int(full_size * 0.72)
    dff_path = str(tmp_path / "tall.dff")
    size, achieved_ratio, vertex_count, _triangles, warnings = write_dff_with_budget(
        mesh, dff_path, cap, rigged=True
    )

    assert size == os.path.getsize(dff_path)
    assert size <= cap
    # The climb-back pass fills the budget instead of stopping at 25-35 percent.
    assert size >= cap * 0.80
    assert achieved_ratio >= 0.5
    assert vertex_count >= int(mesh.vertex_count * 0.5)
    assert warnings == []

    info = inspect_rw_file(dff_path)
    assert info.is_gtasa_compatible is True
    assert info.errors == []
    assert info.frame_count == 33


@pytest.mark.usefixtures("no_blender")
def test_convert_samp_skin_keeps_full_resolution_texture(tmp_path):
    mesh = _lofted_humanoid(rings=160, segments=110, radius_ratio=0.20)
    obj_path = str(tmp_path / "ped.obj")
    with open(obj_path, "w", encoding="utf-8") as handle:
        handle.write("mtllib ped.mtl\n")
        for vertex in mesh.vertices:
            handle.write(f"v {vertex[0]:.6f} {vertex[1]:.6f} {vertex[2]:.6f}\n")
        for uv in mesh.uvs:
            handle.write(f"vt {uv[0]:.6f} {uv[1]:.6f}\n")
        for normal in mesh.normals:
            handle.write(f"vn {normal[0]:.6f} {normal[1]:.6f} {normal[2]:.6f}\n")
        handle.write("usemtl Mat\n")
        for v0, v1, v2, _material in mesh.faces:
            handle.write(
                f"f {v0 + 1}/{v0 + 1}/{v0 + 1} {v1 + 1}/{v1 + 1}/{v1 + 1} "
                f"{v2 + 1}/{v2 + 1}/{v2 + 1}\n"
            )
    with open(str(tmp_path / "ped.mtl"), "w", encoding="utf-8") as handle:
        handle.write("newmtl Mat\nKd 0.80 0.40 0.30\nmap_Kd ped_skin.png\n")
    write_png(str(tmp_path / "ped_skin.png"), 1024, 1024, (120, 90, 70), mode="RGB")

    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), preset="samp_skin", max_size_mb=8.0
    )
    assert result.success is True, result.error
    assert result.verified is True
    assert result.within_size_budget is True
    assert result.max_size_bytes == int(8.0 * 1024 * 1024)
    assert result.dff_size_bytes + result.txd_size_bytes > 1536 * 1024
    assert result.decimation_ratio == pytest.approx(1.0)
    assert not any("swatch" in note for note in result.warnings)
    assert result.texture_max_dim == 1024

    txd_info = inspect_rw_file(result.txd_path)
    assert txd_info.errors == []
    assert [(texture.width, texture.height, texture.d3d_format) for texture in txd_info.textures] == [
        (1024, 1024, "DXT1")
    ]
    assert inspect_rw_file(result.dff_path).errors == []


@pytest.mark.usefixtures("no_blender")
def test_convert_gives_unused_txd_budget_to_a_dense_mesh(tmp_path):
    """A small texture must not reserve the 45 percent a full texture set needs."""
    texture = write_png(str(tmp_path / "tiny.png"), 8, 8, (10, 200, 30), mode="RGB")
    obj_path = _write_grid_obj_with_mtl(str(tmp_path), "alloc", texture, size=56)

    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), max_size_mb=0.3125
    )
    _assert_conversion(result)
    budget = result.max_size_bytes
    assert budget == int(0.3125 * 1024 * 1024)
    # A flat 45/55 split would cap the mesh near 55 percent and decimate it.
    assert result.decimation_ratio == pytest.approx(1.0)
    assert result.vertex_count == 56 * 56
    assert result.dff_size_bytes >= budget * 0.65
    assert result.txd_size_bytes < budget * 0.01


def _translucent_detail(size: int, seed: int = 0) -> Image.Image:
    """A 1024 RGBA image with alpha, so its rung costs the DXT5 block rate."""
    image = Image.new("RGBA", (size, size), (120 + seed % 32, 90, 70, 200))
    pixels = image.load()
    for y in range(0, size, 4):
        for x in range(0, size, 4):
            pixels[x, y] = ((90 + seed * 13) % 256, 140, 200, 60)
    return image


def _assert_ladder_reserve_keeps_full_mesh(textures, mesh, budget_bytes):
    """The pair-level invariant the ladder-aware reserve exists to protect."""
    from janeconverter.renderware.txd_writer import estimate_txd_size_bytes

    full_dff = estimate_dff_size_bytes(mesh)
    top_rung = estimate_txd_size_bytes(
        textures, max_dim=1024, compress=True, generate_mipmaps=True
    )
    # The premise: the 1024 rung cannot be afforded, so the old 45 percent
    # clamp reserved megabytes the dictionary could never spend.
    assert top_rung > int(budget_bytes * 0.45)
    assert full_dff + top_rung > budget_bytes

    reserve = converter_module._plan_txd_reserve(
        textures, budget_bytes, mesh, RW_VERSION_GTASA, False
    )
    ladder = (1024, 512, 256, 128, 64)
    feasible = next(
        estimate
        for dim in ladder
        for mipmaps in (True, False)
        for estimate in [
            estimate_txd_size_bytes(
                textures, max_dim=dim, compress=True, generate_mipmaps=mipmaps
            )
        ]
        if estimate <= int(budget_bytes * 0.45)
    )
    # The reserve never exceeds what the dictionary can really be written at.
    assert reserve <= feasible + 4096
    # And it is strictly smaller than the old flat 45 percent clamp, which is
    # exactly what frees the bytes that let the un-decimated mesh fit.
    assert reserve < int(budget_bytes * 0.45)
    assert budget_bytes - reserve >= full_dff
    return reserve, full_dff


@pytest.mark.usefixtures("no_blender")
def test_convert_reserves_txd_from_the_ladder_rung_actually_written(tmp_path):
    """A 1024 TXD over 45 percent must not steal the bytes a 512 rung leaves.

    Nine 1024x1024 alpha textures cost ~12.6 MB at the 1024 rung, far above the
    45 percent share of an 8 MB budget, so the writer stops at 512 for ~3.1 MB.
    Clamping the *1024* estimate to 45 percent reserved 3.6 MB for a rung the
    ladder never reaches, which pushed ``dff_cap`` to 4.61 MB and forced a
    64,009 vertex mesh to decimate even though the full mesh plus the 512 rung
    fits in 8 MB. The reserve now comes from the rung the dictionary is really
    written at, so the mesh keeps every vertex.
    """
    images = [_translucent_detail(1024, seed) for seed in range(9)]
    for index, image in enumerate(images):
        image.save(str(tmp_path / f"detail_{index}.png"))

    mesh = make_grid_mesh("ladder", size=253)
    mesh.materials = [
        MeshMaterial(name=f"Mat{i}", texture_name=f"detail_{i}") for i in range(9)
    ]
    mesh.faces = [
        (v0, v1, v2, (v0 + v1) % 9) for v0, v1, v2, _material in mesh.faces
    ]

    budget = 8 * 1024 * 1024
    textures = [(f"detail_{i}", images[i]) for i in range(9)]
    reserve, full_dff = _assert_ladder_reserve_keeps_full_mesh(textures, mesh, budget)
    # The discriminating premise: the old reserve decimated, this one does not.
    assert full_dff > budget - int(budget * 0.45)
    assert full_dff <= budget - reserve

    obj_path = str(tmp_path / "ladder.obj")
    with open(obj_path, "w", encoding="utf-8") as handle:
        handle.write("mtllib ladder.mtl\n")
        for vertex in mesh.vertices:
            handle.write(f"v {vertex[0]:.6f} {vertex[1]:.6f} {vertex[2]:.6f}\n")
        for uv in mesh.uvs:
            handle.write(f"vt {uv[0]:.6f} {uv[1]:.6f}\n")
        for normal in mesh.normals:
            handle.write(f"vn {normal[0]:.6f} {normal[1]:.6f} {normal[2]:.6f}\n")
        for slot in range(9):
            handle.write(f"usemtl Mat{slot}\n")
            for v0, v1, v2, material in mesh.faces:
                if material != slot:
                    continue
                handle.write(
                    f"f {v0 + 1}/{v0 + 1}/{v0 + 1} {v1 + 1}/{v1 + 1}/{v1 + 1} "
                    f"{v2 + 1}/{v2 + 1}/{v2 + 1}\n"
                )
    with open(str(tmp_path / "ladder.mtl"), "w", encoding="utf-8") as handle:
        for slot in range(9):
            handle.write(
                f"newmtl Mat{slot}\nKd 0.5 0.5 0.5\nmap_Kd detail_{slot}.png\n"
            )

    result = convert_3d_to_renderware(
        obj_path, output_dir=str(tmp_path / "out"), max_size_mb=8.0
    )
    assert result.success is True, result.error
    assert result.verified is True
    assert result.within_size_budget is True
    # The whole point: no decimation, because the mesh and the rung both fit.
    assert result.decimation_ratio == pytest.approx(1.0)
    assert result.vertex_count == mesh.vertex_count
    assert result.texture_count == 9
    # The ladder really does stop at 512: the 1024 rung is unaffordable with and
    # without mips, which is what makes the reserve come from the 512 estimate.
    assert result.texture_max_dim == 512
    assert result.txd_size_bytes <= reserve
    assert result.dff_size_bytes == full_dff
    assert result.dff_size_bytes + result.txd_size_bytes <= budget


def test_decimate_mesh_simple_preserves_uv_seams_before_collapsing_them():
    """A UV-split mesh must reach the requested ratio without welding seams.

    An MMD ped skin carries one vertex per ``(position, uv)`` pair, so a
    position-only weld cannot express any ratio between 100 percent and the
    ~49 percent position count: a request for 85 percent collapsed straight to
    49 percent and smeared every texture seam. Clustering on the shared
    position plus quantised UV lattice lands near the request instead.
    """
    size = 40
    base: list[tuple[float, float, float]] = []
    base_uv: list[tuple[float, float]] = []
    for row in range(size):
        for column in range(size):
            u = column / (size - 1)
            v = row / (size - 1)
            base.append((u * 4.0, 0.0, v * 4.0))
            base_uv.append((u, v))

    vertices: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    normals: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []
    offset = 0
    for copy in range(2):
        vertices.extend(base)
        for u, v in base_uv:
            uvs.append(((u + copy * 0.5) % 1.0, v))
        normals.extend([(0.0, 1.0, 0.0)] * len(base))
        for row in range(size - 1):
            for column in range(size - 1):
                a = offset + row * size + column
                b = a + 1
                c = a + size
                d = c + 1
                faces.append((a, c, b, 0))
                faces.append((b, c, d, 0))
        offset += len(base)

    mesh = MeshData(
        name="uv_split",
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=[MeshMaterial(name="Mat", texture_name="t")],
    )
    raw_count = mesh.vertex_count
    position_count = len(set(mesh.vertices))
    assert position_count * 1.5 < raw_count, "the fixture must carry real UV splits"

    def seam_count(candidate: MeshData) -> int:
        """Positions that still carry more than one UV, i.e. a live seam."""
        by_position: dict[tuple, set] = {}
        for vertex, uv in zip(candidate.vertices, candidate.uvs):
            by_position.setdefault(vertex, set()).add(uv)
        return sum(1 for seen in by_position.values() if len(seen) > 1)

    input_seams = seam_count(mesh)

    for requested in (0.90, 0.85):
        result = decimate_mesh_simple(mesh, requested)
        achieved = result.vertex_count / raw_count
        # Near the request, not the ~49 percent position-only cliff.
        assert achieved >= requested - 0.08, (requested, achieved)
        assert achieved <= requested + 0.01, (requested, achieved)
        assert result.vertex_count > position_count
        # Most seams survive, because the ratio leaves room for them.
        assert seam_count(result) >= input_seams * 0.5
        assert result.triangle_count > 0
        for face in result.faces:
            assert all(0 <= face[index] < result.vertex_count for index in range(3))

    # A ratio near or below the position count still yields a usable mesh.
    harsh = decimate_mesh_simple(mesh, 0.15)
    assert 0 < harsh.vertex_count < position_count
    assert harsh.triangle_count > 0

    # And the result stays deterministic for the new lattice search.
    assert decimate_mesh_simple(mesh, 0.85) == decimate_mesh_simple(mesh, 0.85)


def test_build_dff_bytes_rigged_does_not_mutate_the_callers_mesh():
    """A rigged build normalises weights locally, never through the caller.

    ``build_dff_bytes(mesh, rigged=True)`` used to call ``build_sa_ped_rig``,
    which rewrote ``mesh.bone_indices`` and ``mesh.bone_weights`` in place and
    replaced the vertices whenever it fitted the mesh. A second build, or any
    post-hoc inspection of the caller's MeshData, then saw remapped indices and
    normalised weights that the original PMX never contained.
    """
    rigged = MeshData(
        name="pure_rig",
        vertices=[
            (0.0, 0.0, 0.0),
            (0.2, 0.0, 0.0),
            (0.2, 0.0, 0.9),
            (0.0, 0.0, 0.9),
        ],
        normals=[(0.0, -1.0, 0.0)] * 4,
        uvs=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
        faces=[(0, 1, 2, 0), (0, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat", texture_name="t")],
        bone_names=["Root", "センター", "上半身"],
        bone_alt_names=["全ての親", "センター", "上半身"],
        bone_parents=[-1, 0, 1],
        bone_positions=[(0.0, 0.0, 0.0)] * 3,
        # Unnormalised weights on a PMX bone index that needs remapping, so any
        # in-place normalisation or remap would be unmistakable.
        bone_indices=[(0, 1, 0, 0), (1, 2, 0, 0), (2, 0, 0, 0), (0, 1, 2, 0)],
        bone_weights=[(3.0, 1.0, 0.0, 0.0)] * 4,
    )
    indices_before = copy.deepcopy(rigged.bone_indices)
    weights_before = copy.deepcopy(rigged.bone_weights)
    vertices_before = copy.deepcopy(rigged.vertices)
    normals_before = copy.deepcopy(rigged.normals)

    first = build_dff_bytes(rigged, RW_VERSION_GTASA, rigged=True)
    second = build_dff_bytes(rigged, RW_VERSION_GTASA, rigged=True)

    assert rigged.bone_indices == indices_before
    assert rigged.bone_weights == weights_before
    assert rigged.vertices == vertices_before
    assert rigged.normals == normals_before
    # Pure and repeatable: the same bytes every time, and a real clump.
    assert first == second
    assert len(first) > 1000
    assert estimate_dff_size_bytes(rigged, RW_VERSION_GTASA, rigged=True) == len(first)


# --- 16. Blender extractor helper regressions -----------------------------


class _FakeLink:
    def __init__(self, from_node, to_socket, to_node):
        self.from_node = from_node
        self.to_socket = to_socket
        self.to_node = to_node


class _FakeSocket:
    def __init__(self, name):
        self.name = name
        self.links = []
        self.default_value = (0.5, 0.5, 0.5, 1.0)


class _FakeNode:
    def __init__(self, bl_idname, name="", type_name="", inputs=None, image=None, node_tree=None):
        self.bl_idname = bl_idname
        self.type = type_name
        self.name = name
        self.inputs = list(inputs or [])
        self.outputs = []
        self.image = image
        self.node_tree = node_tree

    def as_pointer(self):
        return id(self)


class _FakeTree:
    def __init__(self, nodes):
        self.nodes = list(nodes)

    def as_pointer(self):
        return id(self)


class _FakeMaterial:
    def __init__(self, tree):
        self.node_tree = tree


def _fake_image_node(name):
    return _FakeNode("ShaderNodeTexImage", name=name, image=object())


def _fake_link(source, target_socket, target_node):
    """Wire ``source`` into ``target_socket`` and register the output link."""
    output = _FakeSocket("Color")
    source.outputs.append(output)
    link = _FakeLink(source, target_socket, target_node)
    output.links.append(link)
    target_socket.links.append(link)


def test_is_principled_matches_bl_idname_and_type():
    from types import SimpleNamespace

    from janeconverter.renderware import blender_script

    def node(bl_idname, type_name):
        return SimpleNamespace(bl_idname=bl_idname, type=type_name)

    assert blender_script._is_principled(node("ShaderNodeBsdfPrincipled", "BSDF_PRINCIPLED"))
    assert blender_script._is_principled(node("ShaderNodeBsdfPrincipled", "SOMETHING_ELSE"))
    assert blender_script._is_principled(node("ShaderNodeBsdfDiffuse", "BSDF_PRINCIPLED"))
    assert not blender_script._is_principled(node("ShaderNodeBsdfDiffuse", "BSDF_DIFFUSE"))


def test_find_texture_node_walks_through_mix_and_skips_the_normal_map():
    from janeconverter.renderware import blender_script

    diffuse = _fake_image_node("diffuse")
    normal_image = _fake_image_node("normal")
    mix = _FakeNode(
        "ShaderNodeMixRGB",
        inputs=[_FakeSocket("Color1"), _FakeSocket("Color2"), _FakeSocket("Fac")],
    )
    _fake_link(diffuse, mix.inputs[0], mix)
    normal_map = _FakeNode("ShaderNodeNormalMap", inputs=[_FakeSocket("Color")])
    _fake_link(normal_image, normal_map.inputs[0], normal_map)

    base_color = _FakeSocket("Base Color")
    normal_socket = _FakeSocket("Normal")
    _fake_link(mix, base_color, None)
    normal_socket.links.append(_FakeLink(normal_map, normal_socket, None))
    principled = _FakeNode(
        "ShaderNodeBsdfPrincipled",
        type_name="BSDF_PRINCIPLED",
        inputs=[base_color, normal_socket],
    )
    material = _FakeMaterial(_FakeTree([principled, mix, diffuse, normal_map, normal_image]))

    assert blender_script._find_texture_node(material) is diffuse


def test_find_texture_node_descends_into_a_shader_group():
    from janeconverter.renderware import blender_script

    group_image = _fake_image_node("group_diffuse")
    group_base = _FakeSocket("Base Color")
    _fake_link(group_image, group_base, None)
    group_principled = _FakeNode(
        "ShaderNodeBsdfPrincipled", type_name="BSDF_PRINCIPLED", inputs=[group_base]
    )
    group = _FakeNode(
        "ShaderNodeGroup", name="mmd_group", node_tree=_FakeTree([group_principled, group_image])
    )
    outer_principled = _FakeNode(
        "ShaderNodeBsdfPrincipled",
        type_name="BSDF_PRINCIPLED",
        inputs=[_FakeSocket("Base Color")],
    )
    material = _FakeMaterial(_FakeTree([outer_principled, group]))

    assert blender_script._find_texture_node(material) is group_image


def test_find_texture_node_falls_back_past_a_toon_map():
    from janeconverter.renderware import blender_script

    toon_image = _fake_image_node("toon")
    toon_socket = _FakeSocket("Toon")
    toon_link = _FakeLink(toon_image, toon_socket, None)
    toon_socket.links.append(toon_link)
    toon_output = _FakeSocket("Color")
    toon_image.outputs.append(toon_output)
    toon_output.links.append(toon_link)

    loose_diffuse = _fake_image_node("loose_diffuse")
    principled = _FakeNode(
        "ShaderNodeBsdfPrincipled",
        type_name="BSDF_PRINCIPLED",
        inputs=[_FakeSocket("Base Color"), toon_socket],
    )
    material = _FakeMaterial(_FakeTree([loose_diffuse, principled]))

    assert blender_script._find_texture_node(material) is loose_diffuse


class _FakeSaveImage:
    def __init__(self, name, filepath="", fail=False):
        self.name = name
        self.filepath = filepath
        self.filepath_raw = ""
        self.file_format = ""
        self.fail = fail

    def as_pointer(self):
        return id(self)

    def save(self):
        if self.fail:
            raise RuntimeError("cannot write the texture")
        with open(self.filepath_raw, "wb") as handle:
            handle.write(b"png-bytes")


def _fake_bpy():
    from types import SimpleNamespace

    return SimpleNamespace(path=SimpleNamespace(abspath=lambda path: path))


def test_save_texture_disambiguates_colliding_stems(tmp_path):
    from janeconverter.renderware import blender_script

    tex_dir = str(tmp_path / "textures")
    used: dict = {}
    first = _FakeSaveImage("Skin.png")
    second = _FakeSaveImage("Skin.png")

    first_path = blender_script._save_texture(_fake_bpy(), first, tex_dir, used)
    second_path = blender_script._save_texture(_fake_bpy(), second, tex_dir, used)

    assert os.path.basename(first_path) == "Skin.png"
    assert os.path.basename(second_path) == "Skin_1.png"
    assert first_path != second_path
    assert os.path.isfile(first_path)
    assert os.path.isfile(second_path)


def test_save_texture_falls_back_to_the_source_path_when_saving_fails(tmp_path):
    from janeconverter.renderware import blender_script

    source = _touch_file(str(tmp_path / "source" / "original.tga"), b"tga-bytes")
    image = _FakeSaveImage("Broken.png", filepath=source, fail=True)

    written = blender_script._save_texture(_fake_bpy(), image, str(tmp_path / "textures"), {})
    assert written == os.path.abspath(source)
    assert os.path.isfile(written)


# --- 17. Packaged extractor staging (.src -> .py) -------------------------


EXTRACTOR_SOURCE_TEXT = "import sys\nprint('blender extractor stand-in')\n"


def _fake_frozen_bundle(tmp_path, with_python_source: bool = False):
    """A ``JaneConverterEngine/_internal`` tree as PyInstaller lays it out.

    Returns ``(engine_root, staged_source_path)``. The packaged runtime carries
    the extractor as ``blender_script.src``; ``with_python_source`` additionally
    writes a ``.py`` so the resolution order can be proven.
    """
    engine = tmp_path / "JaneConverterEngine"
    renderware = engine / "_internal" / "janeconverter" / "renderware"
    renderware.mkdir(parents=True)
    staged = renderware / "blender_script.src"
    staged.write_text(EXTRACTOR_SOURCE_TEXT, encoding="utf-8")
    if with_python_source:
        staged = renderware / "blender_script.py"
        staged.write_text(EXTRACTOR_SOURCE_TEXT, encoding="utf-8")
    return engine, staged


def _simulate_frozen_runtime(monkeypatch, engine) -> None:
    """Make the engine look like a running PyInstaller onedir binary."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(engine / "_internal"), raising=False)
    monkeypatch.setattr(sys, "executable", str(engine / "JaneConverterEngine.exe"), raising=False)


def test_frozen_build_resolves_the_staged_extractor_source(tmp_path, monkeypatch):
    from janeconverter.renderware import blender_script

    engine, staged = _fake_frozen_bundle(tmp_path)
    _simulate_frozen_runtime(monkeypatch, engine)

    assert staged.suffix == ".src"
    assert not list(engine.rglob("*.py")), "the packaged runtime must ship no Python source"
    assert blender_script.get_blender_script_path() == os.path.abspath(str(staged))


def test_frozen_build_prefers_a_present_python_source(tmp_path, monkeypatch):
    from janeconverter.renderware import blender_script

    engine, staged = _fake_frozen_bundle(tmp_path, with_python_source=True)
    _simulate_frozen_runtime(monkeypatch, engine)

    renderware = engine / "_internal" / "janeconverter" / "renderware"
    assert (renderware / "blender_script.src").is_file()
    assert blender_script.get_blender_script_path() == os.path.abspath(str(staged))


def test_editable_extractor_is_used_without_staging(tmp_path):
    from janeconverter.renderware import blender_script

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    script = blender_script.materialize_blender_script(str(work_dir))

    assert script.lower().endswith(".py")
    assert os.path.isfile(script)
    assert os.path.dirname(os.path.abspath(script)) != os.path.abspath(str(work_dir))
    assert not (work_dir / "blender_script.py").exists()


def test_blender_extraction_materializes_the_staged_extractor(tmp_path, monkeypatch):
    """A frozen build hands Blender a real .py copied out of the staged .src."""
    from janeconverter.renderware import blender_script

    engine, staged = _fake_frozen_bundle(tmp_path)
    _simulate_frozen_runtime(monkeypatch, engine)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    payload = {
        "name": "materialized",
        "vertices": [[0, 0, 0], [1, 0, 0], [1, 0, 1]],
        "normals": [[0, 1, 0]] * 3,
        "uvs": [[0, 0], [1, 0], [1, 1]],
        "faces": [[0, 1, 2, 0]],
        "materials": [{"name": "Mat", "texture_name": "", "texture_path": "", "color": [1, 1, 1, 1]}],
    }
    seen: list = []

    def _runner(argv, timeout=None):
        seen.append(list(argv))
        script = argv[argv.index("--python") + 1]
        # Blender only ever receives a real .py copy inside the work directory.
        assert os.path.isfile(script)
        assert script == os.path.join(str(work_dir), "blender_script.py")
        with open(script, "r", encoding="utf-8") as handle:
            assert handle.read() == EXTRACTOR_SOURCE_TEXT
        out_json = argv[argv.index("--out-json") + 1]
        os.makedirs(os.path.dirname(out_json), exist_ok=True)
        with open(out_json, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        return 0, "", "blender_script.py: extracted 3 verts / 1 tri"

    monkeypatch.setattr(converter_module, "run_subprocess_binary", _runner)

    result = converter_module._run_blender_extraction(
        "blender", str(tmp_path / "scene.glb"), str(work_dir)
    )

    assert result["name"] == "materialized"
    assert seen and seen[0][:3] == ["blender", "--background", "--factory-startup"]
    materialized = work_dir / "blender_script.py"
    assert materialized.is_file()
    assert materialized.read_text(encoding="utf-8") == EXTRACTOR_SOURCE_TEXT
    assert blender_script.get_blender_script_path() == os.path.abspath(str(staged))


# --- 12. folder and .zip archive inputs -----------------------------------


def _build_stored_zip(entries) -> bytes:
    """A stored (uncompressed) zip whose member names stay raw bytes.

    ``zipfile`` always flags a non-ASCII name as UTF-8, so a real CP932
    archive (Japanese Windows tools never set that flag) cannot be produced
    with it. Writing the headers by hand keeps the exact bytes and leaves the
    general purpose flag clear, which is what the CP932 repair path reads.
    """
    local_parts: list[bytes] = []
    central_parts: list[bytes] = []
    offset = 0
    for raw_name, payload in entries:
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        header = struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50, 20, 0, 0, 0, 0, crc, len(payload), len(payload),
            len(raw_name), 0,
        )
        local_parts.append(header + raw_name + payload)
        central_parts.append(
            struct.pack(
                "<IHHHHHHIIIHHHHHII",
                0x02014B50, 20, 20, 0, 0, 0, 0, crc, len(payload), len(payload),
                len(raw_name), 0, 0, 0, 0, 0, offset,
            )
            + raw_name
        )
        offset += len(header) + len(raw_name) + len(payload)
    central = b"".join(central_parts)
    body = b"".join(local_parts)
    end = struct.pack(
        "<IHHHHIIH",
        0x06054B50, 0, 0, len(entries), len(entries), len(central), len(body), 0,
    )
    return body + central + end


def _write_zip(path, entries) -> str:
    with open(path, "wb") as handle:
        handle.write(_build_stored_zip(entries))
    return path


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_archive_with_pmx_and_texture(tmp_path):
    """A .zip of an MMD model converts straight from the archive."""
    texture = write_png(str(tmp_path / "Face.png"), 64, 64, (200, 90, 60), mode="RGB")
    with open(texture, "rb") as handle:
        texture_bytes = handle.read()

    archive = _write_zip(
        str(tmp_path / "Model-Pack.zip"),
        [
            (b"model/Model-Pack.pmx", build_pmx_bytes("tex/Face.png")),
            (b"model/tex/Face.png", texture_bytes),
        ],
    )

    result = convert_3d_to_renderware(archive)

    _assert_conversion(result)
    # The pair lands beside the archive, not inside the extracted scratch copy.
    assert os.path.dirname(result.dff_path) == str(tmp_path)
    assert os.path.dirname(result.txd_path) == str(tmp_path)
    assert os.path.basename(result.dff_path) == "Model-Pack.dff"
    assert os.path.basename(result.txd_path) == "Model-Pack.txd"

    # The real 64x64 PNG was packed, so no colour swatch was synthesised.
    assert result.texture_count == 1
    assert not any("swatch" in note for note in result.warnings), result.warnings
    assert not any("Missing texture" in note for note in result.warnings), result.warnings
    written = inspect_rw_file(result.txd_path)
    assert len(written.textures) == 1
    assert written.textures[0].width == 64
    assert written.textures[0].height == 64


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_archive_with_cp932_member_names(tmp_path):
    """A Shift-JIS zip header (no UTF-8 flag) still resolves Japanese names."""
    texture = write_png(str(tmp_path / "kao.png"), 32, 32, (40, 160, 90), mode="RGB")
    with open(texture, "rb") as handle:
        texture_bytes = handle.read()

    # The PMX body itself is UTF-8 (globals[0] == 1); only the zip headers are
    # CP932, which is exactly what a Japanese Windows archiver produces.
    archive = _write_zip(
        str(tmp_path / "MMD.zip"),
        [
            ("モデル.pmx".encode("cp932"), build_pmx_bytes("tex/顔.png")),
            ("tex/顔.png".encode("cp932"), texture_bytes),
        ],
    )

    result = convert_3d_to_renderware(archive, output_dir=str(tmp_path / "out"))

    _assert_conversion(result)
    # The stem is ASCII sanitised (RenderWare name fields are ASCII), so the
    # Japanese model name becomes the "texture" fallback rather than mojibake.
    assert result.dff_path.endswith(".dff")
    assert os.path.dirname(result.dff_path) == str(tmp_path / "out")
    assert result.texture_count == 1
    assert not any("swatch" in note for note in result.warnings), result.warnings
    assert not any("Missing texture" in note for note in result.warnings), result.warnings
    written = inspect_rw_file(result.txd_path)
    assert len(written.textures) == 1
    assert written.textures[0].width == 32


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_archive_blocks_zip_slip_entries(tmp_path):
    """Absolute and traversing members are skipped, never written."""
    archive = _write_zip(
        str(tmp_path / "slip.zip"),
        [
            (b"../../outside.txt", b"escaped"),
            (b"/etc/passwd", b"root:x:0:0"),
            (b"model/Slip.pmx", build_pmx_bytes("missing.png")),
        ],
    )

    result = convert_3d_to_renderware(archive, output_dir=str(tmp_path / "out"))

    _assert_conversion(result)
    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        assert not (parent / "outside.txt").exists()
    assert not os.path.exists(os.path.join(os.sep, "etc", "passwd_escaped"))
    # Nothing from the archive may be left outside the output directory.
    extracted = [
        os.path.join(root, name)
        for root, _dirs, files in os.walk(str(tmp_path))
        for name in files
    ]
    assert all(os.path.basename(path) not in ("outside.txt", "passwd") for path in extracted)


@pytest.mark.usefixtures("no_blender")
def test_convert_corrupt_zip_reports_a_clean_error(tmp_path):
    archive = str(tmp_path / "broken.zip")
    with open(archive, "wb") as handle:
        handle.write(b"this is definitely not a zip archive")

    result = convert_3d_to_renderware(archive, output_dir=str(tmp_path / "out"))

    assert result.success is False
    assert result.error is not None
    assert "not a readable .zip archive" in result.error
    assert result.dff_path == ""
    assert result.txd_path == ""


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_without_a_model_reports_a_clean_error(tmp_path):
    archive = _write_zip(
        str(tmp_path / "notes.zip"),
        [(b"notes/readme.txt", b"nothing to convert")],
    )

    result = convert_3d_to_renderware(archive, output_dir=str(tmp_path / "out"))

    assert result.success is False
    assert "no 3D model found inside" in result.error
    assert ".pmx" in result.error


@pytest.mark.usefixtures("no_blender")
def test_convert_folder_input_writes_into_the_folder(tmp_path):
    """A model folder converts directly and keeps the pair inside itself."""
    folder = tmp_path / "Remielle"
    (folder / "tex").mkdir(parents=True)
    texture = write_png(str(folder / "tex" / "Face.png"), 64, 64, (90, 60, 200), mode="RGB")
    with open(folder / "Remielle-White-NoHandChestCollision.pmx", "wb") as handle:
        handle.write(build_pmx_bytes("tex/Face.png"))
    assert os.path.isfile(texture)

    result = convert_3d_to_renderware(str(folder))

    _assert_conversion(result)
    assert os.path.dirname(result.dff_path) == str(folder)
    assert os.path.dirname(result.txd_path) == str(folder)
    assert os.path.basename(result.dff_path) == "Remielle-White-NoHa.dff"
    assert os.path.basename(result.txd_path) == "Remielle-White-NoHa.txd"
    assert result.texture_count == 1
    assert not any("swatch" in note for note in result.warnings), result.warnings


@pytest.mark.usefixtures("no_blender")
def test_convert_folder_prefers_pmx_over_obj_and_notes_the_choice(tmp_path):
    folder = tmp_path / "mixed"
    folder.mkdir()
    texture = write_png(str(folder / "tex.png"), 32, 32, (30, 30, 200), mode="RGB")
    write_obj_with_mtl(str(folder), "fallback", texture)
    with open(folder / "primary.pmx", "wb") as handle:
        handle.write(build_pmx_bytes("tex.png"))

    result = convert_3d_to_renderware(str(folder), output_dir=str(tmp_path / "out"))

    _assert_conversion(result)
    assert os.path.basename(result.dff_path) == "primary.dff"
    notes = [note for note in result.warnings if "selected" in note]
    assert notes, result.warnings
    assert "primary.pmx" in notes[0]
    assert "fallback.obj" in notes[0]


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_prefers_pmx_and_notes_the_choice(tmp_path):
    archive = _write_zip(
        str(tmp_path / "bundle.zip"),
        [
            (b"bundle/scene.obj", b"v 0 0 0\nv 1 0 0\nv 0 0 1\nf 1 2 3\n"),
            (b"bundle/hero.pmx", build_pmx_bytes("missing.png")),
        ],
    )

    result = convert_3d_to_renderware(archive, output_dir=str(tmp_path / "out"))

    _assert_conversion(result)
    assert os.path.basename(result.dff_path) == "hero.dff"
    notes = [note for note in result.warnings if "selected" in note]
    assert notes, result.warnings
    assert "hero.pmx" in notes[0]
    assert "scene.obj" in notes[0]


@pytest.mark.usefixtures("no_blender")
def test_convert_empty_folder_reports_a_clean_error(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()

    result = convert_3d_to_renderware(str(folder), output_dir=str(tmp_path / "out"))

    assert result.success is False
    assert "no 3D model found in" in result.error
    assert ".pmx" in result.error


@pytest.mark.usefixtures("no_blender")
def test_convert_folder_skips_macosx_and_hidden_directories(tmp_path):
    folder = tmp_path / "pack"
    (folder / "__MACOSX").mkdir(parents=True)
    (folder / ".cache").mkdir()
    with open(folder / "__MACOSX" / "junk.pmx", "wb") as handle:
        handle.write(build_pmx_bytes())
    with open(folder / ".cache" / "hidden.obj", "w", encoding="utf-8") as handle:
        handle.write("v 0 0 0\n")
    with open(folder / "real.pmx", "wb") as handle:
        handle.write(build_pmx_bytes("missing.png"))

    result = convert_3d_to_renderware(str(folder), output_dir=str(tmp_path / "out"))

    _assert_conversion(result)
    assert os.path.basename(result.dff_path) == "real.dff"


def test_cli_renderware_guardrail_accepts_zip_sources():
    """A .zip is claimed by --rw-convert, never rejected on the media path."""
    import argparse
    from janeconverter.cli import _reject_renderware_source_misuse

    parser = argparse.ArgumentParser()
    args = argparse.Namespace(
        source="Remielle-White.zip",
        rw_output_dir=None,
        rw_preset="gtasa",
        rw_max_size_mb=None,
        rw_verify_preview=False,
        rw_blender_path=None,
    )
    assert _reject_renderware_source_misuse(args, parser) is None


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_convert_accepts_a_zip_archive(tmp_path, capsys):
    from janeconverter.cli import main

    texture = write_png(str(tmp_path / "Face.png"), 32, 32, (10, 120, 60), mode="RGB")
    with open(texture, "rb") as handle:
        texture_bytes = handle.read()
    archive = _write_zip(
        str(tmp_path / "CliPack.zip"),
        [
            (b"CliPack/CliPack.pmx", build_pmx_bytes("tex/Face.png")),
            (b"CliPack/tex/Face.png", texture_bytes),
        ],
    )

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-convert",
            archive,
            "--rw-output-dir",
            str(tmp_path / "out"),
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["success"] is True, payload.get("error")
    assert payload["verified"] is True
    assert os.path.basename(payload["dffPath"]) == "CliPack.dff"
    assert os.path.isfile(payload["dffPath"])
    assert os.path.isfile(payload["txdPath"])


# --- 13. batch discovery and batch conversion -----------------------------


def _write_extracted_model(folder, stem: str, texture_name: str = "tex/Face.png"):
    """Write ``<folder>/<stem>.pmx`` plus the ``tex/Face.png`` it references."""
    os.makedirs(os.path.join(str(folder), "tex"), exist_ok=True)
    image = write_png(os.path.join(str(folder), "tex", "Face.png"), 64, 64, (60, 120, 210), mode="RGB")
    model = os.path.join(str(folder), f"{stem}.pmx")
    with open(model, "wb") as handle:
        handle.write(build_pmx_bytes(texture_name))
    return model, image


def test_discover_batch_sources_returns_a_single_extracted_model_folder(tmp_path):
    from janeconverter.renderware import discover_3d_batch_sources

    # Remielle-White/ as it lands after unzipping: one .pmx beside its tex/ tree.
    folder = tmp_path / "Remielle-White"
    _write_extracted_model(folder, "Remielle-White-NoHandChestCollision")

    discovered = discover_3d_batch_sources(str(folder))

    assert discovered == [os.path.abspath(str(folder))]


def test_discover_batch_sources_expands_archives_and_model_subfolders(tmp_path):
    from janeconverter.renderware import discover_3d_batch_sources

    pack = tmp_path / "downloads"
    pack.mkdir()
    _write_zip(str(pack / "Alpha.zip"), [(b"Alpha/Alpha.pmx", build_pmx_bytes("missing.png"))])
    _write_extracted_model(pack / "Beta", "Beta")
    # Neither of these is a model: one is an MMD asset tree, the other macOS junk.
    (pack / "tex").mkdir()
    (pack / "tex" / "Decoy.pmx").write_bytes(build_pmx_bytes())
    (pack / "__MACOSX").mkdir()
    (pack / "__MACOSX" / "Junk.pmx").write_bytes(build_pmx_bytes())
    # A folder with no model at any depth is not a candidate either.
    (pack / "notes").mkdir()
    (pack / "notes" / "readme.txt").write_text("nothing here", encoding="utf-8")

    discovered = discover_3d_batch_sources(str(pack))

    expected = [str(pack / "Alpha.zip"), str(pack / "Beta")]
    assert discovered == expected
    assert all(os.path.isabs(path) for path in discovered)
    names = [os.path.basename(path).casefold() for path in discovered]
    assert names == sorted(names)
    assert not any("decoy" in name or "junk" in name or "notes" in name for name in names)


def test_discover_batch_sources_passes_files_and_missing_paths_through(tmp_path):
    from janeconverter.renderware import discover_3d_batch_sources

    archive = _write_zip(
        str(tmp_path / "Single.zip"), [(b"Single/Single.pmx", build_pmx_bytes("missing.png"))]
    )
    assert discover_3d_batch_sources(archive) == [os.path.abspath(archive)]

    model, _image = _write_extracted_model(tmp_path / "Model", "Model")
    assert discover_3d_batch_sources(model) == [os.path.abspath(model)]

    ghost = str(tmp_path / "ghost.obj")
    assert discover_3d_batch_sources(ghost) == [os.path.abspath(ghost)]


@pytest.mark.usefixtures("no_blender")
def test_convert_batch_resolves_a_mixed_batch_with_partial_failure(tmp_path):
    """A .zip, an extracted folder and a corrupt .zip: 2 succeed, 1 fails."""
    from janeconverter.renderware import convert_3d_batch_to_renderware

    pack = tmp_path / "downloads"
    pack.mkdir()

    # 1. A .zip holding the model and the texture its material references.
    face = write_png(str(tmp_path / "Face.png"), 64, 64, (200, 90, 60), mode="RGB")
    with open(face, "rb") as handle:
        face_bytes = handle.read()
    archive = _write_zip(
        str(pack / "Packed.zip"),
        [
            (b"Packed/Packed.pmx", build_pmx_bytes("tex/Face.png")),
            (b"Packed/tex/Face.png", face_bytes),
        ],
    )
    # 2. An already extracted model folder with its own tex/ tree.
    extracted = pack / "Extracted"
    _write_extracted_model(extracted, "Extracted")
    # 3. An unreadable archive, which must fail without touching the others.
    corrupt = pack / "Corrupt.zip"
    corrupt.write_bytes(b"definitely not a zip archive")

    output = tmp_path / "out"
    payload = convert_3d_batch_to_renderware(
        [archive, str(extracted), str(corrupt)], output_dir=str(output)
    )

    assert payload["total"] == 3
    assert payload["succeeded"] == 2
    assert payload["failed"] == 1
    assert payload["success"] is False
    assert len(payload["results"]) == 3

    by_input = {os.path.basename(result["input_path"]): result for result in payload["results"]}
    assert by_input["Packed.zip"]["success"] is True
    assert by_input["Extracted"]["success"] is True
    assert by_input["Corrupt.zip"]["success"] is False
    assert "not a readable .zip archive" in by_input["Corrupt.zip"]["error"]

    # Both valid pairs kept the real textures, so no swatch was substituted.
    written_pairs = []
    for name in ("Packed.zip", "Extracted"):
        result = by_input[name]
        assert result["texture_count"] == 1, result["warnings"]
        assert not any("swatch" in note for note in result["warnings"]), result["warnings"]
        assert os.path.isfile(result["dff_path"])
        assert os.path.isfile(result["txd_path"])
        assert os.path.dirname(result["dff_path"]) == str(output)
        textures = inspect_rw_file(result["txd_path"]).textures
        assert len(textures) == 1
        assert textures[0].width == 64
        written_pairs.append(result)

    # Nothing was overwritten and nothing leaked into a staging directory.
    assert {os.path.basename(r["dff_path"]) for r in written_pairs} == {"Packed.dff", "Extracted.dff"}
    assert sorted(os.listdir(str(output))) == ["Extracted.dff", "Extracted.txd", "Packed.dff", "Packed.txd"]
    assert os.path.getsize(written_pairs[0]["dff_path"]) == written_pairs[0]["dff_size_bytes"]


@pytest.mark.usefixtures("no_blender")
def test_convert_batch_never_overwrites_colliding_output_stems(tmp_path):
    """Two archives whose model shares a stem each get their own pair."""
    from janeconverter.renderware import convert_3d_batch_to_renderware

    pack = tmp_path / "downloads"
    pack.mkdir()
    first = _write_zip(
        str(pack / "First.zip"), [(b"First/Model.pmx", build_pmx_bytes("missing.png"))]
    )
    second = _write_zip(
        str(pack / "Second.zip"), [(b"Second/Model.pmx", build_pmx_bytes("missing.png"))]
    )

    output = tmp_path / "out"
    payload = convert_3d_batch_to_renderware([first, second], output_dir=str(output))

    assert payload["total"] == 2
    assert payload["succeeded"] == 2
    assert payload["failed"] == 0
    assert payload["success"] is True

    dff_paths = [result["dff_path"] for result in payload["results"]]
    assert len(set(os.path.normcase(path) for path in dff_paths)) == 2
    for path in dff_paths:
        assert os.path.isfile(path)
    # The first keeps the flat stem, the second lands in its own subfolder.
    assert os.path.basename(dff_paths[0]) == "Model.dff"
    assert os.path.dirname(dff_paths[0]) == str(output)
    assert os.path.basename(dff_paths[1]) == "Model.dff"
    assert os.path.dirname(dff_paths[1]) != str(output)
    assert os.path.isdir(os.path.dirname(dff_paths[1]))
    # Every staged pair was relocated, leaving no work directory behind.
    assert sorted(os.listdir(str(output))) == ["Model-2", "Model.dff", "Model.txd"]
    assert os.path.isfile(os.path.join(str(output), "Model-2", "Model.dff"))
    assert os.path.isfile(os.path.join(str(output), "Model-2", "Model.txd"))


@pytest.mark.usefixtures("no_blender")
def test_convert_batch_deduplicates_repeated_entries(tmp_path):
    """The same source named twice, in either spelling, converts once."""
    from janeconverter.renderware import convert_3d_batch_to_renderware

    pack = tmp_path / "downloads"
    pack.mkdir()
    model, _image = _write_extracted_model(pack / "Solo", "Solo")
    folder = str(pack / "Solo")

    payload = convert_3d_batch_to_renderware(
        [folder, folder, model, model + os.sep], output_dir=str(tmp_path / "out")
    )

    # The folder is one extracted model, the bare .pmx is a second source, so
    # the two distinct paths survive while each repeat collapses.
    assert payload["total"] == 2
    assert {os.path.basename(result["input_path"]) for result in payload["results"]} == {
        "Solo",
        "Solo.pmx",
    }
    assert payload["succeeded"] == 2
    assert payload["failed"] == 0
    assert payload["success"] is True

    repeated = convert_3d_batch_to_renderware(
        [str(pack), str(pack)], output_dir=str(tmp_path / "out2")
    )
    assert repeated["total"] == 1
    assert repeated["succeeded"] == 1


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_batch_schema(tmp_path, capsys):
    from janeconverter.cli import main

    pack = tmp_path / "downloads"
    pack.mkdir()
    _write_zip(str(pack / "CliA.zip"), [(b"CliA/CliA.pmx", build_pmx_bytes("missing.png"))])
    _write_extracted_model(pack / "CliB", "CliB")
    (pack / "CliBroken.zip").write_bytes(b"not a zip at all")

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-batch",
            str(pack / "CliA.zip"),
            str(pack / "CliB"),
            str(pack / "CliBroken.zip"),
            "--rw-output-dir",
            str(tmp_path / "out"),
        ]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv

    # One item failed, so the CLI reports failure on stdout while still
    # emitting the whole batch payload.
    assert excinfo.value.code == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["total"] == 3
    assert payload["succeeded"] == 2
    assert payload["failed"] == 1
    assert payload["success"] is False
    assert len(payload["results"]) == 3
    for result in payload["results"]:
        assert set(result) == set(
            {
                "success",
                "input_path",
                "dff_path",
                "txd_path",
                "dff_size_bytes",
                "txd_size_bytes",
                "max_size_bytes",
                "within_size_budget",
                "vertex_count",
                "triangle_count",
                "texture_count",
                "decimation_ratio",
                "texture_max_dim",
                "backend_used",
                "verified",
                "preview_verified",
                "preset",
                "warnings",
                "error",
            }
        )
    assert sorted(os.listdir(str(tmp_path / "out"))) == [
        "CliA.dff",
        "CliA.txd",
        "CliB.dff",
        "CliB.txd",
    ]


@pytest.mark.usefixtures("no_blender")
def test_cli_rw_batch_exits_zero_when_every_item_succeeds(tmp_path, capsys):
    from janeconverter.cli import main

    pack = tmp_path / "downloads"
    pack.mkdir()
    _write_zip(str(pack / "OkA.zip"), [(b"OkA/OkA.pmx", build_pmx_bytes("missing.png"))])
    _write_extracted_model(pack / "OkB", "OkB")

    argv = sys.argv
    try:
        sys.argv = [
            "janeconverter",
            "--rw-batch",
            str(pack),
        ]
        main()
    finally:
        sys.argv = argv

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["success"] is True
    assert payload["total"] == 2
    assert payload["succeeded"] == 2
    assert payload["failed"] == 0


def test_cli_rw_batch_flag_is_registered():
    from janeconverter.cli import main

    argv = sys.argv
    try:
        sys.argv = ["janeconverter", "--help"]
        with pytest.raises(SystemExit) as excinfo:
            main()
    finally:
        sys.argv = argv
    assert excinfo.value.code == 0

# --- 17. stress-test edge-case regressions --------------------------------


def test_non_finite_vertices_and_uvs_survive_decimation_and_writing(tmp_path):
    mesh = make_grid_mesh("nonfinite", size=8)
    mesh.vertices[0] = (math.nan, 0.0, 0.0)
    mesh.vertices[5] = (math.inf, -math.inf, 0.0)
    mesh.uvs[3] = (math.nan, 0.5)
    mesh.uvs[7] = (0.5, math.inf)

    compressed = decimate_mesh_simple(mesh, 0.5)
    assert 3 <= compressed.vertex_count < mesh.vertex_count
    assert all(
        math.isfinite(component)
        for vertex in compressed.vertices
        for component in vertex
    )
    assert all(
        math.isfinite(component)
        for uv in compressed.uvs
        for component in uv
    )

    dff_path = str(tmp_path / "nonfinite.dff")
    size, _ratio, vertex_count, _triangles, _warnings = write_dff_with_budget(
        mesh, dff_path, 3 * 1024 * 1024
    )
    assert size == os.path.getsize(dff_path)
    assert vertex_count == mesh.vertex_count
    info = inspect_rw_file(dff_path)
    assert info.errors == []
    assert info.vertex_count == vertex_count


def test_non_finite_mesh_above_vertex_limit_is_decimated_and_written(tmp_path):
    columns, rows = 300, 220
    vertices = [
        (float(index % columns), 0.0, float(index // columns))
        for index in range(columns * rows)
    ]
    vertices[0] = (math.nan, math.inf, -math.inf)
    vertices[500] = (0.0, 0.0, math.nan)
    uvs = [
        (
            math.nan if index % 1000 == 0 else (index % columns) / columns,
            (index // columns) / rows,
        )
        for index in range(columns * rows)
    ]
    faces: list[tuple[int, int, int, int]] = []
    for row in range(rows - 1):
        for column in range(columns - 1):
            a = row * columns + column
            b = a + 1
            c = a + columns
            d = c + 1
            faces.append((a, c, b, 0))
            faces.append((b, c, d, 0))
    mesh = MeshData(
        name="nonfinite_big",
        vertices=vertices,
        normals=[(0.0, 1.0, 0.0)] * len(vertices),
        uvs=uvs,
        faces=faces,
        materials=[MeshMaterial(name="Mat")],
    )

    dff_path = str(tmp_path / "nonfinite_big.dff")
    size, _ratio, achieved, _triangles, warnings = write_dff_with_budget(
        mesh, dff_path, 3 * 1024 * 1024
    )
    assert size == os.path.getsize(dff_path)
    assert achieved <= 65535
    assert any("decimated" in note for note in warnings)
    info = inspect_rw_file(dff_path)
    assert info.errors == []
    assert info.vertex_count <= 65535


@pytest.mark.usefixtures("no_blender")
def test_non_finite_obj_above_vertex_limit_converts_cleanly(tmp_path):
    columns, rows = 260, 256
    obj_path = str(tmp_path / "nonfinite_big.obj")
    with open(obj_path, "w", encoding="utf-8") as handle:
        for row in range(rows):
            for column in range(columns):
                if row == 0 and column == 0:
                    handle.write("v nan 0.0 0.0\n")
                elif row == 0 and column == 1:
                    handle.write("v inf 0.0 -inf\n")
                else:
                    handle.write(
                        f"v {column * 0.01:.4f} 0.0 {row * 0.01:.4f}\n"
                    )
        for row in range(rows):
            for column in range(columns):
                if row == 0 and column == 0:
                    handle.write("vt nan 0.5\n")
                else:
                    handle.write(
                        f"vt {column / (columns - 1):.4f} "
                        f"{row / (rows - 1):.4f}\n"
                    )
        handle.write("usemtl Mat\n")
        for row in range(rows - 1):
            for column in range(columns - 1):
                a = row * columns + column + 1
                b = a + 1
                c = a + columns
                d = c + 1
                handle.write(f"f {a}/{a} {c}/{c} {b}/{b}\n")
                handle.write(f"f {b}/{b} {c}/{c} {d}/{d}\n")

    result = convert_3d_to_renderware(obj_path, output_dir=str(tmp_path / "out"))
    assert result.success is True, result.error
    assert result.vertex_count <= 65535
    info = inspect_rw_file(result.dff_path)
    assert info.errors == []
    assert info.vertex_count <= 65535


def test_climb_back_bisection_recovers_vertices_after_an_undershoot(
    tmp_path, monkeypatch
):
    from janeconverter.renderware import dff_writer

    mesh = make_grid_mesh("climb", size=80)
    full_size = estimate_dff_size_bytes(mesh)
    cap = int(full_size * 0.7)
    original = dff_writer.decimate_mesh_simple
    counts: list[int] = []
    first_call = True

    def _undershoot_once(candidate, ratio):
        nonlocal first_call
        # The first pass lands far under the budget, the way a step in the
        # decimator's size curve does; the climb-back must then add vertices.
        effective = ratio * 0.5 if first_call else ratio
        first_call = False
        result = original(candidate, max(0.01, effective))
        counts.append(result.vertex_count)
        return result

    monkeypatch.setattr(dff_writer, "decimate_mesh_simple", _undershoot_once)
    dff_path = str(tmp_path / "climb.dff")
    size, _ratio, vertex_count, _triangles, warnings = write_dff_with_budget(
        mesh, dff_path, cap
    )

    assert warnings == []
    assert size <= cap
    assert size >= cap * 0.9
    assert len(counts) >= 2
    assert counts[0] < vertex_count
    info = inspect_rw_file(dff_path)
    assert info.errors == []
    assert info.vertex_count == vertex_count


def build_rigged_pmd_bytes() -> bytes:
    """PMD 1.0 with a real bone table and per-vertex bone weights."""
    out = bytearray()
    out += b"Pmd"
    out += struct.pack("<f", 1.0)
    out += b"pmd_rigged".ljust(20, b"\x00")
    out += b"comment".ljust(256, b"\x00")

    # (position, uv, bone0, bone1, weight percent)
    vertices = [
        ((0.0, 0.0, 0.0), (0.0, 0.0), 0, 1, 100),
        ((0.2, 0.0, 0.0), (1.0, 0.0), 1, 2, 40),
        ((-0.2, 0.0, 0.0), (0.0, 1.0), 4, 0, 100),
        ((0.0, 1.7, 0.0), (1.0, 1.0), 4, 99, 100),
    ]
    out += struct.pack("<I", len(vertices))
    for position, uv, bone0, bone1, weight in vertices:
        out += struct.pack("<3f", *position)
        out += struct.pack("<3f", 0.0, 1.0, 0.0)
        out += struct.pack("<2f", *uv)
        out += struct.pack("<HHB", bone0, bone1, weight)
        out += b"\x00"  # edge flag

    indices = [0, 1, 2, 0, 2, 3]
    out += struct.pack("<I", len(indices))
    for value in indices:
        out += struct.pack("<H", value)

    out += struct.pack("<I", 1)
    out += struct.pack("<4f", 0.9, 0.3, 0.1, 1.0)
    out += struct.pack("<3f", 0.0, 0.0, 0.0)
    out += struct.pack("<f", 5.0)
    out += struct.pack("<3f", 0.5, 0.5, 0.5)
    out += b"\x00"  # toon index
    out += b"\x00"  # edge flag
    out += struct.pack("<I", len(indices))
    out += b"pmdtex.png".ljust(20, b"\x00")

    bones = [
        ("センター", -1, (0.0, 0.9, 0.0)),
        ("上半身", 0, (0.0, 1.05, 0.0)),
        ("上半身2", 1, (0.0, 1.3, 0.0)),
        ("首", 2, (0.0, 1.5, 0.0)),
        ("頭", 3, (0.0, 1.6, 0.0)),
    ]
    out += struct.pack("<H", len(bones))
    for name, parent, position in bones:
        raw = name.encode("cp932")
        out += raw.ljust(20, b"\x00")
        out += struct.pack("<h", parent)
        out += struct.pack("<HBH", 0, 0, 0xFFFF)  # tail, type, ik parent
        out += struct.pack("<3f", *position)
    return bytes(out)


def test_parse_pmd_bones_and_vertex_weights(tmp_path):
    pmd_path = str(tmp_path / "rigged.pmd")
    with open(pmd_path, "wb") as handle:
        handle.write(build_rigged_pmd_bytes())

    mesh = parse_pmd_file(pmd_path)
    assert mesh.bone_names == ["センター", "上半身", "上半身2", "首", "頭"]
    assert mesh.bone_parents == [-1, 0, 1, 2, 3]
    assert mesh.bone_positions[4] == pytest.approx((0.0, 1.6, 0.0))
    assert mesh.bone_indices[0] == (0, 1, 0, 0)
    assert mesh.bone_weights[0] == pytest.approx((1.0, 0.0, 0.0, 0.0))
    assert mesh.bone_indices[1] == (1, 2, 0, 0)
    assert mesh.bone_weights[1] == pytest.approx((0.4, 0.6, 0.0, 0.0))
    assert mesh.bone_indices[2] == (4, 0, 0, 0)
    assert mesh.bone_weights[2] == pytest.approx((1.0, 0.0, 0.0, 0.0))
    # An out-of-range second bone index is clamped to a zero-weight slot.
    assert mesh.bone_indices[3] == (4, 0, 0, 0)
    assert mesh.bone_weights[3] == pytest.approx((1.0, 0.0, 0.0, 0.0))

    minimal_path = str(tmp_path / "minimal.pmd")
    with open(minimal_path, "wb") as handle:
        handle.write(build_pmd_bytes())
    minimal = parse_pmd_file(minimal_path)
    assert minimal.bone_names is None
    assert minimal.bone_indices is None
    assert minimal.bone_weights is None


@pytest.mark.usefixtures("no_blender")
def test_pmd_real_bones_drive_a_samp_skin_conversion(tmp_path):
    pmd_path = str(tmp_path / "rigged.pmd")
    with open(pmd_path, "wb") as handle:
        handle.write(build_rigged_pmd_bytes())
    write_png(str(tmp_path / "pmdtex.png"), 16, 16, (120, 80, 40), mode="RGB")

    result = convert_3d_to_renderware(
        pmd_path, output_dir=str(tmp_path / "out"), preset="samp_skin"
    )
    assert result.success is True, result.error
    info = inspect_rw_file(result.dff_path)
    assert info.frame_count == 33
    assert info.errors == []

    mesh = parse_pmd_file(pmd_path)
    rig = compute_ped_rig(mesh)
    assert BONE_HEAD in rig.used_bone_indices


def test_thumb_first_mmd_finger_rig_never_anchors_a_finger_slot_on_the_thumb():
    names = [
        "センター",
        "上半身",
        "上半身2",
        "首",
        "頭",
        "左肩",
        "左腕",
        "左ひじ",
        "左手首",
        "左親指0",
        "左親指1",
        "左中指1",
        "左中指2",
    ]
    positions = [
        (0.0, 0.9, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 1.2, 0.0),
        (0.0, 1.5, 0.0),
        (0.0, 1.7, 0.0),
        (0.0, 1.4, 0.1),
        (0.1, 1.4, 0.0),
        (0.4, 1.4, 0.0),
        (0.6, 1.4, 0.0),
        (0.62, 1.45, 0.0),
        (0.63, 1.5, 0.0),
        (0.7, 1.4, 0.0),
        (0.8, 1.4, 0.0),
    ]
    mesh = MeshData(
        name="thumb_first",
        vertices=[(0.0, 0.0, 0.0), (0.2, 0.0, 0.0), (0.0, 1.7, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0)] * 3,
        faces=[(0, 1, 2, 0)],
        materials=[MeshMaterial(name="Mat")],
        bone_names=names,
        bone_parents=[-1, 0, 1, 2, 3, 2, 5, 6, 7, 8, 9, 8, 11],
        bone_positions=positions,
    )

    primary = ped_rig_module._primary_bone_index(mesh)
    assert primary[BONE_L_FINGER] == names.index("左中指1")
    assert primary[BONE_L_FINGER01] == names.index("左中指2")
    assert primary[BONE_L_FINGER] not in (
        names.index("左親指0"),
        names.index("左親指1"),
    )

    # Index finger wins when the middle finger is absent.
    index_only = copy.deepcopy(mesh)
    index_only.bone_names = [
        "左人指1" if name == "左中指1" else "左人指2" if name == "左中指2" else name
        for name in names
    ]
    index_primary = ped_rig_module._primary_bone_index(index_only)
    assert index_primary[BONE_L_FINGER] == index_only.bone_names.index("左人指1")
    assert index_primary[BONE_L_FINGER01] == index_only.bone_names.index("左人指2")

    # A thumb-only skeleton must leave the finger slots unanchored.
    thumb_only = copy.deepcopy(mesh)
    thumb_only.bone_names = ["センター", "左親指0", "左親指1"]
    thumb_only.bone_positions = positions[:1] + positions[9:11]
    thumb_only.bone_parents = [-1, 0, 1]
    thumb_primary = ped_rig_module._primary_bone_index(thumb_only)
    assert BONE_L_FINGER not in thumb_primary
    assert BONE_L_FINGER01 not in thumb_primary

    # The middle finger lies along the hand, where a thumb anchor would twist
    # the wrist roughly 99 degrees.
    fit = ped_rig_module._plan_ped_fit(mesh, mesh.vertices)
    fitted = ped_rig_module._fitted_bone_positions(mesh, fit)
    assert fitted is not None
    fore = fitted[BONE_L_FOREARM]
    hand = fitted[BONE_L_HAND]
    finger = fitted[BONE_L_FINGER]
    hand_axis = tuple(hand[axis] - fore[axis] for axis in range(3))
    finger_axis = tuple(finger[axis] - hand[axis] for axis in range(3))
    dot = sum(hand_axis[axis] * finger_axis[axis] for axis in range(3))
    norms = math.sqrt(sum(c * c for c in hand_axis)) * math.sqrt(
        sum(c * c for c in finger_axis)
    )
    assert dot / norms > 0.99


def test_primary_bones_and_rig_resolve_chinese_local_names_via_alt_names():
    translations = {
        "全ての親": ("根骨", "Root"),
        "センター": ("中心骨", "Center"),
        "上半身": ("上身", "Spine"),
        "上半身2": ("上身二", "Spine1"),
        "首": ("颈部", "Neck"),
        "頭": ("头部", "Head"),
        "左肩": ("左肩部", "LeftShoulder"),
        "左腕": ("左上臂", "LeftUpperArm"),
        "左ひじ": ("左前臂", "LeftForearm"),
        "左手首": ("左手部", "LeftHand"),
        "左人指1": ("左食指根", "LeftIndex1"),
        "左人指2": ("左食指尖", "LeftIndex2"),
        "右肩": ("右肩部", "RightShoulder"),
        "右腕": ("右上臂", "RightUpperArm"),
        "右ひじ": ("右前臂", "RightForearm"),
        "右手首": ("右手部", "RightHand"),
        "右人指1": ("右食指根", "RightIndex1"),
        "右人指2": ("右食指尖", "RightIndex2"),
        "左足": ("左大腿", "LeftUpperLeg"),
        "右足": ("右大腿", "RightUpperLeg"),
        "左ひざ": ("左小腿", "LeftLowerLeg"),
        "右ひざ": ("右小腿", "RightLowerLeg"),
        "はばたき全親": ("翼根", "WingRoot"),
    }
    expected = compute_ped_rig(build_posed_ped_mesh(36.9))
    translated = build_posed_ped_mesh(36.9, name="translated")
    original_names = list(translated.bone_names or ())
    translated.bone_names = [translations[name][0] for name in original_names]
    translated.bone_alt_names = [translations[name][1] for name in original_names]

    primary = ped_rig_module._primary_bone_index(translated)
    assert primary[BONE_HEAD] == translated.bone_names.index("头部")
    assert primary[BONE_PELVIS] == translated.bone_names.index("中心骨")
    assert primary[BONE_L_FINGER] == translated.bone_names.index("左食指根")
    assert primary[BONE_L_FINGER01] == translated.bone_names.index("左食指尖")

    rig = compute_ped_rig(translated)
    assert rig.arm_retarget is not None
    assert rig.arm_retarget.source_degrees == pytest.approx(
        expected.arm_retarget.source_degrees, abs=1e-6
    )
    for got, want in zip(rig.skeleton.positions, expected.skeleton.positions):
        assert got == pytest.approx(want, abs=1e-9)

    # Fallback ladder also resolves through the English alt name, and an empty
    # local name still fits the skeleton when bone_alt_names is populated.
    scratch = copy.deepcopy(translated)
    scratch.bone_names = ["脚趾骨"]
    scratch.bone_alt_names = ["LeftBall"]
    scratch.bone_positions = [(0.0, 0.0, 0.0)]
    scratch.bone_parents = [-1]
    fallback_primary = ped_rig_module._primary_bone_index(scratch)
    assert fallback_primary.get(BONE_L_TOE) == 0

    empty_local = copy.deepcopy(translated)
    empty_local.bone_names = [""] * len(original_names)
    empty_rig = compute_ped_rig(empty_local)
    assert empty_rig.arm_retarget is not None
    for got, want in zip(empty_rig.skeleton.positions, expected.skeleton.positions):
        assert got == pytest.approx(want, abs=1e-9)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("mixamorig:Hips", BONE_PELVIS),
        ("mixamorig:Spine", BONE_SPINE),
        ("mixamorig:Spine1", BONE_SPINE1),
        ("mixamorig:Spine2", BONE_SPINE1),
        ("mixamorig:Neck", BONE_NECK),
        ("mixamorig:Head", BONE_HEAD),
        ("mixamorig:LeftShoulder", BONE_L_CLAVICLE),
        ("mixamorig:LeftArm", BONE_L_UPPERARM),
        ("mixamorig:LeftForeArm", BONE_L_FOREARM),
        ("mixamorig:LeftHand", BONE_L_HAND),
        ("mixamorig:LeftUpLeg", BONE_L_THIGH),
        ("mixamorig:LeftLeg", BONE_L_CALF),
        ("mixamorig:LeftFoot", BONE_L_FOOT),
        ("mixamorig:LeftToeBase", BONE_L_TOE),
        ("mixamorig:RightUpLeg", BONE_R_THIGH),
        ("mixamorig:RightLeg", BONE_R_CALF),
        ("mixamorig:RightFoot", BONE_R_FOOT),
        ("mixamorig:RightToeBase", BONE_R_TOE),
        ("J_Bip_C_Hips", BONE_PELVIS),
        ("J_Bip_C_Spine", BONE_SPINE),
        ("J_Bip_C_Chest", BONE_SPINE1),
        ("J_Bip_C_UpperChest", BONE_SPINE1),
        ("J_Bip_C_Neck", BONE_NECK),
        ("J_Bip_C_Head", BONE_HEAD),
        ("J_Bip_L_UpperArm", BONE_L_UPPERARM),
        ("J_Bip_L_LowerArm", BONE_L_FOREARM),
        ("J_Bip_L_Hand", BONE_L_HAND),
        ("J_Bip_L_UpperLeg", BONE_L_THIGH),
        ("J_Bip_L_LowerLeg", BONE_L_CALF),
        ("J_Bip_L_Foot", BONE_L_FOOT),
        ("J_Bip_L_ToeBase", BONE_L_TOE),
        ("J_Bip_R_Hand", BONE_R_HAND),
        ("J_Bip_R_Foot", BONE_R_FOOT),
        ("spine_01", BONE_SPINE),
        ("spine_02", BONE_SPINE1),
        ("spine_03", BONE_SPINE1),
        ("ball_l", BONE_L_TOE),
        ("ball_r", BONE_R_TOE),
        ("upperarm_l", BONE_L_UPPERARM),
        ("ValveBiped.Bip01_Pelvis", BONE_PELVIS),
        ("ValveBiped.Bip01_L_UpperArm", BONE_L_UPPERARM),
        ("ValveBiped.Bip01_R_Forearm", BONE_R_FOREARM),
        ("ValveBiped.Bip01_L_Thigh", BONE_L_THIGH),
        ("ValveBiped.Bip01_L_Calf", BONE_L_CALF),
        ("ValveBiped.Bip01_L_Foot", BONE_L_FOOT),
        ("ValveBiped.Bip01_Head", BONE_HEAD),
    ],
)
def test_mixamo_vrm_unreal_and_valvebiped_bone_names_map_cleanly(name, expected):
    assert map_pmx_bones_to_sa([name]) == [expected], name


def test_mixamo_leg_pair_and_mmd_english_leg_pair_keep_thigh_and_calf():
    mixamo = map_pmx_bones_to_sa(
        [
            "mixamorig:LeftUpLeg",
            "mixamorig:LeftLeg",
            "mixamorig:RightUpLeg",
            "mixamorig:RightLeg",
        ],
        parents=[-1, 0, -1, 2],
    )
    assert mixamo == [BONE_L_THIGH, BONE_L_CALF, BONE_R_THIGH, BONE_R_CALF]

    mmd_english = map_pmx_bones_to_sa(
        ["leg_L", "knee_L", "leg_R", "knee_R"],
        parents=[-1, 0, -1, 2],
    )
    assert mmd_english == [BONE_L_THIGH, BONE_L_CALF, BONE_R_THIGH, BONE_R_CALF]


def test_z_up_blender_model_maps_to_retail_frame_without_mirroring():
    axes = ped_rig_module._AXIS_MAPS[2]
    assert ped_rig_module._det3(axes) == pytest.approx(1.0)
    mesh = MeshData(
        name="z_up",
        vertices=[
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.9),
            (0.0, -0.3, 0.9),
            (0.3, 0.0, 0.9),
        ],
        normals=[(0.0, 0.0, 1.0)] * 4,
        uvs=[(0.0, 0.0)] * 4,
        faces=[(0, 1, 2, 0), (0, 2, 3, 0)],
        materials=[MeshMaterial(name="Mat")],
        bone_names=["センター", "頭"],
        bone_parents=[-1, 0],
        bone_positions=[(0.0, 0.0, 0.9), (0.0, 0.0, 1.8)],
    )

    fit = ped_rig_module._plan_ped_fit(mesh, mesh.vertices)
    assert fit.axes == axes
    assert fit.flips_winding is False
    # +Z Up -> +X Up, -Y Forward -> +Y Forward, +X Left -> +Z Left.
    assert fit.rotate((0.0, 0.0, 1.0)) == pytest.approx((1.0, 0.0, 0.0))
    assert fit.rotate((0.0, -1.0, 0.0)) == pytest.approx((0.0, 1.0, 0.0))
    assert fit.rotate((1.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, 1.0))

    rig = compute_ped_rig(mesh)
    assert rig.fitted is True
    assert rig.faces == mesh.faces


@pytest.mark.usefixtures("no_blender")
def test_non_ascii_only_model_filename_falls_back_to_model_stem(tmp_path):
    assert converter_module._output_stem(str(tmp_path / "モデル.pmx")) == "model"
    source = tmp_path / "モデル.pmx"
    source.write_bytes(build_pmx_bytes("missing.png"))

    result = convert_3d_to_renderware(str(source), output_dir=str(tmp_path / "out"))

    assert result.success is True, result.error
    assert os.path.basename(result.dff_path) == "model.dff"
    assert os.path.basename(result.txd_path) == "model.txd"


def test_missing_texture_with_path_and_name_is_counted_once(tmp_path):
    mesh = _triangle_mesh(
        [
            MeshMaterial(
                name="face",
                texture_name="Face",
                texture_path="tex/Face.png",
                color=(200, 10, 10, 255),
            )
        ]
    )

    _textures, warnings = converter_module._build_texture_set(mesh, str(tmp_path))

    assert warnings[0].startswith("Missing texture folder(s): 'tex/'")
    assert "1 referenced texture file(s) not found" in warnings[0]
    assert "2 referenced texture file(s)" not in warnings[0]
    assert "'tex/Face.png'" in warnings[0]


@pytest.mark.usefixtures("no_blender")
def test_convert_zip_model_nested_four_folder_levels_deep(tmp_path):
    texture_path = write_png(str(tmp_path / "Face.png"), 16, 16, (90, 160, 60), mode="RGB")
    with open(texture_path, "rb") as handle:
        texture_bytes = handle.read()
    archive = _write_zip(
        str(tmp_path / "Deep-Pack.zip"),
        [
            (b"pack/sub/level4/model/Deep.pmx", build_pmx_bytes("Face.png")),
            (b"pack/sub/level4/model/Face.png", texture_bytes),
        ],
    )

    result = convert_3d_to_renderware(archive)

    _assert_conversion(result)
    assert os.path.basename(result.dff_path) == "Deep.dff"
    assert os.path.basename(result.txd_path) == "Deep.txd"
