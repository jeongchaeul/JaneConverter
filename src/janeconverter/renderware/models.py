"""
Dataclasses shared by the RenderWare writers, inspector, and mesh parsers.

The geometry convention used across this package:

* ``MeshData.vertices`` / ``normals`` are XYZ metres, right handed.
* ``MeshData.uvs`` follow the OpenGL/Blender convention (V grows upwards).
  ``dff_writer`` flips V for the RenderWare stream, which stores V from the
  top left.
* ``MeshData.faces`` holds triangles as ``(v0, v1, v2, material_index)``.
  N-gons are fan triangulated by the parsers, never stored.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class MeshMaterial:
    """One material slot of a mesh, with an optional diffuse texture."""

    name: str
    texture_name: str = ""
    texture_path: str = ""
    color: tuple[int, int, int, int] = (255, 255, 255, 255)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "texture_name": self.texture_name,
            "texture_path": self.texture_path,
            "color": list(self.color),
        }


@dataclass
class MeshData:
    """A single triangulated mesh ready for RenderWare packing."""

    name: str
    vertices: list[tuple[float, float, float]]
    normals: list[tuple[float, float, float]]
    uvs: list[tuple[float, float]]
    faces: list[tuple[int, int, int, int]]
    materials: list[MeshMaterial]
    vertex_colors: list[tuple[int, int, int, int]] | None = None
    # Optional PMX/MMD skinning data carried into the rigged ped writer.
    bone_names: list[str] | None = None
    bone_alt_names: list[str] | None = None
    bone_parents: list[int] | None = None
    bone_positions: list[tuple[float, float, float]] | None = None
    bone_indices: list[tuple[int, int, int, int]] | None = None
    bone_weights: list[tuple[float, float, float, float]] | None = None

    @property
    def triangle_count(self) -> int:
        return len(self.faces)

    @property
    def vertex_count(self) -> int:
        return len(self.vertices)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "vertex_count": len(self.vertices),
            "triangle_count": len(self.faces),
            "vertices": [list(v) for v in self.vertices],
            "normals": [list(n) for n in self.normals],
            "uvs": [list(uv) for uv in self.uvs],
            "faces": [list(f) for f in self.faces],
            "materials": [m.to_dict() for m in self.materials],
            "vertex_colors": [list(c) for c in self.vertex_colors] if self.vertex_colors else None,
        }


@dataclass
class RwTextureInfo:
    """One native texture entry read back out of a .txd."""

    name: str
    mask_name: str
    width: int
    height: int
    depth: int
    mipmap_count: int
    d3d_format: str
    has_alpha: bool
    is_power_of_two: bool

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "mask_name": self.mask_name,
            "width": self.width,
            "height": self.height,
            "depth": self.depth,
            "mipmap_count": self.mipmap_count,
            "d3d_format": self.d3d_format,
            "has_alpha": self.has_alpha,
            "is_power_of_two": self.is_power_of_two,
        }

    def to_camel_dict(self) -> dict:
        """JSON payload matching the desktop bridge's ``RwTextureInfo`` struct."""
        return {
            "name": self.name,
            "maskName": self.mask_name,
            "width": self.width,
            "height": self.height,
            "depth": self.depth,
            "mipmapCount": self.mipmap_count,
            "d3dFormat": self.d3d_format,
            "hasAlpha": self.has_alpha,
            "isPowerOfTwo": self.is_power_of_two,
        }


@dataclass
class RwInspectResult:
    """Structured report on a .dff or .txd file."""

    path: str
    file_type: str
    size_bytes: int
    rw_version_hex: str
    rw_version_label: str
    is_gtasa_compatible: bool
    platform_id: int | None
    clump_count: int
    frame_count: int
    geometry_count: int
    atomic_count: int
    vertex_count: int
    triangle_count: int
    material_names: list[str]
    texture_names: list[str]
    textures: list[RwTextureInfo]
    warnings: list[str]
    errors: list[str]

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "file_type": self.file_type,
            "size_bytes": self.size_bytes,
            "rw_version_hex": self.rw_version_hex,
            "rw_version_label": self.rw_version_label,
            "is_gtasa_compatible": self.is_gtasa_compatible,
            "platform_id": self.platform_id,
            "clump_count": self.clump_count,
            "frame_count": self.frame_count,
            "geometry_count": self.geometry_count,
            "atomic_count": self.atomic_count,
            "vertex_count": self.vertex_count,
            "triangle_count": self.triangle_count,
            "material_names": list(self.material_names),
            "texture_names": list(self.texture_names),
            "textures": [t.to_dict() for t in self.textures],
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }

    def to_camel_dict(self) -> dict:
        """JSON payload matching the desktop bridge's ``RwInspectResult`` struct.

        ``platformId`` is a plain ``u32`` on the Rust side, so an unknown
        platform is reported as 0 rather than null.
        """
        return {
            "path": self.path,
            "fileType": self.file_type,
            "sizeBytes": self.size_bytes,
            "rwVersionHex": self.rw_version_hex,
            "rwVersionLabel": self.rw_version_label,
            "isGtasaCompatible": self.is_gtasa_compatible,
            "platformId": self.platform_id or 0,
            "clumpCount": self.clump_count,
            "frameCount": self.frame_count,
            "geometryCount": self.geometry_count,
            "atomicCount": self.atomic_count,
            "vertexCount": self.vertex_count,
            "triangleCount": self.triangle_count,
            "materialNames": list(self.material_names),
            "textureNames": list(self.texture_names),
            "textures": [t.to_camel_dict() for t in self.textures],
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }


@dataclass
class RwConvertResult:
    """Outcome of a 3D-to-DFF/TXD conversion run."""

    success: bool
    input_path: str
    dff_path: str
    txd_path: str
    dff_size_bytes: int
    txd_size_bytes: int
    max_size_bytes: int
    within_size_budget: bool
    vertex_count: int
    triangle_count: int
    texture_count: int
    decimation_ratio: float
    texture_max_dim: int
    backend_used: str
    verified: bool
    preview_verified: bool
    preset: str = "gtasa"
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "input_path": self.input_path,
            "dff_path": self.dff_path,
            "txd_path": self.txd_path,
            "dff_size_bytes": self.dff_size_bytes,
            "txd_size_bytes": self.txd_size_bytes,
            "max_size_bytes": self.max_size_bytes,
            "within_size_budget": self.within_size_budget,
            "vertex_count": self.vertex_count,
            "triangle_count": self.triangle_count,
            "texture_count": self.texture_count,
            "decimation_ratio": self.decimation_ratio,
            "texture_max_dim": self.texture_max_dim,
            "backend_used": self.backend_used,
            "verified": self.verified,
            "preview_verified": self.preview_verified,
            "preset": self.preset,
            "warnings": list(self.warnings),
            "error": self.error,
        }

    def to_camel_dict(self) -> dict:
        """JSON payload matching the desktop bridge's ``RwConvertResult`` struct."""
        return {
            "success": self.success,
            "inputPath": self.input_path,
            "dffPath": self.dff_path,
            "txdPath": self.txd_path,
            "dffSizeBytes": self.dff_size_bytes,
            "txdSizeBytes": self.txd_size_bytes,
            "maxSizeBytes": self.max_size_bytes,
            "withinSizeBudget": self.within_size_budget,
            "vertexCount": self.vertex_count,
            "triangleCount": self.triangle_count,
            "textureCount": self.texture_count,
            "decimationRatio": self.decimation_ratio,
            "textureMaxDim": self.texture_max_dim,
            "backendUsed": self.backend_used,
            "verified": self.verified,
            "previewVerified": self.preview_verified,
            "preset": self.preset,
            "warnings": list(self.warnings),
            "error": self.error,
        }
