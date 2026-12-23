"""
RenderWare binary stream constants for the GTA-era PC engines.

Every value here comes from the RenderWare 3.x stream format the stock engines
load, so a .dff (Clump) or .txd (TexDictionary) written with these constants
needs no re-export step. The default stamp is San Andreas (3.6.0.3, D3D9); the
:data:`RW_PRESETS` table carries the stamps for GTA III, Vice City and a
generic RenderWare 3.6 target as well.
"""

from __future__ import annotations

from typing import Optional

# Library version stamp written into every chunk header. This is the packing of
# RW version 3.6.0.3 (major 3, minor 6, build 0, revision 3) as GTA San Andreas
# stores it in the high 16 bits of the 32 bit stamp.
RW_VERSION_GTASA = 0x1803FFFF
# GTA III (RenderWare 3.3 family) stream stamp.
RW_VERSION_GTA3 = 0x0C02FFFF
# GTA: Vice City (RenderWare 3.4 family) stream stamp.
RW_VERSION_GTAVC = 0x1003FFFF

# RenderWare library id used for chunks that carry no version stamp (string
# chunks, plugin chunks). Real SA assets leave these as zero.
RW_LIBRARY_NONE = 0x00000000

# Platform ids used by the native texture struct. D3D8 covers GTA III and Vice
# City, D3D9 covers San Andreas and later.
RW_PLATFORM_D3D8 = 8
RW_PLATFORM_D3D9 = 9

# Default cap for a converted model pair, sized to stay well inside the
# streaming budget SA gives a single vehicle/ped model.
DEFAULT_MAX_SIZE_MB = 3.2
DEFAULT_MAX_SIZE_BYTES = int(DEFAULT_MAX_SIZE_MB * 1024 * 1024)

# RW names live in fixed 32 byte fields (31 characters plus a null terminator).
MAX_TEX_NAME_LEN = 32
# San Andreas stores triangle corner indices as unsigned 16 bit values.
MAX_VERTICES_PER_GEOMETRY = 65535

# --- Chunk type ids -------------------------------------------------------
RW_STRUCT = 0x01
RW_STRING = 0x02
RW_EXTENSION = 0x03
RW_TEXTURE = 0x06
RW_MATERIAL = 0x07
RW_MATERIAL_LIST = 0x08
RW_FRAME_LIST = 0x0E
RW_GEOMETRY = 0x0F
RW_CLUMP = 0x10
RW_ATOMIC = 0x14
RW_TEXTURE_NATIVE = 0x15
RW_TEX_DICTIONARY = 0x16
RW_GEOMETRY_LIST = 0x1A
RW_RIGHT_TO_RENDER = 0x1F
RW_BIN_MESH_PLG = 0x050E
RW_FRAME_NAME = 0x0253F2FE
RW_SKIN_PLG = 0x116
RW_HANIM_PLG = 0x11E
RW_EXTRA_VERT_COLOUR = 0x0253F2FD

# HAnimPLG skeleton header constants written for GTA SA / SA-MP ped skins.
RW_HANIM_VERSION = 0x100
RW_HANIM_KEYFRAME_SIZE = 36

# --- Geometry (rpGeometry) flags ------------------------------------------
RPGEOMETRYTRISTRIP = 0x00000001
RPGEOMETRYPOSITIONS = 0x00000002
RPGEOMETRYTEXTURED = 0x00000004
RPGEOMETRYPRELIT = 0x00000008
RPGEOMETRYNORMALS = 0x00000010
RPGEOMETRYLIGHT = 0x00000020
RPGEOMETRYMODULATEMATERIALCOLOR = 0x00000040
RPGEOMETRYTEXTURED2 = 0x00000080
RPGEOMETRYNATIVE = 0x01000000
RPGEOMETRY_UV_COUNT_MASK = 0x00FF0000

# Flags the SA renderer expects on a static, lit, textured, prelit mesh.
RPGEOMETRY_SA_STATIC = (
    RPGEOMETRYPOSITIONS
    | RPGEOMETRYTEXTURED
    | RPGEOMETRYPRELIT
    | RPGEOMETRYNORMALS
    | RPGEOMETRYLIGHT
    | RPGEOMETRYMODULATEMATERIALCOLOR
)

# --- Atomic flags ---------------------------------------------------------
RPATOMICCOLLISIONTEST = 0x01
RPATOMICRENDER = 0x04
RPATOMIC_SA_DEFAULT = RPATOMICCOLLISIONTEST | RPATOMICRENDER

# --- Raster format flags --------------------------------------------------
RASTER_DEFAULT = 0x0000
RASTER_1555 = 0x0100
RASTER_565 = 0x0200
RASTER_4444 = 0x0300
RASTER_8888 = 0x0500
RASTER_888 = 0x0600
RASTER_FORMAT_AUTO_MIPMAP = 0x1000
RASTER_FORMAT_MIPMAP = 0x8000

# Native D3D9 texture struct constants.
RW_TEXTURE_FILTER_LINEAR = 0x06
RW_TEXTURE_ADDRESS_WRAP = 0x01
# filter = linear, U/V addressing = wrap.
RW_TEXTURE_FILTER_FLAGS = (
    RW_TEXTURE_FILTER_LINEAR | (RW_TEXTURE_ADDRESS_WRAP << 8) | (RW_TEXTURE_ADDRESS_WRAP << 12)
)
# rasterType field of a native texture struct: 4 == rwRASTERTYPETEXTURE.
RW_RASTER_TYPE_TEXTURE = 4
# Tex dictionary device id for the PC D3D8 build (GTA III / Vice City).
RW_TXD_DEVICE_D3D8 = 1
# Tex dictionary device id for the PC D3D9 build (San Andreas).
RW_TXD_DEVICE_D3D9 = 2
# D3DFMT_A8R8G8B8, written as a 32 bit fourCC stand-in for uncompressed data.
D3DFMT_A8R8G8B8 = 21

# compression flag bits stored in the native texture struct.
RW_TEX_FLAG_HAS_ALPHA = 0x01
RW_TEX_FLAG_CUBEMAP = 0x02
RW_TEX_FLAG_COMPRESSED = 0x08

# --- Input formats the pure-Python parsers can open ------------------------
# 3D model files, in the order the pipeline reports them.
MODEL_3D_INPUT_EXTENSIONS = (
    ".pmx",
    ".pmd",
    ".obj",
    ".fbx",
    ".gltf",
    ".glb",
    ".dae",
    ".stl",
    ".ply",
    ".blend",
    ".x3d",
)

# Archive containers the pipeline can open by extracting a model folder out of
# them. A .zip of an MMD model is the layout most downloads ship in, so the
# archive is unpacked into a scratch directory and converted from there.
ARCHIVE_3D_INPUT_EXTENSIONS = (".zip",)

# Everything ``--rw-convert`` accepts. Nothing else needs building on.
SUPPORTED_3D_INPUT_EXTENSIONS = MODEL_3D_INPUT_EXTENSIONS + ARCHIVE_3D_INPUT_EXTENSIONS

# Formats mesh_parsers can decode without Blender.
NATIVE_PARSE_EXTENSIONS = (".obj", ".stl", ".pmx", ".pmd")

# --- Version helpers ------------------------------------------------------
# Stamp to label table. The GTA entries must agree with :data:`RW_PRESETS` so an
# inspected file reports the same version string the conversion target does.
RW_VERSION_LABELS = {
    0x0800FFFF: "3.0.0.3",
    0x0C02FFFF: "3.3.0.2",  # GTA III  (RW_VERSION_GTA3)
    0x1003FFFF: "3.4.0.3",  # GTA: Vice City (RW_VERSION_GTAVC)
    0x1400FFFF: "3.5.0.0",
    0x1803FFFF: "3.6.0.3",  # GTA: San Andreas (RW_VERSION_GTASA)
    0x1C0200FF: "3.7.0.2",
}


def rw_version_label(version: int) -> str:
    """Return a human readable label ("3.6.0.3") for a RenderWare stamp."""
    label = RW_VERSION_LABELS.get(version & 0xFFFFFFFF)
    if label:
        return label
    # Fall back to decoding the packed stamp. The high 16 bits carry the minor
    # version (bits 15-10), the build (bits 9-4) and the revision (bits 3-0);
    # every stamp this package writes belongs to the RenderWare 3.x family.
    high = (version >> 16) & 0xFFFF
    minor = (high >> 10) & 0x3F
    build = (high >> 4) & 0x3F
    revision = high & 0xF
    return f"3.{minor}.{build}.{revision}"


def is_gtasa_version(version: int) -> bool:
    """True for any RenderWare 3.6.0.3 build stamp (high 16 bits ``0x1803``).

    The low 16 bits are exporter-specific build/revision ids (stock SA assets
    use ``0xFFFF`` while Kam's, ZModeler, 3ds Max and mobile builds write
    ``0x0000``, ``0x0003``, ``0xFF00`` and others), so comparing the whole
    32 bit word falsely rejects valid custom San Andreas models.
    """
    return (version & 0xFFFF0000) == (RW_VERSION_GTASA & 0xFFFF0000)


# --- Target presets -------------------------------------------------------
# One dict per engine target: the chunk stamp, the native texture platform and
# device ids, and the default combined .dff + .txd byte budget the conversion
# should aim for. ``get_rw_preset`` hands out copies so a caller can mutate
# freely.
DEFAULT_RW_PRESET = "gtasa"

RW_PRESETS: dict[str, dict] = {
    "gtasa": {
        "id": "gtasa",
        "label": "GTA: San Andreas",
        "rw_version": RW_VERSION_GTASA,
        "rw_version_label": "3.6.0.3",
        "platform_id": RW_PLATFORM_D3D9,
        "device_id": RW_TXD_DEVICE_D3D9,
        "default_max_size_mb": 3.2,
    },
    "gtavc": {
        "id": "gtavc",
        "label": "GTA: Vice City",
        "rw_version": RW_VERSION_GTAVC,
        "rw_version_label": "3.4.0.3",
        "platform_id": RW_PLATFORM_D3D8,
        "device_id": RW_TXD_DEVICE_D3D8,
        "default_max_size_mb": 3.2,
    },
    "gta3": {
        "id": "gta3",
        "label": "GTA III",
        "rw_version": RW_VERSION_GTA3,
        "rw_version_label": "3.3.0.2",
        "platform_id": RW_PLATFORM_D3D8,
        "device_id": RW_TXD_DEVICE_D3D8,
        "default_max_size_mb": 3.2,
    },
    "rw36": {
        "id": "rw36",
        "label": "Generic RenderWare 3.6",
        "rw_version": RW_VERSION_GTASA,
        "rw_version_label": "3.6.0.3",
        "platform_id": RW_PLATFORM_D3D9,
        "device_id": RW_TXD_DEVICE_D3D9,
        "default_max_size_mb": 8.0,
    },
    "samp_skin": {
        "id": "samp_skin",
        "label": "GTA SA / SA-MP Ped Skin",
        "rw_version": RW_VERSION_GTASA,
        "rw_version_label": "3.6.0.3",
        "platform_id": RW_PLATFORM_D3D9,
        "device_id": RW_TXD_DEVICE_D3D9,
        "default_max_size_mb": 8.0,
        "rigged": True,
    },
}


def get_rw_preset(preset_id: Optional[str] = None) -> dict:
    """Return a copy of the preset named *preset_id*.

    An unknown or missing id falls back to :data:`DEFAULT_RW_PRESET` so the
    pipeline always has a usable target, and the returned dict always carries
    its canonical ``"id"``.
    """
    key = preset_id.strip().lower() if isinstance(preset_id, str) else ""
    preset = RW_PRESETS.get(key) or RW_PRESETS[DEFAULT_RW_PRESET]
    return dict(preset)
