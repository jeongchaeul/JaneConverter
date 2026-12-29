"""
Pure-Python 3D mesh interchange model and native format parsers/writers.

Zero external dependencies: everything here runs on the standard library so
common 3D-to-3D conversions (``.obj``, ``.stl``, ``.ply``, ``.glb``) work in
milliseconds even on a machine without Blender installed.

The shared data model is :class:`SimpleMesh`: a triangle mesh with parallel
``vertices``, ``normals`` and ``uvs`` arrays plus ``faces`` holding triangle
index triples. Parsers triangulate polygons (fan triangulation) and compute
missing normals so writers always receive complete geometry.
"""

from __future__ import annotations

import base64
import json
import math
import os
import struct
from dataclasses import dataclass, field

# Safety ceiling for any mesh file read or written by the native backend.
MAX_MESH_FILE_BYTES = 512 * 1024 * 1024

NATIVE_FORMATS = ("obj", "stl", "ply", "glb")


class Mesh3DError(ValueError):
    """Raised when a 3D mesh file is malformed, unsupported or too large."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class SimpleMesh:
    """Triangle mesh with parallel vertex/normal/uv arrays."""

    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    normals: list[tuple[float, float, float]] = field(default_factory=list)
    uvs: list[tuple[float, float]] = field(default_factory=list)
    faces: list[tuple[int, int, int]] = field(default_factory=list)
    name: str = "mesh"

    @property
    def vertex_count(self) -> int:
        return len(self.vertices)

    @property
    def triangle_count(self) -> int:
        return len(self.faces)

    def normalized_normals(self) -> list[tuple[float, float, float]]:
        """Normals parallel to ``vertices``, computing smooth normals if absent."""
        if len(self.normals) == len(self.vertices) and self.vertices:
            return [(float(n[0]), float(n[1]), float(n[2])) for n in self.normals]
        return compute_vertex_normals(self.vertices, self.faces)

    def normalized_uvs(self) -> list[tuple[float, float]]:
        """UVs parallel to ``vertices``, defaulting to ``(0, 0)`` when absent."""
        if len(self.uvs) == len(self.vertices):
            return [(float(uv[0]), float(uv[1])) for uv in self.uvs]
        return [(0.0, 0.0) for _ in self.vertices]


def compute_vertex_normals(vertices, faces) -> list[tuple[float, float, float]]:
    """Area-weighted smooth vertex normals accumulated from triangle winding."""
    accumulators = [[0.0, 0.0, 0.0] for _ in vertices]
    for v0, v1, v2 in faces:
        ax, ay, az = vertices[v0]
        bx, by, bz = vertices[v1]
        cx, cy, cz = vertices[v2]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        for index in (v0, v1, v2):
            accumulator = accumulators[index]
            accumulator[0] += nx
            accumulator[1] += ny
            accumulator[2] += nz

    normals: list[tuple[float, float, float]] = []
    for nx, ny, nz in accumulators:
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length > 1e-12:
            normals.append((nx / length, ny / length, nz / length))
        else:
            normals.append((0.0, 0.0, 1.0))
    return normals


def _face_normal(a, b, c) -> tuple[float, float, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length > 1e-12:
        return (nx / length, ny / length, nz / length)
    return (0.0, 0.0, 0.0)


def _validate_mesh(mesh) -> None:
    if not isinstance(mesh, SimpleMesh):
        raise Mesh3DError("Expected a SimpleMesh instance")
    if not mesh.vertices:
        raise Mesh3DError("Mesh has no vertices")
    if not mesh.faces:
        raise Mesh3DError("Mesh has no triangle faces")
    for point in mesh.vertices:
        if not isinstance(point, (list, tuple)) or len(point) < 3:
            raise Mesh3DError("Mesh vertex must be a 3D coordinate")
        try:
            coordinates = (float(point[0]), float(point[1]), float(point[2]))
        except (TypeError, ValueError) as exc:
            raise Mesh3DError("Mesh vertex coordinates must be numeric") from exc
        if not all(math.isfinite(component) for component in coordinates):
            raise Mesh3DError("Mesh vertex coordinates must be finite numbers")
    vertex_count = len(mesh.vertices)
    for face in mesh.faces:
        if not isinstance(face, (list, tuple)) or len(face) != 3:
            raise Mesh3DError("Mesh faces must be triangles")
        for index in face:
            if isinstance(index, bool) or not isinstance(index, int):
                raise Mesh3DError(f"Mesh face index {index!r} must be an integer")
            if index < 0 or index >= vertex_count:
                raise Mesh3DError(
                    f"Mesh face index {index} is out of range for {vertex_count} vertices"
                )


def _finish_mesh(vertices, faces, name, normals=None, uvs=None) -> SimpleMesh:
    if normals is None or len(normals) != len(vertices):
        normals = compute_vertex_normals(vertices, faces)
    if uvs is None or len(uvs) != len(vertices):
        uvs = [(0.0, 0.0)] * len(vertices)
    else:
        uvs = [uv if uv is not None else (0.0, 0.0) for uv in uvs]
    return SimpleMesh(
        vertices=list(vertices),
        normals=list(normals),
        uvs=list(uvs),
        faces=list(faces),
        name=name or "mesh",
    )


def _intern_position(point, vertices, lookup) -> int:
    key = (round(point[0], 6), round(point[1], 6), round(point[2], 6))
    index = lookup.get(key)
    if index is None:
        index = len(vertices)
        lookup[key] = index
        vertices.append(point)
    return index


# ---------------------------------------------------------------------------
# File I/O helpers
# ---------------------------------------------------------------------------


def _read_file_bytes(path, label: str = "mesh") -> bytes:
    if not path:
        raise Mesh3DError(f"No {label} path supplied")
    if not os.path.exists(path):
        raise Mesh3DError(f"{label.capitalize()} file not found: {path}")
    if not os.path.isfile(path):
        raise Mesh3DError(f"{label.capitalize()} path is not a file: {path}")
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise Mesh3DError(f"Cannot stat {label} file {path}: {exc}") from exc
    if size <= 0:
        raise Mesh3DError(f"{label.capitalize()} file is empty: {path}")
    if size > MAX_MESH_FILE_BYTES:
        raise Mesh3DError(
            f"{label.capitalize()} file is too large ({size} bytes); "
            f"the safety ceiling is {MAX_MESH_FILE_BYTES} bytes"
        )
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise Mesh3DError(f"Cannot read {label} file {path}: {exc}") from exc


def _write_file_bytes(path, data: bytes) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            raise Mesh3DError(f"Cannot create output directory {folder}: {exc}") from exc
    temporary = f"{path}.part"
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise Mesh3DError(f"Cannot write mesh file {path}: {exc}") from exc


def _safe_name(name: str, fallback: str = "mesh") -> str:
    text = str(name or "").strip()
    if not text:
        return fallback
    cleaned = "".join("_" if ch.isspace() else ch for ch in text)
    return cleaned or fallback


# ---------------------------------------------------------------------------
# OBJ
# ---------------------------------------------------------------------------


def parse_obj(data, name: str = "mesh") -> SimpleMesh:
    """Parse Wavefront OBJ text/bytes into a triangulated :class:`SimpleMesh`.

    Supports ``v``, ``vn``, ``vt``, and ``f`` records, including ``v/vt/vn``
    spellings, negative (relative) indices, and quad/ngon fan triangulation.
    Vertices are split per unique (position, uv, normal) corner so UV and
    normal seams stay intact.
    """
    if isinstance(data, (bytes, bytearray)):
        text = bytes(data).decode("utf-8", errors="replace")
    elif isinstance(data, str):
        text = data
    else:
        raise Mesh3DError("OBJ parser expects text or bytes")

    positions: list[tuple[float, float, float]] = []
    texcoords: list[tuple[float, float]] = []
    normal_table: list[tuple[float, float, float]] = []

    lookup: dict[tuple[int, int, int], int] = {}
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float] | None] = []
    uvs: list[tuple[float, float]] = []
    faces: list[tuple[int, int, int]] = []
    missing_normals = False

    def _resolve(index: int, count: int, kind: str) -> int:
        if index > 0:
            resolved = index - 1
        elif index < 0:
            resolved = count + index
        else:
            raise Mesh3DError(f"OBJ {kind} index 0 is invalid")
        if resolved < 0 or resolved >= count:
            raise Mesh3DError(
                f"OBJ {kind} index {index} is out of range (have {count})"
            )
        return resolved

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v":
            if len(parts) < 4:
                raise Mesh3DError(f"OBJ line {line_number}: vertex needs 3 coordinates")
            try:
                positions.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError as exc:
                raise Mesh3DError(
                    f"OBJ line {line_number}: invalid vertex coordinate"
                ) from exc
        elif tag == "vt":
            if len(parts) < 3:
                raise Mesh3DError(
                    f"OBJ line {line_number}: texture coordinate needs 2 values"
                )
            try:
                texcoords.append((float(parts[1]), float(parts[2])))
            except ValueError as exc:
                raise Mesh3DError(
                    f"OBJ line {line_number}: invalid texture coordinate"
                ) from exc
        elif tag == "vn":
            if len(parts) < 4:
                raise Mesh3DError(f"OBJ line {line_number}: normal needs 3 values")
            try:
                normal_table.append(
                    (float(parts[1]), float(parts[2]), float(parts[3]))
                )
            except ValueError as exc:
                raise Mesh3DError(f"OBJ line {line_number}: invalid normal") from exc
        elif tag == "f":
            corners = parts[1:]
            if len(corners) < 3:
                continue
            corner_ids: list[int] = []
            for token in corners:
                pieces = token.split("/")
                if len(pieces) > 3:
                    raise Mesh3DError(
                        f"OBJ line {line_number}: malformed face vertex {token!r}"
                    )
                try:
                    v_index = int(pieces[0])
                except ValueError as exc:
                    raise Mesh3DError(
                        f"OBJ line {line_number}: invalid face vertex {token!r}"
                    ) from exc
                vt_index = None
                vn_index = None
                if len(pieces) >= 2 and pieces[1]:
                    try:
                        vt_index = int(pieces[1])
                    except ValueError as exc:
                        raise Mesh3DError(
                            f"OBJ line {line_number}: invalid face texture index {token!r}"
                        ) from exc
                if len(pieces) >= 3 and pieces[2]:
                    try:
                        vn_index = int(pieces[2])
                    except ValueError as exc:
                        raise Mesh3DError(
                            f"OBJ line {line_number}: invalid face normal index {token!r}"
                        ) from exc

                resolved_v = _resolve(v_index, len(positions), "vertex")
                resolved_vt = (
                    _resolve(vt_index, len(texcoords), "texture coordinate")
                    if vt_index is not None
                    else None
                )
                resolved_vn = (
                    _resolve(vn_index, len(normal_table), "normal")
                    if vn_index is not None
                    else None
                )
                key = (
                    resolved_v,
                    resolved_vt if resolved_vt is not None else -1,
                    resolved_vn if resolved_vn is not None else -1,
                )
                vertex_id = lookup.get(key)
                if vertex_id is None:
                    vertex_id = len(vertices)
                    lookup[key] = vertex_id
                    vertices.append(positions[resolved_v])
                    if resolved_vn is not None:
                        normals.append(normal_table[resolved_vn])
                    else:
                        normals.append(None)
                        missing_normals = True
                    if resolved_vt is not None:
                        uvs.append(texcoords[resolved_vt])
                    else:
                        uvs.append((0.0, 0.0))
                corner_ids.append(vertex_id)

            first = corner_ids[0]
            for offset in range(1, len(corner_ids) - 1):
                faces.append((first, corner_ids[offset], corner_ids[offset + 1]))

    if not faces:
        raise Mesh3DError("OBJ file contains no triangle or polygon faces")

    if missing_normals:
        computed = compute_vertex_normals(vertices, faces)
        normals = [
            computed[index] if normals[index] is None else normals[index]
            for index in range(len(vertices))
        ]

    return SimpleMesh(
        vertices=vertices,
        normals=normals,  # type: ignore[arg-type]
        uvs=uvs,
        faces=faces,
        name=name or "mesh",
    )


def parse_obj_file(path: str) -> SimpleMesh:
    data = _read_file_bytes(path, "OBJ")
    name = os.path.splitext(os.path.basename(str(path)))[0] or "mesh"
    return parse_obj(data, name=name)


def write_obj_text(mesh: SimpleMesh) -> str:
    _validate_mesh(mesh)
    normals = mesh.normalized_normals()
    uvs = mesh.normalized_uvs()
    object_name = _safe_name(mesh.name)
    lines = ["# JaneConverter mesh3d OBJ", f"o {object_name}"]
    for x, y, z in mesh.vertices:
        lines.append(f"v {x:.6f} {y:.6f} {z:.6f}")
    for u, v in uvs:
        lines.append(f"vt {u:.6f} {v:.6f}")
    for nx, ny, nz in normals:
        lines.append(f"vn {nx:.6f} {ny:.6f} {nz:.6f}")
    for v0, v1, v2 in mesh.faces:
        a, b, c = v0 + 1, v1 + 1, v2 + 1
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    return "\n".join(lines) + "\n"


def write_obj(path: str, mesh: SimpleMesh) -> None:
    _write_file_bytes(path, write_obj_text(mesh).encode("utf-8"))


# ---------------------------------------------------------------------------
# STL
# ---------------------------------------------------------------------------

_STL_FACET = struct.Struct("<12fH")


def _looks_binary_stl(data: bytes) -> bool:
    if len(data) < 84:
        return False
    count = struct.unpack_from("<I", data, 80)[0]
    expected = 84 + count * 50
    if expected == len(data):
        return True
    head = data[:1024].lstrip().lower()
    if head.startswith(b"solid") and (b"facet" in head or b"endsolid" in head):
        return False
    return expected <= len(data)


def _parse_stl_binary(data: bytes, name: str) -> SimpleMesh:
    if len(data) < 84:
        raise Mesh3DError("Binary STL file is too short to hold a header")
    count = struct.unpack_from("<I", data, 80)[0]
    expected = 84 + count * 50
    if len(data) < expected:
        raise Mesh3DError(
            f"Binary STL is truncated: header declares {count} triangles "
            f"({expected} bytes) but file has {len(data)} bytes"
        )
    vertices: list[tuple[float, float, float]] = []
    lookup: dict[tuple[float, float, float], int] = {}
    faces: list[tuple[int, int, int]] = []
    offset = 84
    for _ in range(count):
        values = _STL_FACET.unpack_from(data, offset)
        offset += 50
        a = (values[3], values[4], values[5])
        b = (values[6], values[7], values[8])
        c = (values[9], values[10], values[11])
        if not all(math.isfinite(component) for point in (a, b, c) for component in point):
            raise Mesh3DError("Binary STL contains a non-finite vertex coordinate")
        v0 = _intern_position(a, vertices, lookup)
        v1 = _intern_position(b, vertices, lookup)
        v2 = _intern_position(c, vertices, lookup)
        if v0 == v1 or v1 == v2 or v0 == v2:
            continue
        faces.append((v0, v1, v2))
    if not faces:
        raise Mesh3DError("Binary STL file contains no valid triangles")
    return _finish_mesh(vertices, faces, name)


def _parse_stl_ascii(data: bytes, name: str) -> SimpleMesh:
    text = data.decode("utf-8", errors="replace")
    vertices: list[tuple[float, float, float]] = []
    lookup: dict[tuple[float, float, float], int] = {}
    faces: list[tuple[int, int, int]] = []
    current: list[int] = []

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        head = tokens[0].lower()
        if head in ("solid", "endsolid", "facet", "outer"):
            continue
        if head in ("endloop", "endfacet"):
            if current:
                if len(current) != 3:
                    raise Mesh3DError(
                        f"ASCII STL line {line_number}: facet has {len(current)} "
                        "vertices, expected 3"
                    )
                if current[0] != current[1] and current[1] != current[2] and current[0] != current[2]:
                    faces.append((current[0], current[1], current[2]))
                current = []
            continue
        if head == "vertex":
            if len(tokens) < 4:
                raise Mesh3DError(
                    f"ASCII STL line {line_number}: vertex needs 3 coordinates"
                )
            try:
                point = (float(tokens[1]), float(tokens[2]), float(tokens[3]))
            except ValueError as exc:
                raise Mesh3DError(
                    f"ASCII STL line {line_number}: invalid vertex coordinate"
                ) from exc
            if not all(math.isfinite(component) for component in point):
                raise Mesh3DError(
                    f"ASCII STL line {line_number}: non-finite vertex coordinate"
                )
            current.append(_intern_position(point, vertices, lookup))
            continue
        raise Mesh3DError(
            f"ASCII STL line {line_number}: unexpected keyword {tokens[0]!r}"
        )

    if current:
        if len(current) == 3:
            if current[0] != current[1] and current[1] != current[2] and current[0] != current[2]:
                faces.append((current[0], current[1], current[2]))
        else:
            raise Mesh3DError("ASCII STL has an unterminated facet")

    if not faces:
        raise Mesh3DError("ASCII STL file contains no triangles")
    return _finish_mesh(vertices, faces, name)


def parse_stl(data, name: str = "mesh") -> SimpleMesh:
    """Parse ASCII or binary STL bytes into a :class:`SimpleMesh`."""
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    if not isinstance(data, (bytes, bytearray)):
        raise Mesh3DError("STL parser expects bytes or text")
    data = bytes(data)
    if len(data) < 15:
        raise Mesh3DError("STL file is too short to contain geometry")
    if _looks_binary_stl(data):
        return _parse_stl_binary(data, name)
    return _parse_stl_ascii(data, name)


def parse_stl_file(path: str) -> SimpleMesh:
    data = _read_file_bytes(path, "STL")
    name = os.path.splitext(os.path.basename(str(path)))[0] or "mesh"
    return parse_stl(data, name=name)


def write_stl(path: str, mesh: SimpleMesh, binary: bool = True) -> None:
    """Write a binary (default) or ASCII STL with computed face normals."""
    _validate_mesh(mesh)
    vertices = mesh.vertices
    safe_name = _safe_name(mesh.name)
    if binary:
        header = b"JaneConverter mesh3d binary STL"[:80].ljust(80, b" ")
        chunks = [header, struct.pack("<I", len(mesh.faces))]
        for v0, v1, v2 in mesh.faces:
            a = vertices[v0]
            b = vertices[v1]
            c = vertices[v2]
            nx, ny, nz = _face_normal(a, b, c)
            chunks.append(
                _STL_FACET.pack(
                    nx, ny, nz,
                    a[0], a[1], a[2],
                    b[0], b[1], b[2],
                    c[0], c[1], c[2],
                    0,
                )
            )
        _write_file_bytes(path, b"".join(chunks))
        return

    lines = [f"solid {safe_name}"]
    for v0, v1, v2 in mesh.faces:
        a = vertices[v0]
        b = vertices[v1]
        c = vertices[v2]
        nx, ny, nz = _face_normal(a, b, c)
        lines.append(f"  facet normal {nx:.6f} {ny:.6f} {nz:.6f}")
        lines.append("    outer loop")
        for point in (a, b, c):
            lines.append(f"      vertex {point[0]:.6f} {point[1]:.6f} {point[2]:.6f}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {safe_name}")
    _write_file_bytes(path, ("\n".join(lines) + "\n").encode("utf-8"))


# ---------------------------------------------------------------------------
# PLY
# ---------------------------------------------------------------------------

_PLY_TYPES = {
    "char": "b", "int8": "b",
    "uchar": "B", "uint8": "B",
    "short": "h", "int16": "h",
    "ushort": "H", "uint16": "H",
    "int": "i", "int32": "i",
    "uint": "I", "uint32": "I",
    "float": "f", "float32": "f",
    "double": "d", "float64": "d",
}

_PLY_FLOAT_TYPES = frozenset({"float", "float32", "double", "float64"})


def _split_ply_header(data: bytes) -> tuple[list[str], int]:
    if not data.startswith(b"ply"):
        raise Mesh3DError("PLY file must start with the 'ply' magic line")
    lines: list[str] = []
    position = 0
    while True:
        newline = data.find(b"\n", position)
        if newline == -1:
            raise Mesh3DError("PLY header is missing 'end_header'")
        raw = data[position:newline]
        position = newline + 1
        line = raw.decode("latin-1").strip()
        lines.append(line)
        if line == "end_header":
            break
        if len(lines) > 10000:
            raise Mesh3DError("PLY header is unreasonably large")
    if not lines or lines[0].lower() != "ply":
        raise Mesh3DError("PLY file must start with the 'ply' magic line")
    return lines, position


def _parse_ply_header(lines: list[str]) -> tuple[str, list[dict]]:
    data_format = ""
    elements: list[dict] = []
    current = None
    for line in lines[1:-1]:
        if not line or line.startswith("comment") or line.startswith("obj_info"):
            continue
        tokens = line.split()
        keyword = tokens[0].lower()
        if keyword == "format":
            if len(tokens) < 3:
                raise Mesh3DError(f"Malformed PLY format line: {line!r}")
            data_format = tokens[1].lower()
        elif keyword == "element":
            if len(tokens) < 3:
                raise Mesh3DError(f"Malformed PLY element line: {line!r}")
            try:
                count = int(tokens[2])
            except ValueError as exc:
                raise Mesh3DError(f"PLY element has invalid count: {line!r}") from exc
            if count < 0:
                raise Mesh3DError(f"PLY element has negative count: {line!r}")
            current = {"name": tokens[1].lower(), "count": count, "properties": []}
            elements.append(current)
        elif keyword == "property":
            if current is None:
                raise Mesh3DError("PLY property appears before any element declaration")
            if len(tokens) < 3:
                raise Mesh3DError(f"Malformed PLY property line: {line!r}")
            if tokens[1].lower() == "list":
                if len(tokens) < 5:
                    raise Mesh3DError(f"Malformed PLY list property line: {line!r}")
                count_type = tokens[2].lower()
                item_type = tokens[3].lower()
                if count_type not in _PLY_TYPES or item_type not in _PLY_TYPES:
                    raise Mesh3DError(
                        f"PLY list property uses an unsupported type: {line!r}"
                    )
                current["properties"].append(
                    {
                        "kind": "list",
                        "count_type": count_type,
                        "item_type": item_type,
                        "name": tokens[4],
                    }
                )
            else:
                prop_type = tokens[1].lower()
                if prop_type not in _PLY_TYPES:
                    raise Mesh3DError(
                        f"PLY property uses an unsupported type: {line!r}"
                    )
                current["properties"].append(
                    {"kind": "scalar", "type": prop_type, "name": tokens[2]}
                )
    if data_format not in ("ascii", "binary_little_endian", "binary_big_endian"):
        raise Mesh3DError(f"Unsupported or missing PLY format: {data_format!r}")
    return data_format, elements


def _ply_convert_scalar(token: str, type_name: str):
    if type_name in _PLY_FLOAT_TYPES:
        try:
            value = float(token)
        except ValueError as exc:
            raise Mesh3DError(f"Invalid PLY floating point value: {token!r}") from exc
        if not math.isfinite(value):
            raise Mesh3DError(f"PLY floating point value is not finite: {token!r}")
        return value
    try:
        return int(token)
    except ValueError:
        try:
            return int(float(token))
        except ValueError as exc:
            raise Mesh3DError(f"Invalid PLY integer value: {token!r}") from exc


def _ply_extract_vertex(record: dict):
    for key in ("x", "y", "z"):
        if key not in record:
            raise Mesh3DError(f"PLY vertex is missing its {key!r} coordinate")
    point = (float(record["x"]), float(record["y"]), float(record["z"]))
    if not all(math.isfinite(component) for component in point):
        raise Mesh3DError("PLY vertex has a non-finite coordinate")
    normal = None
    if all(key in record for key in ("nx", "ny", "nz")):
        normal = (float(record["nx"]), float(record["ny"]), float(record["nz"]))
    uv = None
    if "u" in record and "v" in record:
        uv = (float(record["u"]), float(record["v"]))
    elif "s" in record and "t" in record:
        uv = (float(record["s"]), float(record["t"]))
    elif "texture_u" in record and "texture_v" in record:
        uv = (float(record["texture_u"]), float(record["texture_v"]))
    return point, normal, uv


def _ply_face_indices(record: dict) -> list:
    for key in ("vertex_indices", "vertex_index", "vertex_indexes"):
        value = record.get(key)
        if isinstance(value, list):
            return value
    for value in record.values():
        if isinstance(value, list):
            return value
    raise Mesh3DError("PLY face record has no vertex index list")


def _read_ply_binary_scalar(data: bytes, cursor: int, endian: str, type_name: str):
    code = _PLY_TYPES[type_name]
    fmt = endian + code
    size = struct.calcsize(fmt)
    if cursor + size > len(data):
        raise Mesh3DError("PLY binary data is truncated")
    value = struct.unpack_from(fmt, data, cursor)[0]
    return value, cursor + size


def _read_ply_binary_list(data: bytes, cursor: int, endian: str, prop: dict):
    count_value, cursor = _read_ply_binary_scalar(
        data, cursor, endian, prop["count_type"]
    )
    count = int(count_value)
    if count < 0:
        raise Mesh3DError("PLY list property has a negative length")
    item_code = _PLY_TYPES[prop["item_type"]]
    item_fmt = endian + item_code
    item_size = struct.calcsize(item_fmt)
    total = count * item_size
    if cursor + total > len(data):
        raise Mesh3DError("PLY binary list property extends past the end of the file")
    values = (
        list(struct.unpack_from(f"{endian}{count}{item_code}", data, cursor))
        if count
        else []
    )
    return values, cursor + total


def _read_ply_binary_record(data: bytes, cursor: int, endian: str, properties: list):
    record = {}
    for prop in properties:
        if prop["kind"] == "list":
            values, cursor = _read_ply_binary_list(data, cursor, endian, prop)
            record[prop["name"].lower()] = values
        else:
            value, cursor = _read_ply_binary_scalar(data, cursor, endian, prop["type"])
            record[prop["name"].lower()] = value
    return record, cursor


def _parse_ply_ascii(text: str, elements: list[dict], name: str) -> SimpleMesh:
    tokens = text.split()
    index = 0
    vertices: list[tuple[float, float, float]] = []
    normals: list = []
    uvs: list = []
    polygons: list[list] = []

    def next_token() -> str:
        nonlocal index
        if index >= len(tokens):
            raise Mesh3DError("PLY ASCII data ended unexpectedly")
        token = tokens[index]
        index += 1
        return token

    for element in elements:
        properties = element["properties"]
        element_name = element["name"]
        for _ in range(element["count"]):
            record = {}
            for prop in properties:
                if prop["kind"] == "list":
                    raw_count = _ply_convert_scalar(next_token(), prop["count_type"])
                    list_count = int(raw_count)
                    if list_count < 0 or list_count > 10_000_000:
                        raise Mesh3DError("PLY list property has an invalid length")
                    values = [
                        _ply_convert_scalar(next_token(), prop["item_type"])
                        for _item in range(list_count)
                    ]
                    record[prop["name"].lower()] = values
                else:
                    record[prop["name"].lower()] = _ply_convert_scalar(
                        next_token(), prop["type"]
                    )
            if element_name == "vertex":
                point, normal, uv = _ply_extract_vertex(record)
                vertices.append(point)
                normals.append(normal)
                uvs.append(uv)
            elif element_name == "face":
                polygons.append(_ply_face_indices(record))
    return _build_ply_mesh(vertices, normals, uvs, polygons, name)


def _parse_ply_binary(
    data: bytes, start: int, endian: str, elements: list[dict], name: str
) -> SimpleMesh:
    cursor = start
    vertices: list[tuple[float, float, float]] = []
    normals: list = []
    uvs: list = []
    polygons: list[list] = []

    for element in elements:
        properties = element["properties"]
        element_name = element["name"]
        count = element["count"]

        if (
            element_name == "vertex"
            and properties
            and all(prop["kind"] == "scalar" for prop in properties)
        ):
            prop_names = [prop["name"].lower() for prop in properties]
            fmt = endian + "".join(_PLY_TYPES[prop["type"]] for prop in properties)
            record_struct = struct.Struct(fmt)
            total = record_struct.size * count
            if cursor + total > len(data):
                raise Mesh3DError("PLY binary vertex data is truncated")
            end = cursor + total
            for values in record_struct.iter_unpack(data[cursor:end]):
                record = dict(zip(prop_names, values))
                point, normal, uv = _ply_extract_vertex(record)
                vertices.append(point)
                normals.append(normal)
                uvs.append(uv)
            cursor = end
            continue

        if (
            element_name == "face"
            and len(properties) == 1
            and properties[0]["kind"] == "list"
        ):
            prop = properties[0]
            count_code = _PLY_TYPES[prop["count_type"]]
            item_code = _PLY_TYPES[prop["item_type"]]
            count_struct = struct.Struct(endian + count_code)
            count_size = count_struct.size
            item_size = struct.calcsize(endian + item_code)
            for _ in range(count):
                if cursor + count_size > len(data):
                    raise Mesh3DError("PLY binary face data is truncated")
                list_count = int(count_struct.unpack_from(data, cursor)[0])
                cursor += count_size
                if list_count < 0:
                    raise Mesh3DError("PLY face has a negative index count")
                total = list_count * item_size
                if cursor + total > len(data):
                    raise Mesh3DError(
                        "PLY binary face index list extends past the end of the file"
                    )
                values = (
                    list(
                        struct.unpack_from(
                            f"{endian}{list_count}{item_code}", data, cursor
                        )
                    )
                    if list_count
                    else []
                )
                cursor += total
                polygons.append(values)
            continue

        for _ in range(count):
            record, cursor = _read_ply_binary_record(
                data, cursor, endian, properties
            )
            if element_name == "vertex":
                point, normal, uv = _ply_extract_vertex(record)
                vertices.append(point)
                normals.append(normal)
                uvs.append(uv)
            elif element_name == "face":
                polygons.append(_ply_face_indices(record))

    return _build_ply_mesh(vertices, normals, uvs, polygons, name)


def _build_ply_mesh(vertices, normals, uvs, polygons, name: str) -> SimpleMesh:
    if not vertices:
        raise Mesh3DError("PLY file contains no vertices")
    if not polygons:
        raise Mesh3DError("PLY file contains no faces")
    vertex_count = len(vertices)
    faces: list[tuple[int, int, int]] = []
    for polygon in polygons:
        if len(polygon) < 3:
            continue
        indices: list[int] = []
        for raw_index in polygon:
            try:
                index = int(raw_index)
            except (TypeError, ValueError) as exc:
                raise Mesh3DError(
                    f"PLY face has an invalid vertex index: {raw_index!r}"
                ) from exc
            if index < 0 or index >= vertex_count:
                raise Mesh3DError(
                    f"PLY face index {index} is out of range for {vertex_count} vertices"
                )
            indices.append(index)
        first = indices[0]
        for offset in range(1, len(indices) - 1):
            faces.append((first, indices[offset], indices[offset + 1]))
    if not faces:
        raise Mesh3DError("PLY file contains no triangle or polygon faces")
    return _finish_mesh(vertices, faces, name, normals=normals, uvs=uvs)


def parse_ply(data, name: str = "mesh") -> SimpleMesh:
    """Parse ASCII or binary PLY bytes into a triangulated :class:`SimpleMesh`."""
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    if not isinstance(data, (bytes, bytearray)):
        raise Mesh3DError("PLY parser expects bytes or text")
    data = bytes(data)
    lines, start = _split_ply_header(data)
    data_format, elements = _parse_ply_header(lines)
    if data_format == "ascii":
        text = data[start:].decode("utf-8", errors="replace")
        return _parse_ply_ascii(text, elements, name)
    endian = "<" if data_format == "binary_little_endian" else ">"
    return _parse_ply_binary(data, start, endian, elements, name)


def parse_ply_file(path: str) -> SimpleMesh:
    data = _read_file_bytes(path, "PLY")
    name = os.path.splitext(os.path.basename(str(path)))[0] or "mesh"
    return parse_ply(data, name=name)


def write_ply(path: str, mesh: SimpleMesh, binary: bool = True) -> None:
    """Write a binary little-endian (default) or ASCII PLY file."""
    _validate_mesh(mesh)
    normals = mesh.normalized_normals()
    uvs = mesh.normalized_uvs()
    header = [
        "ply",
        "format binary_little_endian 1.0" if binary else "format ascii 1.0",
        "comment JaneConverter mesh3d",
        f"element vertex {len(mesh.vertices)}",
        "property float x",
        "property float y",
        "property float z",
        "property float nx",
        "property float ny",
        "property float nz",
        "property float u",
        "property float v",
        f"element face {len(mesh.faces)}",
        "property list uchar int vertex_indices",
        "end_header",
    ]
    header_bytes = ("\n".join(header) + "\n").encode("ascii")

    if binary:
        chunks = [header_bytes]
        vertex_struct = struct.Struct("<8f")
        for index, (x, y, z) in enumerate(mesh.vertices):
            nx, ny, nz = normals[index]
            u, v = uvs[index]
            chunks.append(vertex_struct.pack(x, y, z, nx, ny, nz, u, v))
        face_struct = struct.Struct("<B3i")
        for v0, v1, v2 in mesh.faces:
            chunks.append(face_struct.pack(3, v0, v1, v2))
        _write_file_bytes(path, b"".join(chunks))
        return

    lines: list[str] = []
    for index, (x, y, z) in enumerate(mesh.vertices):
        nx, ny, nz = normals[index]
        u, v = uvs[index]
        lines.append(
            f"{x:.6f} {y:.6f} {z:.6f} {nx:.6f} {ny:.6f} {nz:.6f} {u:.6f} {v:.6f}"
        )
    for v0, v1, v2 in mesh.faces:
        lines.append(f"3 {v0} {v1} {v2}")
    body = "\n".join(lines) + ("\n" if lines else "")
    _write_file_bytes(path, header_bytes + body.encode("ascii"))


# ---------------------------------------------------------------------------
# GLB (glTF 2.0 binary)
# ---------------------------------------------------------------------------

_GLB_MAGIC = b"glTF"
_GLB_JSON_CHUNK = 0x4E4F534A
_GLB_BIN_CHUNK = 0x004E4942

_GLTF_COMPONENT_TYPES = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_GLTF_TYPE_COUNTS = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def _parse_glb_document(data: bytes) -> tuple[dict, bytes | None]:
    if len(data) < 12:
        raise Mesh3DError("GLB file is too short to hold a header")
    magic, version, total_length = struct.unpack_from("<4sII", data, 0)
    if magic != _GLB_MAGIC:
        raise Mesh3DError(
            f"GLB magic header is invalid: expected b'glTF', got {magic!r}"
        )
    if version != 2:
        raise Mesh3DError(
            f"Unsupported GLB container version {version}; glTF 2.0 is required"
        )
    if total_length < 12 or total_length > len(data):
        raise Mesh3DError(
            f"GLB header length {total_length} does not fit file size {len(data)}"
        )

    offset = 12
    json_chunk = None
    bin_chunk = None
    while offset + 8 <= total_length:
        chunk_length, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        chunk_end = offset + chunk_length
        if chunk_end > total_length or chunk_end > len(data):
            raise Mesh3DError("GLB chunk extends past the end of the file")
        chunk_data = data[offset:chunk_end]
        offset = chunk_end
        if json_chunk is None:
            if chunk_type != _GLB_JSON_CHUNK:
                raise Mesh3DError("The first GLB chunk must be the JSON chunk")
            json_chunk = chunk_data
        elif chunk_type == _GLB_BIN_CHUNK and bin_chunk is None:
            bin_chunk = chunk_data

    if json_chunk is None:
        raise Mesh3DError("GLB file contains no JSON chunk")
    try:
        document = json.loads(json_chunk.decode("utf-8").rstrip("\x00 \t\r\n"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Mesh3DError(f"GLB JSON chunk is invalid: {exc}") from exc
    if not isinstance(document, dict):
        raise Mesh3DError("GLB JSON chunk must be a JSON object")
    return document, bin_chunk


def _glb_buffer_bytes(document: dict, bin_chunk, index: int, cache: dict) -> bytes:
    if index in cache:
        return cache[index]
    buffers = document.get("buffers") or []
    if not isinstance(buffers, list) or index < 0 or index >= len(buffers):
        raise Mesh3DError(f"glTF buffer index {index} is out of range")
    buffer = buffers[index]
    if not isinstance(buffer, dict):
        raise Mesh3DError("glTF buffer entry is malformed")
    uri = buffer.get("uri")
    declared = buffer.get("byteLength")
    if uri is None:
        if index == 0 and bin_chunk is not None:
            payload = bin_chunk
        else:
            raise Mesh3DError("glTF buffer has no BIN chunk or URI")
    elif isinstance(uri, str) and uri.startswith("data:"):
        try:
            _header, _separator, encoded = uri.partition(",")
            payload = base64.b64decode(encoded)
        except Exception as exc:
            raise Mesh3DError(f"glTF data URI buffer could not be decoded: {exc}") from exc
    else:
        raise Mesh3DError(
            "GLB references an external buffer URI, which the native parser "
            "does not support; use the Blender backend instead"
        )
    if isinstance(declared, int) and declared >= 0 and len(payload) < declared:
        raise Mesh3DError("glTF buffer is shorter than its declared byteLength")
    cache[index] = payload
    return payload


def _normalize_gltf_values(values, component_type: int):
    if component_type == 5120:
        scale, minimum = 127.0, -1.0
    elif component_type == 5121:
        scale, minimum = 255.0, 0.0
    elif component_type == 5122:
        scale, minimum = 32767.0, -1.0
    elif component_type == 5123:
        scale, minimum = 65535.0, 0.0
    elif component_type == 5125:
        scale, minimum = 4294967295.0, 0.0
    else:
        return values

    def _convert(value):
        if isinstance(value, tuple):
            return tuple(max(component / scale, minimum) for component in value)
        return max(value / scale, minimum)

    return [_convert(value) for value in values]


def _read_gltf_accessor(
    document: dict, accessor_index, bin_chunk, cache: dict
) -> list:
    accessors = document.get("accessors") or []
    if (
        not isinstance(accessors, list)
        or not isinstance(accessor_index, int)
        or accessor_index < 0
        or accessor_index >= len(accessors)
    ):
        raise Mesh3DError(f"glTF accessor index {accessor_index!r} is out of range")
    accessor = accessors[accessor_index]
    if not isinstance(accessor, dict):
        raise Mesh3DError("glTF accessor entry is malformed")
    component_type = accessor.get("componentType")
    if component_type not in _GLTF_COMPONENT_TYPES:
        raise Mesh3DError(
            f"glTF accessor uses an unsupported componentType {component_type!r}"
        )
    type_name = accessor.get("type")
    if type_name not in _GLTF_TYPE_COUNTS:
        raise Mesh3DError(f"glTF accessor uses an unsupported type {type_name!r}")
    count = accessor.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise Mesh3DError("glTF accessor has an invalid count")
    components = _GLTF_TYPE_COUNTS[type_name]
    code, component_size = _GLTF_COMPONENT_TYPES[component_type]
    normalized = bool(accessor.get("normalized", False))
    byte_offset = accessor.get("byteOffset", 0) or 0
    buffer_view_index = accessor.get("bufferView")

    if buffer_view_index is None:
        zero = tuple([0.0] * components) if components > 1 else 0.0
        return [zero for _ in range(count)]

    buffer_views = document.get("bufferViews") or []
    if (
        not isinstance(buffer_views, list)
        or not isinstance(buffer_view_index, int)
        or buffer_view_index < 0
        or buffer_view_index >= len(buffer_views)
    ):
        raise Mesh3DError(
            f"glTF bufferView index {buffer_view_index!r} is out of range"
        )
    view = buffer_views[buffer_view_index]
    if not isinstance(view, dict):
        raise Mesh3DError("glTF bufferView entry is malformed")
    buffer_index = view.get("buffer")
    if not isinstance(buffer_index, int):
        raise Mesh3DError("glTF bufferView has no buffer index")
    payload = _glb_buffer_bytes(document, bin_chunk, buffer_index, cache)
    view_offset = view.get("byteOffset", 0) or 0
    view_length = view.get("byteLength")
    if isinstance(view_length, bool) or not isinstance(view_length, int) or view_length < 0:
        raise Mesh3DError("glTF bufferView has an invalid byteLength")
    if view_offset < 0 or view_offset + view_length > len(payload):
        raise Mesh3DError("glTF bufferView extends past the end of its buffer")
    if byte_offset < 0:
        raise Mesh3DError("glTF accessor has a negative byteOffset")

    element_size = component_size * components
    stride = view.get("byteStride") or 0
    if stride and stride < element_size:
        raise Mesh3DError(
            "glTF bufferView byteStride is smaller than its accessor element size"
        )

    if count == 0:
        return []

    view_end = view_offset + view_length
    if not stride or stride == element_size:
        start = view_offset + byte_offset
        needed = count * element_size
        if start + needed > view_end:
            raise Mesh3DError("glTF accessor extends past the end of its bufferView")
        flat = struct.unpack_from(f"<{count * components}{code}", payload, start)
        if components == 1:
            values = list(flat)
        else:
            values = [
                tuple(flat[i : i + components])
                for i in range(0, len(flat), components)
            ]
    else:
        start = view_offset + byte_offset
        fmt = f"<{components}{code}"
        values = []
        for index in range(count):
            position = start + index * stride
            if position + element_size > view_end:
                raise Mesh3DError("glTF accessor extends past the end of its bufferView")
            chunk = struct.unpack_from(fmt, payload, position)
            values.append(chunk[0] if components == 1 else chunk)

    if normalized:
        values = _normalize_gltf_values(values, component_type)
    return values


def _identity_matrix() -> tuple:
    return (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    )


def _mat4_multiply(a, b):
    if a is None:
        return b
    if b is None:
        return a
    result = [0.0] * 16
    for row in range(4):
        for column in range(4):
            total = 0.0
            for k in range(4):
                total += a[row * 4 + k] * b[k * 4 + column]
            result[row * 4 + column] = total
    return tuple(result)


def _vec3_or_default(value, default):
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return (float(value[0]), float(value[1]), float(value[2]))
        except (TypeError, ValueError):
            return default
    return default


def _node_local_matrix(node: dict):
    matrix = node.get("matrix")
    if isinstance(matrix, list) and len(matrix) == 16:
        try:
            column_major = [float(value) for value in matrix]
        except (TypeError, ValueError):
            return None
        # glTF stores matrices column-major; convert to row-major.
        return tuple(
            column_major[column * 4 + row]
            for row in range(4)
            for column in range(4)
        )
    translation = node.get("translation")
    rotation = node.get("rotation")
    scale = node.get("scale")
    if translation is None and rotation is None and scale is None:
        return None
    tx, ty, tz = _vec3_or_default(translation, (0.0, 0.0, 0.0))
    sx, sy, sz = _vec3_or_default(scale, (1.0, 1.0, 1.0))
    if isinstance(rotation, (list, tuple)) and len(rotation) >= 4:
        try:
            x, y, z, w = (float(rotation[0]), float(rotation[1]), float(rotation[2]), float(rotation[3]))
        except (TypeError, ValueError):
            x, y, z, w = 0.0, 0.0, 0.0, 1.0
    else:
        x, y, z, w = 0.0, 0.0, 0.0, 1.0
    length = math.sqrt(x * x + y * y + z * z + w * w)
    if length > 1e-12:
        x, y, z, w = x / length, y / length, z / length, w / length
    else:
        x, y, z, w = 0.0, 0.0, 0.0, 1.0
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    r00, r01, r02 = 1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)
    r10, r11, r12 = 2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)
    r20, r21, r22 = 2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)
    return (
        r00 * sx, r01 * sy, r02 * sz, tx,
        r10 * sx, r11 * sy, r12 * sz, ty,
        r20 * sx, r21 * sy, r22 * sz, tz,
        0.0, 0.0, 0.0, 1.0,
    )


def _collect_mesh_instances(document: dict) -> list[tuple[int, object]]:
    nodes = document.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return []
    roots = None
    scenes = document.get("scenes")
    if isinstance(scenes, list) and scenes:
        scene_index = document.get("scene", 0)
        if isinstance(scene_index, int) and 0 <= scene_index < len(scenes):
            scene = scenes[scene_index]
            if isinstance(scene, dict) and isinstance(scene.get("nodes"), list):
                roots = scene["nodes"]
    if roots is None:
        children: set[int] = set()
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("children"), list):
                for child in node["children"]:
                    if isinstance(child, int):
                        children.add(child)
        roots = [index for index in range(len(nodes)) if index not in children]

    instances: list[tuple[int, object]] = []
    visited: set[int] = set()

    def walk(node_index, parent_matrix) -> None:
        if (
            isinstance(node_index, bool)
            or not isinstance(node_index, int)
            or node_index < 0
            or node_index >= len(nodes)
            or node_index in visited
        ):
            return
        visited.add(node_index)
        node = nodes[node_index]
        if not isinstance(node, dict):
            return
        world = _mat4_multiply(parent_matrix, _node_local_matrix(node))
        mesh_index = node.get("mesh")
        if isinstance(mesh_index, int) and not isinstance(mesh_index, bool):
            instances.append((mesh_index, world))
        children_list = node.get("children")
        if isinstance(children_list, list):
            for child in children_list:
                if isinstance(child, int) and not isinstance(child, bool):
                    walk(child, world)

    for root in roots:
        walk(root, None)
    return instances


def _transform_point(matrix, point):
    x, y, z = point
    return (
        matrix[0] * x + matrix[1] * y + matrix[2] * z + matrix[3],
        matrix[4] * x + matrix[5] * y + matrix[6] * z + matrix[7],
        matrix[8] * x + matrix[9] * y + matrix[10] * z + matrix[11],
    )


def _transform_normal(matrix, normal):
    x, y, z = normal
    nx = matrix[0] * x + matrix[1] * y + matrix[2] * z
    ny = matrix[4] * x + matrix[5] * y + matrix[6] * z
    nz = matrix[8] * x + matrix[9] * y + matrix[10] * z
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length > 1e-12:
        return (nx / length, ny / length, nz / length)
    return (0.0, 0.0, 1.0)


def parse_glb(data, name: str = "mesh") -> SimpleMesh:
    """Parse a glTF 2.0 binary (``.glb``) into a triangulated :class:`SimpleMesh`."""
    if not isinstance(data, (bytes, bytearray)):
        raise Mesh3DError("GLB parser expects bytes")
    document, bin_chunk = _parse_glb_document(bytes(data))
    meshes = document.get("meshes")
    if not isinstance(meshes, list) or not meshes:
        raise Mesh3DError("GLB file contains no meshes")

    cache: dict = {}
    instances = _collect_mesh_instances(document)
    if not instances:
        instances = [(index, None) for index in range(len(meshes))]

    vertices: list[tuple[float, float, float]] = []
    normals: list = []
    uvs: list = []
    faces: list[tuple[int, int, int]] = []

    for mesh_index, matrix in instances:
        if mesh_index < 0 or mesh_index >= len(meshes):
            raise Mesh3DError(f"glTF node references missing mesh {mesh_index}")
        mesh_definition = meshes[mesh_index]
        if not isinstance(mesh_definition, dict):
            raise Mesh3DError("glTF mesh entry is malformed")
        primitives = mesh_definition.get("primitives") or []
        if not isinstance(primitives, list):
            raise Mesh3DError("glTF mesh primitives are malformed")
        apply_transform = matrix is not None and tuple(matrix) != _identity_matrix()

        for primitive in primitives:
            if not isinstance(primitive, dict):
                raise Mesh3DError("glTF primitive is malformed")
            mode = primitive.get("mode", 4)
            if mode != 4:
                continue
            attributes = primitive.get("attributes") or {}
            if not isinstance(attributes, dict) or "POSITION" not in attributes:
                raise Mesh3DError("glTF primitive has no POSITION attribute")

            raw_positions = _read_gltf_accessor(
                document, attributes["POSITION"], bin_chunk, cache
            )
            if not isinstance(raw_positions, list) or not raw_positions:
                continue
            count = len(raw_positions)
            primitive_vertices: list[tuple[float, float, float]] = []
            for raw_point in raw_positions:
                if not isinstance(raw_point, (tuple, list)) or len(raw_point) < 3:
                    raise Mesh3DError("glTF POSITION accessor must contain VEC3 values")
                point = (float(raw_point[0]), float(raw_point[1]), float(raw_point[2]))
                if apply_transform:
                    point = _transform_point(matrix, point)
                if not all(math.isfinite(component) for component in point):
                    raise Mesh3DError("glTF POSITION contains a non-finite coordinate")
                primitive_vertices.append(point)

            primitive_normals = None
            if "NORMAL" in attributes:
                raw_normals = _read_gltf_accessor(
                    document, attributes["NORMAL"], bin_chunk, cache
                )
                if len(raw_normals) != count:
                    raise Mesh3DError(
                        "glTF NORMAL accessor count does not match POSITION"
                    )
                primitive_normals = []
                for raw_normal in raw_normals:
                    if not isinstance(raw_normal, (tuple, list)) or len(raw_normal) < 3:
                        raise Mesh3DError(
                            "glTF NORMAL accessor must contain VEC3 values"
                        )
                    normal = (
                        float(raw_normal[0]),
                        float(raw_normal[1]),
                        float(raw_normal[2]),
                    )
                    if apply_transform:
                        normal = _transform_normal(matrix, normal)
                    primitive_normals.append(normal)

            primitive_uvs = None
            if "TEXCOORD_0" in attributes:
                raw_uvs = _read_gltf_accessor(
                    document, attributes["TEXCOORD_0"], bin_chunk, cache
                )
                if len(raw_uvs) != count:
                    raise Mesh3DError(
                        "glTF TEXCOORD_0 accessor count does not match POSITION"
                    )
                primitive_uvs = []
                for raw_uv in raw_uvs:
                    if not isinstance(raw_uv, (tuple, list)) or len(raw_uv) < 2:
                        raise Mesh3DError(
                            "glTF TEXCOORD_0 accessor must contain VEC2 values"
                        )
                    primitive_uvs.append((float(raw_uv[0]), float(raw_uv[1])))

            if "indices" in primitive:
                raw_indices = _read_gltf_accessor(
                    document, primitive["indices"], bin_chunk, cache
                )
                index_list: list[int] = []
                for value in raw_indices:
                    if isinstance(value, (tuple, list)):
                        raise Mesh3DError(
                            "glTF indices accessor must contain SCALAR values"
                        )
                    index_list.append(int(value))
            else:
                index_list = list(range(count))

            if len(index_list) % 3 != 0:
                raise Mesh3DError(
                    "glTF triangle index count is not a multiple of 3"
                )
            for index in index_list:
                if index < 0 or index >= count:
                    raise Mesh3DError(
                        f"glTF index {index} is out of range for {count} vertices"
                    )

            base = len(vertices)
            vertices.extend(primitive_vertices)
            if primitive_normals is not None:
                normals.extend(primitive_normals)
            else:
                normals.extend([None] * count)
            if primitive_uvs is not None:
                uvs.extend(primitive_uvs)
            else:
                uvs.extend([(0.0, 0.0)] * count)
            for offset in range(0, len(index_list), 3):
                faces.append(
                    (
                        base + index_list[offset],
                        base + index_list[offset + 1],
                        base + index_list[offset + 2],
                    )
                )

    if not faces:
        raise Mesh3DError("GLB file contains no triangle geometry")
    if any(normal is None for normal in normals):
        computed = compute_vertex_normals(vertices, faces)
        normals = [
            computed[index] if normals[index] is None else normals[index]
            for index in range(len(vertices))
        ]
    uvs = [uv if uv is not None else (0.0, 0.0) for uv in uvs]
    return SimpleMesh(
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        name=name or "mesh",
    )


def parse_glb_file(path: str) -> SimpleMesh:
    data = _read_file_bytes(path, "GLB")
    name = os.path.splitext(os.path.basename(str(path)))[0] or "mesh"
    return parse_glb(data, name=name)


def write_glb_bytes(mesh: SimpleMesh) -> bytes:
    """Serialize *mesh* as a minimal valid glTF 2.0 binary ``.glb``."""
    _validate_mesh(mesh)
    normals = mesh.normalized_normals()
    uvs = mesh.normalized_uvs()
    vertex_count = len(mesh.vertices)
    index_count = len(mesh.faces) * 3
    mesh_name = str(mesh.name or "mesh")

    pack3 = struct.Struct("<3f").pack
    pack2 = struct.Struct("<2f").pack

    position_bytes = bytearray()
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for x, y, z in mesh.vertices:
        position_bytes += pack3(x, y, z)
        if x < min_x:
            min_x = x
        if y < min_y:
            min_y = y
        if z < min_z:
            min_z = z
        if x > max_x:
            max_x = x
        if y > max_y:
            max_y = y
        if z > max_z:
            max_z = z
    position_bytes = bytes(position_bytes)
    normal_bytes = b"".join(pack3(nx, ny, nz) for nx, ny, nz in normals)
    uv_bytes = b"".join(pack2(u, v) for u, v in uvs)

    use_uint16 = vertex_count <= 65535
    index_code = "H" if use_uint16 else "I"
    index_component_type = 5123 if use_uint16 else 5125
    index_struct = struct.Struct(f"<3{index_code}")
    index_bytes = b"".join(
        index_struct.pack(v0, v1, v2) for v0, v1, v2 in mesh.faces
    )

    bin_chunks: list[bytes] = []
    bin_offset = 0

    def append_view(chunk: bytes, target: int) -> tuple[int, int]:
        nonlocal bin_offset
        padding = (-bin_offset) % 4
        if padding:
            bin_chunks.append(b"\x00" * padding)
            bin_offset += padding
        start = bin_offset
        bin_chunks.append(chunk)
        bin_offset += len(chunk)
        return start, len(chunk)

    buffer_views = []
    accessors = []

    position_offset, position_length = append_view(position_bytes, 34962)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": position_offset,
            "byteLength": position_length,
            "target": 34962,
        }
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": 5126,
            "count": vertex_count,
            "type": "VEC3",
            "min": [min_x, min_y, min_z],
            "max": [max_x, max_y, max_z],
        }
    )

    normal_offset, normal_length = append_view(normal_bytes, 34962)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": normal_offset,
            "byteLength": normal_length,
            "target": 34962,
        }
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": 5126,
            "count": vertex_count,
            "type": "VEC3",
        }
    )

    uv_offset, uv_length = append_view(uv_bytes, 34962)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": uv_offset,
            "byteLength": uv_length,
            "target": 34962,
        }
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": 5126,
            "count": vertex_count,
            "type": "VEC2",
        }
    )

    index_offset, index_length = append_view(index_bytes, 34963)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": index_offset,
            "byteLength": index_length,
            "target": 34963,
        }
    )
    accessors.append(
        {
            "bufferView": len(buffer_views) - 1,
            "componentType": index_component_type,
            "count": index_count,
            "type": "SCALAR",
        }
    )

    bin_data = b"".join(bin_chunks)
    bin_padding = (-len(bin_data)) % 4
    if bin_padding:
        bin_data += b"\x00" * bin_padding

    gltf = {
        "asset": {"version": "2.0", "generator": "JaneConverter mesh3d"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": mesh_name}],
        "meshes": [
            {
                "name": mesh_name,
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": 0,
                            "NORMAL": 1,
                            "TEXCOORD_0": 2,
                        },
                        "indices": 3,
                        "mode": 4,
                    }
                ],
            }
        ],
        "buffers": [{"byteLength": bin_offset}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    json_bytes = json.dumps(
        gltf, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    json_padding = (-len(json_bytes)) % 4
    if json_padding:
        json_bytes += b" " * json_padding

    total_length = 12 + 8 + len(json_bytes) + 8 + len(bin_data)
    parts = [
        struct.pack("<4sII", _GLB_MAGIC, 2, total_length),
        struct.pack("<II", len(json_bytes), _GLB_JSON_CHUNK),
        json_bytes,
        struct.pack("<II", len(bin_data), _GLB_BIN_CHUNK),
        bin_data,
    ]
    return b"".join(parts)


def write_glb(path: str, mesh: SimpleMesh) -> None:
    _write_file_bytes(path, write_glb_bytes(mesh))


# ---------------------------------------------------------------------------
# Unified dispatch
# ---------------------------------------------------------------------------

_NATIVE_PARSERS = {
    "obj": parse_obj,
    "stl": parse_stl,
    "ply": parse_ply,
    "glb": parse_glb,
}


def load_mesh(path: str) -> SimpleMesh:
    """Load any native format (``obj``/``stl``/``ply``/``glb``) from disk."""
    extension = os.path.splitext(str(path))[1].lower().lstrip(".")
    if extension not in _NATIVE_PARSERS:
        raise Mesh3DError(
            f"Unsupported native mesh format: {extension or '(none)'}; "
            f"supported: {', '.join(NATIVE_FORMATS)}"
        )
    data = _read_file_bytes(path, extension.upper())
    name = os.path.splitext(os.path.basename(str(path)))[0] or "mesh"
    return _NATIVE_PARSERS[extension](data, name=name)


def save_mesh(path: str, mesh: SimpleMesh, target_format: str | None = None) -> None:
    """Write *mesh* to *path* in any native format (``obj``/``stl``/``ply``/``glb``)."""
    if target_format is None:
        target_format = os.path.splitext(str(path))[1]
    target = str(target_format or "").strip().lower().lstrip(".")
    if target == "obj":
        write_obj(path, mesh)
    elif target == "stl":
        write_stl(path, mesh)
    elif target == "ply":
        write_ply(path, mesh)
    elif target == "glb":
        write_glb(path, mesh)
    else:
        raise Mesh3DError(
            f"Unsupported native mesh output format: {target or '(none)'}; "
            f"supported: {', '.join(NATIVE_FORMATS)}"
        )
