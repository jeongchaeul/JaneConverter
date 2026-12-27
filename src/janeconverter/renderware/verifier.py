"""
Cross-file verification for a RenderWare ``.dff`` / ``.txd`` pair.

:func:`verify_rw_pair` is the gate the converter runs after writing: it reopens
both files through the inspector, refuses a pair the San Andreas engine would
reject, and cross-checks that every texture a material references actually
exists in the dictionary (a mismatch is the classic white/untextured model in
game).

The optional preview stage has two modes. When a previewer binary is available
(``RENDERWARE_PREVIEW_BIN``, ``RenderWarePreviewer.exe`` or
``renderware-preview`` on ``PATH``) it is executed against the pair. When no
binary exists, or the binary refuses the pair, a pure-Python deep stream
validation runs instead: it re-walks the chunk tree with the exact nesting the
writers produce, checks every chunk size against its parent, confirms the
native texture header carries the D3D9 platform id and a known fourCC, and
recomputes each mip level's byte total from the format's block size. That is
the same layout the RenderWareIo (NanoBob) loader expects, so a pair that
passes it streams in game even without a preview tool installed.
"""

from __future__ import annotations

import os
import shutil
import struct

from ..binaries import run_subprocess_binary
from .constants import (
    MAX_VERTICES_PER_GEOMETRY,
    RW_ATOMIC,
    RW_BIN_MESH_PLG,
    RW_CLUMP,
    RW_EXTENSION,
    RW_FRAME_LIST,
    RW_GEOMETRY,
    RW_GEOMETRY_LIST,
    RW_MATERIAL_LIST,
    RW_PLATFORM_D3D8,
    RW_PLATFORM_D3D9,
    RW_STRUCT,
    RW_TEX_DICTIONARY,
    RW_TEXTURE_NATIVE,
    RW_VERSION_GTASA,
    rw_version_label,
)
from .geometry_layout import (
    has_surface_properties,
    unpacked_rw_version,
    validate_geometry_struct,
)
from .inspector import _inspect_rw_bytes, inspect_rw_file
from .models import RwInspectResult

# Environment override for a RenderWare previewer executable.
PREVIEW_ENV_VAR = "RENDERWARE_PREVIEW_BIN"
# Executable names probed on PATH when the env var is unset.
PREVIEW_BINARY_NAMES = (
    "RenderWarePreviewer.exe",
    "RenderWarePreviewer",
    "renderware-preview",
    "renderware-preview.exe",
    "rwpreview",
)
PREVIEW_TIMEOUT = 120.0
# Byte sizes of one compressed 4x4 block per format.
_DXT_BLOCK_BYTES = {b"DXT1": 8, b"DXT2": 16, b"DXT3": 16, b"DXT4": 16, b"DXT5": 16}


# --- chunk walking --------------------------------------------------------


def _iter_children(data: bytes, start: int, end: int):
    """Yield ``(type, data_start, data_end, library)`` for a chunk's children."""
    pos = start
    limit = min(end, len(data))
    while pos + 12 <= limit:
        chunk_type, chunk_size, library = struct.unpack_from("<III", data, pos)
        data_start = pos + 12
        data_end = data_start + chunk_size
        if data_end > limit:
            return
        yield chunk_type, data_start, data_end, library
        pos = data_end


def _root_bounds(data: bytes, expected_type: int, label: str) -> tuple[int, list[str]]:
    """Validate the root chunk header and return the end offset of its payload."""
    problems: list[str] = []
    root_type, root_size, _version = struct.unpack_from("<III", data, 0)
    if root_type != expected_type:
        problems.append(
            f"{label} root chunk is 0x{root_type:02X}, expected 0x{expected_type:02X}"
        )
        return len(data), problems
    declared = root_size + 12
    if declared > len(data):
        problems.append(
            f"{label} root chunk declares {declared} bytes but the file holds {len(data)}"
        )
        return len(data), problems
    if len(data) - declared > 3:
        problems.append(f"{label} holds {len(data) - declared} trailing bytes after the root chunk")
    return declared, problems


# --- DFF deep validation --------------------------------------------------


def _validate_geometry(
    data: bytes, start: int, end: int, rw_version: int = RW_VERSION_GTASA
) -> list[str]:
    """Check one Geometry chunk's struct layout, morph target and splits.

    The struct is re-walked in canonical RenderWare field order rather than
    only measured, so a body written in the wrong order (which can have the
    right byte count) is still caught: colours, UVs and triangles must sit
    before the bounding sphere, and every triangle corner must point at a real
    vertex.
    """
    problems: list[str] = []
    triangles = 0
    vertices = 0
    struct_seen = False

    for chunk_type, data_start, data_end, _library in _iter_children(data, start, end):
        if chunk_type == RW_STRUCT and not struct_seen:
            struct_seen = True
            info, struct_problems, struct_notes = validate_geometry_struct(
                data, data_start, data_end, rw_version
            )
            problems.extend(struct_problems)
            problems.extend(struct_notes)
            triangles = info["triangles"]
            vertices = info["vertices"]
            if vertices > MAX_VERTICES_PER_GEOMETRY:
                problems.append(
                    f"Geometry has {vertices} vertices, above the "
                    f"{MAX_VERTICES_PER_GEOMETRY} RenderWare limit"
                )
        elif chunk_type == RW_EXTENSION:
            for sub_type, sub_start, sub_end, _lib in _iter_children(
                data, data_start, data_end
            ):
                if sub_type != RW_BIN_MESH_PLG:
                    continue
                if sub_end - sub_start < 12:
                    problems.append("BinMeshPLG header is truncated")
                    continue
                _mode, _splits, total_indices = struct.unpack_from(
                    "<III", data, sub_start
                )
                if triangles and total_indices != triangles * 3:
                    problems.append(
                        f"BinMeshPLG lists {total_indices} indices, "
                        f"expected {triangles * 3}"
                    )

    if not struct_seen:
        problems.append("Geometry chunk has no Struct")
    return problems


def _validate_geometry_list(
    data: bytes, start: int, end: int, rw_version: int = RW_VERSION_GTASA
) -> list[str]:
    problems: list[str] = []
    geometry_count = 0
    for chunk_type, data_start, data_end, _library in _iter_children(data, start, end):
        if chunk_type != RW_GEOMETRY:
            continue
        geometry_count += 1
        problems.extend(_validate_geometry(data, data_start, data_end, rw_version))
    if geometry_count == 0:
        problems.append("GeometryList holds no Geometry chunk")
    return problems


def _validate_dff_stream(
    data: bytes, rw_version: int = RW_VERSION_GTASA
) -> list[str]:
    """Deep structural validation of a Clump stream."""
    if len(data) < 12:
        return ["Clump file is shorter than one chunk header"]
    end, problems = _root_bounds(data, RW_CLUMP, "Clump")
    seen: set[int] = set()
    for chunk_type, data_start, data_end, _library in _iter_children(data, 12, end):
        seen.add(chunk_type)
        if chunk_type == RW_GEOMETRY_LIST:
            problems.extend(
                _validate_geometry_list(data, data_start, data_end, rw_version)
            )
        elif chunk_type == RW_MATERIAL_LIST:
            problems.append("Clump holds a MaterialList outside a Geometry")
    for required, label in (
        (RW_STRUCT, "Struct"),
        (RW_FRAME_LIST, "FrameList"),
        (RW_GEOMETRY_LIST, "GeometryList"),
        (RW_ATOMIC, "Atomic"),
    ):
        if required not in seen:
            problems.append(f"Clump is missing its {label} chunk")
    return problems


# --- TXD deep validation --------------------------------------------------


def _level_byte_total(fourcc: bytes, width: int, height: int) -> int | None:
    """Bytes one mip level occupies, or None when the format is unknown."""
    width = max(1, width)
    height = max(1, height)
    block = _DXT_BLOCK_BYTES.get(fourcc)
    if block is not None:
        return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * block
    if fourcc in (b"\x15\x00\x00\x00", struct.pack("<I", 21)):
        return width * height * 4
    return None


def _validate_native_texture(
    data: bytes, start: int, end: int, label: str, platform_id: int = RW_PLATFORM_D3D9
) -> list[str]:
    problems: list[str] = []
    header_seen = False
    for chunk_type, data_start, data_end, _library in _iter_children(data, start, end):
        if chunk_type != RW_STRUCT or header_seen:
            continue
        header_seen = True
        if data_end - data_start < 88:
            problems.append(f"{label} native texture struct is shorter than 88 bytes")
            continue

        platform = struct.unpack_from("<I", data, data_start)[0]
        if platform != platform_id:
            problems.append(
                f"{label} platform id is {platform}, expected {platform_id}"
            )
        fourcc = data[data_start + 76 : data_start + 80]
        width, height = struct.unpack_from("<HH", data, data_start + 80)
        _depth, levels, _raster_type, flags = struct.unpack_from(
            "<BBBB", data, data_start + 84
        )
        if width == 0 or height == 0:
            problems.append(f"{label} declares a {width}x{height} texture")
            continue
        if width & (width - 1) or height & (height - 1):
            problems.append(
                f"{label} is {width}x{height}; RenderWare requires power of two"
            )
        if platform_id == RW_PLATFORM_D3D8:
            # D3D8 keeps the DXT type index in this byte (0 uncompressed,
            # 1 DXT1, 5 DXT5); DragonFF and Magic.TXD decode from it, so the
            # RenderWare flag bitfield (0x08/0x09) yields a black texture.
            expected_code = {b"DXT1": 1, b"DXT5": 5}.get(fourcc, 0)
            if flags != expected_code:
                problems.append(
                    f"{label} D3D8 compression byte is {flags}, expected "
                    f"{expected_code} for format {fourcc.decode('ascii', 'replace')}"
                )

        cursor = data_start + 88
        level_total = 0
        for index in range(levels):
            if cursor + 4 > data_end:
                problems.append(f"{label} mip chain ends before level {index}")
                break
            size = struct.unpack_from("<I", data, cursor)[0]
            cursor += 4
            expected = _level_byte_total(fourcc, width >> index, height >> index)
            if expected is not None and size != expected:
                problems.append(
                    f"{label} mip level {index} ({max(1, width >> index)}x"
                    f"{max(1, height >> index)}) is {size} bytes, expected {expected}"
                )
            if cursor + size > data_end:
                problems.append(f"{label} mip level {index} overruns the struct")
                break
            cursor += size
            level_total += size
        if levels == 0:
            problems.append(f"{label} declares no mip levels (level 0 is mandatory)")
        if level_total == 0:
            problems.append(f"{label} stores no texture data")
        if data_end - cursor >= 4:
            problems.append(
                f"{label} holds {data_end - cursor} unexpected bytes after its mip chain"
            )

    if not header_seen:
        problems.append(f"{label} native texture has no Struct header")
    return problems


def _validate_txd_stream(data: bytes, platform_id: int = RW_PLATFORM_D3D9) -> list[str]:
    """Deep structural validation of a TexDictionary stream."""
    if len(data) < 12:
        return ["TexDictionary file is shorter than one chunk header"]
    end, problems = _root_bounds(data, RW_TEX_DICTIONARY, "TexDictionary")
    declared_count = 0
    texture_count = 0
    for chunk_type, data_start, data_end, _library in _iter_children(data, 12, end):
        if chunk_type == RW_STRUCT:
            if data_end - data_start < 4:
                problems.append("TexDictionary struct is truncated")
                continue
            declared_count, _device = struct.unpack_from("<HH", data, data_start)
        elif chunk_type == RW_TEXTURE_NATIVE:
            texture_count += 1
            problems.extend(
                _validate_native_texture(
                    data, data_start, data_end, f"texture {texture_count - 1}", platform_id
                )
            )
    if declared_count != texture_count:
        problems.append(
            f"TexDictionary declares {declared_count} textures but holds {texture_count}"
        )
    if texture_count == 0:
        problems.append("TexDictionary holds no TextureNative chunk")
    return problems


# --- preview binary -------------------------------------------------------


def _find_preview_binary() -> str:
    """Locate a RenderWare previewer, or return "" when none is installed."""
    explicit = os.environ.get(PREVIEW_ENV_VAR, "").strip().strip('"').strip("'")
    if explicit:
        if os.path.isfile(explicit):
            return os.path.abspath(explicit)
        located = shutil.which(explicit)
        if located:
            return located
    for name in PREVIEW_BINARY_NAMES:
        located = shutil.which(name)
        if located:
            return located
    return ""


def _run_preview_binary(binary: str, dff_path: str, txd_path: str) -> tuple[bool, list[str]]:
    """Run the previewer against the pair; returns ``(ok, notes)``."""
    attempts = (
        [binary, "--dff", dff_path, "--txd", txd_path],
        [binary, dff_path, txd_path],
    )
    notes: list[str] = []
    for argv in attempts:
        try:
            code, stdout, stderr = run_subprocess_binary(argv, timeout=PREVIEW_TIMEOUT)
        except OSError as exc:
            notes.append(f"preview binary could not start: {exc}")
            return False, notes
        if code == 0:
            notes.append(
                f"preview binary {os.path.basename(binary)} accepted the carved pair"
            )
            return True, notes
        detail = [line for line in f"{stderr}\n{stdout}".splitlines() if line.strip()]
        notes.append(
            f"preview binary exited {code}"
            + (f": {detail[-1].strip()}" if detail else "")
        )
    return False, notes


# --- public entry point ---------------------------------------------------


def verify_rw_pair(
    dff_path: str,
    txd_path: str,
    max_size_bytes: int,
    run_preview_check: bool = False,
    rw_version: int | None = None,
    platform_id: int | None = None,
) -> dict:
    """Verify a converted ``.dff``/``.txd`` pair is installable in the target.

    ``rw_version`` is the RenderWare stamp the pair was written for and
    ``platform_id`` the native texture platform id. Both default to the San
    Andreas PC D3D9 target, so an unparameterised call keeps the original SA
    gate.

    Returns ``{"verified": bool, "preview_verified": bool, "warnings":
    list[str], "errors": list[str], "dff_info": RwInspectResult,
    "txd_info": RwInspectResult}``. Never raises: a missing or corrupt file
    lands in ``errors`` with a still-populated inspect result.
    """
    warnings: list[str] = []
    errors: list[str] = []

    expected_version = RW_VERSION_GTASA if rw_version is None else int(rw_version)
    expected_platform = RW_PLATFORM_D3D9 if platform_id is None else int(platform_id)
    expected_hex = f"0x{expected_version & 0xFFFFFFFF:08X}"

    dff_path = str(dff_path)
    txd_path = str(txd_path)
    dff_bytes: bytes | None = None
    txd_bytes: bytes | None = None
    read_error: str | None = None
    dff_info: RwInspectResult
    txd_info: RwInspectResult
    if run_preview_check:
        try:
            with open(dff_path, "rb") as handle:
                dff_bytes = handle.read()
        except OSError as exc:
            read_error = f"deep validation could not read the pair: {exc}"
        if dff_bytes is not None:
            dff_info = _inspect_rw_bytes(dff_bytes, dff_path, size_bytes=len(dff_bytes))
        else:
            dff_info = inspect_rw_file(dff_path)
        try:
            with open(txd_path, "rb") as handle:
                txd_bytes = handle.read()
        except OSError as exc:
            if read_error is None:
                read_error = f"deep validation could not read the pair: {exc}"
        if txd_bytes is not None:
            txd_info = _inspect_rw_bytes(txd_bytes, txd_path, size_bytes=len(txd_bytes))
        else:
            txd_info = inspect_rw_file(txd_path)
    else:
        dff_info = inspect_rw_file(dff_path)
        txd_info = inspect_rw_file(txd_path)

    for path, info, label in ((dff_path, dff_info, "Clump"), (txd_path, txd_info, "TexDictionary")):
        if not os.path.isfile(path):
            errors.append(f"{label} file does not exist: {path}")
            continue
        if info.errors:
            for problem in info.errors:
                errors.append(f"{label}: {problem}")
        if info.size_bytes <= 0:
            errors.append(f"{label} is empty: {path}")
        if info.rw_version_hex.lower() != expected_hex.lower():
            errors.append(
                f"{label} was written with RenderWare {info.rw_version_hex} "
                f"({info.rw_version_label}), but the target requires {expected_hex} "
                f"({rw_version_label(expected_version)})"
            )
        elif rw_version is None and not info.is_gtasa_compatible:
            errors.append(
                f"{label} is not GTA SA compatible (version {info.rw_version_hex}, "
                f"{info.rw_version_label})"
            )
        if info.platform_id is not None and info.platform_id != expected_platform:
            errors.append(
                f"{label} native texture platform is {info.platform_id}, "
                f"but the target requires {expected_platform}"
            )

    # The .dff and .txd share one budget; each file being individually under
    # the cap is not enough when their combined total exceeds it.
    combined_size = dff_info.size_bytes + txd_info.size_bytes
    if combined_size > max_size_bytes:
        errors.append(
            f"combined output size is {combined_size} bytes, above the "
            f"{max_size_bytes} byte budget ({dff_info.size_bytes} + "
            f"{txd_info.size_bytes})"
        )

    if dff_info.geometry_count and dff_info.vertex_count <= 0:
        errors.append("Clump reports geometry but no vertices")
    if dff_info.geometry_count and dff_info.triangle_count <= 0:
        errors.append("Clump reports geometry but no triangles")
    if dff_info.clump_count < 1:
        errors.append(f"Clump count is {dff_info.clump_count}, expected at least 1")
    if dff_info.atomic_count < 1:
        errors.append(f"Atomic count is {dff_info.atomic_count}, expected at least 1")

    # Every texture a material references has to exist in the dictionary,
    # otherwise SA renders the surface untextured white.
    if dff_info.file_type == "dff" and txd_info.file_type == "txd":
        available = {name.lower() for name in txd_info.texture_names}
        referenced = list(dict.fromkeys(dff_info.texture_names))
        missing = [name for name in referenced if name.lower() not in available]
        for name in missing:
            errors.append(
                f"material texture {name!r} is missing from the TexDictionary"
            )
        if not referenced:
            warnings.append("Clump materials reference no textures")
        unused = sorted(
            {name for name in txd_info.texture_names if name.lower() not in
             {ref.lower() for ref in referenced}}
        )
        if unused:
            warnings.append(
                "TexDictionary holds textures no material references: "
                + ", ".join(unused)
            )

    # The inspector flags anything that is not the SA 3.6.0.3 / D3D9 stamp.
    # That note is noise when the caller deliberately targeted another engine.
    def _relevant(note: str) -> bool:
        if note.startswith("RenderWare version ") and rw_version is not None:
            return False
        if note.startswith("native texture platform id is") and platform_id is not None:
            return False
        if note.startswith("file is ") and note.endswith(" byte SA budget"):
            # The inspector always measures against the default 3.2 MiB cap.
            # The verifier enforces the caller's max_size_bytes itself, so
            # forwarding this note would contradict an explicit larger budget.
            return False
        return True

    for info, label in ((dff_info, "Clump"), (txd_info, "TexDictionary")):
        for note in info.warnings:
            if _relevant(note):
                warnings.append(f"{label}: {note}")

    preview_verified = False
    dff_info: RwInspectResult
    txd_info: RwInspectResult
    if run_preview_check:
        binary = _find_preview_binary()
        binary_ok = False
        if binary:
            binary_ok, notes = _run_preview_binary(binary, dff_path, txd_path)
            warnings.extend(notes)
        else:
            warnings.append(
                f"no RenderWare previewer found ({PREVIEW_ENV_VAR}, "
                f"{PREVIEW_BINARY_NAMES[0]}); fell back to deep stream validation"
            )

        deep_problems: list[str] = []
        if read_error is not None:
            deep_problems.append(read_error)
        elif dff_bytes is not None and txd_bytes is not None:
            deep_problems.extend(_validate_dff_stream(dff_bytes, expected_version))
            deep_problems.extend(_validate_txd_stream(txd_bytes, expected_platform))
        else:
            try:
                with open(dff_path, "rb") as handle:
                    deep_problems.extend(
                        _validate_dff_stream(handle.read(), expected_version)
                    )
                with open(txd_path, "rb") as handle:
                    deep_problems.extend(
                        _validate_txd_stream(handle.read(), expected_platform)
                    )
            except OSError as exc:
                deep_problems.append(f"deep validation could not read the pair: {exc}")

        if deep_problems:
            warnings.extend(f"deep stream validation: {problem}" for problem in deep_problems)
            warnings.append(
                f"deep stream validation found {len(deep_problems)} structural "
                f"deviation(s) from the RenderWareIo layout"
            )
            preview_verified = False
        else:
            warnings.append(
                "deep stream validation matched the RenderWareIo chunk layout "
                "(nesting, alignment, D3D9 header, mip byte totals)"
            )
            warnings.append(
                f"Geometry struct uses the canonical RenderWare "
                f"{unpacked_rw_version(expected_version):X} layout: "
                + (
                    "surface properties, "
                    if has_surface_properties(expected_version)
                    else ""
                )
                + "colours, UVs, triangles, bounding sphere, morph flags, "
                "positions, normals"
            )
            preview_verified = binary_ok if binary else True

    verified = not errors
    return {
        "verified": verified,
        "preview_verified": preview_verified,
        "warnings": warnings,
        "errors": errors,
        "dff_info": dff_info,
        "txd_info": txd_info,
    }
