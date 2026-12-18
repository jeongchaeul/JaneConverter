"""
RenderWare binary stream constants for GTA San Andreas (PC, D3D9).

Every value here is taken from the RenderWare 3.6.0.3 stream format that the
stock San Andreas engine (1.0 US) loads, so a .dff (Clump) or .txd
(TexDictionary) written with these constants needs no re-export step.
"""

from __future__ import annotations

# Library version stamp written into every chunk header. This is the packing of
# RW version 3.6.0.3 (major 3, minor 6, build 0, revision 3) as GTA San Andreas
# stores it in the high 16 bits of the 32 bit stamp.
RW_VERSION_GTASA = 0x1803FFFF

# RenderWare library id used for chunks that carry no version stamp (string
# chunks, plugin chunks). Real SA assets leave these as zero.
RW_LIBRARY_NONE = 0x00000000

# Platform ids used by the native texture struct.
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
# Tex dictionary device id for the PC D3D9 build.
RW_TXD_DEVICE_D3D9 = 2
# D3DFMT_A8R8G8B8, written as a 32 bit fourCC stand-in for uncompressed data.
D3DFMT_A8R8G8B8 = 21

# compression flag bits stored in the native texture struct.
RW_TEX_FLAG_HAS_ALPHA = 0x01
RW_TEX_FLAG_CUBEMAP = 0x02
RW_TEX_FLAG_COMPRESSED = 0x08

# --- Input formats the pure-Python parsers can open ------------------------
SUPPORTED_3D_INPUT_EXTENSIONS = (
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

# Formats mesh_parsers can decode without Blender.
NATIVE_PARSE_EXTENSIONS = (".obj", ".stl", ".pmx", ".pmd")

# --- Version helpers ------------------------------------------------------
RW_VERSION_LABELS = {
    0x0800FFFF: "3.0.0.3",
    0x0C02FFFF: "3.1.0.2",
    0x1003FFFF: "3.2.0.3",
    0x1400FFFF: "3.4.0.3",
    0x1803FFFF: "3.6.0.3",
    0x1C0200FF: "3.7.0.2",
}


def rw_version_label(version: int) -> str:
    """Return a human readable label ("3.6.0.3") for a RenderWare stamp."""
    label = RW_VERSION_LABELS.get(version & 0xFFFFFFFF)
    if label:
        return label
    # Fall back to decoding the packed nibbles: 0xMMMMmmmR.
    major = (version >> 16) & 0xF
    minor = (version >> 12) & 0xF
    build = (version >> 8) & 0xF
    revision = version & 0xF
    return f"{major}.{minor}.{build}.{revision}"


def is_gtasa_version(version: int) -> bool:
    """True when the stamp is exactly what SA's PC D3D9 build accepts."""
    return (version & 0xFFFFFFFF) == RW_VERSION_GTASA
