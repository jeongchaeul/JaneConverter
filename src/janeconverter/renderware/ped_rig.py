"""
Canonical GTA SA / SA-MP ped skeleton, PMX bone mapping and skin weight fitting.

The 32-bone table matches the bone ids, hierarchy and HAnim node flags of a
stock San Andreas ped. The rest pose is read straight out of retail
``ballas1.dff`` and lives in the retail **Pelvis-bind space** stock ped DFFs
actually use::

    +X = Up        +Y = Forward        +Z = Left

so the pelvis sits at ``(0, 0, 0)``, the head pivot near ``+0.688``, the ankles
near ``X = -0.87`` and the toe tips near ``X = -0.999``. Every bone also carries
the exact orthonormalised local rest rotation from that file: a stock ped frame
is not identity rotated, ``.ifp`` animation quaternions compose against the
bone-local rest rotation, and an identity rig lays the ped out sideways in
SA-MP.

World and inverse bind matrices are real affine 4x4 matrices in row-major order
(translation in row 3, homogeneous ``1.0`` in element 15) so
``inverse_bind @ world == identity``. ``serialize_inverse_bind_matrix`` zeroes
the fourth column and element 15 when packing ``SkinPLG`` bytes, which is the
exact quirk stock San Andreas DFFs carry.

Bind worlds are anchored at the Pelvis (``world_pelvis = identity``), because
that is the space a stock ped's geometry is authored in and the frame the
``Atomic`` points at (``atomic.frame == 2`` in retail ``ballas1.dff``). The
engine relation is ``SkinPLG[k] == world_atomic @ inverse(FrameList world k)``,
which collapses to ``inverse(bind world k)`` once the atomic frame is the
identity bind anchor.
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
    SABone(25, 2, 41, "L Thigh", 0x02),
    SABone(26, 25, 42, "L Calf", 0x00),
    SABone(27, 26, 43, "L Foot", 0x00),
    SABone(28, 27, 44, "L Toe0", 0x01),
    SABone(29, 2, 51, "R Thigh", 0x00),
    SABone(30, 29, 52, "R Calf", 0x00),
    SABone(31, 30, 53, "R Foot", 0x00),
    SABone(32, 31, 54, "R Toe0", 0x01),
)

SA_BONE_COUNT = len(SA_BONES)

# Retail ``ballas1.dff`` rest positions, aligned with SA_BONES order and expressed
# in the Pelvis-bind space a stock San Andreas ped actually uses: +X is Up, +Y is
# Forward, +Z is Left. The Pelvis sits at the origin, the ankles reach
# ``X = -0.87`` and the toe tips ``X = -0.999``. The values are read back out of
# the retail ``SkinPLG`` inverse bind matrices, so they reproduce the retail
# FrameList worlds to 1.4e-7.
SA_BONE_POSITIONS: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 0.0),  #  0 Root
    (0.0, 0.0, 0.0),  #  1 Pelvis
    (-0.005776883568614721, -0.05040860176086426, 0.004793726373463869),  #  2 Spine
    (0.2762424270973078, -0.05040047007925069, 0.004794118080392581),  #  3 Spine1
    (0.5480693823709722, -0.05029548946231275, 0.0047944951920400975),  #  4 Neck
    (0.687987728276515, -0.008761745061404341, 0.004794516682259645),  #  5 Head
    (0.699552636891401, 0.00920971805446327, 0.0043785047520861695),  #  6 Jaw
    (0.7731389480528646, -0.020628947740194276, 0.02859344435725565),  #  7 L Brow
    (0.7726423814668415, -0.020924704371707487, -0.015334537551967868),  #  8 R Brow
    (0.5480362015556067, -0.05020201870568431, 0.036625494757620565),  #  9 Bip01 L Clavicle
    (0.5250489745931596, -0.0530849119340354, 0.20181289088773038),  # 10 L UpperArm
    (0.24828265179952114, -0.055162205224641166, 0.30403205791186966),  # 11 L ForeArm
    (-0.015414461396436596, -0.05307991151284333, 0.4014274260142652),  # 12 L Hand
    (-0.09545898212032608, -0.05973365081849019, 0.43828858140161314),  # 13 L Finger
    (-0.15732196724901273, -0.0641773064326762, 0.44236478875993585),  # 14 L Finger01
    (0.5480362382607402, -0.050202114563176414, -0.02703649779243827),  # 15 Bip01 R Clavicle
    (0.5250492666546903, -0.05308550111655931, -0.1922239057999943),  # 16 R UpperArm
    (0.24992366539902877, -0.05517510722832513, -0.29878060840686277),  # 17 R ForeArm
    (-0.012210119599450509, -0.053104541518641905, -0.4003086141341639),  # 18 R Hand
    (-0.09166510254611558, -0.05976196126129403, -0.438423197969101),  # 19 R Finger
    (-0.15345623295158325, -0.0642080678944516, -0.4434711729489028),  # 20 R Finger01
    (0.4132740545056314, -0.11875247002666152, 0.10584394895364622),  # 21 L breast
    (0.41573958163120817, -0.11875274255181717, -0.09479113809282584),  # 22 R breast
    (0.16823838110148343, -0.12023271245254104, 0.004378061550104813),  # 23 Belly
    (-4.3629057699945406e-08, 1.5249990940185976e-12, 0.12050054222345352),  # 24 L Thigh
    (-0.46152342533585844, -0.04870536883112043, 0.153383821175832),  # 25 L Calf
    (-0.8693482785665638, -0.09659465897359831, 0.1824587457890981),  # 26 L Foot
    (-0.9990353798321154, 0.05271324515973522, 0.1824583584814646),  # 27 L Toe0
    (5.341516384760325e-08, 6.058024915045479e-11, -0.12050054222345352),  # 28 R Thigh
    (-0.4616891788275691, -0.04709910790812917, -0.1533968171293431),  # 29 R Calf
    (-0.8696772726745535, -0.09356899374468394, -0.18248438693426033),  # 30 R Foot
    (-0.9993643878646494, 0.05573892613808584, -0.18248477541677185),  # 31 R Toe0
)

# Retail ``ballas1.dff`` local rest rotations, row-major and aligned with
# SA_BONES order. These are the rotations a stock ped frame really carries in its
# FrameList (orthonormalised, determinant 1.0 to 3e-16), and ``.ifp`` animation
# quaternions compose against them.
SA_STOCK_LOCAL_ROTATIONS: tuple[tuple[float, ...], ...] = (
    (0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0),  #  0 Root
    (0.0, -1.3868000223724574e-06, 0.9999999999990385, 0.9999999999990385, 1.386800136056628e-06, 1.923214459711308e-12, -1.3868001360579615e-06, 0.9999999999980769, 1.3868000223711238e-06),  #  1 Pelvis
    (0.9999996830074893, 0.0007962304947732755, 1.3856954147728257e-06, -0.0007962304890005696, 0.9999996829997948, -4.1615043419204735e-06, -1.3890084921682636e-06, 4.160399689817054e-06, 0.999999999990381),  #  2 Spine
    (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),  #  3 Spine1
    (0.9588815917339365, 0.28380643585689286, 0.0, -0.2838064358568928, 0.9588815917339364, 0.0, 0.0, 0.0, 1.0),  #  4 Neck
    (0.9711009312567814, -0.23866918802436937, 0.0, 0.2386691880243694, 0.9711009312567814, 0.0, 0.0, 0.0, 1.0),  #  5 Head
    (-0.35470639506533397, 0.9349777394648264, 2.2357327635362023e-06, -0.9349777394671631, -0.3547063950662204, 5.306195461932476e-13, 7.930292050028288e-07, -2.090360177089606e-06, 0.9999999999975009),  #  6 Jaw
    (0.14745110360177693, 0.9770389256783146, 0.15379567534876548, -0.987723254725106, 0.15356913490217775, -0.028623292624016788, -0.05158433988975149, -0.14768702893200053, 0.9876880060846022),  #  7 L Brow
    (0.1502731811788219, 0.9811045993050388, -0.12186769974401027, -0.9884722841545469, 0.15140192685039547, 2.0688793538931536e-06, 0.01845303434911811, 0.12046253263354033, 0.9925463534539953),  #  8 R Brow
    (-0.13703009446944409, 0.022643590281113287, 0.9903080435040787, -0.28452678612014254, -0.95850919280427, -0.017453804452027294, 0.948824146609812, -0.2841608613600543, 0.13778731320870616),  #  9 Bip01 L Clavicle
    (0.47248572209691764, 0.0009943138595923063, -0.8813377637174655, 0.013331369355200297, 0.9998768918758358, 0.008275003554878566, 0.881237491829342, -0.01565926028478514, 0.4724142997006587),  # 10 L UpperArm
    (0.9998956305425587, -0.014447422673223837, -1.912983324002108e-09, 0.01444742267322384, 0.9998956305425589, 1.7814186060629248e-18, 1.912783666944751e-09, -2.763768042991984e-11, 1.0),  # 11 L ForeArm
    (0.9935640065880144, 0.08259665940442439, 0.07751359021488949, 0.07733906834229654, 0.005315136034952314, -0.9969906809177684, -0.08276009497769976, 0.9965688843146566, -0.001107020832076614),  # 12 L Hand
    (0.9342007854828592, 0.3567475461687405, -0.00028408764708954284, -0.3567476592820321, 0.9342004892830108, -0.0007439221559860908, 2.4152217133015076e-09, 0.0007963202655904426, 0.999999682936967),  # 13 L Finger
    (0.776191600609074, 0.6304971047863137, 2.1427713169026025e-09, -0.6304971047863137, 0.776191600609074, 2.7879555372375354e-16, -1.663200922426055e-09, -1.3510113279250145e-09, 1.0),  # 14 L Finger01
    (-0.1370300935889648, 0.02264908680140247, -0.9903079179316209, -0.28452680797378516, -0.958509283123375, 0.017448487343104266, -0.9488241401836529, 0.2841601186538607, 0.1377888891434119),  # 15 Bip01 R Clavicle
    (0.4862772110445705, 0.0007784644654764207, 0.8738042503969584, 0.013220404181179009, 0.9998785882042766, -0.008248015755862195, -0.8737045810409835, 0.015562867463892282, 0.4862078796402839),  # 16 R UpperArm
    (0.9998956305425587, -0.014447422673223837, -1.604415264541917e-08, 0.01444742267322384, 0.9998956305425589, 2.9881444006406113e-17, 1.6042478125480757e-08, -2.3179668458041846e-10, 0.9999999999999999),  # 17 R ForeArm
    (0.9935640024584992, 0.08259668141287242, -0.07751361969504465, 0.07733909756679216, 0.005315140633237815, 0.9969906786262364, 0.08276011724376517, -0.9965688824660488, -0.0011070204012938224),  # 18 R Hand
    (0.9342007755499296, 0.3567475721779298, 0.00028408988506394245, -0.3567476852929953, 0.9342004793511507, 0.0007439208093008847, -4.964194817044504e-09, -0.0007963198059083322, 0.999999682937333),  # 19 R Finger
    (0.7761915477449266, 0.6304971698662377, 3.868034856775885e-09, -0.6304971698662377, 0.7761915477449266, -1.8989740403301715e-09, -4.1996337202898275e-09, -9.648174306498413e-10, 1.0),  # 20 R Finger01
    (0.15614529104956706, 0.9871903753333503, 0.03276905449116383, -0.9547837122653805, 0.14235565887295065, 0.26100369572017, 0.25299547599865296, -0.07204185752773855, 0.9647814570607004),  # 21 L breast
    (0.10000099367786272, 0.9943551546505394, -0.03546304672954674, -0.9897912911490842, 0.0957778053710963, -0.10554530763480352, -0.1015529479083152, 0.045655650452034444, 0.9937819480916993),  # 22 R breast
    (0.03274395239527937, 0.9994637730174034, 2.7114667133075315e-06, -0.9994637730210774, 0.032743952395399734, -2.5483116281213773e-14, -8.878416245170433e-08, -2.7100127508689874e-06, 0.999999999996324),  # 23 Belly
    (-0.9919905483022439, -0.10468649674752323, 0.07067877671369677, -0.10468010156819958, 0.9944986680409406, 0.0038046813883116436, -0.07068824806631732, -0.003624453548599267, -0.9974918721081333),  # 24 L Thigh
    (0.9999313334084525, -0.01171872296772852, 0.0, 0.01171872296772852, 0.9999313334084526, 0.0, -8.916336290119444e-57, -1.2744735289059618e-57, 1.0),  # 25 L Calf
    (0.9906956052812443, 0.1162978645437227, 0.07068963416936586, -0.11633375538976631, 0.993203569601715, -0.0036230770520573412, -0.07063055311508518, -0.004634224096982541, 0.9974917788802452),  # 26 L Foot
    (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0),  # 27 L Toe0
    (-0.9923468350232795, -0.10123401255663145, -0.07070667380780898, -0.10123618211412229, 0.9948560432907015, -0.0035621003531656355, 0.07070356745056348, 0.003623234694791967, -0.997490790794637),  # 28 R Thigh
    (0.9999313333320603, -0.011718729486091248, 0.0, 0.011718729486091248, 0.9999313333320603, 0.0, 2.5825513403123738e-58, 9.956824444577827e-60, 1.0),  # 29 R Calf
    (0.9910924217775813, 0.11285838237790068, -0.0707021712685863, -0.11288551333726186, 0.9936013903839662, 0.003624624895345753, 0.07065884497804803, 0.004388912632149836, 0.9974908847063594),  # 30 R Foot
    (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0),  # 31 R Toe0
)

# Retail Pelvis local translation inside the Root frame. The Pelvis is the bind
# anchor, so this offset only ever reaches the FrameList.
SA_PELVIS_LOCAL_TRANSLATION: tuple[float, float, float] = (
    -0.02070464938879013,
    -0.0036629559472203255,
    0.0,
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

# Retail ped proportions, measured off ballas1.dff: the body is 1.87 m tall and
# its soles sit at ``X = -0.999`` in Pelvis-bind space.
SA_TARGET_HEIGHT = 1.87
SA_GROUND_X = -0.999

# Sanity band for the fitted uniform scale.
SA_MIN_FIT_SCALE = 1e-4
SA_MAX_FIT_SCALE = 1e4

# Row-major identity 3x3.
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


def _rotation_rows(matrix: Sequence[float]) -> tuple[float, ...]:
    """Row-major 3x3 rotation part of a row-major 4x4 matrix."""
    return (
        matrix[0], matrix[1], matrix[2],
        matrix[4], matrix[5], matrix[6],
        matrix[8], matrix[9], matrix[10],
    )


def _build_skeleton(
    positions: Sequence[Sequence[float]] | None = None,
) -> SaSkeleton:
    """Skeleton anchored at the Pelvis, laid out exactly like retail ballas1.dff.

    ``positions`` are bone pivots in Pelvis-bind space; the default is the retail
    rest pose. The Pelvis (slot 1) is pinned to the origin, so its bind world and
    its inverse bind matrix are both the identity, which is what the second
    SkinPLG slot of a stock ped carries. Slot 0 is the unweighted Root scene
    pivot: its bind world is the inverse of the Pelvis local matrix, so the
    ``SkinPLG`` bytes it serialises are the Pelvis local matrix itself, which is
    exactly what retail ``ballas1.dff`` stores there.

    Every real bone takes its local rotation from ``SA_STOCK_LOCAL_ROTATIONS``
    and its local translation from the parent-space offset to its pivot, so
    ``local_rotations[j]`` matches the retail FrameList rotation and
    ``world @ inverse_bind == identity`` holds for all 32 slots.
    """
    source = SA_BONE_POSITIONS if positions is None else positions
    if len(source) != SA_BONE_COUNT:
        raise ValueError(
            f"skeleton needs {SA_BONE_COUNT} bone positions, got {len(source)}"
        )
    pivots = [[float(p[0]), float(p[1]), float(p[2])] for p in source]
    # The Pelvis is the bind anchor of every stock ped, so it sits at the origin.
    pivots[BONE_PELVIS] = [0.0, 0.0, 0.0]

    local_translations: list[tuple[float, float, float]] = []
    local_matrices: list[tuple[float, ...]] = []
    world_matrices: list[tuple[float, ...]] = []
    inverse_bind_matrices: list[tuple[float, ...]] = []

    # Slot 0 (Root): scene pivot at the origin, retail orientation.
    local_translations.append((0.0, 0.0, 0.0))
    local_matrices.append(
        tuple(compose_matrix(SA_STOCK_LOCAL_ROTATIONS[BONE_ROOT], (0.0, 0.0, 0.0)))
    )
    # Slot 1 (Pelvis): identity bind world with the retail local offset.
    local_translations.append(SA_PELVIS_LOCAL_TRANSLATION)
    local_matrices.append(
        tuple(
            compose_matrix(
                SA_STOCK_LOCAL_ROTATIONS[BONE_PELVIS], SA_PELVIS_LOCAL_TRANSLATION
            )
        )
    )
    world_matrices.append(tuple(invert_rigid_matrix(local_matrices[BONE_PELVIS])))
    world_matrices.append(tuple(identity_matrix()))
    inverse_bind_matrices.append(local_matrices[BONE_PELVIS])
    inverse_bind_matrices.append(tuple(identity_matrix()))

    for index in range(BONE_SPINE, SA_BONE_COUNT):
        parent = SA_BONES[index].parent_frame - 1
        parent_world = world_matrices[parent]
        parent_rotation = _rotation_rows(parent_world)
        offset = (
            pivots[index][0] - pivots[parent][0],
            pivots[index][1] - pivots[parent][1],
            pivots[index][2] - pivots[parent][2],
        )
        # Local translation is the parent-space offset: t = (p - t_p) @ R_p^T.
        local = rotate3(offset, transpose3(parent_rotation))
        local_matrix = compose_matrix(SA_STOCK_LOCAL_ROTATIONS[index], local)
        # Row-vector composition: local @ parent gives the cumulative world.
        world = matmul4(local_matrix, parent_world)
        local_translations.append((local[0], local[1], local[2]))
        local_matrices.append(tuple(local_matrix))
        world_matrices.append(tuple(world))
        inverse_bind_matrices.append(tuple(invert_rigid_matrix(world)))

    return SaSkeleton(
        bones=SA_BONES,
        positions=tuple((p[0], p[1], p[2]) for p in pivots),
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


# Back accessories (wings, feathers, cape/cloak cloth, flutter ribbons) ride the
# upper spine. They are resolved before any limb or finger keyword so a name
# such as "はばたき全親", "fluttering master" or "Skn_L_WingA_01_1" can never
# fall onto a hand or finger bone through a stray substring.
_WING_KEYWORDS = (
    "翼",
    "羽",
    "はばたき",
    "羽ばたき",
    "wing",
    "wings",
    "feather",
    "feathers",
    "flutter",
    "fluttering",
    "cape",
    "cloak",
    "mantle",
)

# Every word the English ladder keys off. Used to accept a keyword that is
# followed by another known word inside one compact token ("ring" + "finger").
_EN_BONE_WORDS = (
    "root",
    "allparent",
    "master",
    "base",
    "center",
    "centre",
    "pelvis",
    "hips",
    "hip",
    "lowerbody",
    "waist",
    "spine",
    "upperbody",
    "torso",
    "chest",
    "ribcage",
    "neck",
    "head",
    "jaw",
    "chin",
    "brow",
    "eyebrow",
    "eye",
    "belly",
    "stomach",
    "breast",
    "clavicle",
    "collar",
    "shoulder",
    "upperarm",
    "lowerarm",
    "forearm",
    "elbow",
    "arm",
    "hand",
    "wrist",
    "finger",
    "thumb",
    "index",
    "middle",
    "ring",
    "pinky",
    "upperleg",
    "lowerleg",
    "upleg",
    "thigh",
    "calf",
    "shin",
    "knee",
    "leg",
    "foot",
    "ankle",
    "toe",
    "hair",
    "skirt",
    "cloth",
    "bone",
    "joint",
)


def _keyword_hit(compact: str, keyword: str) -> bool:
    """Whether ``keyword`` sits on a safe boundary inside ``compact``.

    Short keywords (``ring``, ``arm``, ``leg``, ``toe``, ``hip`` ...) must not
    fire inside unrelated words such as ``fluttering``, ``garment`` or
    ``allegro``, while real compounds (``ringfinger``, ``upperarm``,
    ``l_ring1``, ``index1``, ``pinky3``) still resolve. A hit is safe when it
    starts the compact name or follows a non-letter, and ends the name, ends
    before a non-letter (digit or separator), or is immediately followed by
    another known bone word.
    """
    start = 0
    length = len(keyword)
    while True:
        index = compact.find(keyword, start)
        if index < 0:
            return False
        if index == 0 or not compact[index - 1].isalpha():
            end = index + length
            if (
                end >= len(compact)
                or not compact[end].isalpha()
                or compact.startswith(_EN_BONE_WORDS, end)
            ):
                return True
        start = index + 1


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


def _side_bone(side: str | None, left: int, right: int) -> int | None:
    """Resolve a sided SA bone, refusing to guess when the name has no side.

    A side-less name ("UpperArm", "Clavicle", "Finger") returns ``None`` so the
    caller walks up to the nearest mapped parent bone (or the keyword fallback)
    instead of being silently welded onto the left side of the body.
    """
    if side == "R":
        return right
    if side == "L":
        return left
    return None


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

    # Wings, feathers, capes and flutter ribbons are back accessories, never
    # fingers: resolve them before any limb or finger keyword is consulted.
    jp_lower = jp.lower()
    if any(keyword in jp_lower for keyword in _WING_KEYWORDS):
        return BONE_SPINE1

    for prefix in ("左", "右"):
        if jp.startswith(prefix):
            rest = jp[len(prefix) :]
            if any(word in rest for word in _JP_FINGER_WORDS):
                base = BONE_L_FINGER if prefix == "左" else BONE_R_FINGER
                # 指0 / 指１ are the finger root joint, 指２ / 指３ the tip joint.
                if rest.endswith(("2", "3", "２", "３")):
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

    if compact in ("root", "allparent", "allparentbone", "master", "base") or (
        _keyword_hit(compact, "root")
    ):
        return BONE_ROOT
    if compact in ("center", "centre", "pelvis", "lowerbody", "waist") or (
        _keyword_hit(compact, "pelvis")
        or _keyword_hit(compact, "hips")
        or _keyword_hit(compact, "hip")
    ):
        return BONE_PELVIS
    if compact in ("spine", "upperbody", "spine0", "torso"):
        return BONE_SPINE
    if compact in ("spine1", "spine2", "chest", "upperbody2", "ribcage", "torso2"):
        return BONE_SPINE1
    if _keyword_hit(compact, "neck"):
        return BONE_NECK
    if _keyword_hit(compact, "head"):
        return BONE_HEAD
    if _keyword_hit(compact, "jaw") or _keyword_hit(compact, "chin"):
        return BONE_JAW
    if _keyword_hit(compact, "brow") or _keyword_hit(compact, "eyebrow"):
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
    if "upperarm" in compact or _keyword_hit(compact, "arm"):
        return _side_bone(side, BONE_L_UPPERARM, BONE_R_UPPERARM)
    if _keyword_hit(compact, "hand") or _keyword_hit(compact, "wrist"):
        return _side_bone(side, BONE_L_HAND, BONE_R_HAND)
    if "finger" in compact or any(
        _keyword_hit(compact, key)
        for key in ("thumb", "index", "middle", "ring", "pinky")
    ):
        finger_tip = "01" in compact or compact.endswith(
            ("1", "2", "3", "02", "03", "tip", "end")
        )
        return _side_bone(
            side,
            BONE_L_FINGER01 if finger_tip else BONE_L_FINGER,
            BONE_R_FINGER01 if finger_tip else BONE_R_FINGER,
        )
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
        or _keyword_hit(compact, "upleg")
        or _keyword_hit(compact, "leg")
    ):
        return _side_bone(side, BONE_L_THIGH, BONE_R_THIGH)
    if _keyword_hit(compact, "foot") or _keyword_hit(compact, "ankle"):
        return _side_bone(side, BONE_L_FOOT, BONE_R_FOOT)
    if _keyword_hit(compact, "toe"):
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
    # Faces in retail winding. The fit mirrors the source axes, so the corner
    # order may differ from ``mesh.faces``; the writer must use these.
    faces: list[tuple[int, int, int, int]] | None = None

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


# Row-major triplets mapping a source up axis onto retail Pelvis-bind space
# (+X Up, +Y Forward, +Z Left). Row ``r`` holds the coefficients of new axis ``r``,
# so ``new[r] = sum(point[i] * map[r][i])``.
_AXIS_MAPS: tuple[tuple[tuple[float, float, float], ...], ...] = (
    # Up = +X: already the retail Pelvis-bind space.
    ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    # Up = +Y, X = Left, Z = Back: MMD / PMX, glTF, three.js.
    ((0.0, 1.0, 0.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0)),
    # Up = +Z, X = Left, Y = Forward: Blender, OBJ, STL.
    ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
)


def _det3(rows: Sequence[Sequence[float]]) -> float:
    """Determinant of a row-major 3x3."""
    return (
        rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
        - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
        + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
    )


@dataclass(frozen=True)
class PedFit:
    """Axis swap, offset and uniform scale that land a mesh on a stock ped.

    ``point`` returns ``(mapped + offset) * scale``, so the Pelvis bind anchor and
    the retail sole plane can both be hit exactly instead of one being traded off
    against the other.
    """

    axes: tuple[tuple[float, float, float], ...]
    offset: tuple[float, float, float]
    scale: float

    @property
    def flips_winding(self) -> bool:
        """True when the axis swap reverses handedness, so triangles must flip."""
        return _det3(self.axes) < 0.0

    @property
    def is_identity(self) -> bool:
        return (
            self.axes == _AXIS_MAPS[0]
            and self.offset == (0.0, 0.0, 0.0)
            and abs(self.scale - 1.0) <= 1e-12
        )

    def rotate(self, vector: Sequence[float]) -> tuple[float, float, float]:
        x, y, z = float(vector[0]), float(vector[1]), float(vector[2])
        return (
            x * self.axes[0][0] + y * self.axes[0][1] + z * self.axes[0][2],
            x * self.axes[1][0] + y * self.axes[1][1] + z * self.axes[1][2],
            x * self.axes[2][0] + y * self.axes[2][1] + z * self.axes[2][2],
        )

    def point(self, position: Sequence[float]) -> tuple[float, float, float]:
        x, y, z = self.rotate(position)
        return (
            (x + self.offset[0]) * self.scale,
            (y + self.offset[1]) * self.scale,
            (z + self.offset[2]) * self.scale,
        )

    def normal(self, normal: Sequence[float]) -> tuple[float, float, float]:
        # The axis maps are orthonormal and the scale is positive, so a unit
        # normal only needs rotating.
        return self.rotate(normal)


def _detect_up_axis(mesh: MeshData, bounds) -> int:
    """Which source axis points up: 0 = +X, 1 = +Y, 2 = +Z.

    The head-to-pelvis line decides it whenever both bones are identifiable,
    because that is anatomy and cannot be fooled: an MMD wing span is three times
    wider than the body is tall and a hair ribbon can be deep, so neither the
    bounding box nor a raw bone span is safe on an anime ped. Meshes without
    identifiable bones fall back to the bone span, then to the bounding box.
    """
    raw = mesh.bone_positions or ()
    primary = _primary_bone_index(mesh)
    head = primary.get(BONE_HEAD)
    pelvis = primary.get(BONE_PELVIS)
    if (
        head is not None
        and pelvis is not None
        and 0 <= head < len(raw)
        and 0 <= pelvis < len(raw)
    ):
        delta = [
            float(raw[head][axis]) - float(raw[pelvis][axis]) for axis in range(3)
        ]
        if max(abs(value) for value in delta) > 1e-6:
            return max(range(3), key=lambda axis: abs(delta[axis]))
    if len(raw) > 1:
        spans = [
            max(float(p[axis]) for p in raw) - min(float(p[axis]) for p in raw)
            for axis in range(3)
        ]
        if max(spans) > 1e-6:
            return spans.index(max(spans))
    min_x, max_x, min_y, max_y, min_z, max_z = bounds
    spans = [max_x - min_x, max_y - min_y, max_z - min_z]
    return spans.index(max(spans))


def _plan_ped_fit(mesh: MeshData, vertices) -> PedFit:
    """Choose the axis swap, offset and scale that put *vertices* on a stock ped.

    The Pelvis bone, when the source has one, becomes the origin: that centres the
    body in Y and Z off a real anatomical pivot, so wide wings or long hair can
    never push the torso sideways. The uniform scale then puts the soles exactly
    on ``SA_GROUND_X``, so the ped neither floats above the road nor sinks into
    it. A source with no pelvis bone is scaled to ``SA_TARGET_HEIGHT`` instead and
    seated on the same sole plane.
    """
    axis = _detect_up_axis(mesh, _bounds(vertices))
    axes = _AXIS_MAPS[axis]
    mapped = [
        (
            v[0] * axes[0][0] + v[1] * axes[0][1] + v[2] * axes[0][2],
            v[0] * axes[1][0] + v[1] * axes[1][1] + v[2] * axes[1][2],
            v[0] * axes[2][0] + v[1] * axes[2][1] + v[2] * axes[2][2],
        )
        for v in vertices
    ]
    min_x = max_x = mapped[0][0]
    min_y = max_y = mapped[0][1]
    min_z = max_z = mapped[0][2]
    for x, y, z in mapped[1:]:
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
    height = max_x - min_x

    anchor = None
    raw_positions = mesh.bone_positions or ()
    pelvis_index = _primary_bone_index(mesh).get(BONE_PELVIS)
    if pelvis_index is not None and 0 <= pelvis_index < len(raw_positions):
        pivot = raw_positions[pelvis_index]
        anchor = (
            float(pivot[0]) * axes[0][0]
            + float(pivot[1]) * axes[0][1]
            + float(pivot[2]) * axes[0][2],
            float(pivot[0]) * axes[1][0]
            + float(pivot[1]) * axes[1][1]
            + float(pivot[2]) * axes[1][2],
            float(pivot[0]) * axes[2][0]
            + float(pivot[1]) * axes[2][1]
            + float(pivot[2]) * axes[2][2],
        )

    if anchor is not None:
        offset = (-anchor[0], -anchor[1], -anchor[2])
        sole = min_x + offset[0]
        scale = SA_GROUND_X / sole if sole < -1e-6 else 0.0
        if not (
            math.isfinite(scale) and SA_MIN_FIT_SCALE <= scale <= SA_MAX_FIT_SCALE
        ):
            anchor = None

    if anchor is None:
        scale = SA_TARGET_HEIGHT / height if height > 1e-9 else 1.0
        if not (
            math.isfinite(scale) and SA_MIN_FIT_SCALE <= scale <= SA_MAX_FIT_SCALE
        ):
            scale = 1.0
        offset = (
            (SA_GROUND_X / scale) - min_x,
            -0.5 * (min_y + max_y),
            -0.5 * (min_z + max_z),
        )

    return PedFit(axes=axes, offset=offset, scale=scale)


# Primary anatomical bone for each SA slot, tried in order. Only a real
# anatomical bone is ever used as an anchor: wing, hair, cloth and ribbon bones
# are skipped, so an accessory can never drag the torso or head off-centre.
_PRIMARY_BONE_NAMES: dict[int, tuple[str, ...]] = {
    BONE_PELVIS: ("下半身", "センター", "センター2", "pelvis", "hips", "lowerbody", "center", "centre"),
    BONE_SPINE: ("上半身", "spine", "upperbody"),
    BONE_SPINE1: ("上半身2", "上半身3", "spine1", "chest", "upperbody2"),
    BONE_NECK: ("首", "neck"),
    BONE_HEAD: ("頭", "head"),
    BONE_L_CLAVICLE: ("左肩", "leftshoulder", "lshoulder", "leftclavicle"),
    BONE_R_CLAVICLE: ("右肩", "rightshoulder", "rshoulder", "rightclavicle"),
    BONE_L_UPPERARM: ("左腕", "leftupperarm", "lupperarm", "leftarm"),
    BONE_R_UPPERARM: ("右腕", "rightupperarm", "rupperarm", "rightarm"),
    BONE_L_FOREARM: ("左ひじ", "leftforearm", "lforearm", "leftlowerarm"),
    BONE_R_FOREARM: ("右ひじ", "rightforearm", "rforearm", "rightlowerarm"),
    BONE_L_HAND: ("左手首", "lefthand", "lhand", "leftwrist"),
    BONE_R_HAND: ("右手首", "righthand", "rhand", "rightwrist"),
    BONE_L_THIGH: ("左足", "leftupleg", "lthigh", "leftthigh", "leftupperleg"),
    BONE_R_THIGH: ("右足", "rightupleg", "rthigh", "rightthigh", "rightupperleg"),
    BONE_L_CALF: ("左ひざ", "leftleg", "lcalf", "leftcalf", "leftlowerleg"),
    BONE_R_CALF: ("右ひざ", "rightleg", "rcalf", "rightcalf", "rightlowerleg"),
    BONE_L_FOOT: ("左足首", "leftfoot", "lfoot", "leftankle"),
    BONE_R_FOOT: ("右足首", "rightfoot", "rfoot", "rightankle"),
}

# Words that mark a bone as an accessory rather than anatomy.
_ACCESSORY_KEYWORDS = _WING_KEYWORDS + (
    "hair",
    "髪",
    "skirt",
    "スカート",
    "cloth",
    "ribbon",
    "リボン",
    "tail",
    "しっぽ",
    "尻尾",
    "breast",
    "胸",
    "bust",
    "scarf",
    "マフラー",
    "sleeve",
    "袖",
)


def _norm_bone_name(name: str) -> str:
    """Bone name with separators removed and case folded, for exact matching."""
    return re.sub(r"[\s\u3000_.\-:|/\\]+", "", str(name)).lower()


def _is_accessory_name(name: str) -> bool:
    """True when a bone is hair, cloth, a wing, a ribbon or a breast."""
    lowered = name.lower()
    compact = _compact_jp(name).lower()
    return any(
        keyword in lowered or keyword in compact for keyword in _ACCESSORY_KEYWORDS
    )


def _primary_bone_index(mesh: MeshData) -> dict[int, int]:
    """Source bone index to use as the anchor for each SA slot.

    The exact anatomical table wins, so ``下半身`` anchors the Pelvis even when a
    715-bone MMD rig also maps a dozen wing and skirt bones onto the same slot.
    Anything the table misses falls back to the generic name ladder, skipping
    accessories.
    """
    names = mesh.bone_names or ()
    if not names:
        return {}
    first: dict[str, int] = {}
    for index, raw in enumerate(names):
        key = _norm_bone_name(raw)
        if key and key not in first:
            first[key] = index
    found: dict[int, int] = {}
    for slot, candidates in _PRIMARY_BONE_NAMES.items():
        for candidate in candidates:
            index = first.get(_norm_bone_name(candidate))
            if index is not None:
                found[slot] = index
                break
    for index, raw in enumerate(names):
        if _is_accessory_name(raw):
            continue
        slot = _map_bone_name(raw)
        if slot is None or slot in found:
            continue
        found[slot] = index
    return found


def _fitted_bone_positions(
    mesh: MeshData, fit: PedFit
) -> list[tuple[float, float, float]] | None:
    """Rest pivots for all 32 SA slots, in the fitted Pelvis-bind space.

    Only the primary anatomical bone anchors a slot. Slots the source does not
    provide (Jaw, both brows, both breasts, Belly, both toes, both finger joints)
    keep their retail offset from the nearest mapped ancestor, so they travel with
    the body instead of being averaged out of wing or hair bones.
    """
    raw_positions = mesh.bone_positions or ()
    if not raw_positions or not mesh.bone_names:
        return None
    primary = _primary_bone_index(mesh)
    positions: list[tuple[float, float, float] | None] = [None] * SA_BONE_COUNT
    for slot, index in primary.items():
        if 0 <= slot < SA_BONE_COUNT and 0 <= index < len(raw_positions):
            positions[slot] = fit.point(raw_positions[index])
    if all(position is None for position in positions):
        return None
    positions[BONE_PELVIS] = (0.0, 0.0, 0.0)
    positions[BONE_ROOT] = (0.0, 0.0, 0.0)
    for index in range(BONE_SPINE, SA_BONE_COUNT):
        if positions[index] is not None:
            continue
        parent = SA_BONES[index].parent_frame - 1
        anchor = positions[parent] or (0.0, 0.0, 0.0)
        retail = SA_BONE_POSITIONS[index]
        retail_parent = SA_BONE_POSITIONS[parent] if parent >= 0 else (0.0, 0.0, 0.0)
        positions[index] = (
            anchor[0] + retail[0] - retail_parent[0],
            anchor[1] + retail[1] - retail_parent[1],
            anchor[2] + retail[2] - retail_parent[2],
        )
    return [position or (0.0, 0.0, 0.0) for position in positions]


def _fit_mesh(mesh: MeshData):
    """Fitted geometry plus the transform that produced it.

    Returns ``(fit, vertices, normals, faces)``. Vertices move into retail
    Pelvis-bind space, normals follow the same axis swap, and the face list keeps
    its winding unless the swap mirrors handedness, in which case the last two
    corners are exchanged so the surface still faces outward.
    """
    identity_fit = PedFit(axes=_AXIS_MAPS[0], offset=(0.0, 0.0, 0.0), scale=1.0)
    vertices = [(float(v[0]), float(v[1]), float(v[2])) for v in mesh.vertices]
    if not vertices:
        return identity_fit, [], [], []
    fit = _plan_ped_fit(mesh, vertices)
    fitted_vertices = [fit.point(v) for v in vertices]
    raw_normals = mesh.normals
    fitted_normals = (
        [fit.normal(n) for n in raw_normals]
        if len(raw_normals) == len(vertices)
        else []
    )
    if fit.flips_winding:
        faces = [
            (face[0], face[2], face[1], face[3])
            if len(face) >= 4
            else tuple(face)
            for face in mesh.faces
        ]
    else:
        faces = list(mesh.faces)
    return fit, fitted_vertices, fitted_normals, faces


def fit_mesh_to_sa_ped(
    mesh: MeshData,
) -> tuple[
    list[tuple[float, float, float]],
    list[tuple[float, float, float]],
    list[tuple[int, int, int, int]],
    bool,
]:
    """Fit *mesh* into retail Pelvis-bind space without mutating it.

    Returns ``(vertices, normals, faces, changed)``. A PMX / MMD model arrives
    Y-up with its own proportions, so the fit maps it to ``+X`` Up, ``+Y``
    Forward and ``+Z`` Left, scales it to retail ped proportions off the Pelvis
    and the sole plane, and reverses triangle winding when the axis swap mirrors
    handedness. Z-up and already-X-up sources go through the same path.
    """
    fit, vertices, normals, faces = _fit_mesh(mesh)
    return vertices, normals, faces, not fit.is_identity


def _fallback_weights_for_point(x: float, y: float, z: float) -> list[tuple[int, float]]:
    """Region weights used when a mesh arrives without any PMX skin data.

    ``x`` is Up, ``y`` Forward and ``z`` Left in retail Pelvis-bind space, so
    every threshold below is a retail ``ballas1.dff`` bone pivot.
    """
    side_left = z >= 0.0
    reach = abs(z)
    # Out past the fingertips (retail L Finger01 sits at 0.44) nothing is a limb:
    # a wing, cape or hair sheet belongs to the upper spine.
    if reach > 0.50:
        return [(BONE_SPINE1, 1.0)]
    # Arms win over torso once a vertex is clearly out past the shoulders.
    if reach > 0.20 and x > -0.35:
        if side_left:
            if reach > 0.42:
                return [(BONE_L_HAND, 1.0)]
            if reach > 0.28:
                return [(BONE_L_FOREARM, 1.0)]
            return [(BONE_L_UPPERARM, 1.0)]
        if reach > 0.42:
            return [(BONE_R_HAND, 1.0)]
        if reach > 0.28:
            return [(BONE_R_FOREARM, 1.0)]
        return [(BONE_R_UPPERARM, 1.0)]

    if x > 0.62:
        return [(BONE_HEAD, 1.0)]
    if x > 0.50:
        return [(BONE_NECK, 1.0)]
    if x > 0.24:
        return [(BONE_SPINE1, 1.0)]
    if x > 0.02:
        return [(BONE_SPINE, 1.0)]
    if x > -0.08:
        return [(BONE_PELVIS, 1.0)]

    if side_left:
        thigh, calf, foot, toe = BONE_L_THIGH, BONE_L_CALF, BONE_L_FOOT, BONE_L_TOE
    else:
        thigh, calf, foot, toe = BONE_R_THIGH, BONE_R_CALF, BONE_R_FOOT, BONE_R_TOE
    if x < -0.95 and y > 0.0:
        return [(toe, 1.0)]
    if x < -0.80:
        return [(foot, 1.0)]
    if x < -0.30:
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
        index = int(bone)
        # Root carries the retail padding bind matrix and owns no vertices, so
        # anything that lands on it follows the Pelvis.
        if index <= BONE_ROOT or index >= SA_BONE_COUNT:
            index = BONE_PELVIS
        indices[slot] = index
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

    fit, vertices, normals, faces = _fit_mesh(mesh)
    fitted = not fit.is_identity
    vertex_count = len(vertices)

    # A source with real bone pivots gets a skeleton fitted to its own
    # proportions, so the bind matrices sit on the geometry instead of on the
    # retail body. Sources without bones use the retail rest pose unchanged.
    skeleton = SA_SKELETON
    fitted_positions = _fitted_bone_positions(mesh, fit)
    if fitted_positions is not None:
        skeleton = _build_skeleton(fitted_positions)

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
                if sa_bone == BONE_ROOT:
                    # Root owns no geometry: its bind matrix is the retail
                    # padding value, not a working bone.
                    sa_bone = BONE_PELVIS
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
        skeleton=skeleton,
        faces=faces,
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
        if rig.faces is not None:
            mesh.faces = list(rig.faces)
    return rig
