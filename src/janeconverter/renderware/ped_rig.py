"""
Canonical GTA SA / SA-MP ped skeleton, PMX bone mapping and skin weight fitting.

The 32-bone table below matches the bone ids, hierarchy, HAnim node flags and
rest-pose proportions verified from stock San Andreas ``emmet.dff``. All
positions are Z-up metres with the pelvis at the origin, the head pivot near
``+0.68`` and the toes near ``-0.92``.

World and inverse bind matrices are computed as real affine 4x4 matrices in
row-major order (translation in row 3, homogeneous ``1.0`` in element 15) so
``inverse_bind @ world == identity``. ``serialize_inverse_bind_matrix`` zeroes
the fourth column and element 15 when packing ``SkinPLG`` bytes, which is the
exact quirk stock San Andreas DFFs carry.

Every bone also carries a real orientation. A stock ped frame is not identity
rotated: ``.ifp`` animation quaternions compose against the bone-local rest
rotation, so an identity rig lays the model out sideways in SA-MP. Root keeps
the verified stock orientation and every other bone aims its local X axis at
its first child, which makes ``SkinPLG`` inverse bind matrices carry the
rotation the engine expects.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import NamedTuple, Sequence

from .models import MeshData


class SABone(NamedTuple):
    frame_index: int
    parent_frame: int
    bone_id: int
    name: str
    hanim_flags: int


# Canonical 32 GTA SA ped bones. ``frame_index`` is the FrameList index (frame
# 0 is the unnamed scene root), ``parent_frame`` is the parent FrameList index
# and ``bone_id`` is the HAnim node id.
SA_BONES: tuple[SABone, ...] = (
    SABone(1, 0, 0, "Root", 0x00),
    SABone(2, 1, 1, "Pelvis", 0x00),
    SABone(3, 2, 2, "Spine", 0x02),
    SABone(4, 3, 3, "Spine1", 0x02),
    SABone(5, 4, 4, "Neck", 0x02),
    SABone(6, 5, 5, "Head", 0x02),
    SABone(7, 6, 8, "Jaw", 0x03),
    SABone(8, 6, 6, "L Brow", 0x03),
    SABone(9, 6, 7, "R Brow", 0x01),
    SABone(10, 5, 31, "Bip01 L Clavicle", 0x02),
    SABone(11, 10, 32, "L UpperArm", 0x00),
    SABone(12, 11, 33, "L Forearm", 0x00),
    SABone(13, 12, 34, "L Hand", 0x00),
    SABone(14, 13, 35, "L Finger", 0x00),
    SABone(15, 14, 36, "L Finger01", 0x01),
    SABone(16, 5, 21, "Bip01 R Clavicle", 0x00),
    SABone(17, 16, 22, "R UpperArm", 0x00),
    SABone(18, 17, 23, "R Forearm", 0x00),
    SABone(19, 18, 24, "R Hand", 0x00),
    SABone(20, 19, 25, "R Finger", 0x00),
    SABone(21, 20, 26, "R Finger01", 0x01),
    SABone(22, 4, 302, "L breast", 0x03),
    SABone(23, 4, 301, "R breast", 0x01),
    SABone(24, 3, 201, "Belly", 0x01),
    SABone(25, 3, 41, "L Thigh", 0x02),
    SABone(26, 25, 42, "L Calf", 0x00),
    SABone(27, 26, 43, "L Foot", 0x00),
    SABone(28, 27, 44, "L Toe0", 0x01),
    SABone(29, 3, 51, "R Thigh", 0x00),
    SABone(30, 29, 52, "R Calf", 0x00),
    SABone(31, 30, 53, "R Foot", 0x00),
    SABone(32, 31, 54, "R Toe0", 0x01),
)

SA_BONE_COUNT = len(SA_BONES)

# Canonical Z-up rest-pose positions, aligned with SA_BONES order.
SA_BONE_POSITIONS: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 0.0),      # Root
    (0.0, 0.0, 0.0),      # Pelvis
    (0.0, 0.0, 0.10),     # Spine
    (0.0, 0.0, 0.26),     # Spine1
    (0.0, 0.0, 0.52),     # Neck
    (0.0, 0.0, 0.68),     # Head
    (0.0, 0.05, 0.70),    # Jaw
    (0.03, 0.09, 0.80),   # L Brow
    (-0.03, 0.09, 0.80),  # R Brow
    (0.06, 0.0, 0.50),    # Bip01 L Clavicle
    (0.17, 0.0, 0.46),    # L UpperArm
    (0.38, 0.0, 0.26),    # L Forearm
    (0.56, 0.0, 0.08),    # L Hand
    (0.62, 0.0, -0.01),   # L Finger
    (0.65, 0.0, -0.06),   # L Finger01
    (-0.06, 0.0, 0.50),   # Bip01 R Clavicle
    (-0.17, 0.0, 0.46),   # R UpperArm
    (-0.38, 0.0, 0.26),   # R Forearm
    (-0.56, 0.0, 0.08),   # R Hand
    (-0.62, 0.0, -0.01),  # R Finger
    (-0.65, 0.0, -0.06),  # R Finger01
    (0.07, 0.06, 0.36),   # L breast
    (-0.07, 0.06, 0.36),  # R breast
    (0.0, 0.05, 0.17),    # Belly
    (0.09, 0.0, -0.02),   # L Thigh
    (0.10, 0.0, -0.45),   # L Calf
    (0.10, 0.0, -0.85),   # L Foot
    (0.10, 0.12, -0.92),  # L Toe0
    (-0.09, 0.0, -0.02),  # R Thigh
    (-0.10, 0.0, -0.45),  # R Calf
    (-0.10, 0.0, -0.85),  # R Foot
    (-0.10, 0.12, -0.92), # R Toe0
)

# Bone index shortcuts (FrameList index - 1 == SkinPLG matrix index).
BONE_ROOT = 0
BONE_PELVIS = 1
BONE_SPINE = 2
BONE_SPINE1 = 3
BONE_NECK = 4
BONE_HEAD = 5
BONE_JAW = 6
BONE_L_BROW = 7
BONE_R_BROW = 8
BONE_L_CLAVICLE = 9
BONE_L_UPPERARM = 10
BONE_L_FOREARM = 11
BONE_L_HAND = 12
BONE_L_FINGER = 13
BONE_L_FINGER01 = 14
BONE_R_CLAVICLE = 15
BONE_R_UPPERARM = 16
BONE_R_FOREARM = 17
BONE_R_HAND = 18
BONE_R_FINGER = 19
BONE_R_FINGER01 = 20
BONE_L_BREAST = 21
BONE_R_BREAST = 22
BONE_BELLY = 23
BONE_L_THIGH = 24
BONE_L_CALF = 25
BONE_L_FOOT = 26
BONE_L_TOE = 27
BONE_R_THIGH = 28
BONE_R_CALF = 29
BONE_R_FOOT = 30
BONE_R_TOE = 31

# Target proportions used when auto-fitting MMD-scale or Y-up meshes.
SA_TARGET_HEIGHT = 1.75
SA_GROUND_Z = -0.92

# Root world rotation, verified against stock ``emmet.dff``. Row-major 3x3 whose
# rows are the bone's local X, Y and Z axes in world space: X points along world
# +Y, Y along world +Z and Z along world +X.
SA_ROOT_WORLD_ROTATION: tuple[float, ...] = (
    0.0, 1.0, 0.0,
    0.0, 0.0, 1.0,
    1.0, 0.0, 0.0,
)

# Row-major identity 3x3, used when a bone has no direction of its own.
IDENTITY_ROTATION: tuple[float, ...] = (
    1.0, 0.0, 0.0,
    0.0, 1.0, 0.0,
    0.0, 0.0, 1.0,
)


def identity_matrix() -> list[float]:
    return [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def translation_matrix(position: Sequence[float]) -> list[float]:
    """Row-major rigid translation matrix (translation in row 3)."""
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        float(position[0]), float(position[1]), float(position[2]), 1.0,
    ]


def transpose3(rotation: Sequence[float]) -> tuple[float, ...]:
    """Transpose of a row-major 3x3 rotation (its inverse when orthonormal)."""
    return (
        rotation[0], rotation[3], rotation[6],
        rotation[1], rotation[4], rotation[7],
        rotation[2], rotation[5], rotation[8],
    )


def matmul3(a: Sequence[float], b: Sequence[float]) -> tuple[float, ...]:
    """Row-major 3x3 product; each row of the result is a row of ``a`` through ``b``."""
    a0, a1, a2 = a[0], a[1], a[2]
    a3, a4, a5 = a[3], a[4], a[5]
    a6, a7, a8 = a[6], a[7], a[8]
    return (
        a0 * b[0] + a1 * b[3] + a2 * b[6],
        a0 * b[1] + a1 * b[4] + a2 * b[7],
        a0 * b[2] + a1 * b[5] + a2 * b[8],
        a3 * b[0] + a4 * b[3] + a5 * b[6],
        a3 * b[1] + a4 * b[4] + a5 * b[7],
        a3 * b[2] + a4 * b[5] + a5 * b[8],
        a6 * b[0] + a7 * b[3] + a8 * b[6],
        a6 * b[1] + a7 * b[4] + a8 * b[7],
        a6 * b[2] + a7 * b[5] + a8 * b[8],
    )


def rotate3(vector: Sequence[float], rotation: Sequence[float]) -> tuple[float, ...]:
    """Row-vector transform ``vector @ rotation``."""
    x, y, z = float(vector[0]), float(vector[1]), float(vector[2])
    return (
        x * rotation[0] + y * rotation[3] + z * rotation[6],
        x * rotation[1] + y * rotation[4] + z * rotation[7],
        x * rotation[2] + y * rotation[5] + z * rotation[8],
    )


def cross3(a: Sequence[float], b: Sequence[float]) -> tuple[float, ...]:
    """Cross product ``a x b``."""
    ax, ay, az = a[0], a[1], a[2]
    bx, by, bz = b[0], b[1], b[2]
    return (
        ay * bz - az * by,
        az * bx - ax * bz,
        ax * by - ay * bx,
    )


def compose_matrix(rotation: Sequence[float], translation: Sequence[float]) -> list[float]:
    """Row-major rigid 4x4 from a 3x3 rotation and a row-3 translation."""
    return [
        rotation[0], rotation[1], rotation[2], 0.0,
        rotation[3], rotation[4], rotation[5], 0.0,
        rotation[6], rotation[7], rotation[8], 0.0,
        float(translation[0]), float(translation[1]), float(translation[2]), 1.0,
    ]


def invert_rigid_matrix(matrix: Sequence[float]) -> list[float]:
    """Inverse of a row-major rigid 4x4 matrix (rotation transpose + -t R^T)."""
    r00, r01, r02 = matrix[0], matrix[1], matrix[2]
    r10, r11, r12 = matrix[4], matrix[5], matrix[6]
    r20, r21, r22 = matrix[8], matrix[9], matrix[10]
    tx, ty, tz = matrix[12], matrix[13], matrix[14]
    # Inverse rotation is the transpose.
    i00, i01, i02 = r00, r10, r20
    i10, i11, i12 = r01, r11, r21
    i20, i21, i22 = r02, r12, r22
    # Inverse translation for row-vector convention: -t * R^T.
    itx = -(tx * i00 + ty * i10 + tz * i20)
    ity = -(tx * i01 + ty * i11 + tz * i21)
    itz = -(tx * i02 + ty * i12 + tz * i22)
    return [
        i00, i01, i02, 0.0,
        i10, i11, i12, 0.0,
        i20, i21, i22, 0.0,
        itx, ity, itz, 1.0,
    ]


def matmul4(a: Sequence[float], b: Sequence[float]) -> list[float]:
    """Standard row-major 4x4 matrix product."""
    out = [0.0] * 16
    for row in range(4):
        row_offset = row * 4
        a0, a1, a2, a3 = a[row_offset : row_offset + 4]
        for col in range(4):
            out[row_offset + col] = (
                a0 * b[col]
                + a1 * b[4 + col]
                + a2 * b[8 + col]
                + a3 * b[12 + col]
            )
    return out


def serialize_inverse_bind_matrix(matrix: Sequence[float]) -> list[float]:
    """Return the emmet.dff SkinPLG row layout: 4th column and elem 15 zeroed."""
    values = [float(value) for value in matrix[:16]]
    values[3] = 0.0
    values[7] = 0.0
    values[11] = 0.0
    values[15] = 0.0
    return values


@dataclass(frozen=True)
class SaSkeleton:
    bones: tuple[SABone, ...]
    positions: tuple[tuple[float, float, float], ...]
    local_translations: tuple[tuple[float, float, float], ...]
    local_matrices: tuple[tuple[float, ...], ...]
    world_matrices: tuple[tuple[float, ...], ...]
    inverse_bind_matrices: tuple[tuple[float, ...], ...]


def _first_child_index(index: int) -> int | None:
    """First bone in ``SA_BONES`` order whose parent frame is bone ``index``'s."""
    frame_index = SA_BONES[index].frame_index
    for child_index, child in enumerate(SA_BONES):
        if child.parent_frame == frame_index:
            return child_index
    return None


def _bone_world_rotations(
    positions: Sequence[tuple[float, float, float]],
) -> tuple[tuple[float, ...], ...]:
    """World rotation per bone, rows being the bone's local X, Y, Z axes.

    Root keeps the stock San Andreas orientation. Every other bone points its X
    axis at the position of its first child; a leaf bone (``L Toe0``, ``Jaw``,
    a brow, a breast) has no direction of its own, so it inherits its parent's
    world rotation unchanged and its local rotation stays the identity.
    """
    rotations: list[tuple[float, ...]] = []
    for index, bone in enumerate(SA_BONES):
        if index == BONE_ROOT:
            rotations.append(SA_ROOT_WORLD_ROTATION)
            continue
        parent_rotation = rotations[bone.parent_frame - 1]
        child_index = _first_child_index(index)
        if child_index is None:
            rotations.append(parent_rotation)
            continue
        origin = positions[index]
        target = positions[child_index]
        dx = target[0] - origin[0]
        dy = target[1] - origin[1]
        dz = target[2] - origin[2]
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length < 1e-6:
            rotations.append(parent_rotation)
            continue
        x_axis = (dx / length, dy / length, dz / length)
        # Orthogonalise a reference axis against X to build a stable Y, then
        # complete the right-handed frame with Z.
        if abs(x_axis[1]) < 0.95:
            ref_x, ref_y, ref_z = 0.0, 1.0, 0.0
            dot = x_axis[1]
        else:
            ref_x, ref_y, ref_z = 0.0, 0.0, 1.0
            dot = x_axis[2]
        yx = ref_x - dot * x_axis[0]
        yy = ref_y - dot * x_axis[1]
        yz = ref_z - dot * x_axis[2]
        y_length = math.sqrt(yx * yx + yy * yy + yz * yz)
        if y_length < 1e-9:
            rotations.append(parent_rotation)
            continue
        y_axis = (yx / y_length, yy / y_length, yz / y_length)
        z_axis = cross3(x_axis, y_axis)
        rotations.append(
            (
                x_axis[0], x_axis[1], x_axis[2],
                y_axis[0], y_axis[1], y_axis[2],
                z_axis[0], z_axis[1], z_axis[2],
            )
        )
    return tuple(rotations)


def _build_skeleton() -> SaSkeleton:
    positions = tuple((float(p[0]), float(p[1]), float(p[2])) for p in SA_BONE_POSITIONS)
    world_rotations = _bone_world_rotations(positions)
    local_translations: list[tuple[float, float, float]] = []
    local_matrices: list[tuple[float, ...]] = []
    world_matrices: list[tuple[float, ...]] = []
    inverse_bind_matrices: list[tuple[float, ...]] = []

    frame0_world = identity_matrix()
    for index, bone in enumerate(SA_BONES):
        px, py, pz = positions[index]
        if bone.parent_frame <= 0:
            parent_rotation = IDENTITY_ROTATION
            parent_world = frame0_world
            offset = (px, py, pz)
        else:
            parent_index = bone.parent_frame - 1
            parent_rotation = world_rotations[parent_index]
            parent_world = world_matrices[parent_index]
            parent_position = positions[parent_index]
            offset = (px - parent_position[0], py - parent_position[1], pz - parent_position[2])
        # Local rotation takes the bone's world axes back into parent space, and
        # the local translation is the parent-space offset: t = (p - t_p) @ R_p^T.
        parent_inverse_rotation = transpose3(parent_rotation)
        local_rotation = matmul3(world_rotations[index], parent_inverse_rotation)
        local = rotate3(offset, parent_inverse_rotation)
        local_matrix = compose_matrix(local_rotation, local)
        local_translations.append(local)
        local_matrices.append(tuple(local_matrix))
        # Row-vector composition: local @ parent gives the cumulative world matrix.
        world = matmul4(local_matrix, parent_world)
        world_matrices.append(tuple(world))
        inverse_bind_matrices.append(tuple(invert_rigid_matrix(world)))

    return SaSkeleton(
        bones=SA_BONES,
        positions=positions,
        local_translations=tuple(local_translations),
        local_matrices=tuple(local_matrices),
        world_matrices=tuple(world_matrices),
        inverse_bind_matrices=tuple(inverse_bind_matrices),
    )


SA_SKELETON = _build_skeleton()


# --- PMX / MMD bone name mapping ------------------------------------------

_JP_EXACT = {
    "全ての親": BONE_ROOT,
    "全ての親ボーン": BONE_ROOT,
    "センター": BONE_PELVIS,
    "センター2": BONE_PELVIS,
    "下半身": BONE_PELVIS,
    "上半身": BONE_SPINE,
    "上半身2": BONE_SPINE1,
    "首": BONE_NECK,
    "頭": BONE_HEAD,
    "あご": BONE_JAW,
    "顎": BONE_JAW,
    "左眉": BONE_L_BROW,
    "右眉": BONE_R_BROW,
    "左胸": BONE_L_BREAST,
    "右胸": BONE_R_BREAST,
    "腹": BONE_BELLY,
    "お腹": BONE_BELLY,
    "左肩": BONE_L_CLAVICLE,
    "右肩": BONE_R_CLAVICLE,
    "左腕": BONE_L_UPPERARM,
    "右腕": BONE_R_UPPERARM,
    "左ひじ": BONE_L_FOREARM,
    "右ひじ": BONE_R_FOREARM,
    "左手首": BONE_L_HAND,
    "右手首": BONE_R_HAND,
    "左足": BONE_L_THIGH,
    "右足": BONE_R_THIGH,
    "左ひざ": BONE_L_CALF,
    "右ひざ": BONE_R_CALF,
    "左足首": BONE_L_FOOT,
    "右足首": BONE_R_FOOT,
    "左つま先": BONE_L_TOE,
    "右つま先": BONE_R_TOE,
}

_JP_PREFIXES: tuple[tuple[str, int, int], ...] = (
    ("左足首", BONE_L_FOOT, BONE_L_FOOT),
    ("右足首", BONE_R_FOOT, BONE_R_FOOT),
    ("左つま先", BONE_L_TOE, BONE_L_TOE),
    ("右つま先", BONE_R_TOE, BONE_R_TOE),
    ("左ひざ", BONE_L_CALF, BONE_L_CALF),
    ("右ひざ", BONE_R_CALF, BONE_R_CALF),
    ("左手首", BONE_L_HAND, BONE_L_HAND),
    ("右手首", BONE_R_HAND, BONE_R_HAND),
    ("左ひじ", BONE_L_FOREARM, BONE_L_FOREARM),
    ("右ひじ", BONE_R_FOREARM, BONE_R_FOREARM),
    ("左足", BONE_L_THIGH, BONE_L_THIGH),
    ("右足", BONE_R_THIGH, BONE_R_THIGH),
    ("左腕", BONE_L_UPPERARM, BONE_L_UPPERARM),
    ("右腕", BONE_R_UPPERARM, BONE_R_UPPERARM),
    ("左肩", BONE_L_CLAVICLE, BONE_L_CLAVICLE),
    ("右肩", BONE_R_CLAVICLE, BONE_R_CLAVICLE),
    ("左胸", BONE_L_BREAST, BONE_L_BREAST),
    ("右胸", BONE_R_BREAST, BONE_R_BREAST),
)

_JP_FINGER_WORDS = ("親指", "人指", "中指", "薬指", "小指")

_FACE_KEYWORDS = (
    "hair",
    "髪",
    "eye",
    "目",
    "brow",
    "眉",
    "face",
    "顔",
    "head",
    "頭",
    "ear",
    "耳",
    "mouth",
    "口",
    "nose",
    "鼻",
    "teeth",
    "歯",
    "tongue",
    "舌",
    "ahoge",
    "アホ毛",
)
_HIP_KEYWORDS = (
    "skirt",
    "スカート",
    "hip",
    "腰",
    "pelvis",
    "belt",
    "ベルト",
    "coat",
    "コート",
    "裾",
)


def _compact_jp(name: str) -> str:
    return re.sub(r"[\s\u3000･・]", "", name)


def _side_of(name: str) -> str | None:
    text = name.strip()
    if not text:
        return None
    if "左" in text:
        return "L"
    if "右" in text:
        return "R"
    lower = text.lower()
    tokens = [token for token in re.split(r"[\s_.\-:|/\\]+", lower) if token]
    for token in tokens:
        if token in ("l", "left"):
            return "L"
        if token in ("r", "right"):
            return "R"
    compact = re.sub(r"[^a-z]", "", lower)
    if compact.startswith("left"):
        return "L"
    if compact.startswith("right"):
        return "R"
    if "left" in compact:
        return "L"
    if "right" in compact:
        return "R"
    if compact.startswith("l") and len(compact) > 1 and compact[1:] in (
        "brow",
        "clavicle",
        "shoulder",
        "upperarm",
        "forearm",
        "hand",
        "finger",
        "finger01",
        "finger1",
        "finger2",
        "breast",
        "thigh",
        "calf",
        "foot",
        "toe",
        "toe0",
    ):
        return "L"
    if compact.startswith("r") and len(compact) > 1 and compact[1:] in (
        "brow",
        "clavicle",
        "shoulder",
        "upperarm",
        "forearm",
        "hand",
        "finger",
        "finger01",
        "finger1",
        "finger2",
        "breast",
        "thigh",
        "calf",
        "foot",
        "toe",
        "toe0",
    ):
        return "R"
    return None


def _side_bone(side: str | None, left: int, right: int) -> int:
    if side == "R":
        return right
    return left


def _map_bone_name(name: str) -> int | None:
    """Map one PMX / MMD bone name (JP or EN) to a canonical SA bone index."""
    if not name or not isinstance(name, str):
        return None

    jp = _compact_jp(name)
    if not jp:
        return None
    if "IK" in jp or "ＩＫ" in jp or "ik" in jp.lower():
        return None

    upper_jp = jp
    direct = _JP_EXACT.get(upper_jp)
    if direct is not None:
        return direct

    for prefix in ("左", "右"):
        if jp.startswith(prefix):
            rest = jp[len(prefix) :]
            if any(word in rest for word in _JP_FINGER_WORDS):
                base = BONE_L_FINGER if prefix == "左" else BONE_R_FINGER
                if rest.endswith(("2", "２")):
                    return base + 1
                return base
    for prefix, left_index, right_index in _JP_PREFIXES:
        if jp.startswith(prefix):
            return left_index if prefix.startswith("左") else right_index
    if jp.startswith("左胸") or jp.startswith("右胸"):
        return BONE_L_BREAST if jp.startswith("左") else BONE_R_BREAST

    # English / romaji path.
    side = _side_of(name)
    lower = name.strip().lower()
    tokens = [token for token in re.split(r"[\s_.\-:|/\\]+", lower) if token]
    ignored = {
        "bip01",
        "bip001",
        "bip0",
        "bip",
        "mixamorig",
        "jnt",
        "bone",
        "def",
        "org",
        "mch",
        "l",
        "r",
        "left",
        "right",
    }
    filtered = [token for token in tokens if token not in ignored]
    compact = "".join(filtered)
    if not compact:
        compact = re.sub(r"[^a-z0-9]", "", lower)
    if compact.startswith("left") and len(compact) > 4:
        compact = compact[4:]
    elif compact.startswith("right") and len(compact) > 5:
        compact = compact[5:]

    if compact in ("root", "allparent", "allparentbone", "master", "base"):
        return BONE_ROOT
    if compact in ("center", "centre", "pelvis", "hips", "hip", "lowerbody", "waist"):
        return BONE_PELVIS
    if compact in ("spine", "upperbody", "spine0", "torso"):
        return BONE_SPINE
    if compact in ("spine1", "spine2", "chest", "upperbody2", "ribcage", "torso2"):
        return BONE_SPINE1
    if compact == "neck":
        return BONE_NECK
    if compact == "head":
        return BONE_HEAD
    if compact in ("jaw", "chin"):
        return BONE_JAW
    if "brow" in compact or "eyebrow" in compact:
        return _side_bone(side, BONE_L_BROW, BONE_R_BROW)
    if compact in ("belly", "stomach"):
        return BONE_BELLY
    if "breast" in compact:
        return _side_bone(side, BONE_L_BREAST, BONE_R_BREAST)
    if (
        "clavicle" in compact
        or "collar" in compact
        or "shoulder" in compact
    ):
        return _side_bone(side, BONE_L_CLAVICLE, BONE_R_CLAVICLE)
    if (
        "forearm" in compact
        or "lowerarm" in compact
        or "elbow" in compact
    ):
        return _side_bone(side, BONE_L_FOREARM, BONE_R_FOREARM)
    if "upperarm" in compact or compact in ("arm", "arm01"):
        return _side_bone(side, BONE_L_UPPERARM, BONE_R_UPPERARM)
    if "hand" in compact or "wrist" in compact:
        return _side_bone(side, BONE_L_HAND, BONE_R_HAND)
    if "finger" in compact or any(
        key in compact for key in ("thumb", "index", "middle", "ring", "pinky")
    ):
        finger_tip = (
            "01" in compact
            or "finger1" in compact
            or "finger2" in compact
            or compact.endswith("1")
            or compact.endswith("2")
            or compact.endswith(("tip", "end"))
        )
        if side == "R":
            return BONE_R_FINGER01 if finger_tip else BONE_R_FINGER
        return BONE_L_FINGER01 if finger_tip else BONE_L_FINGER
    if (
        "calf" in compact
        or "shin" in compact
        or "lowerleg" in compact
        or "knee" in compact
    ):
        return _side_bone(side, BONE_L_CALF, BONE_R_CALF)
    if (
        "thigh" in compact
        or "upperleg" in compact
        or compact in ("leg", "leg01", "upleg")
    ):
        return _side_bone(side, BONE_L_THIGH, BONE_R_THIGH)
    if "foot" in compact or "ankle" in compact:
        return _side_bone(side, BONE_L_FOOT, BONE_R_FOOT)
    if "toe" in compact:
        return _side_bone(side, BONE_L_TOE, BONE_R_TOE)
    return None


def _fallback_bone(local_name: str, alt_name: str = "") -> int:
    text = f"{local_name or ''} {alt_name or ''}".lower()
    if any(keyword in text for keyword in _FACE_KEYWORDS):
        return BONE_HEAD
    if any(keyword in text for keyword in _HIP_KEYWORDS):
        return BONE_PELVIS
    return BONE_SPINE1


def map_pmx_bones_to_sa(
    local_names: Sequence[str],
    alt_names: Sequence[str] | None = None,
    parents: Sequence[int] | None = None,
) -> list[int]:
    """Map every PMX bone to a canonical SA bone index.

    Unmapped bones walk up ``parents`` to the nearest mapped ancestor; bones
    with no mapped ancestor fall back by keyword (hair/eye/brow/face -> Head,
    skirt/hip -> Pelvis) or default to Spine1.
    """
    names = list(local_names or ())
    count = len(names)
    alt = list(alt_names or ())
    mapped: list[int | None] = [None] * count
    for index in range(count):
        local = names[index] if index < len(names) else ""
        alternative = alt[index] if index < len(alt) else ""
        result = _map_bone_name(local)
        if result is None and alternative:
            result = _map_bone_name(alternative)
        mapped[index] = result

    parent_list = list(parents or ())
    for index in range(count):
        if mapped[index] is not None:
            continue
        seen: set[int] = set()
        parent = parent_list[index] if index < len(parent_list) else -1
        found: int | None = None
        while isinstance(parent, int) and 0 <= parent < count and parent not in seen:
            seen.add(parent)
            if mapped[parent] is not None:
                found = mapped[parent]
                break
            parent = parent_list[parent] if parent < len(parent_list) else -1
        if found is not None:
            mapped[index] = found
        else:
            local = names[index] if index < len(names) else ""
            alternative = alt[index] if index < len(alt) else ""
            mapped[index] = _fallback_bone(local, alternative)
    return [int(value) if value is not None else BONE_SPINE1 for value in mapped]


# --- mesh fitting and weight normalization --------------------------------


@dataclass
class PedRig:
    """Normalized skinning data for one mesh on the canonical SA skeleton."""

    bone_indices: list[tuple[int, int, int, int]]
    bone_weights: list[tuple[float, float, float, float]]
    used_bone_indices: list[int]
    max_weights_per_vertex: int
    vertices: list[tuple[float, float, float]]
    normals: list[tuple[float, float, float]]
    fitted: bool
    skeleton: SaSkeleton = SA_SKELETON

    @property
    def world_matrices(self) -> tuple[tuple[float, ...], ...]:
        return self.skeleton.world_matrices

    @property
    def inverse_bind_matrices(self) -> tuple[tuple[float, ...], ...]:
        return self.skeleton.inverse_bind_matrices


def _bounds(vertices: Sequence[tuple[float, float, float]]):
    first = vertices[0]
    min_x = max_x = first[0]
    min_y = max_y = first[1]
    min_z = max_z = first[2]
    for x, y, z in vertices:
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        elif y > max_y:
            max_y = y
        if z < min_z:
            min_z = z
        elif z > max_z:
            max_z = z
    return min_x, max_x, min_y, max_y, min_z, max_z


def _detect_y_up(mesh: MeshData, bounds) -> bool:
    _min_x, _max_x, min_y, max_y, min_z, max_z = bounds
    y_extent = max_y - min_y
    z_extent = max_z - min_z
    bone_positions = mesh.bone_positions
    if bone_positions:
        ys = [float(p[1]) for p in bone_positions]
        zs = [float(p[2]) for p in bone_positions]
        bone_y = max(ys) - min(ys)
        bone_z = max(zs) - min(zs)
        if bone_y > max(bone_z * 1.2, 1e-6):
            return True
    if y_extent > 0.8 and y_extent > z_extent * 1.5:
        return True
    return False


def fit_mesh_to_sa_ped(
    mesh: MeshData,
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]], bool]:
    """Return fitted vertices/normals and whether anything changed.

    Already SA-scale, Z-up meshes are left byte-for-byte untouched. Y-up MMD
    meshes are rotated into Z-up, and meshes outside the 0.8..3.0 m height band
    are scaled to 1.75 m with their feet on the SA ground plane.
    """
    vertices = [(float(v[0]), float(v[1]), float(v[2])) for v in mesh.vertices]
    if not vertices:
        return vertices, [], False
    normals = (
        [(float(n[0]), float(n[1]), float(n[2])) for n in mesh.normals]
        if len(mesh.normals) == len(vertices)
        else []
    )

    bounds = _bounds(vertices)
    y_up = _detect_y_up(mesh, bounds)
    changed = False

    if y_up:
        rotated_vertices: list[tuple[float, float, float]] = []
        for x, y, z in vertices:
            rotated_vertices.append((x, -z, y))
        vertices = rotated_vertices
        if normals:
            rotated_normals: list[tuple[float, float, float]] = []
            for nx, ny, nz in normals:
                rotated_normals.append((nx, -nz, ny))
            normals = rotated_normals
        changed = True
        bounds = _bounds(vertices)

    min_x, max_x, min_y, max_y, min_z, max_z = bounds
    height = max_z - min_z
    if changed or height > 3.0 or height < 0.8:
        if height > 1e-9:
            scale = SA_TARGET_HEIGHT / height
            center_x = (min_x + max_x) * 0.5
            center_y = (min_y + max_y) * 0.5
            vertices = [
                (
                    (x - center_x) * scale,
                    (y - center_y) * scale,
                    (z - min_z) * scale + SA_GROUND_Z,
                )
                for x, y, z in vertices
            ]
            # A positive uniform scale leaves unit normals unchanged.
            changed = True

    return vertices, normals, changed


def _fallback_weights_for_point(x: float, y: float, z: float) -> list[tuple[int, float]]:
    """Region weights used when a mesh arrives without any PMX skin data."""
    side_left = x >= 0.0
    # Arms win over torso when the vertex is clearly out past the shoulders.
    if abs(x) > 0.20 and z > 0.04:
        ax = abs(x)
        if side_left:
            if ax > 0.56:
                return [(BONE_L_HAND, 1.0)]
            if ax > 0.34:
                return [(BONE_L_FOREARM, 1.0)]
            return [(BONE_L_UPPERARM, 1.0)]
        if ax > 0.56:
            return [(BONE_R_HAND, 1.0)]
        if ax > 0.34:
            return [(BONE_R_FOREARM, 1.0)]
        return [(BONE_R_UPPERARM, 1.0)]

    if z > 0.56:
        return [(BONE_HEAD, 1.0)]
    if z > 0.48:
        return [(BONE_NECK, 1.0)]
    if z > 0.34:
        return [(BONE_SPINE1, 1.0)]
    if z > 0.16:
        return [(BONE_SPINE, 1.0)]
    if z > -0.06:
        return [(BONE_PELVIS, 1.0)]

    if side_left:
        thigh, calf, foot, toe = BONE_L_THIGH, BONE_L_CALF, BONE_L_FOOT, BONE_L_TOE
    else:
        thigh, calf, foot, toe = BONE_R_THIGH, BONE_R_CALF, BONE_R_FOOT, BONE_R_TOE
    if z < -0.86 and y > 0.04:
        return [(toe, 1.0)]
    if z < -0.78:
        return [(foot, 1.0)]
    if z < -0.38:
        return [(calf, 1.0)]
    return [(thigh, 1.0)]


def _pack_weights(pairs: list[tuple[int, float]]) -> tuple[tuple[int, int, int, int], tuple[float, float, float, float]]:
    if not pairs:
        pairs = [(BONE_PELVIS, 1.0)]
    pairs = sorted(pairs, key=lambda item: (-item[1], item[0]))[:4]
    total = sum(weight for _bone, weight in pairs if weight > 0.0)
    if not math.isfinite(total) or total <= 1e-12:
        pairs = [(BONE_PELVIS, 1.0)]
        total = 1.0
    indices = [0, 0, 0, 0]
    weights = [0.0, 0.0, 0.0, 0.0]
    for slot, (bone, weight) in enumerate(pairs):
        indices[slot] = int(bone) if bone < SA_BONE_COUNT else BONE_PELVIS
        weights[slot] = float(weight) / total
    return (
        (indices[0], indices[1], indices[2], indices[3]),
        (weights[0], weights[1], weights[2], weights[3]),
    )


def compute_ped_rig(mesh: MeshData) -> PedRig:
    """Build normalized SA weights and fitted geometry without mutating *mesh*."""
    if mesh is None:
        raise ValueError("mesh is required")
    if not mesh.vertices:
        raise ValueError("mesh has no vertices")

    vertices, normals, fitted = fit_mesh_to_sa_ped(mesh)
    vertex_count = len(vertices)

    raw_indices = mesh.bone_indices
    raw_weights = mesh.bone_weights
    has_weights = bool(
        raw_indices
        and raw_weights
        and len(raw_indices) == vertex_count
        and len(raw_weights) == vertex_count
    )

    mapping: list[int] | None = None
    if has_weights and mesh.bone_names:
        mapping = map_pmx_bones_to_sa(
            mesh.bone_names, mesh.bone_alt_names, mesh.bone_parents
        )
    elif has_weights and not mesh.bone_names:
        # Indices already address SA bones directly.
        mapping = None

    bone_indices: list[tuple[int, int, int, int]] = []
    bone_weights: list[tuple[float, float, float, float]] = []

    for vertex_index in range(vertex_count):
        pairs: list[tuple[int, float]] = []
        if has_weights:
            indices_row = raw_indices[vertex_index]
            weights_row = raw_weights[vertex_index]
            accumulators: dict[int, float] = {}
            for slot in range(min(4, len(indices_row), len(weights_row))):
                weight = float(weights_row[slot])
                if not math.isfinite(weight) or weight <= 0.0:
                    continue
                raw_bone = int(indices_row[slot])
                if mapping is not None:
                    if 0 <= raw_bone < len(mapping):
                        sa_bone = mapping[raw_bone]
                    else:
                        continue
                else:
                    if 0 <= raw_bone < SA_BONE_COUNT:
                        sa_bone = raw_bone
                    else:
                        continue
                accumulators[sa_bone] = accumulators.get(sa_bone, 0.0) + weight
            for sa_bone, weight in accumulators.items():
                if weight > 0.0:
                    pairs.append((sa_bone, weight))
        if not pairs:
            x, y, z = vertices[vertex_index]
            pairs = _fallback_weights_for_point(x, y, z)
        index_row, weight_row = _pack_weights(pairs)
        bone_indices.append(index_row)
        bone_weights.append(weight_row)

    used_set: set[int] = set()
    max_weights = 1
    for indices_row, weights_row in zip(bone_indices, bone_weights):
        count = 0
        for bone, weight in zip(indices_row, weights_row):
            if weight > 0.0 and 0 <= bone < SA_BONE_COUNT:
                used_set.add(bone)
                count += 1
        if count > max_weights:
            max_weights = count
    if not used_set:
        used_set.add(BONE_PELVIS)
    max_weights = max(1, min(4, max_weights))

    return PedRig(
        bone_indices=bone_indices,
        bone_weights=bone_weights,
        used_bone_indices=sorted(used_set),
        max_weights_per_vertex=max_weights,
        vertices=vertices,
        normals=normals,
        fitted=fitted,
    )


def build_sa_ped_rig(mesh: MeshData) -> PedRig:
    """Normalize weights on *mesh* in place and return the fitted :class:`PedRig`."""
    rig = compute_ped_rig(mesh)
    mesh.bone_indices = list(rig.bone_indices)
    mesh.bone_weights = list(rig.bone_weights)
    if rig.fitted:
        mesh.vertices = list(rig.vertices)
        if rig.normals:
            mesh.normals = list(rig.normals)
    return rig
