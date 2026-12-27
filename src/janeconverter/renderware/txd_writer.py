"""
Write GTA San Andreas PC RenderWare TexDictionary (.txd) files.

The layout produced here is the one the stock SA D3D9 renderer streams: a
``TexDictionary`` chunk holding a ``<HH`` struct of ``(count, device_id=2)``,
one ``TextureNative`` chunk per texture (platform 9, fourCC DXT1/DXT5 or
D3DFMT_A8R8G8B8), and a trailing empty ``Extension``.
"""

from __future__ import annotations

import os
import struct
import tempfile

from PIL import Image

from .constants import (
    D3DFMT_A8R8G8B8,
    MAX_TEX_NAME_LEN,
    RASTER_4444,
    RASTER_565,
    RASTER_8888,
    RASTER_FORMAT_MIPMAP,
    RW_EXTENSION,
    RW_PLATFORM_D3D8,
    RW_PLATFORM_D3D9,
    RW_RASTER_TYPE_TEXTURE,
    RW_STRUCT,
    RW_TEX_DICTIONARY,
    RW_TEX_FLAG_COMPRESSED,
    RW_TEX_FLAG_HAS_ALPHA,
    RW_TEXTURE_FILTER_FLAGS,
    RW_TEXTURE_NATIVE,
    RW_TXD_DEVICE_D3D9,
    RW_VERSION_GTASA,
)
from .dxt import (
    _meaningful_alpha,
    compute_target_dimensions,
    dxt_mip_chain_size,
    encode_dxt1_rgba,
    encode_dxt5_rgba,
    prepare_texture_mipmaps,
)

# D3D8 stores a DXT type index in the native struct's compression byte, where
# D3D9 stores the RenderWare flag bitfield. 0 means uncompressed.
_D3D8_DXT_TYPE_NONE = 0
_D3D8_DXT_TYPE_DXT1 = 1
_D3D8_DXT_TYPE_DXT5 = 5

# Extensions stripped from a texture file name before it becomes an RW name.
_STRIPPABLE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".tga", ".tif", ".tiff", ".gif",
    ".dds", ".webp", ".pcx", ".ppm", ".argb", ".rgba",
    ".sph", ".spa", ".psd", ".exr", ".hdr",
}
_SAFE_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def sanitize_rw_name(name: str) -> str:
    """Reduce an arbitrary string to a legal 32 byte RenderWare name field.

    Path components and a texture extension are dropped, everything outside
    ``[A-Za-z0-9_.-]`` becomes an underscore, and the result is capped at 31
    characters so a null terminator still fits in the fixed 32 byte field.
    """
    text = str(name or "").strip().replace("\\", "/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]

    stem, ext = os.path.splitext(text)
    # Only a real extension is dropped: Blender's numeric duplicates
    # ("tex.001", "tex.0001") are part of the name, not a file suffix.
    if stem and (ext.lower() in _STRIPPABLE_EXTENSIONS or (2 <= len(ext) - 1 <= 4 and ext[1:].isalpha())):
        text = stem

    cleaned = "".join(ch if ch in _SAFE_NAME_CHARS else "_" for ch in text if ch.isascii())
    cleaned = cleaned.strip("._-")
    # Collapse runs of separators so "a  b" does not become "a__b".
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    if not cleaned:
        cleaned = "texture"
    return cleaned[: MAX_TEX_NAME_LEN - 1]


def _fixed_name_field(name: str) -> bytes:
    """Encode a name into the fixed 32 byte, null padded, null terminated field."""
    encoded = name.encode("ascii", "replace")
    return encoded[: MAX_TEX_NAME_LEN - 1].ljust(MAX_TEX_NAME_LEN, b"\x00")


def _chunk(chunk_type: int, payload: bytes, library: int) -> bytes:
    """Write a chunk header plus payload, padded to a 4 byte boundary."""
    padding = -len(payload) % 4
    return (
        struct.pack("<III", chunk_type, len(payload) + padding, library)
        + payload
        + b"\x00" * padding
    )


def _rgba_to_bgra(rgba: bytes) -> bytes:
    """Swap R/B for D3D's A8R8G8B8 byte order (little endian BGRA)."""
    bgra = bytearray(len(rgba))
    bgra[0::4] = rgba[2::4]
    bgra[1::4] = rgba[1::4]
    bgra[2::4] = rgba[0::4]
    bgra[3::4] = rgba[3::4]
    return bytes(bgra)


def _build_texture_native(
    name: str,
    image: Image.Image,
    max_dim: int,
    compress: bool,
    generate_mipmaps: bool,
    rw_version: int,
    platform_id: int = RW_PLATFORM_D3D9,
) -> bytes:
    width, height, has_alpha, levels = prepare_texture_mipmaps(image, max_dim, generate_mipmaps)
    level_count = len(levels)

    payloads: list[bytes] = []
    if compress:
        d3d_format = b"DXT5" if has_alpha else b"DXT1"
        depth = 16
        for index in range(level_count):
            level = levels[index]
            levels[index] = b""
            level_w = max(width >> index, 1)
            level_h = max(height >> index, 1)
            if has_alpha:
                payloads.append(encode_dxt5_rgba(level, level_w, level_h))
            else:
                payloads.append(encode_dxt1_rgba(level, level_w, level_h))
        # Matches stock SA compressed TXDs (bb.txd / emmet.txd): the raster
        # format advertises the 16 bit source layout, RASTER_565 for DXT1 and
        # RASTER_4444 for DXT5, while the engine reads the real format from the
        # fourCC. Never leave these as 0x0600/0x0500 (RASTER_888/RASTER_8888).
        raster_format = RASTER_4444 if has_alpha else RASTER_565
        format_field = d3d_format
        if platform_id == RW_PLATFORM_D3D8:
            # The D3D8 native struct stores the DXT type index in its single
            # "compression" byte (1 = DXT1, 5 = DXT5), not the RenderWare flag
            # bitfield: DragonFF and Magic.TXD both read it that way, and the
            # RW 0x08/0x09 value leaves a D3D8 texture decoding to black.
            compression_flags = _D3D8_DXT_TYPE_DXT5 if has_alpha else _D3D8_DXT_TYPE_DXT1
        else:
            compression_flags = RW_TEX_FLAG_COMPRESSED | (
                RW_TEX_FLAG_HAS_ALPHA if has_alpha else 0
            )
    else:
        depth = 32
        for index in range(level_count):
            level = levels[index]
            levels[index] = b""
            payloads.append(_rgba_to_bgra(level))
        raster_format = RASTER_8888
        format_field = struct.pack("<I", D3DFMT_A8R8G8B8)
        if platform_id == RW_PLATFORM_D3D8:
            # 0 means "not block compressed" in the D3D8 compression byte.
            compression_flags = _D3D8_DXT_TYPE_NONE
        else:
            compression_flags = RW_TEX_FLAG_HAS_ALPHA if has_alpha else 0

    if level_count > 1:
        raster_format |= RASTER_FORMAT_MIPMAP

    body = bytearray()
    body += struct.pack("<II", platform_id, RW_TEXTURE_FILTER_FLAGS)
    body += _fixed_name_field(name)
    body += _fixed_name_field("")
    body += struct.pack("<I", raster_format)
    body += format_field
    body += struct.pack(
        "<HHBBBB",
        width,
        height,
        depth,
        level_count,
        RW_RASTER_TYPE_TEXTURE,
        compression_flags,
    )
    for payload in payloads:
        body += struct.pack("<I", len(payload))
        body += payload

    native = _chunk(RW_STRUCT, bytes(body), rw_version) + _chunk(RW_EXTENSION, b"", rw_version)
    return _chunk(RW_TEXTURE_NATIVE, native, rw_version)


def build_txd_bytes(
    textures: list[tuple[str, Image.Image]],
    max_dim: int = 512,
    compress: bool = True,
    generate_mipmaps: bool = True,
    rw_version: int = RW_VERSION_GTASA,
    platform_id: int = RW_PLATFORM_D3D9,
    device_id: int = RW_TXD_DEVICE_D3D9,
) -> bytes:
    """Pack ``[(name, image), ...]`` into a complete PC TexDictionary.

    ``rw_version``, ``platform_id`` and ``device_id`` select the target
    engine; the defaults produce the SA PC D3D9 dictionary.
    """
    if not textures:
        raise ValueError("a TexDictionary needs at least one texture")
    if max_dim < 1:
        raise ValueError("max_dim must be positive")

    used_names: set[str] = set()
    native_chunks: list[bytes] = []
    for raw_name, image in textures:
        if image is None:
            raise ValueError(f"texture {raw_name!r} has no image data")
        base = sanitize_rw_name(raw_name)
        # Identical truncation and dedup semantics to the converter's
        # _alloc_texture_name, so the .dff and .txd names can never diverge.
        candidate = base
        counter = 1
        while candidate.lower() in used_names:
            suffix = f"_{counter}"
            candidate = base[: max(1, MAX_TEX_NAME_LEN - 1 - len(suffix))] + suffix
            counter += 1
        candidate = candidate[: MAX_TEX_NAME_LEN - 1]
        used_names.add(candidate.lower())
        native_chunks.append(
            _build_texture_native(
                candidate,
                image,
                max_dim,
                compress,
                generate_mipmaps,
                rw_version,
                platform_id,
            )
        )

    payload = bytearray()
    payload += _chunk(RW_STRUCT, struct.pack("<HH", len(native_chunks), device_id), rw_version)
    for chunk in native_chunks:
        payload += chunk
    payload += _chunk(RW_EXTENSION, b"", rw_version)
    return _chunk(RW_TEX_DICTIONARY, bytes(payload), rw_version)


# Fixed byte overheads of the TXD container, matching _build_texture_native's
# chunk layout: root chunk header + dictionary struct chunk + trailing
# extension chunk (12 + 16 + 12), and per texture the TextureNative chunk
# header + Struct chunk header + 88 byte fixed header + Extension chunk header
# (12 + 12 + 88 + 12).
_TXD_ROOT_OVERHEAD = 40
_TEXTURE_NATIVE_OVERHEAD = 124


def _rgba_mip_chain_size(width: int, height: int, generate_mipmaps: bool) -> int:
    """Total size of uncompressed per-level prefixes plus BGRA payloads."""
    total = 0
    level_w, level_h = width, height
    while True:
        total += 4 + level_w * level_h * 4
        if not generate_mipmaps or (level_w == 1 and level_h == 1):
            break
        level_w = max(level_w >> 1, 1)
        level_h = max(level_h >> 1, 1)
    return total


def estimate_txd_size_bytes(
    textures: list[tuple[str, Image.Image]],
    max_dim: int = 512,
    compress: bool = True,
    generate_mipmaps: bool = True,
    has_alpha_flags: list[bool] | None = None,
) -> int:
    """Return the exact byte size ``build_txd_bytes`` would produce.

    Uses only chunk header overhead, 4 byte alignment, power-of-two target
    dimensions and DXT1/DXT5 block counts, so the budget ladder can skip
    resolutions that cannot fit without running block compression.
    ``has_alpha_flags`` may carry precomputed ``_meaningful_alpha`` results per
    texture so callers do not rebuild alpha histograms for every rung.
    """
    if not textures:
        raise ValueError("a TexDictionary needs at least one texture")
    if max_dim < 1:
        raise ValueError("max_dim must be positive")

    total = _TXD_ROOT_OVERHEAD
    for index, (raw_name, image) in enumerate(textures):
        if image is None:
            raise ValueError(f"texture {raw_name!r} has no image data")
        if has_alpha_flags is not None and index < len(has_alpha_flags):
            has_alpha = bool(has_alpha_flags[index])
        else:
            has_alpha = _meaningful_alpha(image)
        width, height = compute_target_dimensions(image.width, image.height, max_dim)
        if compress:
            levels_size = dxt_mip_chain_size(width, height, has_alpha, generate_mipmaps)
        else:
            levels_size = _rgba_mip_chain_size(width, height, generate_mipmaps)
        total += _TEXTURE_NATIVE_OVERHEAD + levels_size
    return total


def _write_atomic(output_path: str, data: bytes) -> None:
    """Write bytes through a temp file in the target directory, then rename."""
    directory = os.path.dirname(os.path.abspath(output_path)) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb", dir=directory, prefix=".janeconverter-txd-", suffix=".tmp", delete=False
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


def write_txd_with_budget(
    textures: list[tuple[str, Image.Image]],
    output_path: str,
    max_size_bytes: int,
    rw_version: int = RW_VERSION_GTASA,
    platform_id: int = RW_PLATFORM_D3D9,
    device_id: int = RW_TXD_DEVICE_D3D9,
) -> tuple[int, int, list[str]]:
    """Write the largest TexDictionary that fits ``max_size_bytes``.

    The texture resolution ladder is walked from 1024 down to 64. The mip chain
    is only dropped while the file is within one and a bit of the budget, since
    removing it saves roughly a quarter; otherwise the ladder shrinks first.
    ``rw_version``/``platform_id``/``device_id`` select the target engine.
    Returns ``(size_bytes, used_max_dim, warnings)``.
    """
    if max_size_bytes <= 0:
        raise ValueError("max_size_bytes must be positive")
    if not textures:
        raise ValueError("a TexDictionary needs at least one texture")

    has_alpha_flags: list[bool] = []
    for raw_name, image in textures:
        if image is None:
            raise ValueError(f"texture {raw_name!r} has no image data")
        has_alpha_flags.append(_meaningful_alpha(image))

    def _build(max_dim: int, generate_mipmaps: bool) -> bytes:
        return build_txd_bytes(
            textures,
            max_dim=max_dim,
            compress=True,
            generate_mipmaps=generate_mipmaps,
            rw_version=rw_version,
            platform_id=platform_id,
            device_id=device_id,
        )

    def _estimate(max_dim: int, generate_mipmaps: bool) -> int:
        return estimate_txd_size_bytes(
            textures,
            max_dim=max_dim,
            compress=True,
            generate_mipmaps=generate_mipmaps,
            has_alpha_flags=has_alpha_flags,
        )

    warnings: list[str] = []
    ladder = (1024, 512, 256, 128, 64)
    smallest: tuple[int, int, bool] | None = None

    def _record_smallest(size: int, max_dim: int, mipmaps: bool) -> None:
        nonlocal smallest
        if smallest is None or size < smallest[0]:
            smallest = (size, max_dim, mipmaps)

    for max_dim in ladder:
        estimated = _estimate(max_dim, True)
        _record_smallest(estimated, max_dim, True)
        if estimated <= max_size_bytes:
            data = _build(max_dim, True)
            size = len(data)
            if size <= max_size_bytes:
                _write_atomic(output_path, data)
                if max_dim < ladder[0]:
                    warnings.append(
                        f"textures downscaled to {max_dim}x{max_dim} to fit the size budget"
                    )
                return size, max_dim, warnings
            # A rare alpha-threshold flip after resizing can make the real file
            # larger than estimated: keep walking down the ladder.

        # Dropping the mip chain saves about a quarter at most, so only worth
        # trying while the file is close to the budget.
        if estimated <= max_size_bytes * 1.35:
            estimated_no_mips = _estimate(max_dim, False)
            _record_smallest(estimated_no_mips, max_dim, False)
            if estimated_no_mips <= max_size_bytes:
                data = _build(max_dim, False)
                size = len(data)
                if size <= max_size_bytes:
                    _write_atomic(output_path, data)
                    if max_dim < ladder[0]:
                        warnings.append(
                            f"textures downscaled to {max_dim}x{max_dim} to fit the size budget"
                        )
                    warnings.append("mipmaps dropped to fit the size budget")
                    return size, max_dim, warnings

    # Nothing fit: emit the smallest attempt so the caller still gets a file.
    size, max_dim, mipmaps = smallest if smallest is not None else (0, ladder[-1], False)
    data = _build(max_dim, mipmaps)
    _write_atomic(output_path, data)
    warnings.append(
        f"TexDictionary is {len(data)} bytes, above the {max_size_bytes} byte budget"
    )
    if not mipmaps:
        warnings.append("mipmaps dropped to fit the size budget")
    return len(data), max_dim, warnings
