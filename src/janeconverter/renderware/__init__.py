"""
RenderWare (.dff / .txd) pipeline for the GTA-era PC engines.

Converts any supported 3D asset into an installable model pair, without
requiring a game-side re-export:

* :func:`convert_3d_to_renderware` drives the whole pipeline (backend choice,
  Mahoraga fallback cascade, size budgeting, texture synthesis, verification)
  for a selectable target preset (``gtasa``, ``gtavc``, ``gta3``, ``rw36``,
  ``samp_skin``). ``samp_skin`` emits the 33-frame rigged SA-MP ped skeleton
  with HAnimPLG, SkinPLG and the skin RightToRender atomic plugin.
* :func:`verify_rw_pair` gates the result: format checks, texture
  cross-reference, and optional deep stream validation.
* :func:`inspect_rw_file` reports the structure of an existing ``.dff``/``.txd``.
* :func:`setup_blender_addons` installs ``mmd_tools`` and ``DragonFF`` into the
  local headless Blender.
* The writers (:func:`write_dff_with_budget`, :func:`write_txd_with_budget`)
  and the pure-Python parsers are exposed for callers that already hold a mesh.

The writers default to RenderWare 3.6.0.3, platform 9 (D3D9), which is what the
stock San Andreas 1.0 US executable streams; :data:`RW_PRESETS` carries the
stamps and platform ids for the other supported targets.
"""

from .blender_setup import setup_blender_addons
from .constants import (
    DEFAULT_RW_PRESET,
    RW_PRESETS,
    RW_PLATFORM_D3D8,
    RW_PLATFORM_D3D9,
    RW_TXD_DEVICE_D3D8,
    RW_TXD_DEVICE_D3D9,
    RW_VERSION_GTA3,
    RW_VERSION_GTASA,
    RW_VERSION_GTAVC,
    get_rw_preset,
)
from .converter import (
    RwConvertError,
    blender_info_payload,
    convert_3d_batch_to_renderware,
    convert_3d_to_renderware,
    discover_3d_batch_sources,
    mesh_from_payload,
)
from .dff_writer import (
    build_dff_bytes,
    decimate_mesh_simple,
    estimate_dff_size_bytes,
    write_dff_with_budget,
)
from .dxt import (
    encode_dxt1_rgba,
    encode_dxt5_rgba,
    nearest_power_of_two,
    prepare_texture_mipmaps,
)
from .inspector import inspect_rw_file
from .mesh_parsers import (
    MeshParseError,
    compute_vertex_normals,
    parse_3d_file_native,
    parse_obj_file,
    parse_pmd_file,
    parse_pmx_bytes,
    parse_pmx_file,
    parse_stl_file,
)
from .models import MeshData, MeshMaterial, RwConvertResult, RwInspectResult, RwTextureInfo
from .ped_rig import (
    SA_BONES,
    SA_BONE_COUNT,
    build_sa_ped_rig,
    compute_ped_rig,
    map_pmx_bones_to_sa,
)
from .txd_writer import build_txd_bytes, sanitize_rw_name, write_txd_with_budget
from .verifier import verify_rw_pair

__all__ = [
    # pipeline
    "convert_3d_to_renderware",
    "convert_3d_batch_to_renderware",
    "discover_3d_batch_sources",
    "mesh_from_payload",
    "blender_info_payload",
    "RwConvertError",
    # targets
    "RW_PRESETS",
    "DEFAULT_RW_PRESET",
    "get_rw_preset",
    "RW_VERSION_GTA3",
    "RW_VERSION_GTAVC",
    "RW_VERSION_GTASA",
    "RW_PLATFORM_D3D8",
    "RW_PLATFORM_D3D9",
    "RW_TXD_DEVICE_D3D8",
    "RW_TXD_DEVICE_D3D9",
    # Blender add-on setup
    "setup_blender_addons",
    # verification
    "verify_rw_pair",
    "inspect_rw_file",
    # writers
    "build_dff_bytes",
    "estimate_dff_size_bytes",
    "build_txd_bytes",
    "write_dff_with_budget",
    "write_txd_with_budget",
    "decimate_mesh_simple",
    "sanitize_rw_name",
    # ped skeleton / rigging
    "SA_BONES",
    "SA_BONE_COUNT",
    "build_sa_ped_rig",
    "compute_ped_rig",
    "map_pmx_bones_to_sa",
    # compression
    "encode_dxt1_rgba",
    "encode_dxt5_rgba",
    "nearest_power_of_two",
    "prepare_texture_mipmaps",
    # parsers
    "MeshParseError",
    "parse_3d_file_native",
    "parse_obj_file",
    "parse_stl_file",
    "parse_pmx_file",
    "parse_pmx_bytes",
    "parse_pmd_file",
    "compute_vertex_normals",
    # models
    "MeshData",
    "MeshMaterial",
    "RwConvertResult",
    "RwInspectResult",
    "RwTextureInfo",
]
