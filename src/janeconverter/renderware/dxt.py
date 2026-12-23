"""
Deterministic BC1 (DXT1) and BC3 (DXT5) block compression for GTA SA textures.

San Andreas on PC expects 4x4 block compressed D3D9 textures. Pure Python is
slow at this, so the encoder is written around three rules:

* gather each 4x4 block with C level ``bytes`` slicing,
* pick the two endpoints from actual block pixels (brightest pixel first, then
  the pixel furthest from it), never from the channel bounding box, whose
  diagonal can be a colour pair the block does not contain at all,
* choose the 2 bit indices with an integer projection onto the endpoint axis
  instead of four distance tests per pixel.

Floats are avoided entirely so the output is bit identical on every platform
for the same input bytes.
"""

from __future__ import annotations

import struct

from PIL import Image

_BLOCK_STRUCT = struct.Struct("<HHI")
_ALPHA_HEAD_STRUCT = struct.Struct("<BB")

# 5/6 bit to 8 bit expansion, exactly as D3D does it.
_EXPAND5 = tuple((v << 3) | (v >> 2) for v in range(32))
_EXPAND6 = tuple((v << 2) | (v >> 4) for v in range(64))
# 8 bit to 5/6 bit quantisation with rounding.
_TO5 = tuple((v * 31 + 127) // 255 for v in range(256))
_TO6 = tuple((v * 63 + 127) // 255 for v in range(256))

# Projection bucket -> DXT1 index. Bucket 0 is the low endpoint (index 1),
# bucket 3 the high endpoint (index 0), buckets 1/2 the 1/3 and 2/3 blends
# (indices 3 and 2 in the 4 colour palette order).
_COLOR_INDEX = (1, 3, 2, 0)
# Projection bucket -> DXT5 alpha index. The encoder writes a0 = amax and
# a1 = amin, so the block runs in the 8 alpha interpolated mode where index 0
# is a0 (bucket 7, the maximum) and index 1 is a1 (bucket 0, the minimum);
# buckets 1..6 land on the blends counted back from a1 (indices 7..2).
_ALPHA_INDEX = (1, 7, 6, 5, 4, 3, 2, 0)
# Constant alpha block: a0 == a1 keeps the exact value at index 0.
_FLAT_ALPHA_BLOCK = tuple(
    _ALPHA_HEAD_STRUCT.pack(value, value) + b"\x00\x00\x00\x00\x00\x00"
    for value in range(256)
)


def nearest_power_of_two(val: int, max_dim: int = 1024, min_dim: int = 16) -> int:
    """Clamp ``val`` into ``[min_dim, max_dim]`` and snap to the nearest power of two.

    The comparison is geometric (log space), so 100 snaps to 128 rather than 64.
    A non power of two ``max_dim`` is honoured as a hard ceiling that is itself
    reduced to the largest power of two it contains.
    """
    max_dim = max(int(max_dim), int(min_dim), 1)
    # Largest power of two not exceeding max_dim.
    ceiling = 1 << (max_dim.bit_length() - 1)
    floor_dim = max(int(min_dim), 1)
    floor_dim = 1 << (floor_dim.bit_length() - 1) if floor_dim > 1 else 1

    value = int(val)
    if value <= floor_dim:
        return floor_dim
    if value >= ceiling:
        return ceiling

    lower = 1 << (value.bit_length() - 1)
    upper = lower << 1
    if upper > ceiling:
        return ceiling
    # Geometric midpoint: pick upper when value^2 > lower*upper.
    return lower if value * value <= lower * upper else upper


def compute_target_dimensions(width: int, height: int, max_dim: int) -> tuple[int, int]:
    """Snap ``width`` x ``height`` to the power-of-two TXD storage ceiling."""
    return (
        nearest_power_of_two(width, max_dim),
        nearest_power_of_two(height, max_dim),
    )


def _dxt_level_payload_size(level_width: int, level_height: int, has_alpha: bool) -> int:
    """Byte length of one DXT1/DXT5 mip payload with 4x4 block rounding."""
    blocks = max(1, (level_width + 3) // 4) * max(1, (level_height + 3) // 4)
    return blocks * (16 if has_alpha else 8)


def dxt_mip_chain_size(
    width: int,
    height: int,
    has_alpha: bool,
    generate_mipmaps: bool = True,
) -> int:
    """Total size of the per-level length prefixes plus DXT payloads.

    Mirrors the payload loop in ``_build_texture_native`` exactly: each level
    is a 4 byte little-endian length prefix followed by its DXT1/DXT5 block
    data, with dimensions halved down to 1x1 when mipmaps are generated.
    """
    total = 0
    level_w, level_h = width, height
    while True:
        total += 4 + _dxt_level_payload_size(level_w, level_h, has_alpha)
        if not generate_mipmaps or (level_w == 1 and level_h == 1):
            break
        level_w = max(level_w >> 1, 1)
        level_h = max(level_h >> 1, 1)
    return total


def _pad_to_multiple_of_four(rgba: bytes, width: int, height: int) -> tuple[bytes, int, int]:
    """Return RGBA bytes whose width and height are multiples of 4.

    Edge pixels are replicated (clamp addressing), which is what the hardware
    sampler does at the border and what keeps the block loop branch free.
    """
    if width % 4 == 0 and height % 4 == 0:
        return rgba, width, height

    padded_w = (width + 3) & ~3
    padded_h = (height + 3) & ~3
    src_stride = width * 4
    dst_stride = padded_w * 4
    buf = bytearray(dst_stride * padded_h)
    for y in range(padded_h):
        src_y = (y if y < height else height - 1) * src_stride
        row = rgba[src_y : src_y + src_stride]
        if padded_w != width:
            row = row + row[-4:] * (padded_w - width)
        base = y * dst_stride
        buf[base : base + dst_stride] = row
    return bytes(buf), padded_w, padded_h


def _color_block(
    r0: bytes,
    r1: bytes,
    r2: bytes,
    r3: bytes,
    _to5=_TO5,
    _to6=_TO6,
    _expand5=_EXPAND5,
    _expand6=_EXPAND6,
    _color_index=_COLOR_INDEX,
    _pack=_BLOCK_STRUCT.pack,
) -> bytes:
    """Encode one 4x4 block as an 8 byte DXT1 colour block."""
    if r0 == r1 == r2 == r3:
        pixel = r0[:4]
        if r0 == pixel * 4:
            # Uniform block: every pixel is the same colour, so c0 == c1
            # selects the exact colour at index 0 without the channel work.
            c = (_to5[pixel[0]] << 11) | (_to6[pixel[1]] << 5) | _to5[pixel[2]]
            return _pack(c, c, 0)
    # Gather each channel into a contiguous 16 byte strand: 4 rows x 4 pixels.
    rs = r0[0::4] + r1[0::4] + r2[0::4] + r3[0::4]
    gs = r0[1::4] + r1[1::4] + r2[1::4] + r3[1::4]
    bs = r0[2::4] + r1[2::4] + r2[2::4] + r3[2::4]

    # Endpoints are two real block pixels. A channel bounding box picks the
    # corners of the box instead: a red|blue block gets magenta and black, an
    # axis neither colour lies on, so both collapse onto the black endpoint.
    # Start at the brightest pixel and jump to the pixel furthest from it: that
    # pair always spans the colour spread the block actually contains.
    luma = [rs[i] * 77 + gs[i] * 150 + bs[i] * 29 for i in range(16)]
    first = 0
    brightest = luma[0]
    for i in range(1, 16):
        if luma[i] > brightest:
            brightest = luma[i]
            first = i
    far_r = rs[first]
    far_g = gs[first]
    far_b = bs[first]
    second = first
    spread = -1
    for i in range(16):
        delta_r = rs[i] - far_r
        delta_g = gs[i] - far_g
        delta_b = bs[i] - far_b
        distance = delta_r * delta_r + delta_g * delta_g + delta_b * delta_b
        if distance > spread:
            spread = distance
            second = i

    c0 = (_to5[far_r] << 11) | (_to6[far_g] << 5) | _to5[far_b]
    c1 = (_to5[rs[second]] << 11) | (_to6[gs[second]] << 5) | _to5[bs[second]]
    if c0 < c1:
        c0, c1 = c1, c0
    elif c0 == c1:
        # Flat block: c0 == c1 selects RenderWare's 3 colour mode, where index 0
        # is c0 exactly. Every index stays 0, so no pixel can land on the
        # transparent index 3 and the block decodes to the precise colour.
        return _pack(c0, c1, 0)

    er0 = _expand5[c0 >> 11]
    eg0 = _expand6[(c0 >> 5) & 0x3F]
    eb0 = _expand5[c0 & 0x1F]
    er1 = _expand5[c1 >> 11]
    eg1 = _expand6[(c1 >> 5) & 0x3F]
    eb1 = _expand5[c1 & 0x1F]

    dr = er0 - er1
    dg = eg0 - eg1
    db = eb0 - eb1
    denom = dr * dr + dg * dg + db * db
    half = denom >> 1
    bits = 0
    # A distinct c0/c1 pair always expands to a non-zero axis, so denom > 0.
    # t = round(3 * dot(p - c1, d) / |d|^2) in exact integers: a truncated
    # 16.16 scale used to lose whole buckets on wide blocks (a red|blue pair
    # has |d|^2 = 130050, where the old scale collapsed to 1).
    for i in range(16):
        dot = (rs[i] - er1) * dr + (gs[i] - eg1) * dg + (bs[i] - eb1) * db
        if dot <= 0:
            t = 0
        elif dot >= denom:
            t = 3
        else:
            t = (3 * dot + half) // denom
        bits |= _color_index[t] << (i << 1)
    return _pack(c0, c1, bits)


def _alpha_block(
    r0: bytes,
    r1: bytes,
    r2: bytes,
    r3: bytes,
    _alpha_index=_ALPHA_INDEX,
    _pack_head=_ALPHA_HEAD_STRUCT.pack,
    _flat_alpha=_FLAT_ALPHA_BLOCK,
) -> bytes:
    """Encode one 4x4 block as an 8 byte DXT5 alpha block."""
    if r0 == r1 == r2 == r3:
        pixel = r0[:4]
        if r0 == pixel * 4:
            return _flat_alpha[pixel[3]]
    a = r0[3::4] + r1[3::4] + r2[3::4] + r3[3::4]
    amax = max(a)
    amin = min(a)
    if amax == amin:
        # Single alpha value: a0 == a1 keeps the exact value at index 0.
        return _flat_alpha[amax]

    scale = (7 << 16) // (amax - amin)
    bits = 0
    shift = 0
    for value in a:
        q = (((value - amin) * scale) + 0x8000) >> 16
        if q > 7:
            q = 7
        elif q < 0:
            q = 0
        bits |= _alpha_index[q] << shift
        shift += 3
    return _pack_head(amax, amin) + bits.to_bytes(6, "little")


def _validate(rgba: bytes, width: int, height: int) -> int:
    if width <= 0 or height <= 0:
        raise ValueError("texture dimensions must be positive")
    need = width * height * 4
    if len(rgba) < need:
        raise ValueError(f"rgba buffer too short: need {need} bytes for {width}x{height}, got {len(rgba)}")
    return need


def encode_dxt1_rgba(rgba_bytes: bytes, width: int, height: int) -> bytes:
    """Compress an RGBA byte buffer to BC1/DXT1.

    The block count is ``ceil(w/4) * ceil(h/4)`` and each block is 8 bytes, so
    the result is 0.5 bytes per pixel. Alpha is ignored: pick DXT5 when the
    source has meaningful alpha.
    """
    need = _validate(rgba_bytes, width, height)
    if isinstance(rgba_bytes, bytes) and len(rgba_bytes) == need:
        raw = rgba_bytes
    else:
        raw = bytes(rgba_bytes[:need])
    data, pw, ph = _pad_to_multiple_of_four(raw, width, height)

    color_block = _color_block
    blocks_w = pw >> 2
    stride = pw * 4
    out = bytearray()
    append = out.extend
    for by in range(ph >> 2):
        base = by * 4 * stride
        b0 = base
        b1 = base + stride
        b2 = base + 2 * stride
        b3 = base + 3 * stride
        for bx in range(blocks_w):
            off = bx << 4
            append(
                color_block(
                    data[b0 + off : b0 + off + 16],
                    data[b1 + off : b1 + off + 16],
                    data[b2 + off : b2 + off + 16],
                    data[b3 + off : b3 + off + 16],
                )
            )
    return bytes(out)


def encode_dxt5_rgba(rgba_bytes: bytes, width: int, height: int) -> bytes:
    """Compress an RGBA byte buffer to BC3/DXT5 (interpolated alpha + DXT1 colour).

    Each block is 16 bytes: an 8 byte DXT5 alpha block followed by an 8 byte
    DXT1 colour block, so the result is 1 byte per pixel.
    """
    need = _validate(rgba_bytes, width, height)
    if isinstance(rgba_bytes, bytes) and len(rgba_bytes) == need:
        raw = rgba_bytes
    else:
        raw = bytes(rgba_bytes[:need])
    data, pw, ph = _pad_to_multiple_of_four(raw, width, height)

    alpha_block = _alpha_block
    color_block = _color_block
    blocks_w = pw >> 2
    stride = pw * 4
    out = bytearray()
    append = out.extend
    for by in range(ph >> 2):
        base = by * 4 * stride
        b0 = base
        b1 = base + stride
        b2 = base + 2 * stride
        b3 = base + 3 * stride
        for bx in range(blocks_w):
            off = bx << 4
            r0 = data[b0 + off : b0 + off + 16]
            r1 = data[b1 + off : b1 + off + 16]
            r2 = data[b2 + off : b2 + off + 16]
            r3 = data[b3 + off : b3 + off + 16]
            append(alpha_block(r0, r1, r2, r3))
            append(color_block(r0, r1, r2, r3))
    return bytes(out)


def _meaningful_alpha(image: Image.Image) -> bool:
    """True when more than ~0.5% of pixels are not effectively opaque."""
    if "A" not in image.getbands():
        return False
    alpha = image.getchannel("A")
    low, _high = alpha.getextrema()
    if low >= 250:
        return False
    histogram = alpha.histogram()
    transparent = sum(histogram[:250])
    total = image.width * image.height
    if total <= 0:
        return False
    return transparent * 200 > total


def prepare_texture_mipmaps(
    image: Image.Image,
    max_dim: int,
    generate_mipmaps: bool = True,
) -> tuple[int, int, bool, list[bytes]]:
    """Normalise a texture for TXD storage.

    Returns ``(width, height, has_alpha, [rgba_level0, ...])`` where the
    dimensions are powers of two no larger than ``max_dim`` and every level is
    a tightly packed RGBA byte string.
    """
    if image is None:
        raise ValueError("image is required")

    # Pillow's Lanczos resize works channel by channel, so an RGB source can
    # be resized first and expanded to RGBA afterwards: same bytes, one fewer
    # full resolution copy and a three channel resample.
    deferred_rgba = image.mode == "RGB"
    if image.mode == "RGBA" or deferred_rgba:
        converted = image
    else:
        converted = image.convert("RGBA")
    target_w, target_h = compute_target_dimensions(converted.width, converted.height, max_dim)
    if (target_w, target_h) != converted.size:
        converted = converted.resize((target_w, target_h), Image.LANCZOS)
    if deferred_rgba:
        converted = converted.convert("RGBA")

    has_alpha = _meaningful_alpha(converted)
    levels = [converted.tobytes()]

    if generate_mipmaps:
        width, height = target_w, target_h
        current = converted
        while width > 1 or height > 1:
            width = max(width >> 1, 1)
            height = max(height >> 1, 1)
            current = current.resize((width, height), Image.LANCZOS)
            levels.append(current.tobytes())

    return target_w, target_h, has_alpha, levels
