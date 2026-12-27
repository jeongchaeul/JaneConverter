"""
Structural inspection of RenderWare .dff (Clump) and .txd (TexDictionary) files.

The parser is defensive by design: every read is bounds checked against its
parent chunk, and any inconsistency is recorded as a warning or error string
instead of raising. A truncated or garbage file still returns a populated
``RwInspectResult`` so a caller can report on it.
"""

from __future__ import annotations

import os
import struct

from .constants import (
    DEFAULT_MAX_SIZE_BYTES,
    MAX_VERTICES_PER_GEOMETRY,
    RASTER_1555,
    RASTER_4444,
    RASTER_8888,
    RW_ATOMIC,
    RW_CLUMP,
    RW_FRAME_LIST,
    RW_GEOMETRY,
    RW_GEOMETRY_LIST,
    RW_MATERIAL,
    RW_MATERIAL_LIST,
    RW_PLATFORM_D3D8,
    RW_PLATFORM_D3D9,
    RW_STRING,
    RW_STRUCT,
    RW_TEX_DICTIONARY,
    RW_TEXTURE,
    RW_TEXTURE_NATIVE,
    RW_TXD_DEVICE_D3D8,
    RW_TXD_DEVICE_D3D9,
    RW_VERSION_GTASA,
    is_gtasa_version,
    rw_version_label,
)
from .geometry_layout import validate_geometry_struct
from .models import RwInspectResult, RwTextureInfo

_D3D_FORMAT_NAMES = {
    21: "A8R8G8B8",
    22: "X8R8G8B8",
    23: "R5G6B5",
    24: "X1R5G5B5",
    25: "A1R5G5B5",
    26: "A4R4G4B4",
    28: "R8G8B8",
    50: "L8",
    51: "A8",
}
_COMPRESSED_FORMATS = (b"DXT1", b"DXT2", b"DXT3", b"DXT4", b"DXT5")
_ALPHA_FORMATS = ("A8R8G8B8", "A4R4G4B4", "A1R5G5B5", "A8")
# Raster formats with an alpha channel: 1555, 4444 and 8888.
_RASTER_ALPHA_FORMATS = (RASTER_1555, RASTER_4444, RASTER_8888)
# D3D8 compression byte values that name an alpha carrying DXT format.
_D3D8_ALPHA_DXT_TYPES = (3, 5)


class _Findings:
    """Mutable accumulator shared by the parse helpers."""

    __slots__ = (
        "clump_count",
        "frame_count",
        "geometry_count",
        "atomic_count",
        "vertex_count",
        "triangle_count",
        "material_names",
        "texture_names",
        "textures",
        "platform_id",
    )

    def __init__(self) -> None:
        self.clump_count = 0
        self.frame_count = 0
        self.geometry_count = 0
        self.atomic_count = 0
        self.vertex_count = 0
        self.triangle_count = 0
        self.material_names: list[str] = []
        self.texture_names: list[str] = []
        self.textures: list[RwTextureInfo] = []
        self.platform_id: int | None = None


def _iter_chunks(data: bytes, start: int, end: int, errors: list[str]):
    """Yield ``(type, data_start, data_end, library)`` with bounds checks."""
    pos = start
    limit = min(end, len(data))
    while pos + 12 <= limit:
        chunk_type, chunk_size, library = struct.unpack_from("<III", data, pos)
        data_start = pos + 12
        data_end = data_start + chunk_size
        if data_end > limit:
            errors.append(
                f"chunk 0x{chunk_type:02X} at 0x{pos:X} declares {chunk_size} bytes "
                f"but only {limit - data_start} remain in its parent"
            )
            return
        yield chunk_type, data_start, data_end, library
        # RenderWare 3.x chunks are packed byte-aligned back-to-back; rounding
        # up here breaks custom files with unaligned plugin/string chunks.
        pos = data_end


def _read_fixed_string(data: bytes, start: int, size: int) -> str:
    raw = data[start : start + size]
    terminator = raw.find(b"\x00")
    if terminator >= 0:
        raw = raw[:terminator]
    return raw.decode("ascii", "replace").strip()


def _format_of(fourcc: bytes) -> str:
    if fourcc in _COMPRESSED_FORMATS:
        return fourcc.decode("ascii")
    value = struct.unpack("<I", fourcc)[0] if len(fourcc) == 4 else 0
    return _D3D_FORMAT_NAMES.get(value, f"0x{value:08X}")


def _is_power_of_two(value: int) -> bool:
    return value > 0 and (value & (value - 1)) == 0


def _parse_texture_native(
    data: bytes, start: int, end: int, findings: _Findings, errors: list[str]
) -> None:
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type != RW_STRUCT:
            continue
        if data_end - data_start < 88:
            errors.append("TextureNative struct is shorter than the 88 byte D3D9 header")
            return

        platform = struct.unpack_from("<I", data, data_start)[0]
        name = _read_fixed_string(data, data_start + 8, 32)
        mask_name = _read_fixed_string(data, data_start + 40, 32)
        fourcc = data[data_start + 76 : data_start + 80]
        width, height = struct.unpack_from("<HH", data, data_start + 80)
        depth, levels, _raster_type, flags = struct.unpack_from("<BBBB", data, data_start + 84)

        d3d_format = _format_of(fourcc)
        if platform == RW_PLATFORM_D3D8:
            # D3D8 stores the DXT type index in the byte D3D9 uses as the
            # RenderWare flag bitfield: 0 none, 1 DXT1, 3 DXT3, 5 DXT5. A DXT1
            # texture therefore sets bit 0 while carrying no alpha, so the
            # D3D9 bit test would mark every D3D8 DXT1 texture as alpha. Read
            # the compression byte by value, and let the raster format cover
            # uncompressed D3D8 textures (their compression byte is 0).
            raster_format = struct.unpack_from("<I", data, data_start + 72)[0]
            has_alpha = (
                flags in _D3D8_ALPHA_DXT_TYPES
                or fourcc in (b"DXT3", b"DXT4", b"DXT5")
                or d3d_format in _ALPHA_FORMATS
                or (raster_format & 0x0F00) in _RASTER_ALPHA_FORMATS
            )
        else:
            has_alpha = (
                bool(flags & 0x01)
                or fourcc in (b"DXT3", b"DXT4", b"DXT5")
                or d3d_format in _ALPHA_FORMATS
            )

        if findings.platform_id is None:
            findings.platform_id = platform
        if name and name not in findings.texture_names:
            findings.texture_names.append(name)

        findings.textures.append(
            RwTextureInfo(
                name=name,
                mask_name=mask_name,
                width=width,
                height=height,
                depth=depth,
                mipmap_count=levels,
                d3d_format=d3d_format,
                has_alpha=has_alpha,
                is_power_of_two=_is_power_of_two(width) and _is_power_of_two(height),
            )
        )
        return


def _parse_txd(data: bytes, start: int, end: int, findings: _Findings, errors: list[str]) -> None:
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type == RW_STRUCT:
            if data_end - data_start < 4:
                errors.append("TexDictionary struct is truncated")
                continue
            count, device_id = struct.unpack_from("<HH", data, data_start)
            if count == 0:
                errors.append("TexDictionary declares zero textures")
            if device_id not in (0, RW_TXD_DEVICE_D3D8, RW_TXD_DEVICE_D3D9):
                errors.append(
                    f"TexDictionary device id is {device_id}, expected "
                    f"{RW_TXD_DEVICE_D3D8} (D3D8) or {RW_TXD_DEVICE_D3D9} (D3D9)"
                )
        elif chunk_type == RW_TEXTURE_NATIVE:
            _parse_texture_native(data, data_start, data_end, findings, errors)


def _parse_material_texture_name(
    data: bytes, start: int, end: int, errors: list[str]
) -> str:
    """Return the texture name of the first Texture chunk inside a material."""
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type != RW_TEXTURE:
            continue
        for inner_type, inner_start, inner_end, _l in _iter_chunks(data, data_start, data_end, errors):
            if inner_type == RW_STRING:
                name = _read_fixed_string(data, inner_start, inner_end - inner_start)
                if name:
                    return name
        return ""
    return ""


def _parse_material(
    data: bytes, start: int, end: int, findings: _Findings, errors: list[str], index: int
) -> None:
    texture_name = _parse_material_texture_name(data, start, end, errors)
    if texture_name:
        if texture_name not in findings.texture_names:
            findings.texture_names.append(texture_name)
        findings.material_names.append(texture_name)
    else:
        findings.material_names.append(f"material_{index}")


def _parse_material_list(
    data: bytes, start: int, end: int, findings: _Findings, errors: list[str]
) -> None:
    material_index = 0
    expected_materials = 0
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type == RW_STRUCT:
            size = data_end - data_start
            if size < 4:
                errors.append("MaterialList struct is truncated")
                continue
            count = struct.unpack_from("<I", data, data_start)[0]
            if size < 4 + 4 * count:
                errors.append(
                    f"MaterialList struct declares {count} slots but only "
                    f"{size - 4} bytes of slot indices remain"
                )
                continue
            indices = struct.unpack_from(f"<{count}i", data, data_start + 4)
            for slot, index in enumerate(indices):
                if index == -1:
                    expected_materials += 1
                elif index < 0 or index >= slot:
                    errors.append(
                        f"MaterialList slot {slot} has invalid index {index} "
                        f"(expected -1 for a new Material chunk or 0..{slot - 1} "
                        f"to reuse an earlier material)"
                    )
            continue
        if chunk_type == RW_MATERIAL:
            _parse_material(data, data_start, data_end, findings, errors, material_index)
            material_index += 1
    if material_index != expected_materials:
        errors.append(
            f"MaterialList holds {material_index} Material chunk(s) but its slot "
            f"indices request {expected_materials}"
        )


def _parse_geometry(
    data: bytes,
    start: int,
    end: int,
    findings: _Findings,
    errors: list[str],
    warnings: list[str],
    rw_version: int = RW_VERSION_GTASA,
) -> None:
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type == RW_STRUCT:
            if data_end - data_start < 16:
                errors.append("Geometry struct header is truncated")
                continue
            _flags, triangle_count, vertex_count, _morphs = struct.unpack_from(
                "<IIII", data, data_start
            )
            findings.geometry_count += 1
            findings.vertex_count += vertex_count
            findings.triangle_count += triangle_count
            if vertex_count > MAX_VERTICES_PER_GEOMETRY:
                warnings.append(
                    f"geometry has {vertex_count} vertices, above the "
                    f"{MAX_VERTICES_PER_GEOMETRY} vertex RenderWare limit"
                )
            # Re-walk the body in canonical field order: a struct written with
            # the right byte count but the wrong order parses as garbage in
            # every loader, so measuring alone is not enough.
            _info, problems, notes = validate_geometry_struct(
                data, data_start, data_end, rw_version
            )
            errors.extend(problems)
            warnings.extend(notes)
        elif chunk_type == RW_MATERIAL_LIST:
            _parse_material_list(data, data_start, data_end, findings, errors)


def _parse_clump(
    data: bytes,
    start: int,
    end: int,
    findings: _Findings,
    errors: list[str],
    warnings: list[str],
    rw_version: int = RW_VERSION_GTASA,
) -> None:
    for chunk_type, data_start, data_end, _library in _iter_chunks(data, start, end, errors):
        if chunk_type == RW_STRUCT:
            if data_end - data_start < 12:
                errors.append("Clump struct is truncated")
                continue
            atomic_count, _light_count, _camera_count = struct.unpack_from(
                "<III", data, data_start
            )
            findings.clump_count += 1
            findings.atomic_count = max(findings.atomic_count, atomic_count)
        elif chunk_type == RW_FRAME_LIST:
            for sub_type, sub_start, sub_end, _lib in _iter_chunks(data, data_start, data_end, errors):
                if sub_type == RW_STRUCT and sub_end - sub_start >= 4:
                    findings.frame_count = struct.unpack_from("<I", data, sub_start)[0]
        elif chunk_type == RW_GEOMETRY_LIST:
            for sub_type, sub_start, sub_end, _lib in _iter_chunks(data, data_start, data_end, errors):
                if sub_type == RW_GEOMETRY:
                    _parse_geometry(
                        data, sub_start, sub_end, findings, errors, warnings, rw_version
                    )
        elif chunk_type == RW_ATOMIC:
            findings.atomic_count = max(findings.atomic_count, 1)


def _inspect_rw_bytes(
    data: bytes, path: str, size_bytes: int | None = None
) -> RwInspectResult:
    """Inspect already-loaded .dff or .txd bytes and report their structure."""
    errors: list[str] = []
    warnings: list[str] = []
    findings = _Findings()
    extension = os.path.splitext(str(path))[1].lower()
    file_type = {".dff": "dff", ".txd": "txd"}.get(extension, "unknown")
    actual_size = len(data) if size_bytes is None else size_bytes

    if len(data) < 12:
        errors.append(f"file is {len(data)} bytes, too short for a RenderWare chunk header")
        return RwInspectResult(
            path=str(path),
            file_type=file_type,
            size_bytes=actual_size,
            rw_version_hex="0x00000000",
            rw_version_label="unknown",
            is_gtasa_compatible=False,
            platform_id=None,
            clump_count=0,
            frame_count=0,
            geometry_count=0,
            atomic_count=0,
            vertex_count=0,
            triangle_count=0,
            material_names=[],
            texture_names=[],
            textures=[],
            warnings=warnings,
            errors=errors,
        )

    root_type, root_size, root_version = struct.unpack_from("<III", data, 0)
    rw_version_hex = f"0x{root_version:08X}"

    if file_type == "unknown":
        if root_type == RW_CLUMP:
            file_type = "dff"
        elif root_type == RW_TEX_DICTIONARY:
            file_type = "txd"

    declared = root_size + 12
    if declared > len(data):
        errors.append(
            f"root chunk declares {declared} bytes but the file is {len(data)} bytes (truncated)"
        )
    elif declared < len(data) and len(data) - declared > 3:
        warnings.append(f"{len(data) - declared} trailing bytes after the root chunk")

    try:
        if root_type == RW_CLUMP:
            _parse_clump(data, 12, declared, findings, errors, warnings, root_version)
            file_type = "dff"
        elif root_type == RW_TEX_DICTIONARY:
            _parse_txd(data, 12, declared, findings, errors)
            file_type = "txd"
        else:
            errors.append(f"root chunk type is 0x{root_type:02X}, expected Clump (0x10) or TexDictionary (0x16)")
    except (struct.error, IndexError, ValueError) as exc:  # pragma: no cover - defensive
        errors.append(f"parse aborted: {exc}")

    if not is_gtasa_version(root_version):
        warnings.append(
            f"RenderWare version {rw_version_hex} ({rw_version_label(root_version)}) is not "
            f"0x{RW_VERSION_GTASA:08X} (3.6.0.3); SA may refuse the file"
        )
    if findings.platform_id is not None and findings.platform_id not in (
        RW_PLATFORM_D3D8,
        RW_PLATFORM_D3D9,
    ):
        warnings.append(
            f"native texture platform id is {findings.platform_id}, expected "
            f"{RW_PLATFORM_D3D8} (D3D8) or {RW_PLATFORM_D3D9} (D3D9)"
        )
    if actual_size > DEFAULT_MAX_SIZE_BYTES:
        warnings.append(
            f"file is {actual_size} bytes, above the {DEFAULT_MAX_SIZE_BYTES} byte SA budget"
        )
    for texture in findings.textures:
        if not texture.is_power_of_two:
            warnings.append(
                f"texture {texture.name or '(unnamed)'} is {texture.width}x{texture.height}; "
                f"SA requires power of two dimensions"
            )

    is_gtasa_compatible = (
        file_type in ("dff", "txd")
        and is_gtasa_version(root_version)
        and not errors
    )

    return RwInspectResult(
        path=str(path),
        file_type=file_type,
        size_bytes=actual_size,
        rw_version_hex=rw_version_hex,
        rw_version_label=rw_version_label(root_version),
        is_gtasa_compatible=is_gtasa_compatible,
        platform_id=findings.platform_id,
        clump_count=findings.clump_count,
        frame_count=findings.frame_count,
        geometry_count=findings.geometry_count,
        atomic_count=findings.atomic_count,
        vertex_count=findings.vertex_count,
        triangle_count=findings.triangle_count,
        material_names=findings.material_names,
        texture_names=findings.texture_names,
        textures=findings.textures,
        warnings=warnings,
        errors=errors,
    )


def inspect_rw_file(path: str) -> RwInspectResult:
    """Inspect a .dff or .txd file and report its structure.

    Never raises for malformed input: problems land in ``errors`` and
    recoverable oddities in ``warnings``.
    """
    extension = os.path.splitext(str(path))[1].lower()
    file_type = {".dff": "dff", ".txd": "txd"}.get(extension, "unknown")

    size_bytes = 0
    try:
        size_bytes = os.path.getsize(path)
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        return RwInspectResult(
            path=str(path),
            file_type=file_type,
            size_bytes=size_bytes,
            rw_version_hex="0x00000000",
            rw_version_label="unknown",
            is_gtasa_compatible=False,
            platform_id=None,
            clump_count=0,
            frame_count=0,
            geometry_count=0,
            atomic_count=0,
            vertex_count=0,
            triangle_count=0,
            material_names=[],
            texture_names=[],
            textures=[],
            warnings=[],
            errors=[f"cannot read file: {exc}"],
        )

    return _inspect_rw_bytes(data, str(path), size_bytes=size_bytes)
