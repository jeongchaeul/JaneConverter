"""
General 3D-to-3D mesh interchange package.

Converts 3D assets between common interchange formats without requiring a game
engine target:

* :func:`convert_mesh` converts one file, taking a pure-Python fast path for
  ``.obj`` / ``.stl`` / ``.ply`` / ``.glb`` when no Blender-only feature is
  requested, and a headless Blender backend otherwise.
* :func:`batch_convert_meshes` converts many files and reports per-item
  success/failure without aborting on the first error.
* :class:`Mesh3DError` is raised for malformed, unsupported or oversized input.
"""

from .blender_interchange import (
    BLENDER_INTERCHANGE_SCRIPT,
    BlenderInterchangeError,
)
from .converter import (
    NATIVE_3D_FORMATS,
    SUPPORTED_3D_INPUT_FORMATS,
    SUPPORTED_3D_OUTPUT_FORMATS,
    batch_convert_meshes,
    convert_mesh,
)
from .native import (
    Mesh3DError,
    SimpleMesh,
    load_mesh,
    save_mesh,
)

__all__ = [
    "convert_mesh",
    "batch_convert_meshes",
    "Mesh3DError",
    "SUPPORTED_3D_INPUT_FORMATS",
    "SUPPORTED_3D_OUTPUT_FORMATS",
    "NATIVE_3D_FORMATS",
    "SimpleMesh",
    "BlenderInterchangeError",
    "BLENDER_INTERCHANGE_SCRIPT",
    "load_mesh",
    "save_mesh",
]
