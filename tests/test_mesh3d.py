"""Hermetic tests for the general 3D-to-3D mesh interchange package."""

from __future__ import annotations

import json
import os
import struct

import pytest

from janeconverter.mesh3d import (
    NATIVE_3D_FORMATS,
    SUPPORTED_3D_INPUT_FORMATS,
    SUPPORTED_3D_OUTPUT_FORMATS,
    BlenderInterchangeError,
    Mesh3DError,
    batch_convert_meshes,
    convert_mesh,
)
from janeconverter.mesh3d import blender_interchange, native

SQUARE_OBJ = """# square quad with uvs and a normal
o square
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
vt 0 0
vt 1 0
vt 1 1
vt 0 1
vn 0 0 1
f 1/1/1 2/2/1 3/3/1 4/4/1
"""


# --- 1. Native round-trip across all four native formats -------------------


def test_native_round_trip_obj_stl_ply_glb_obj(tmp_path):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")

    current = str(source)
    chain = ["stl", "ply", "glb", "obj"]
    for target in chain:
        result = convert_mesh(
            current, target, output_dir=str(tmp_path / f"out_{target}")
        )
        assert result["success"] is True
        assert result["backend"] == "native"
        assert result["sourceFormat"] == os.path.splitext(current)[1].lstrip(".").lower()
        assert result["targetFormat"] == target
        assert result["vertexCount"] == 4
        assert result["triangleCount"] == 2
        output_path = result["outputPath"]
        assert os.path.isfile(output_path)
        assert os.path.getsize(output_path) > 0
        assert result["outputSizeBytes"] == os.path.getsize(output_path)
        current = output_path

    final_mesh = native.load_mesh(current)
    assert final_mesh.vertex_count == 4
    assert final_mesh.triangle_count == 2


def test_native_path_never_touches_blender(tmp_path, monkeypatch):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise AssertionError(
            "Blender must not be resolved for native-only conversions"
        )

    monkeypatch.setattr(blender_interchange, "get_blender_binary", _boom)
    monkeypatch.setattr(blender_interchange, "run_subprocess_binary", _boom)

    result = convert_mesh(str(source), "glb", output_dir=str(tmp_path / "out"))
    assert result["backend"] == "native"
    assert os.path.isfile(result["outputPath"])


def test_format_constants_match_contract():
    assert NATIVE_3D_FORMATS == {"obj", "stl", "ply", "glb"}
    assert SUPPORTED_3D_OUTPUT_FORMATS == {
        "glb", "gltf", "fbx", "obj", "stl", "ply", "dae", "usdz", "abc"
    }
    for extension in ("obj", "fbx", "glb", "gltf", "dae", "stl", "ply", "abc",
                      "usd", "usda", "usdc", "usdz", "x3d", "wrl", "blend",
                      "pmx", "pmd"):
        assert extension in SUPPORTED_3D_INPUT_FORMATS


# --- 2. OBJ parsing: quads, ngons, negative indices ------------------------


def test_parse_obj_triangulates_quads_ngons_and_negative_indices():
    quad = native.parse_obj(
        "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n"
    )
    assert quad.vertex_count == 4
    assert quad.triangle_count == 2
    assert set(quad.faces) == {(0, 1, 2), (0, 2, 3)}

    ngon = native.parse_obj(
        "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv -1 1 0\nf 1 2 3 4 5\n"
    )
    assert ngon.vertex_count == 5
    assert ngon.triangle_count == 3

    negative = native.parse_obj(
        "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf -4 -3 -2 -1\n"
    )
    assert negative.vertex_count == 4
    assert negative.triangle_count == 2
    assert set(negative.faces) == {(0, 1, 2), (0, 2, 3)}


def test_parse_obj_errors_are_mesh3d_errors():
    with pytest.raises(Mesh3DError):
        native.parse_obj("v 0 0 0\nv 1 0 0\nv 0 1 0\n")  # no faces
    with pytest.raises(Mesh3DError):
        native.parse_obj("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 99\n")  # out of range


# --- 3. Binary STL header/count validation ---------------------------------


def test_binary_stl_header_and_triangle_count(tmp_path):
    mesh = native.parse_obj(SQUARE_OBJ)
    output = tmp_path / "square.stl"
    native.write_stl(str(output), mesh)
    data = output.read_bytes()

    assert len(data) == 84 + 50 * 2
    assert len(data) >= 84
    declared = struct.unpack_from("<I", data, 80)[0]
    assert declared == 2

    parsed = native.parse_stl(data)
    assert parsed.vertex_count == 4
    assert parsed.triangle_count == 2


def test_ascii_stl_round_trip(tmp_path):
    mesh = native.parse_obj(SQUARE_OBJ)
    output = tmp_path / "square_ascii.stl"
    native.write_stl(str(output), mesh, binary=False)
    data = output.read_bytes()

    assert data.lstrip().startswith(b"solid")
    parsed = native.parse_stl(data)
    assert parsed.vertex_count == 4
    assert parsed.triangle_count == 2


def test_malformed_stl_raises_mesh3d_error():
    with pytest.raises(Mesh3DError):
        native.parse_stl(b"solid broken\nendsolid broken\n")
    with pytest.raises(Mesh3DError):
        native.parse_stl(b"\x00" * 90)


# --- 4. PLY binary and ASCII parsing/writing -------------------------------


def test_ply_binary_and_ascii_round_trip(tmp_path):
    mesh = native.parse_obj(SQUARE_OBJ)
    for binary, filename in ((True, "square_bin.ply"), (False, "square_ascii.ply")):
        output = tmp_path / filename
        native.write_ply(str(output), mesh, binary=binary)
        data = output.read_bytes()

        assert data.startswith(b"ply\n")
        if binary:
            assert b"format binary_little_endian 1.0" in data
        else:
            assert b"format ascii 1.0" in data

        parsed = native.parse_ply(data)
        assert parsed.vertex_count == 4
        assert parsed.triangle_count == 2


def test_parse_ply_ascii_with_quad_face():
    text = (
        "ply\n"
        "format ascii 1.0\n"
        "element vertex 4\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "element face 1\n"
        "property list uchar int vertex_indices\n"
        "end_header\n"
        "0 0 0\n"
        "1 0 0\n"
        "1 1 0\n"
        "0 1 0\n"
        "4 0 1 2 3\n"
    )
    mesh = native.parse_ply(text.encode("ascii"))
    assert mesh.vertex_count == 4
    assert mesh.triangle_count == 2


def test_malformed_ply_raises_mesh3d_error():
    with pytest.raises(Mesh3DError):
        native.parse_ply(b"not a ply file\n")
    with pytest.raises(Mesh3DError):
        native.parse_ply(
            b"ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\n"
            b"end_header\n0\n"
        )


# --- 5. GLB magic header, chunk layout and parsing -------------------------


def test_glb_writer_header_chunks_and_parse(tmp_path):
    mesh = native.parse_obj(SQUARE_OBJ)
    output = tmp_path / "square.glb"
    native.write_glb(str(output), mesh)
    data = output.read_bytes()

    assert data[:4] == b"glTF"
    version, total_length = struct.unpack_from("<II", data, 4)
    assert version == 2
    assert total_length == len(data)

    json_length, json_type = struct.unpack_from("<II", data, 12)
    assert json_type == 0x4E4F534A
    json_start = 20
    document = json.loads(data[json_start:json_start + json_length].decode("utf-8"))
    assert document["asset"]["version"] == "2.0"
    primitive = document["meshes"][0]["primitives"][0]
    assert primitive["mode"] == 4
    assert "POSITION" in primitive["attributes"]
    indices_accessor = document["accessors"][primitive["indices"]]
    assert indices_accessor["componentType"] in (5123, 5125)

    bin_length, bin_type = struct.unpack_from("<II", data, json_start + json_length)
    assert bin_type == 0x004E4942
    assert json_start + json_length + 8 + bin_length == len(data)

    parsed = native.parse_glb(data)
    assert parsed.vertex_count == 4
    assert parsed.triangle_count == 2


def test_malformed_glb_raises_mesh3d_error():
    good = native.write_glb_bytes(native.parse_obj(SQUARE_OBJ))
    with pytest.raises(Mesh3DError):
        native.parse_glb(b"not a glb")
    with pytest.raises(Mesh3DError):
        native.parse_glb(good[:20])
    with pytest.raises(Mesh3DError):
        native.parse_glb(b"NOPE" + good[4:])


# --- 6. Mocked headless Blender invocation ---------------------------------


def _fake_interchange_runner(calls, vertex_count=12, triangle_count=6):
    """Stand-in for ``run_subprocess_binary`` that writes the output file."""

    def _runner(argv, timeout=None):
        call = {
            "argv": list(argv),
            "timeout": timeout,
            "script_text": "",
        }
        script_path = argv[argv.index("--python") + 1]
        call["script_exists"] = os.path.isfile(script_path)
        if call["script_exists"]:
            with open(script_path, "r", encoding="utf-8") as handle:
                call["script_text"] = handle.read()
        calls.append(call)

        output_path = argv[argv.index("--output") + 1]
        folder = os.path.dirname(output_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(output_path, "wb") as handle:
            handle.write(b"GLB-DATA")
        summary = {
            "vertex_count": vertex_count,
            "triangle_count": triangle_count,
            "output_path": output_path,
            "output_size_bytes": os.path.getsize(output_path),
        }
        stdout = blender_interchange.SUMMARY_MARKER + json.dumps(summary) + "\n"
        return 0, stdout, ""

    return _runner


def test_blender_fbx_to_glb_mocked_with_decimate_and_pack(tmp_path, monkeypatch):
    source = tmp_path / "character.fbx"
    source.write_bytes(b"fake fbx bytes")
    calls: list = []

    monkeypatch.setattr(
        blender_interchange, "get_blender_binary", lambda *_a, **_k: "blender-fake"
    )
    monkeypatch.setattr(
        blender_interchange,
        "run_subprocess_binary",
        _fake_interchange_runner(calls, vertex_count=12, triangle_count=6),
    )

    result = convert_mesh(
        str(source),
        "glb",
        output_dir=str(tmp_path / "out"),
        decimate_ratio=0.5,
        pack_textures=True,
    )

    assert result["success"] is True
    assert result["backend"] == "blender"
    assert result["sourceFormat"] == "fbx"
    assert result["targetFormat"] == "glb"
    assert result["vertexCount"] == 12
    assert result["triangleCount"] == 6
    assert result["outputSizeBytes"] == len(b"GLB-DATA")
    assert os.path.isfile(result["outputPath"])

    assert len(calls) == 1
    call = calls[0]
    argv = call["argv"]
    assert argv[0] == "blender-fake"
    assert "--background" in argv
    assert "-noaudio" in argv
    assert "--python" in argv
    assert "--" in argv
    assert call["timeout"] == 600.0
    assert call["script_exists"] is True

    assert argv[argv.index("--input") + 1] == os.path.abspath(str(source))
    assert argv[argv.index("--output") + 1] == os.path.abspath(result["outputPath"])
    assert argv[argv.index("--target-format") + 1] == "glb"
    assert argv[argv.index("--decimate-ratio") + 1] == "0.5"
    assert "--pack-textures" in argv

    assert "pack_all" in call["script_text"]
    assert "DECIMATE" in call["script_text"]
    assert "JCN_MESH3D_JSON:" in call["script_text"]
    assert "export_scene.gltf" in call["script_text"]

    # Temp script is cleaned up after the subprocess finishes.
    script_path = argv[argv.index("--python") + 1]
    assert not os.path.exists(script_path)


def test_blender_decimate_ratio_is_clamped_to_floor(tmp_path, monkeypatch):
    source = tmp_path / "model.fbx"
    source.write_bytes(b"fbx")
    calls: list = []
    monkeypatch.setattr(
        blender_interchange, "get_blender_binary", lambda *_a, **_k: "blender"
    )
    monkeypatch.setattr(
        blender_interchange,
        "run_subprocess_binary",
        _fake_interchange_runner(calls),
    )

    convert_mesh(
        str(source), "glb", output_dir=str(tmp_path / "out"), decimate_ratio=0.001
    )
    argv = calls[0]["argv"]
    assert argv[argv.index("--decimate-ratio") + 1] == "0.05"


def test_blender_interchange_script_compiles():
    compile(
        blender_interchange.BLENDER_INTERCHANGE_SCRIPT,
        "mesh3d_interchange.py",
        "exec",
    )


# --- 7. Missing Blender error and batch mixed results ----------------------


def test_missing_blender_for_fbx_raises_actionable_error(tmp_path, monkeypatch):
    source = tmp_path / "model.fbx"
    source.write_bytes(b"fbx")
    monkeypatch.setattr(
        blender_interchange, "get_blender_binary", lambda *_a, **_k: None
    )

    with pytest.raises(BlenderInterchangeError) as excinfo:
        convert_mesh(str(source), "glb", output_dir=str(tmp_path / "out"))
    message = str(excinfo.value)
    assert "Blender" in message
    assert "JANECONVERTER_BLENDER_PATH" in message


def test_prefer_blender_with_missing_blender_raises(tmp_path, monkeypatch):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")
    monkeypatch.setattr(
        blender_interchange, "get_blender_binary", lambda *_a, **_k: None
    )
    with pytest.raises(BlenderInterchangeError):
        convert_mesh(
            str(source),
            "stl",
            output_dir=str(tmp_path / "out"),
            prefer_blender=True,
        )


def test_batch_convert_meshes_mixed_success_and_failure(tmp_path):
    good_a = tmp_path / "a.obj"
    good_a.write_text(SQUARE_OBJ, encoding="utf-8")
    good_b = tmp_path / "b.obj"
    good_b.write_text(SQUARE_OBJ.replace("o square", "o other"), encoding="utf-8")
    missing = tmp_path / "missing.obj"
    bad = tmp_path / "bad.obj"
    bad.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\n", encoding="utf-8")  # no faces

    batch = batch_convert_meshes(
        [str(good_a), str(missing), str(bad), str(good_b)],
        "stl",
        output_dir=str(tmp_path / "out"),
    )

    assert batch["success"] is False
    assert batch["targetFormat"] == "stl"
    assert batch["total"] == 4
    assert batch["succeeded"] == 2
    assert batch["failed"] == 2
    assert len(batch["results"]) == 4

    successes = [item for item in batch["results"] if item["success"]]
    failures = [item for item in batch["results"] if not item["success"]]
    assert len(successes) == 2
    assert len(failures) == 2
    for item in successes:
        assert item["backend"] == "native"
        assert item["vertexCount"] == 4
        assert item["triangleCount"] == 2
        assert os.path.isfile(item["outputPath"])
    for item in failures:
        assert item["error"]
        assert item["outputPath"] == ""


def test_batch_convert_meshes_all_success(tmp_path):
    sources = []
    for name in ("one.obj", "two.obj"):
        path = tmp_path / name
        path.write_text(SQUARE_OBJ, encoding="utf-8")
        sources.append(str(path))

    batch = batch_convert_meshes(
        sources, "ply", output_dir=str(tmp_path / "out")
    )
    assert batch["success"] is True
    assert batch["total"] == 2
    assert batch["succeeded"] == 2
    assert batch["failed"] == 0
    for item in batch["results"]:
        assert item["success"] is True
        assert os.path.isfile(item["outputPath"])


# --- 8. Errors, size ceiling, and same-format safety -----------------------


def test_unsupported_formats_and_missing_source_raise_mesh3d_error(tmp_path):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")

    with pytest.raises(Mesh3DError):
        convert_mesh(str(tmp_path / "missing.obj"), "stl")
    with pytest.raises(Mesh3DError):
        convert_mesh(str(source), "mp4")
    with pytest.raises(Mesh3DError):
        convert_mesh(str(tmp_path / "model.unknown"), "stl")


def test_file_size_ceiling_is_enforced(tmp_path, monkeypatch):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")
    monkeypatch.setattr(native, "MAX_MESH_FILE_BYTES", 16)

    with pytest.raises(Mesh3DError) as excinfo:
        convert_mesh(str(source), "stl", output_dir=str(tmp_path / "out"))
    assert "too large" in str(excinfo.value)


def test_same_format_conversion_does_not_overwrite_source(tmp_path):
    source = tmp_path / "square.obj"
    source.write_text(SQUARE_OBJ, encoding="utf-8")
    original = source.read_bytes()

    result = convert_mesh(str(source), "obj")
    assert os.path.abspath(result["outputPath"]) != os.path.abspath(str(source))
    assert source.read_bytes() == original
    assert os.path.isfile(result["outputPath"])
