"""
RenderWare (.dff / .txd) pipeline for GTA San Andreas.

Converts any supported 3D asset into an installable SA PC model pair, without
requiring a game-side re-export:

* :func:`convert_3d_to_renderware` drives the whole pipeline (backend choice,
  Mahoraga fallback cascade, size budgeting, texture synthesis, verification).
* :func:`verify_rw_pair` gates the result: format checks, texture
  cross-reference, and optional deep stream validation.
* :func:`inspect_rw_file` reports the structure of an existing ``.dff``/``.txd``.
* The writers (:func:`write_dff_with_budget`, :func:`write_txd_with_budget`)
  and the pure-Python parsers are exposed for callers that already hold a mesh.

All three writers target RenderWare 3.6.0.3, platform 9 (D3D9), which is what
the stock San Andreas 1.0 US executable streams.
"""

from .converter import (
    RwConvertError,
    blender_info_payload,
    convert_3d_to_renderware,
    mesh_from_payload,
)
from .dff_writer import (
    build_dff_bytes,
    decimate_mesh_simple,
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
from .txd_writer import build_txd_bytes, sanitize_rw_name, write_txd_with_budget
from .verifier import verify_rw_pair

__all__ = [
    # pipeline
    "convert_3d_to_renderware",
    "mesh_from_payload",
    "blender_info_payload",
    "RwConvertError",
    # verification
    "verify_rw_pair",
    "inspect_rw_file",
    # writers
    "build_dff_bytes",
    "build_txd_bytes",
    "write_dff_with_budget",
    "write_txd_with_budget",
    "decimate_mesh_simple",
    "sanitize_rw_name",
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
