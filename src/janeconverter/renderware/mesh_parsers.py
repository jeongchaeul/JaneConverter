"""
Pure-Python mesh parsers that need no Blender.

Covered natively: Wavefront ``.obj`` (including ``.mtl`` ``map_Kd`` diffuse
textures), binary and ASCII ``.stl``, and MMD ``.pmx`` (2.0/2.1) and ``.pmd``
(1.0). Everything is decoded into a single triangulated :class:`MeshData`
whose UVs follow the OpenGL convention; ``dff_writer`` flips V for the
RenderWare stream.
"""

from __future__ import annotations

from array import array
import math
import os
import struct
import sys
import unicodedata

from .models import MeshData, MeshMaterial

_U16_STRUCT = struct.Struct("<H")
_U32_STRUCT = struct.Struct("<I")
_I8_STRUCT = struct.Struct("<b")
_I16_STRUCT = struct.Struct("<h")
_I32_STRUCT = struct.Struct("<i")
_F32_STRUCT = struct.Struct("<f")
_F32_2_STRUCT = struct.Struct("<2f")
_F32_3_STRUCT = struct.Struct("<3f")
_F32_4_STRUCT = struct.Struct("<4f")
_STL_TRI_STRUCT = struct.Struct("<12fH")
_PMD_VERT_STRUCT = struct.Struct("<8fHHBB")


class MeshParseError(ValueError):
    """Raised when a mesh file cannot be decoded."""


# --- shared helpers -------------------------------------------------------


def compute_vertex_normals(vertices, faces) -> list[tuple[float, float, float]]:
    """Area weighted vertex normals, accumulated from the triangle winding."""
    accumulators = [[0.0, 0.0, 0.0] for _ in vertices]
    for v0, v1, v2, *_rest in faces:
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


def _planar_uvs(vertices, normals) -> list[tuple[float, float]]:
    """Planar texture coordinates chosen per vertex from its dominant normal axis."""
    if not vertices:
        return []
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    span_x = (max(xs) - min(xs)) or 1.0
    span_y = (max(ys) - min(ys)) or 1.0
    span_z = (max(zs) - min(zs)) or 1.0
    min_x, min_y, min_z = min(xs), min(ys), min(zs)

    uvs: list[tuple[float, float]] = []
    for index, (x, y, z) in enumerate(vertices):
        nx, ny, nz = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
        ax, ay, az = abs(nx), abs(ny), abs(nz)
        if az >= ax and az >= ay:
            uvs.append(((x - min_x) / span_x, (y - min_y) / span_y))
        elif ax >= ay:
            uvs.append(((z - min_z) / span_z, (y - min_y) / span_y))
        else:
            uvs.append(((x - min_x) / span_x, (z - min_z) / span_z))
    return uvs


def _split_object_stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0] or "mesh"


class _Cursor:
    """Bounds checked little endian reader over a bytes buffer."""

    __slots__ = ("data", "pos", "end")

    def __init__(self, data: bytes, pos: int = 0, end: int | None = None) -> None:
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else min(end, len(data))

    def remaining(self) -> int:
        return self.end - self.pos

    def read(self, size: int) -> bytes:
        if size < 0 or self.pos + size > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed {size}, "
                f"{self.remaining()} available)"
            )
        start = self.pos
        self.pos = start + size
        return self.data[start : self.pos]

    def skip(self, size: int) -> None:
        if size < 0 or self.pos + size > self.end:
            raise MeshParseError(f"cannot skip {size} bytes at {self.pos}")
        self.pos += size

    def u8(self) -> int:
        if self.pos + 1 > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed 1, "
                f"{self.remaining()} available)"
            )
        val = self.data[self.pos]
        self.pos += 1
        return val

    def u16(self) -> int:
        if self.pos + 2 > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed 2, "
                f"{self.remaining()} available)"
            )
        val = _U16_STRUCT.unpack_from(self.data, self.pos)[0]
        self.pos += 2
        return val

    def u32(self) -> int:
        if self.pos + 4 > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed 4, "
                f"{self.remaining()} available)"
            )
        val = _U32_STRUCT.unpack_from(self.data, self.pos)[0]
        self.pos += 4
        return val

    def i32(self) -> int:
        if self.pos + 4 > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed 4, "
                f"{self.remaining()} available)"
            )
        val = _I32_STRUCT.unpack_from(self.data, self.pos)[0]
        self.pos += 4
        return val

    def f32(self) -> float:
        if self.pos + 4 > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed 4, "
                f"{self.remaining()} available)"
            )
        val = _F32_STRUCT.unpack_from(self.data, self.pos)[0]
        self.pos += 4
        return val

    def f32s(self, count: int) -> tuple[float, ...]:
        need = 4 * count
        if count < 0 or self.pos + need > self.end:
            raise MeshParseError(
                f"unexpected end of data at byte {self.pos} (needed {need}, "
                f"{self.remaining()} available)"
            )
        pos = self.pos
        self.pos = pos + need
        if count == 2:
            return _F32_2_STRUCT.unpack_from(self.data, pos)
        if count == 3:
            return _F32_3_STRUCT.unpack_from(self.data, pos)
        if count == 4:
            return _F32_4_STRUCT.unpack_from(self.data, pos)
        return struct.unpack_from(f"<{count}f", self.data, pos)

    def index(self, size: int) -> int:
        if size == 1:
            return self.u8()
        if size == 2:
            return self.u16()
        if size == 4:
            return self.u32()
        raise MeshParseError(f"unsupported index width {size}")

    def signed_index(self, size: int) -> int:
        if size == 1:
            if self.pos + 1 > self.end:
                raise MeshParseError(
                    f"unexpected end of data at byte {self.pos} (needed 1, "
                    f"{self.remaining()} available)"
                )
            val = _I8_STRUCT.unpack_from(self.data, self.pos)[0]
            self.pos += 1
            return val
        if size == 2:
            if self.pos + 2 > self.end:
                raise MeshParseError(
                    f"unexpected end of data at byte {self.pos} (needed 2, "
                    f"{self.remaining()} available)"
                )
            val = _I16_STRUCT.unpack_from(self.data, self.pos)[0]
            self.pos += 2
            return val
        if size == 4:
            return self.i32()
        raise MeshParseError(f"unsupported index width {size}")


# --- Wavefront OBJ --------------------------------------------------------


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        return token[1:-1]
    return token


def _strip_inline_comment(line: str) -> str:
    """Drop a ``#`` comment while keeping ``#`` that belongs to a name.

    Wavefront assets routinely ship files such as ``face#1.png``, so a ``#``
    only opens a comment at the head of the line or after whitespace, and
    never while a single or double quote is still open.
    """
    if "#" not in line:
        return line
    quote = ""
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char == "#" and (index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line


# Wavefront text from Japanese MMD tools is routinely Shift-JIS, not UTF-8.
# GB18030 covers Simplified Chinese exports whose bytes are not valid cp932.
_OBJ_TEXT_ENCODINGS = ("utf-8", "cp932", "gb18030")


def _decode_text_line(raw: bytes) -> str:
    """Decode one raw line, so a single bad byte cannot poison the file.

    ``latin-1`` maps every possible byte value, so it is the terminal branch
    and a line is always produced.
    """
    for encoding in _OBJ_TEXT_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _sniff_utf16(raw: bytes) -> str | None:
    """Guess a BOM-less UTF-16 byte order from the NUL parity of a sample.

    Ascii-heavy Wavefront text in UTF-16 leaves a NUL in every other byte, so
    one parity dominates the count. Ordinary UTF-8/Shift-JIS text carries no
    NUL bytes at all, which keeps this sniff from misfiring.
    """
    sample = raw[:4096]
    sample = sample[: len(sample) - (len(sample) % 2)]
    pairs = len(sample) // 2
    if pairs < 2:
        return None
    even_nuls = sum(1 for index in range(0, len(sample), 2) if sample[index] == 0)
    odd_nuls = sum(1 for index in range(1, len(sample), 2) if sample[index] == 0)
    minority_cap = pairs * 0.05
    if odd_nuls >= pairs * 0.25 and even_nuls <= minority_cap:
        return "utf-16-le"
    if even_nuls >= pairs * 0.25 and odd_nuls <= minority_cap:
        return "utf-16-be"
    return None


def _read_text_lines(path: str) -> list[str]:
    """Read a Wavefront text file, whatever the exporter encoded it as.

    MMD exporters write ``.obj``/``.mtl`` in cp932, so a hard UTF-8 read with
    ``errors="replace"`` turns a material name like ``丁`` or ``髪D`` into
    U+FFFD. The declared ``map_Kd`` basename then matches no file on disk, the
    resolver returns nothing, and every material falls back to a blank colour
    swatch, which is what produces a nearly empty ``.txd``.

    A UTF-8 BOM, a UTF-16 BOM and BOM-less UTF-16 are all detected up front.
    Otherwise the whole file is tried as UTF-8 first; when that fails the raw
    bytes are split on newlines and each line is decoded on its own, so a pure
    cp932 file, a pure GB18030 file and a file that mixes UTF-8 and cp932
    lines all decode without losing either half.
    """
    with open(path, "rb") as handle:
        raw = handle.read()
    if raw[:2] == b"\xff\xfe":
        return raw[2:].decode("utf-16-le", "replace").splitlines()
    if raw[:2] == b"\xfe\xff":
        return raw[2:].decode("utf-16-be", "replace").splitlines()
    if raw[:3] == b"\xef\xbb\xbf":
        raw = raw[3:]
    utf16_encoding = _sniff_utf16(raw)
    if utf16_encoding is not None:
        return raw.decode(utf16_encoding, "replace").splitlines()
    try:
        return raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        chunks = raw.split(b"\n")
        if chunks and chunks[-1] == b"":
            chunks.pop()  # a trailing newline is not an extra blank line
        return [_decode_text_line(chunk.rstrip(b"\r")) for chunk in chunks]


_MTL_SINGLE_ARG_OPTIONS = frozenset(
    {"-blendu", "-blendv", "-clamp", "-cc", "-boost", "-bm", "-texres", "-imfchan", "-type"}
)
_MTL_PAIR_ARG_OPTIONS = frozenset({"-mm"})
_MTL_TRIPLE_ARG_OPTIONS = frozenset({"-o", "-s", "-t"})


def _is_float_token(token: str) -> bool:
    try:
        float(token)
    except ValueError:
        return False
    return True


def _parse_mtl_texture_path(rest: str) -> str:
    """Extract the filename from a ``map_*`` line, skipping its options.

    Wavefront allows ``-blendu``-style switches (and their operands) ahead of
    the filename, so ``map_Kd -o 0 0 0 "my face.png"`` has to yield
    ``my face.png`` and an option-only ``map_Kd -o 0 0 0`` has to yield ``""``.
    Everything left over is one filename, spaces included.
    """
    text = rest.strip()
    if not text:
        return ""
    tokens = text.split()
    index = 0
    while index < len(tokens):
        option = tokens[index].lower()
        if option in _MTL_SINGLE_ARG_OPTIONS:
            index += 2
        elif option in _MTL_PAIR_ARG_OPTIONS:
            index += 3
        elif option in _MTL_TRIPLE_ARG_OPTIONS:
            index += 1
            consumed = 0
            while index < len(tokens) and consumed < 3 and _is_float_token(tokens[index]):
                index += 1
                consumed += 1
        else:
            break
    remainder = " ".join(tokens[index:]).strip()
    return _strip_quotes(remainder).strip()


def _parse_mtl(path: str) -> dict[str, dict]:
    """Read a .mtl into ``{name: {"texture", "color", "mtl_dir"}}``."""
    materials: dict[str, dict] = {}
    try:
        lines = _read_text_lines(path)
    except OSError:
        return materials

    mtl_dir = os.path.dirname(os.path.abspath(path))
    current: dict | None = None
    for raw in lines:
        line = _strip_inline_comment(raw).strip()
        if not line:
            continue
        parts = line.split(None, 1)
        keyword = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if keyword == "newmtl":
            name = _strip_quotes(rest).strip()
            if not name:
                current = None
                continue
            current = {"texture": "", "color": (255, 255, 255, 255), "mtl_dir": mtl_dir}
            materials[name] = current
        elif current is None:
            continue
        elif keyword in ("map_kd", "map_kd_off"):
            candidate = _parse_mtl_texture_path(rest)
            if candidate:
                current["texture"] = candidate
        elif keyword in ("map_ka", "map_d"):
            # Ambient and opacity maps only stand in when no diffuse map exists.
            if not current.get("texture"):
                candidate = _parse_mtl_texture_path(rest)
                if candidate:
                    current["texture"] = candidate
        elif keyword == "kd":
            values = rest.split()
            if len(values) < 3:
                continue
            try:
                red, green, blue = (float(values[0]), float(values[1]), float(values[2]))
            except ValueError:
                continue
            current["color"] = tuple(
                min(max(int(round(c * 255)), 0), 255) for c in (red, green, blue)
            ) + (255,)
        elif keyword == "d":
            values = rest.split()
            if values and values[0].lower() == "-halo":
                values = values[1:]
            if not values:
                continue
            try:
                alpha = min(max(float(values[0]), 0.0), 1.0)
            except ValueError:
                continue
            color = current["color"]
            current["color"] = (color[0], color[1], color[2], int(round(alpha * 255)))
        elif keyword == "tr":
            values = rest.split()
            if not values:
                continue
            try:
                transparency = min(max(float(values[0]), 0.0), 1.0)
            except ValueError:
                continue
            color = current["color"]
            current["color"] = (
                color[0],
                color[1],
                color[2],
                int(round((1.0 - transparency) * 255)),
            )
    return materials


def _case_insensitive_dir_entry(directory: str, name: str) -> str:
    """Return the on-disk entry of ``directory`` that matches ``name``.

    The match folds letter case and Unicode normalisation. A case or
    normalisation insensitive filesystem (APFS, NTFS, HFS+) accepts a
    reference whose spelling differs from the stored entry, so the stored
    spelling has to come from the directory listing: callers compare the
    resolved path literally.
    """
    try:
        entries = os.listdir(directory)
    except OSError:
        return ""
    if name in entries:
        return os.path.join(directory, name)
    folded = unicodedata.normalize("NFC", name).casefold()
    for entry in entries:
        if unicodedata.normalize("NFC", entry).casefold() == folded:
            return os.path.join(directory, entry)
    return ""


def _case_insensitive_join(root: str, relative: str) -> str:
    """Join ``relative`` onto ``root``, spelling every segment as stored on disk."""
    current = root
    for part in relative.split(os.sep):
        if not part or part == ".":
            continue
        if part == "..":
            current = os.path.dirname(current)
            continue
        match = _case_insensitive_dir_entry(current, part)
        if not match:
            return ""
        current = match
    return current if os.path.isfile(current) else ""


def _resolve_mtllib(library: str, base_dir: str) -> str:
    """Locate a ``mtllib`` reference, tolerating separators and letter case."""
    text = _strip_quotes(str(library or "").strip()).strip()
    if not text:
        return ""
    normalized = text.replace("\\", os.sep).replace("/", os.sep)
    if os.path.isabs(normalized):
        resolved = _case_insensitive_join(
            os.path.dirname(normalized), os.path.basename(normalized)
        )
        if resolved:
            return resolved
        return normalized if os.path.isfile(normalized) else ""

    roots = [base_dir]
    parent = os.path.dirname(base_dir)
    if parent and parent != base_dir:
        roots.append(parent)
    try:
        roots.extend(
            os.path.join(base_dir, entry)
            for entry in os.listdir(base_dir)
            if os.path.isdir(os.path.join(base_dir, entry))
        )
    except OSError:
        pass

    for root in roots:
        match = _case_insensitive_join(root, normalized)
        if match:
            return match
    return ""


def parse_obj_file(path: str) -> MeshData:
    """Parse a Wavefront .obj (with .mtl textures) into a triangulated mesh."""
    try:
        lines = _read_text_lines(path)
    except OSError as exc:
        raise MeshParseError(f"cannot read OBJ file: {exc}") from exc

    raw_positions: list[tuple[float, float, float]] = []
    raw_uvs: list[tuple[float, float]] = []
    raw_normals: list[tuple[float, float, float]] = []

    # Faces are collected with their material name, then resolved at the end
    # because a .mtl may be parsed after the first usemtl.
    raw_faces: list[
        tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], str]
    ] = []
    used_materials: list[str] = []
    used_materials_set: set[str] = set()
    current_material = ""
    mtl_libraries: list[str] = []
    base_dir = os.path.dirname(os.path.abspath(path))

    for raw_line in lines:
        line = _strip_inline_comment(raw_line).strip()
        if not line:
            continue
        parts = line.split()
        keyword = parts[0].lower()
        if keyword == "v" and len(parts) >= 4:
            try:
                raw_positions.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                continue
        elif keyword == "vt" and len(parts) >= 3:
            try:
                raw_uvs.append((float(parts[1]), float(parts[2])))
            except ValueError:
                continue
        elif keyword == "vn" and len(parts) >= 4:
            try:
                raw_normals.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                continue
        elif keyword == "f" and len(parts) >= 4:
            corners: list[tuple[int, int, int]] = []
            for token in parts[1:]:
                fields = token.split("/")
                position_index = _resolve_index(fields[0], len(raw_positions))
                uv_index = _resolve_index(fields[1], len(raw_uvs)) if len(fields) > 1 else -1
                normal_index = _resolve_index(fields[2], len(raw_normals)) if len(fields) > 2 else -1
                if position_index < 0:
                    corners = []
                    break
                corners.append((position_index, uv_index, normal_index))
            if len(corners) < 3:
                continue
            if current_material not in used_materials_set:
                used_materials_set.add(current_material)
                used_materials.append(current_material)
            for k in range(1, len(corners) - 1):
                a = corners[0]
                b = corners[k]
                c = corners[k + 1]
                raw_faces.append((a, b, c, current_material))  # type: ignore[arg-type]
        elif keyword == "usemtl":
            current_material = _strip_quotes(" ".join(parts[1:])).strip()
            if current_material and current_material not in used_materials_set:
                used_materials_set.add(current_material)
                used_materials.append(current_material)
        elif keyword == "mtllib" and len(parts) >= 2:
            mtl_libraries.append(_strip_quotes(" ".join(parts[1:])))

    if not raw_positions or not raw_faces:
        raise MeshParseError("OBJ contains no usable geometry")

    mtl_data: dict[str, dict] = {}
    for library in mtl_libraries:
        resolved_library = _resolve_mtllib(library, base_dir)
        if resolved_library:
            mtl_data.update(_parse_mtl(resolved_library))

    if not mtl_data:
        # A missing or broken mtllib still leaves the conventional stem.mtl.
        fallback_name = os.path.splitext(os.path.basename(path))[0] + ".mtl"
        fallback_path = os.path.join(base_dir, fallback_name)
        if not os.path.isfile(fallback_path):
            fallback_path = _case_insensitive_dir_entry(base_dir, fallback_name)
        if fallback_path:
            mtl_data.update(_parse_mtl(fallback_path))

    mtl_data_lower = {name.casefold(): info for name, info in mtl_data.items()}

    def _material_info(name: str) -> dict:
        if not name:
            return {}
        info = mtl_data.get(name)
        if info is not None:
            return info
        return mtl_data_lower.get(name.casefold(), {})

    if not used_materials:
        used_materials.append("")

    material_index_of: dict[str, int] = {}
    materials: list[MeshMaterial] = []
    for name in used_materials:
        info = _material_info(name)
        texture_path = str(info.get("texture", "") or "")
        mtl_dir = str(info.get("mtl_dir", "") or "")
        if texture_path and mtl_dir and os.path.normcase(mtl_dir) != os.path.normcase(base_dir):
            normalized_tex = texture_path.replace("\\", os.sep).replace("/", os.sep)
            if not os.path.isabs(normalized_tex):
                # The stored spelling wins over the .mtl spelling: macOS and
                # Windows call a differently cased or differently normalised
                # reference an existing file.
                resolved_tex = _case_insensitive_join(mtl_dir, normalized_tex)
                if resolved_tex:
                    texture_path = resolved_tex
                else:
                    direct = os.path.join(mtl_dir, normalized_tex)
                    if os.path.isfile(direct):
                        texture_path = direct
        texture_basename = os.path.basename(texture_path.replace("\\", "/"))
        materials.append(
            MeshMaterial(
                name=name or "material_0",
                texture_name=os.path.splitext(texture_basename)[0] if texture_path else "",
                texture_path=texture_path,
                color=tuple(info.get("color", (255, 255, 255, 255))),  # type: ignore[arg-type]
            )
        )
        material_index_of[name] = len(materials) - 1

    # Expand the separate position/uv/normal index spaces into one vertex list.
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    faces: list[tuple[int, int, int, int]] = []
    vertex_of_key: dict[tuple[int, int, int], int] = {}

    for corner_a, corner_b, corner_c, material_name in raw_faces:
        indices: list[int] = []
        for position_index, uv_index, normal_index in (corner_a, corner_b, corner_c):
            key = (position_index, uv_index, normal_index)
            existing = vertex_of_key.get(key)
            if existing is None:
                existing = len(vertices)
                vertex_of_key[key] = existing
                vertices.append(raw_positions[position_index])
                uvs.append(raw_uvs[uv_index] if 0 <= uv_index < len(raw_uvs) else (0.0, 0.0))
                normals.append(
                    raw_normals[normal_index] if 0 <= normal_index < len(raw_normals) else (0.0, 0.0, 0.0)
                )
            indices.append(existing)
        faces.append((indices[0], indices[1], indices[2], material_index_of.get(material_name, 0)))

    if any(_is_zero_normal(normal) for normal in normals):
        computed = compute_vertex_normals(vertices, faces)
        normals = [
            computed[index] if _is_zero_normal(normals[index]) else normals[index]
            for index in range(len(normals))
        ]

    return MeshData(
        name=_split_object_stem(path),
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=materials,
    )


def _is_zero_normal(normal) -> bool:
    return normal[0] == 0.0 and normal[1] == 0.0 and normal[2] == 0.0


def _resolve_index(token: str, count: int) -> int:
    """Resolve a 1-based or negative OBJ index into a 0-based one; -1 if invalid."""
    if not token:
        return -1
    try:
        value = int(token)
    except ValueError:
        return -1
    if value > 0:
        index = value - 1
    elif value < 0:
        index = count + value
    else:
        return -1
    if 0 <= index < count:
        return index
    return -1


# --- STL ------------------------------------------------------------------


def parse_stl_file(path: str) -> MeshData:
    """Parse binary or ASCII STL into a welded, normal-carrying mesh."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise MeshParseError(f"cannot read STL file: {exc}") from exc
    if len(data) < 15:
        raise MeshParseError("STL file is too small to contain geometry")

    positions: list[tuple[float, float, float]] = []
    vertex_of_key: dict[tuple[int, int, int], int] = {}
    faces: list[tuple[int, int, int, int]] = []

    def add_vertex(coords) -> int:
        key = (
            int(round(coords[0] * 1e5)),
            int(round(coords[1] * 1e5)),
            int(round(coords[2] * 1e5)),
        )
        existing = vertex_of_key.get(key)
        if existing is None:
            existing = len(positions)
            vertex_of_key[key] = existing
            positions.append((float(coords[0]), float(coords[1]), float(coords[2])))
        return existing

    triangle_count = 0
    if len(data) >= 84:
        triangle_count = struct.unpack_from("<I", data, 80)[0]
    is_binary = len(data) == 84 + triangle_count * 50 and triangle_count > 0

    if is_binary:
        view = memoryview(data)[84:]
        for tri in _STL_TRI_STRUCT.iter_unpack(view):
            i0 = add_vertex((tri[3], tri[4], tri[5]))
            i1 = add_vertex((tri[6], tri[7], tri[8]))
            i2 = add_vertex((tri[9], tri[10], tri[11]))
            if i0 != i1 and i1 != i2 and i0 != i2:
                faces.append((i0, i1, i2, 0))
    else:
        text = data.decode("utf-8", "replace")
        pending: list[tuple[float, float, float]] = []
        for raw_line in text.splitlines():
            parts = raw_line.strip().split()
            if len(parts) >= 4 and parts[0].lower() == "vertex":
                try:
                    pending.append((float(parts[1]), float(parts[2]), float(parts[3])))
                except ValueError:
                    pending = []
                    continue
                if len(pending) == 3:
                    indices = [add_vertex(corner) for corner in pending]
                    if len(set(indices)) == 3:
                        faces.append((indices[0], indices[1], indices[2], 0))
                    pending = []

    if not positions or not faces:
        raise MeshParseError("STL contains no usable triangles")

    normals = compute_vertex_normals(positions, faces)
    return MeshData(
        name=_split_object_stem(path),
        vertices=positions,
        normals=normals,
        uvs=_planar_uvs(positions, normals),
        faces=faces,
        materials=[MeshMaterial(name=_split_object_stem(path))],
    )


# --- MMD PMX --------------------------------------------------------------


def _decode_pmx_text(cursor: _Cursor, encoding: str) -> str:
    byte_length = cursor.i32()
    if byte_length < 0:
        raise MeshParseError(f"negative text length {byte_length} in PMX header")
    return cursor.read(byte_length).decode(encoding, "replace")


def _parse_pmx_bones(
    cursor: _Cursor, encoding: str, bone_index_size: int
) -> tuple[list[str], list[str], list[tuple[float, float, float]], list[int]] | None:
    """Read the PMX bone table defensively.

    Returns ``(local_names, alt_names, positions, parents)`` or ``None`` when
    the section is absent or truncated (minimal fixtures end after materials).
    """
    try:
        bone_count = cursor.i32()
    except MeshParseError:
        return None
    if bone_count <= 0 or bone_count > cursor.remaining() // 12 + 1:
        return None
    local_names: list[str] = []
    alt_names: list[str] = []
    positions: list[tuple[float, float, float]] = []
    parents: list[int] = []
    try:
        for _ in range(bone_count):
            local_name = _decode_pmx_text(cursor, encoding)
            alt_name = _decode_pmx_text(cursor, encoding)
            position = cursor.f32s(3)
            parent = cursor.signed_index(bone_index_size)
            cursor.i32()  # deform layer
            flags = cursor.u16()
            # 0x0001 set means the tail reference is a bone index; clear means
            # it is a 12 byte Vec3 connection offset. Matches mmd_tools
            # ``Bone.load`` and the PMX 2.0 spec.
            if flags & 0x0001:
                cursor.signed_index(bone_index_size)  # tail bone index
            else:
                cursor.skip(12)  # tail position offset
            # 0x0100 rotate-inherit and 0x0200 translate-inherit share one
            # payload. 0x0080 is a passive modifier bit (local parent inherit)
            # and carries no payload, so it must never be treated as inherit.
            if flags & 0x0300:  # inherit rotation / translation
                cursor.signed_index(bone_index_size)
                cursor.f32()
            if flags & 0x0400:  # fixed axis, Vec3
                cursor.skip(12)
            if flags & 0x0800:  # local coordinate axes, 2 x Vec3
                cursor.skip(24)
            if flags & 0x2000:  # external parent deform, int key
                cursor.i32()
            if flags & 0x0020:  # IK chain
                cursor.signed_index(bone_index_size)  # target
                cursor.i32()  # loop count
                cursor.f32()  # limit angle
                link_count = cursor.i32()
                if link_count < 0 or link_count > 1024:
                    raise MeshParseError("invalid PMX IK link count")
                for _link in range(link_count):
                    cursor.signed_index(bone_index_size)
                    has_limit = cursor.u8()
                    if has_limit:
                        cursor.skip(24)
            local_names.append(local_name)
            alt_names.append(alt_name)
            positions.append((float(position[0]), float(position[1]), float(position[2])))
            parents.append(int(parent))
    except (MeshParseError, struct.error, IndexError, ValueError):
        return None
    return local_names, alt_names, positions, parents


def parse_pmx_file(path: str) -> MeshData:
    """Parse MMD PMX 2.0/2.1 into a triangulated mesh with material textures."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise MeshParseError(f"cannot read PMX file: {exc}") from exc
    return parse_pmx_bytes(data, name=_split_object_stem(path))


def parse_pmx_bytes(data: bytes, name: str = "pmx") -> MeshData:
    cursor = _Cursor(data)
    if cursor.read(4) != b"PMX ":
        raise MeshParseError("not a PMX file (bad magic)")
    version = cursor.f32()
    if version < 1.9 or version > 2.2:
        raise MeshParseError(f"unsupported PMX version {version:.2f}")

    global_count = cursor.u8()
    if global_count < 8:
        raise MeshParseError(f"PMX header declares only {global_count} globals")
    globals_raw = cursor.read(global_count)
    encoding = "utf-16-le" if globals_raw[0] == 0 else "utf-8"
    additional_vec4 = globals_raw[1]
    vertex_index_size = globals_raw[2]
    texture_index_size = globals_raw[3]
    material_index_size = globals_raw[4]
    bone_index_size = globals_raw[5]
    morph_index_size = globals_raw[6]
    rigid_index_size = globals_raw[7]
    for width in (
        vertex_index_size,
        texture_index_size,
        material_index_size,
        bone_index_size,
        morph_index_size,
        rigid_index_size,
    ):
        if width not in (1, 2, 4):
            raise MeshParseError(f"PMX declares an invalid index width of {width}")

    _decode_pmx_text(cursor, encoding)  # model name, local
    _decode_pmx_text(cursor, encoding)  # model name, universal
    _decode_pmx_text(cursor, encoding)  # comment, local
    _decode_pmx_text(cursor, encoding)  # comment, universal

    vertex_count = cursor.i32()
    if vertex_count < 0:
        raise MeshParseError("negative PMX vertex count")
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    vertex_bone_indices: list[tuple[int, int, int, int]] = []
    vertex_bone_weights: list[tuple[float, float, float, float]] = []
    for _ in range(vertex_count):
        position = cursor.f32s(3)
        normal = cursor.f32s(3)
        uv = cursor.f32s(2)
        if additional_vec4:
            cursor.skip(16 * additional_vec4)
        weight_type = cursor.u8()
        if weight_type == 0:  # BDEF1
            raw_indices = [cursor.signed_index(bone_index_size)]
            raw_weights = [1.0]
        elif weight_type == 1:  # BDEF2
            first = cursor.signed_index(bone_index_size)
            second = cursor.signed_index(bone_index_size)
            weight = cursor.f32()
            raw_indices = [first, second]
            raw_weights = [weight, 1.0 - weight]
        elif weight_type in (2, 4):  # BDEF4 / QDEF
            raw_indices = [cursor.signed_index(bone_index_size) for _ in range(4)]
            raw_weights = list(cursor.f32s(4))
        elif weight_type == 3:  # SDEF
            first = cursor.signed_index(bone_index_size)
            second = cursor.signed_index(bone_index_size)
            weight = cursor.f32()
            cursor.skip(36)  # C, R0, R1 spherical deform vectors
            raw_indices = [first, second]
            raw_weights = [weight, 1.0 - weight]
        else:
            raise MeshParseError(f"unknown PMX weight type {weight_type}")
        slot_indices = [0, 0, 0, 0]
        slot_weights = [0.0, 0.0, 0.0, 0.0]
        for slot in range(min(4, len(raw_indices))):
            bone_index = int(raw_indices[slot])
            bone_weight = float(raw_weights[slot]) if slot < len(raw_weights) else 0.0
            if bone_index < 0 or not math.isfinite(bone_weight) or bone_weight < 0.0:
                bone_index = 0
                bone_weight = 0.0
            slot_indices[slot] = bone_index
            slot_weights[slot] = bone_weight
        vertex_bone_indices.append(
            (slot_indices[0], slot_indices[1], slot_indices[2], slot_indices[3])
        )
        vertex_bone_weights.append(
            (slot_weights[0], slot_weights[1], slot_weights[2], slot_weights[3])
        )
        cursor.skip(4)  # edge scale
        vertices.append((position[0], position[1], position[2]))
        normals.append((normal[0], normal[1], normal[2]))
        # PMX UV origin is top left; store OpenGL style (V up).
        uvs.append((uv[0], 1.0 - uv[1]))

    surface_count = cursor.i32()
    if surface_count < 0:
        raise MeshParseError("negative PMX surface count")
    index_bytes = surface_count * vertex_index_size
    if cursor.pos + index_bytes > cursor.end:
        raise MeshParseError(
            f"unexpected end of data at byte {cursor.pos} (needed {index_bytes}, "
            f"{cursor.remaining()} available)"
        )
    idx_start = cursor.pos
    cursor.pos = idx_start + index_bytes
    if vertex_index_size == 1:
        indices = array("B")
        indices.frombytes(memoryview(data)[idx_start : idx_start + index_bytes])
    elif vertex_index_size == 2:
        indices = array("H")
        indices.frombytes(memoryview(data)[idx_start : idx_start + index_bytes])
        if sys.byteorder != "little":
            indices.byteswap()
    else:
        indices = array("I")
        indices.frombytes(memoryview(data)[idx_start : idx_start + index_bytes])
        if sys.byteorder != "little":
            indices.byteswap()

    texture_count = cursor.i32()
    if texture_count < 0:
        raise MeshParseError("negative PMX texture count")
    texture_paths = [
        _decode_pmx_text(cursor, encoding).strip().strip("\x00") for _ in range(texture_count)
    ]

    material_count = cursor.i32()
    if material_count < 0:
        raise MeshParseError("negative PMX material count")
    materials: list[MeshMaterial] = []
    material_face_counts: list[int] = []
    for _ in range(material_count):
        local_name = _decode_pmx_text(cursor, encoding).strip().strip("\x00")
        universal_name = _decode_pmx_text(cursor, encoding).strip().strip("\x00")
        diffuse = cursor.f32s(4)
        cursor.f32s(3)  # specular
        cursor.f32()  # specularity
        cursor.f32s(3)  # ambient
        cursor.u8()  # draw flags
        cursor.f32s(4)  # edge colour
        cursor.f32()  # edge size
        texture_index = cursor.signed_index(texture_index_size)
        cursor.signed_index(texture_index_size)  # environment texture
        cursor.u8()  # environment blend mode
        toon_reference = cursor.u8()
        # 0 means a texture table index, 1 means a built-in shared toon slot
        # which is always read as a single byte.
        cursor.skip(texture_index_size if toon_reference == 0 else 1)  # toon texture
        _decode_pmx_text(cursor, encoding)  # memo
        face_count = cursor.i32()

        texture_path = ""
        if 0 <= texture_index < len(texture_paths):
            texture_path = texture_paths[texture_index].replace("\\", "/")
        materials.append(
            MeshMaterial(
                name=local_name or universal_name or f"material_{len(materials)}",
                texture_name=(
                    os.path.splitext(os.path.basename(texture_path))[0] if texture_path else ""
                ),
                texture_path=texture_path,
                color=(
                    int(min(max(diffuse[0], 0.0), 1.0) * 255),
                    int(min(max(diffuse[1], 0.0), 1.0) * 255),
                    int(min(max(diffuse[2], 0.0), 1.0) * 255),
                    int(min(max(diffuse[3], 0.0), 1.0) * 255),
                ),
            )
        )
        material_face_counts.append(max(face_count, 0))

    bones = _parse_pmx_bones(cursor, encoding, bone_index_size)

    if not vertices or not indices:
        raise MeshParseError("PMX contains no usable geometry")

    # Map each triangle to the material whose index block it belongs to.
    faces: list[tuple[int, int, int, int]] = []
    index_cursor = 0
    total_indices = len(indices)
    for material_slot, count in enumerate(material_face_counts):
        block = min(count, total_indices - index_cursor)
        if block <= 0:
            continue
        block -= block % 3
        for offset in range(0, block, 3):
            a = indices[index_cursor + offset]
            b = indices[index_cursor + offset + 1]
            c = indices[index_cursor + offset + 2]
            if max(a, b, c) >= len(vertices):
                continue
            if a == b or b == c or a == c:
                continue
            faces.append((a, b, c, material_slot))
        index_cursor += block
        if index_cursor >= total_indices:
            break

    # Any surface indices after the declared material blocks still form a mesh.
    remaining = total_indices - index_cursor
    remaining -= remaining % 3
    for offset in range(0, remaining, 3):
        a = indices[index_cursor + offset]
        b = indices[index_cursor + offset + 1]
        c = indices[index_cursor + offset + 2]
        if max(a, b, c) >= len(vertices) or a == b or b == c or a == c:
            continue
        faces.append((a, b, c, 0))

    if not faces:
        raise MeshParseError("PMX contains no usable triangles")
    if not materials:
        materials = [MeshMaterial(name="material_0")]

    bone_names = bone_alt_names = bone_positions = bone_parents = None
    if bones is not None:
        bone_names, bone_alt_names, bone_positions, bone_parents = bones
        bone_count = len(bone_names)
        for vertex_index in range(len(vertex_bone_indices)):
            indices_row = list(vertex_bone_indices[vertex_index])
            weights_row = list(vertex_bone_weights[vertex_index])
            for slot in range(4):
                if indices_row[slot] >= bone_count:
                    indices_row[slot] = 0
                    weights_row[slot] = 0.0
            vertex_bone_indices[vertex_index] = (
                indices_row[0],
                indices_row[1],
                indices_row[2],
                indices_row[3],
            )
            vertex_bone_weights[vertex_index] = (
                weights_row[0],
                weights_row[1],
                weights_row[2],
                weights_row[3],
            )

    return MeshData(
        name=name,
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=materials,
        bone_names=bone_names,
        bone_alt_names=bone_alt_names,
        bone_parents=bone_parents,
        bone_positions=bone_positions,
        bone_indices=vertex_bone_indices,
        bone_weights=vertex_bone_weights,
    )


# --- MMD PMD --------------------------------------------------------------


def _decode_pmd_field(raw: bytes) -> str:
    terminator = raw.find(b"\x00")
    if terminator >= 0:
        raw = raw[:terminator]
    for encoding in ("cp932", "utf-8", "latin-1"):
        try:
            return raw.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace").strip()


def _parse_pmd_texture_field(raw: str) -> str:
    """Pick the diffuse name out of PMD's ``face.bmp*toon.sph`` texture field.

    PMD packs the diffuse texture and a sphere map into one 20 byte field
    separated by ``*``. Sphere tokens (``.sph``/``.spa``) are not diffuse
    images, so the first token that is neither is the diffuse name.
    """
    for token in raw.split("*"):
        candidate = token.strip().strip("\x00").strip()
        if not candidate:
            continue
        if candidate.lower().endswith((".sph", ".spa")):
            continue
        return candidate
    return ""


def _parse_pmd_bones(
    cursor: _Cursor,
) -> tuple[list[str], list[int], list[tuple[float, float, float]]] | None:
    """Read the PMD 1.0 bone table defensively.

    Returns ``(names, parents, positions)`` or ``None`` when the section is
    absent or truncated (minimal fixtures end after materials).
    """
    if cursor.remaining() < 2:
        return None
    try:
        bone_count = cursor.u16()
    except MeshParseError:
        return None
    if bone_count == 0 or bone_count * 39 > cursor.remaining():
        return None
    names: list[str] = []
    parents: list[int] = []
    positions: list[tuple[float, float, float]] = []
    try:
        for _ in range(bone_count):
            name = _decode_pmd_field(cursor.read(20))
            parent = struct.unpack("<h", cursor.read(2))[0]
            cursor.skip(5)  # tail index, bone type, IK parent
            position = cursor.f32s(3)
            names.append(name)
            parents.append(-1 if parent < 0 else int(parent))
            positions.append(
                (float(position[0]), float(position[1]), float(position[2]))
            )
    except (MeshParseError, struct.error, IndexError, ValueError):
        return None
    return names, parents, positions


def parse_pmd_file(path: str) -> MeshData:
    """Parse MMD PMD 1.0 into a triangulated mesh."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise MeshParseError(f"cannot read PMD file: {exc}") from exc

    cursor = _Cursor(data)
    if cursor.read(3) != b"Pmd":
        raise MeshParseError("not a PMD file (bad magic)")
    cursor.f32()  # version
    cursor.skip(20)  # model name
    cursor.skip(256)  # comment

    vertex_count = cursor.u32()
    if vertex_count > cursor.remaining() // 38 + 1:
        raise MeshParseError(f"PMD vertex count {vertex_count} exceeds the file size")
    vert_bytes = vertex_count * 38
    if cursor.pos + vert_bytes > cursor.end:
        raise MeshParseError(
            f"unexpected end of data at byte {cursor.pos} (needed {vert_bytes}, "
            f"{cursor.remaining()} available)"
        )
    v_start = cursor.pos
    cursor.pos = v_start + vert_bytes
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    vertex_bone_indices: list[tuple[int, int, int, int]] = []
    vertex_bone_weights: list[tuple[float, float, float, float]] = []
    append_v = vertices.append
    append_n = normals.append
    append_uv = uvs.append
    append_bi = vertex_bone_indices.append
    append_bw = vertex_bone_weights.append
    for row in _PMD_VERT_STRUCT.iter_unpack(memoryview(data)[v_start : v_start + vert_bytes]):
        append_v((row[0], row[1], row[2]))
        append_n((row[3], row[4], row[5]))
        append_uv((row[6], 1.0 - row[7]))
        weight_byte = row[10]
        weight0 = (0 if weight_byte < 0 else (100 if weight_byte > 100 else weight_byte)) / 100.0
        append_bi((row[8], row[9], 0, 0))
        append_bw((weight0, 1.0 - weight0, 0.0, 0.0))

    face_index_count = cursor.u32()
    idx_bytes = face_index_count * 2
    if cursor.pos + idx_bytes > cursor.end:
        raise MeshParseError(
            f"unexpected end of data at byte {cursor.pos} (needed {idx_bytes}, "
            f"{cursor.remaining()} available)"
        )
    idx_start = cursor.pos
    cursor.pos = idx_start + idx_bytes
    indices = array("H")
    indices.frombytes(memoryview(data)[idx_start : idx_start + idx_bytes])
    if sys.byteorder != "little":
        indices.byteswap()

    material_count = cursor.u32()
    materials: list[MeshMaterial] = []
    material_face_counts: list[int] = []
    for index in range(material_count):
        diffuse = cursor.f32s(4)
        cursor.f32s(3)  # specular
        cursor.f32()  # specularity
        cursor.f32s(3)  # ambient
        cursor.skip(1)  # toon index
        cursor.skip(1)  # edge flag
        face_count = cursor.u32()
        texture_path = _parse_pmd_texture_field(_decode_pmd_field(cursor.read(20)))
        texture_basename = os.path.basename(texture_path.replace("\\", "/"))
        materials.append(
            MeshMaterial(
                name=f"material_{index}",
                texture_name=(
                    os.path.splitext(texture_basename)[0]
                    if texture_path
                    else ""
                ),
                texture_path=texture_path,
                color=(
                    int(min(max(diffuse[0], 0.0), 1.0) * 255),
                    int(min(max(diffuse[1], 0.0), 1.0) * 255),
                    int(min(max(diffuse[2], 0.0), 1.0) * 255),
                    int(min(max(diffuse[3], 0.0), 1.0) * 255),
                ),
            )
        )
        material_face_counts.append(face_count)

    bones = _parse_pmd_bones(cursor)

    if not vertices or not indices:
        raise MeshParseError("PMD contains no usable geometry")

    usable_indices = len(indices) - (len(indices) % 3)
    faces: list[tuple[int, int, int, int]] = []
    index_cursor = 0
    for material_slot, count in enumerate(material_face_counts):
        block = min(count, usable_indices - index_cursor)
        if block <= 0:
            continue
        block -= block % 3
        for offset in range(0, block, 3):
            a = indices[index_cursor + offset]
            b = indices[index_cursor + offset + 1]
            c = indices[index_cursor + offset + 2]
            if max(a, b, c) >= len(vertices) or a == b or b == c or a == c:
                continue
            faces.append((a, b, c, material_slot))
        index_cursor += block
        if index_cursor >= usable_indices:
            break

    remaining = usable_indices - index_cursor
    for offset in range(0, remaining - remaining % 3, 3):
        a = indices[index_cursor + offset]
        b = indices[index_cursor + offset + 1]
        c = indices[index_cursor + offset + 2]
        if max(a, b, c) >= len(vertices) or a == b or b == c or a == c:
            continue
        faces.append((a, b, c, 0))

    if not faces:
        raise MeshParseError("PMD contains no usable triangles")
    if not materials:
        materials = [MeshMaterial(name="material_0")]

    bone_names = bone_parents = bone_positions = None
    bone_indices = bone_weights = None
    if bones is not None:
        bone_names, bone_parents, bone_positions = bones
        bone_count = len(bone_names)
        for vertex_index in range(len(vertex_bone_indices)):
            indices_row = list(vertex_bone_indices[vertex_index])
            weights_row = list(vertex_bone_weights[vertex_index])
            for slot in range(4):
                if indices_row[slot] >= bone_count:
                    indices_row[slot] = 0
                    weights_row[slot] = 0.0
            vertex_bone_indices[vertex_index] = (
                indices_row[0],
                indices_row[1],
                indices_row[2],
                indices_row[3],
            )
            vertex_bone_weights[vertex_index] = (
                weights_row[0],
                weights_row[1],
                weights_row[2],
                weights_row[3],
            )
        bone_indices = vertex_bone_indices
        bone_weights = vertex_bone_weights

    return MeshData(
        name=_split_object_stem(path),
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
        materials=materials,
        bone_names=bone_names,
        bone_parents=bone_parents,
        bone_positions=bone_positions,
        bone_indices=bone_indices,
        bone_weights=bone_weights,
    )


# --- dispatch -------------------------------------------------------------


def parse_3d_file_native(path: str) -> MeshData:
    """Parse a supported 3D file without Blender.

    Raises :class:`MeshParseError` for formats that need the Blender backend
    (``.fbx``, ``.gltf``, ``.glb``, ``.dae``, ``.blend``, ``.ply``, ``.x3d``).
    """
    extension = os.path.splitext(str(path))[1].lower()
    if extension == ".obj":
        return parse_obj_file(path)
    if extension == ".stl":
        return parse_stl_file(path)
    if extension == ".pmx":
        return parse_pmx_file(path)
    if extension == ".pmd":
        return parse_pmd_file(path)
    raise MeshParseError(
        f"{extension or '(no extension)'} needs the Blender backend; "
        f"pure-Python parsing covers .obj, .stl, .pmx and .pmd"
    )
