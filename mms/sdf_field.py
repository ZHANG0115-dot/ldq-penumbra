"""解析式面部阴影 SDF：从 MikuMikuToon 的 canonical 场移植。

不是光照烘焙，也不是距离场：这里存的是一张「阈值角」贴图。
  T = acos(clip(1 - 2*S, -1, 1)) / pi
S 是作者手绘的 4 层 canonincal 场（20 条主交界 + 颊部亮岛 + 鼻翼阴影 + 鼻梁高光），
用 PCHIP 在余弦阈值空间里插值合成，再按颅骨柱面坐标 (phi, z) 重采样到模型 UV。
R = T(u)，G = T(1-u)：光从角色右侧来查 R，左侧来查 G。

用法：bake(obj, face_mats) -> bpy.types.Image
"""
import math

import numpy as np

# 本模块是纯 numpy（+ 少量 bpy 只用于取 UV / 建图）。
try:
    import bpy
except Exception:  # pragma: no cover - 允许在 Blender 外用 stub 导入
    bpy = None

_SPLINE_FIELD_CACHE = None

_MAIN_V_KNOTS = (
    0.18, 0.22, 0.26, 0.30, 0.34, 0.38, 0.42, 0.46, 0.50,
    0.54, 0.58, 0.63, 0.69, 0.75, 0.82, 0.89, 0.96,
)

_MAIN_CURVE_TABLE = (
    (0.0000, (0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200, 0.0200)),
    (0.0109, (0.4200, 0.3791, 0.3087, 0.2510, 0.2031, 0.1621, 0.1386, 0.1190, 0.1093, 0.1034, 0.0966, 0.0829, 0.0878, 0.1259, 0.1709, 0.2239, 0.2850)),
    (0.0364, (0.4550, 0.4421, 0.3796, 0.3307, 0.2896, 0.2554, 0.2280, 0.2134, 0.1977, 0.1889, 0.1850, 0.1753, 0.1792, 0.1899, 0.2046, 0.2244, 0.2880)),
    (0.0760, (0.4780, 0.4723, 0.4153, 0.3735, 0.3369, 0.3078, 0.2838, 0.2715, 0.2598, 0.2492, 0.2437, 0.2363, 0.2295, 0.2265, 0.2222, 0.2249, 0.2910)),
    (0.1284, (0.4830, 0.4747, 0.4207, 0.3839, 0.3517, 0.3262, 0.3047, 0.2930, 0.2842, 0.2735, 0.2676, 0.2617, 0.2568, 0.2520, 0.2490, 0.2568, 0.3050)),
    (0.1786, (0.4900, 0.4815, 0.4277, 0.3954, 0.3671, 0.3466, 0.3270, 0.3153, 0.3114, 0.3045, 0.2997, 0.2977, 0.2967, 0.2948, 0.2938, 0.2957, 0.3350)),
    (0.2204, (0.4980, 0.4986, 0.4391, 0.4078, 0.3814, 0.3609, 0.3433, 0.3335, 0.3326, 0.3365, 0.3433, 0.3511, 0.3638, 0.3726, 0.3824, 0.3961, 0.4123)),
    (0.2653, (0.5000, 0.5001, 0.4816, 0.4708, 0.4610, 0.4894, 0.4980, 0.4940, 0.4560, 0.4180, 0.4434, 0.4434, 0.4386, 0.4376, 0.4366, 0.4434, 0.4640)),
    (0.3127, (0.5010, 0.5007, 0.4900, 0.4911, 0.4926, 0.4967, 0.4993, 0.4950, 0.4872, 0.4768, 0.4795, 0.4730, 0.4662, 0.4616, 0.4593, 0.4652, 0.4706)),
    (0.3706, (0.5015, 0.5012, 0.4935, 0.4943, 0.4962, 0.4989, 0.5001, 0.4958, 0.4918, 0.4880, 0.4846, 0.4782, 0.4704, 0.4661, 0.4642, 0.4699, 0.4752)),
    (0.4304, (0.5020, 0.5019, 0.4978, 0.4989, 0.5003, 0.5003, 0.5010, 0.4981, 0.4974, 0.4969, 0.4954, 0.4905, 0.4846, 0.4798, 0.4827, 0.4875, 0.4916)),
    (0.5000, (0.5045, 0.5043, 0.5033, 0.5046, 0.5072, 0.5086, 0.5035, 0.5004, 0.5004, 0.5003, 0.5000, 0.4998, 0.4993, 0.4990, 0.4990, 0.4993, 0.5007)),
    (0.5609, (0.5140, 0.5181, 0.5269, 0.5367, 0.5396, 0.5269, 0.5090, 0.5056, 0.5171, 0.5494, 0.5611, 0.5582, 0.5484, 0.5396, 0.5308, 0.5191, 0.5060)),
    (0.6294, (0.5400, 0.5527, 0.5714, 0.5883, 0.6029, 0.6131, 0.6229, 0.6261, 0.6329, 0.6376, 0.6310, 0.6173, 0.6046, 0.5948, 0.5762, 0.5499, 0.5186)),
    (0.7034, (0.5450, 0.5553, 0.5747, 0.5948, 0.6121, 0.6248, 0.6357, 0.6426, 0.6488, 0.6522, 0.6504, 0.6416, 0.6299, 0.6191, 0.6025, 0.5761, 0.5546)),
    (0.7796, (0.5490, 0.5580, 0.5783, 0.6018, 0.6221, 0.6371, 0.6495, 0.6602, 0.6646, 0.6666, 0.6685, 0.6665, 0.6567, 0.6440, 0.6303, 0.6039, 0.5661)),
    (0.8536, (0.5680, 0.5785, 0.5969, 0.6302, 0.6585, 0.6810, 0.7015, 0.7123, 0.7211, 0.7269, 0.7279, 0.7230, 0.7084, 0.6898, 0.6663, 0.6292, 0.5680)),
    (0.9240, (0.6250, 0.6444, 0.6311, 0.6741, 0.7093, 0.7396, 0.7611, 0.7768, 0.7895, 0.7963, 0.7973, 0.7895, 0.7729, 0.7474, 0.7142, 0.6653, 0.5982)),
    (0.9755, (0.6350, 0.6449, 0.6928, 0.7378, 0.7710, 0.8033, 0.8316, 0.8541, 0.8649, 0.8698, 0.8668, 0.8502, 0.8326, 0.8072, 0.7691, 0.7134, 0.5987)),
    (1.0000, (0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800, 0.9800)),
)

_CHEEK_WING_RINGS = (
    (0.3127, ((0.3490, 0.4721), (0.3724, 0.4438), (0.3832, 0.4330), (0.3939, 0.4291),
              (0.4106, 0.4418), (0.4194, 0.4526), (0.4360, 0.4741), (0.4555, 0.4995),
              (0.4575, 0.5044), (0.4203, 0.5103), (0.4018, 0.5083), (0.3812, 0.5034),
              (0.3607, 0.4995), (0.3421, 0.4848))),
    (0.3706, ((0.3490, 0.4731), (0.3617, 0.4565), (0.3812, 0.4350), (0.3939, 0.4301),
              (0.4057, 0.4399), (0.4194, 0.4555), (0.4311, 0.4731), (0.4438, 0.4956),
              (0.4409, 0.5073), (0.4154, 0.5083), (0.3978, 0.5064), (0.3783, 0.5024),
              (0.3568, 0.4976), (0.3441, 0.4927))),
    (0.4477, ((0.3490, 0.4751), (0.3675, 0.4506), (0.3763, 0.4409), (0.3803, 0.4370),
              (0.3998, 0.4467), (0.4096, 0.4585), (0.4213, 0.4761), (0.4330, 0.4946),
              (0.4311, 0.5073), (0.4086, 0.5064), (0.3920, 0.5044), (0.3744, 0.5005),
              (0.3558, 0.4966), (0.3431, 0.4858))),
    (0.5174, ((0.3539, 0.4751), (0.3646, 0.4594), (0.3783, 0.4477), (0.3881, 0.4438),
              (0.3969, 0.4497), (0.4047, 0.4585), (0.4164, 0.4751), (0.4233, 0.4907),
              (0.4213, 0.4995), (0.4037, 0.5015), (0.3900, 0.4995), (0.3754, 0.4966),
              (0.3597, 0.4936), (0.3500, 0.4839))),
    (0.5696, ((0.3597, 0.4780), (0.3656, 0.4702), (0.3724, 0.4643), (0.3851, 0.4594),
              (0.3881, 0.4614), (0.3978, 0.4721), (0.4027, 0.4800), (0.4066, 0.4907),
              (0.4047, 0.4936), (0.3920, 0.4966), (0.3842, 0.4976), (0.3734, 0.4956),
              (0.3636, 0.4927), (0.3578, 0.4897))),
    (0.6040, ((0.3656, 0.4839), (0.3666, 0.4809), (0.3685, 0.4800), (0.3734, 0.4800),
              (0.3744, 0.4809), (0.3763, 0.4829), (0.3773, 0.4848), (0.3793, 0.4888),
              (0.3803, 0.4936), (0.3773, 0.4927), (0.3724, 0.4917), (0.3715, 0.4907),
              (0.3695, 0.4897), (0.3666, 0.4868))),
)

_CHEEK_WING_SEED = (0.3729, 0.4873)

_CHEEK_WING_PEAK = 0.6196

_NOSE_SHADOW_RINGS = (
    (0.2576, ((0.4047, 0.4047), (0.4047, 0.3715), (0.4194, 0.3646), (0.4477, 0.3646),
              (0.4800, 0.3675), (0.4878, 0.3851), (0.4936, 0.4027), (0.4966, 0.4350),
              (0.4936, 0.4604), (0.4848, 0.4927), (0.4673, 0.4897), (0.4409, 0.4643),
              (0.4194, 0.4370), (0.4145, 0.4213))),
    (0.2204, ((0.4448, 0.4418), (0.4545, 0.4233), (0.4633, 0.4125), (0.4790, 0.3988),
              (0.4868, 0.4027), (0.4936, 0.4213), (0.4946, 0.4350), (0.4946, 0.4467),
              (0.4917, 0.4614), (0.4868, 0.4819), (0.4848, 0.4868), (0.4633, 0.4721),
              (0.4565, 0.4633), (0.4448, 0.4457))),
    (0.1654, ((0.4536, 0.4409), (0.4575, 0.4311), (0.4682, 0.4174), (0.4819, 0.4057),
              (0.4888, 0.4076), (0.4936, 0.4233), (0.4936, 0.4350), (0.4927, 0.4457),
              (0.4907, 0.4555), (0.4858, 0.4721), (0.4819, 0.4790), (0.4682, 0.4682),
              (0.4604, 0.4565), (0.4536, 0.4438))),
    (0.0955, ((0.4585, 0.4350), (0.4624, 0.4262), (0.4702, 0.4164), (0.4819, 0.4066),
              (0.4888, 0.4086), (0.4927, 0.4223), (0.4927, 0.4330), (0.4917, 0.4409),
              (0.4897, 0.4506), (0.4868, 0.4663), (0.4790, 0.4721), (0.4702, 0.4604),
              (0.4633, 0.4506), (0.4585, 0.4399))),
    (0.0364, ((0.4624, 0.4360), (0.4663, 0.4252), (0.4721, 0.4174), (0.4829, 0.4086),
              (0.4888, 0.4106), (0.4927, 0.4233), (0.4927, 0.4321), (0.4917, 0.4379),
              (0.4897, 0.4477), (0.4878, 0.4614), (0.4839, 0.4673), (0.4721, 0.4565),
              (0.4673, 0.4487), (0.4624, 0.4370))),
    (0.0076, ((0.4692, 0.4321), (0.4712, 0.4272), (0.4770, 0.4184), (0.4878, 0.4106),
              (0.4888, 0.4125), (0.4917, 0.4242), (0.4917, 0.4321), (0.4917, 0.4360),
              (0.4897, 0.4438), (0.4878, 0.4575), (0.4819, 0.4624), (0.4761, 0.4526),
              (0.4721, 0.4457), (0.4682, 0.4350))),
)

_NOSE_SHADOW_SEED = (0.4817, 0.4354)

_NOSE_GLINT_RINGS = (
    (0.6040, ((0.5073, 0.4448), (0.5103, 0.4282), (0.5249, 0.4106), (0.5337, 0.4164),
              (0.5474, 0.4311), (0.5552, 0.4477), (0.5562, 0.4536), (0.5464, 0.4761),
              (0.5337, 0.4956), (0.5210, 0.4995), (0.5132, 0.4761), (0.5093, 0.4614))),
    (0.6873, ((0.5093, 0.4457), (0.5112, 0.4321), (0.5191, 0.4154), (0.5288, 0.4194),
              (0.5396, 0.4350), (0.5445, 0.4497), (0.5455, 0.4545), (0.5396, 0.4712),
              (0.5298, 0.4907), (0.5200, 0.4907), (0.5142, 0.4702), (0.5103, 0.4555))),
    (0.7796, ((0.5103, 0.4457), (0.5122, 0.4340), (0.5191, 0.4184), (0.5288, 0.4223),
              (0.5376, 0.4370), (0.5425, 0.4516), (0.5415, 0.4585), (0.5376, 0.4692),
              (0.5298, 0.4858), (0.5210, 0.4868), (0.5152, 0.4673), (0.5112, 0.4516))),
    (0.8716, ((0.5112, 0.4438), (0.5132, 0.4350), (0.5191, 0.4203), (0.5249, 0.4223),
              (0.5308, 0.4360), (0.5327, 0.4418), (0.5347, 0.4516), (0.5318, 0.4604),
              (0.5249, 0.4741), (0.5181, 0.4770), (0.5132, 0.4604), (0.5112, 0.4497))),
    (0.9532, ((0.5112, 0.4457), (0.5122, 0.4379), (0.5171, 0.4262), (0.5239, 0.4272),
              (0.5279, 0.4389), (0.5298, 0.4467), (0.5298, 0.4516), (0.5279, 0.4585),
              (0.5220, 0.4721), (0.5210, 0.4741), (0.5132, 0.4585), (0.5122, 0.4516))),
    (0.9924, ((0.5122, 0.4457), (0.5132, 0.4389), (0.5171, 0.4291), (0.5220, 0.4301),
              (0.5259, 0.4399), (0.5279, 0.4467), (0.5279, 0.4526), (0.5269, 0.4585),
              (0.5210, 0.4702), (0.5171, 0.4721), (0.5142, 0.4575), (0.5122, 0.4497))),
)

_NOSE_GLINT_SEED = (0.5198, 0.4491)

_SPLINE_FIELD_RES = 320

_SCLERA_HINTS = ("白目", "白眼", "眼白", "sclera", "eyewhite", "eye_white", "eye white")

_EXTRA_FACE_HINTS = ("face", "head", "skin_face", "顔", "颜", "脸", "臉")

_NON_FACE_HINTS = ("目", "瞳", "眉", "睫", "口", "舌", "齿", "歯", "髪", "发",
                   "hair", "eye", "lash", "brow", "mouth", "tooth", "teeth",
                   "tongue", "mmd_edge")

ANGLES = 9                          # 0, 22.5, ... 180 degrees, light from +u

STEPS = ANGLES - 1                  # bands between the frames; T runs k/8 .. 8/8

GRID = 384                          # the art masks are drawn on this square

SDF_SIZE = 1024                     # the reprojected float32 RGBA map

SMOOTH_SIGMA = 1.2                  # gaussian on each mask before the 0.5 cut

EDGE_PIXELS = 2.0                   # width of the lit-ness ramp of one frame

FIELD_SIGMA = 2.0                   # gaussian on T: melts the last pixel steps

V_EYE = 0.20                        # v of the eye line

V_CHIN = -1.0                       # v of the chin bottom

V_TOP = 1.0                         # v of the forehead top

NOSE_HALF_U = 0.14                  # the nose bridge columns, |u| < this

EPS = 1e-9

SEAM_EPS = 1e-6                     # a UV on 1.0 is kept just inside the island

def _unit(value):
    array = np.asarray(value, dtype=np.float64).reshape(-1)
    length = float(np.sqrt((array * array).sum()))
    if not math.isfinite(length) or length < 1e-9:
        return None
    return array / length

def right_of(front):
    """角色自己的右手方向：先水平化，再 right = normalize(cross(Z, front))。

    MMD 站姿（front=(0,-1,0)）下得到 (1,0,0)，也就是「+X 侧 = 角色右脸」，
    与烘焙时 u_canon 增大的方向一致。
    """
    level = np.asarray(front, dtype=np.float64).reshape(-1).copy()
    level[2] = 0.0
    ahead = _unit(level)
    if ahead is None:
        return np.array((1.0, 0.0, 0.0), dtype=np.float64)
    side = _unit(np.cross((0.0, 0.0, 1.0), ahead))
    if side is None:
        side = np.array((1.0, 0.0, 0.0), dtype=np.float64)
    return side

def _is_non_face_name(name):
    low = str(name or "").lower()
    if low.startswith("mmd_edge.") or low == "mmt_outline":
        return True
    return any(hint in low for hint in _NON_FACE_HINTS)


def _face_front(mesh, slots, face_points, eyes):
    """True outward facing direction of the face island in mesh space.

    Recessed eyeballs (e.g. MMD models where the eyeball sits behind the nose
    and front cheek mean) can invert ``eyes.mean() - face.mean()`` by 180 deg.
    Area-weighted face polygon normals point cleanly out of every open anime
    face mesh; closed test spheres whose normals sum near zero fall back to
    ``mmt_face_normal.front_of``.
    """
    if np is not None and mesh is not None and slots and len(mesh.polygons):
        try:
            total = len(mesh.polygons)
            slot_ids = np.empty(total, dtype=np.int32)
            mesh.polygons.foreach_get("material_index", slot_ids)
            mask = np.isin(slot_ids, list(slots))
            if bool(mask.any()):
                normals = np.empty(total * 3, dtype=np.float32)
                mesh.polygons.foreach_get("normal", normals)
                normals = normals.reshape(-1, 3)[mask]
                areas = np.empty(total, dtype=np.float32)
                mesh.polygons.foreach_get("area", areas)
                areas = areas[mask]
                area_sum = float(areas.sum())
                if area_sum > 1e-9:
                    avg = (normals * areas[:, None]).sum(axis=0)
                    horiz = np.array((float(avg[0]), float(avg[1]), 0.0), dtype=np.float64)
                    length = float(np.linalg.norm(horiz))
                    if length > 0.15 * area_sum:
                        return (horiz / length).astype(np.float32)
        except Exception:
            pass
    if face_points is None or not len(face_points):
        return np.array((0.0, -1.0, 0.0), dtype=np.float32)
    face = np.asarray(face_points, dtype=np.float64).reshape(-1, 3).mean(axis=0)
    if eyes is not None and len(eyes) >= 4:
        face = face - np.asarray(eyes, dtype=np.float64).reshape(-1, 3).mean(axis=0)
    face[2] = 0.0
    length = float(np.linalg.norm(face))
    if length < 1e-6:
        return np.array((0.0, -1.0, 0.0), dtype=np.float32)
    return (face / length).astype(np.float32)



def _face_triangles(mesh, slots):
    """Loop index triples (fan triangulation) of the polygons that use *slots*."""
    total = len(mesh.polygons)
    if not total:
        return None
    starts = np.empty(total, dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    counts = np.empty(total, dtype=np.int32)
    mesh.polygons.foreach_get("loop_total", counts)
    mats = np.empty(total, dtype=np.int32)
    mesh.polygons.foreach_get("material_index", mats)
    triples = []
    for index in range(total):
        count = int(counts[index])
        if count < 3 or int(mats[index]) not in slots:
            continue
        start = int(starts[index])
        for corner in range(1, count - 1):
            triples.append((start, start + corner, start + corner + 1))
    if not triples:
        return None
    return np.array(triples, dtype=np.int32)

def _loop_data(mesh):
    """(vertex index per loop, uv per loop) of the active UV map.

    Blender 5.x 把 UV 存成 CORNER/FLOAT2 属性，``uv_layers[i].data`` 是空的，
    所以先试属性，再退回老接口。
    """
    count = len(mesh.loops)
    if not count:
        return None, None
    loop_verts = np.empty(count, dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loop_verts)
    active = getattr(mesh.uv_layers, "active", None)
    name = getattr(active, "name", None)
    if not name:
        return loop_verts, None
    flat = np.empty(count * 2, dtype=np.float32)
    attr = mesh.attributes.get(name)
    if attr is not None and len(attr.data) == count:
        try:
            attr.data.foreach_get("vector", flat)
            return loop_verts, flat.reshape(-1, 2)
        except Exception:
            pass
    layer = mesh.uv_layers.get(name)
    if layer is not None and len(layer.data) == count:
        layer.data.foreach_get("uv", flat)
        return loop_verts, flat.reshape(-1, 2)
    return loop_verts, None


def _wrap_uv(uv):
    """Wrap UVs to ``[0, 1)`` without tearing an island that ends exactly on 1.0."""
    values = np.array(uv, dtype=np.float64, copy=True)
    values[values >= 1.0 - SEAM_EPS] = 1.0 - SEAM_EPS
    return values % 1.0

def _sample(field, u, v):
    """Bilinear read of *field* at canonical ``(u, v)`` (``u``/``v`` any shape)."""
    last = GRID - 1
    gx = np.clip((np.asarray(u, dtype=np.float64) + 1.0) * (0.5 * last), 0.0, last)
    gy = np.clip((np.asarray(v, dtype=np.float64) + 1.0) * (0.5 * last), 0.0, last)
    x0 = np.floor(gx).astype(np.int64)
    y0 = np.floor(gy).astype(np.int64)
    x1 = np.minimum(x0 + 1, last)
    y1 = np.minimum(y0 + 1, last)
    fx = gx - x0
    fy = gy - y0
    lower = field[y0, x0] * (1.0 - fx) + field[y0, x1] * fx
    upper = field[y1, x0] * (1.0 - fx) + field[y1, x1] * fx
    return lower * (1.0 - fy) + upper * fy

def _box(field, radius):
    """沿两个轴的盒式滑动平均（边缘复制填充，与 mmt_detail._box 等价）。"""
    if radius < 1:
        return field
    out = field
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        padded = np.pad(out, pad, mode="edge")
        cum = np.cumsum(padded, axis=axis, dtype=np.float64)
        zero = np.zeros_like(np.take(cum, [0], axis=axis))
        cum = np.concatenate([zero, cum], axis=axis)
        size = 2 * radius + 1
        low = np.take(cum, range(size, cum.shape[axis]), axis=axis)
        high = np.take(cum, range(0, cum.shape[axis] - size), axis=axis)
        out = (low - high) / float(size)
    return out


def _blur(mask, sigma):
    """三次盒式模糊近似高斯（与 mmt_detail._gauss 完全一致）。"""
    radius = max(1, int(round(float(sigma))) - 1)
    out = mask.astype(np.float64)
    for _ in range(3):
        out = _box(out, radius)
    return out


def _upsample_grid(small, target):
    """Fast bilinear resample of a 2D array to ``(target, target)``."""
    h, w = small.shape
    if h == target and w == target:
        return small.astype(np.float64, copy=False)
    gy = np.linspace(0.0, h - 1, target, dtype=np.float64)
    gx = np.linspace(0.0, w - 1, target, dtype=np.float64)
    y0 = np.floor(gy).astype(np.int64)
    x0 = np.floor(gx).astype(np.int64)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    fy = (gy - y0)[:, None]
    fx = (gx - x0)[None, :]
    top = small[y0[:, None], x0[None, :]] * (1.0 - fx) + small[y0[:, None], x1[None, :]] * fx
    bot = small[y1[:, None], x0[None, :]] * (1.0 - fx) + small[y1[:, None], x1[None, :]] * fx
    return top * (1.0 - fy) + bot * fy

def _smoothstep(edge0, edge1, x):
    t = np.clip((x - edge0) / max(edge1 - edge0, EPS), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)

def _pchip_eval(xk, yk, xq):
    """Monotone piecewise cubic Hermite interpolation (Fritsch-Carlson)."""
    xk = np.asarray(xk, dtype=np.float64)
    yk = np.asarray(yk, dtype=np.float64)
    n = len(xk)
    h = np.diff(xk)
    delta = np.diff(yk) / h
    d = np.zeros(n, dtype=np.float64)
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] > 0.0:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    d[0] = ((2.0 * h[0] + h[1]) * delta[0] - h[0] * delta[1]) / (h[0] + h[1])
    if d[0] * delta[0] <= 0.0:
        d[0] = 0.0
    elif delta[0] * delta[1] < 0.0 and abs(d[0]) > abs(3.0 * delta[0]):
        d[0] = 3.0 * delta[0]
    d[-1] = ((2.0 * h[-1] + h[-2]) * delta[-1] - h[-1] * delta[-2]) / (h[-1] + h[-2])
    if d[-1] * delta[-1] <= 0.0:
        d[-1] = 0.0
    elif delta[-1] * delta[-2] < 0.0 and abs(d[-1]) > abs(3.0 * delta[-1]):
        d[-1] = 3.0 * delta[-1]
    xq_c = np.clip(xq, xk[0], xk[-1])
    idx = np.clip(np.searchsorted(xk, xq_c, side="right") - 1, 0, n - 2)
    hi = h[idx]
    t = (xq_c - xk[idx]) / hi
    t2 = t * t
    t3 = t2 * t
    return ((2.0 * t3 - 3.0 * t2 + 1.0) * yk[idx]
            + (t3 - 2.0 * t2 + t) * hi * d[idx]
            + (-2.0 * t3 + 3.0 * t2) * yk[idx + 1]
            + (t3 - t2) * hi * d[idx + 1])

def _catmull_rom_closed(pts, samples_per_seg=6):
    """Subdivide a closed 2D polygon into a smooth Catmull-Rom spline polyline."""
    pts = np.asarray(pts, dtype=np.float64)
    n = len(pts)
    t = np.linspace(0.0, 1.0, samples_per_seg, endpoint=False)[:, None]
    t2 = t * t
    t3 = t2 * t
    out = []
    for i in range(n):
        p0 = pts[(i - 1) % n]
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n]
        seg = 0.5 * ((2.0 * p1)
                     + (-p0 + p2) * t
                     + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                     + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3)
        out.append(seg)
    return np.vstack(out)

def _poly_sdf_2d(U, V, poly, closed=True):
    """Exact 2D signed distance from grid ``(U, V)`` to an open or closed polyline."""
    px = U.ravel()
    py = V.ravel()
    n = len(poly)
    m = n if closed else n - 1
    d2 = np.full(px.shape, np.inf, dtype=np.float64)
    inside = np.zeros(px.shape, dtype=bool)
    for i in range(m):
        x0, y0 = float(poly[i, 0]), float(poly[i, 1])
        x1, y1 = float(poly[(i + 1) % n, 0]), float(poly[(i + 1) % n, 1])
        ex, ey = x1 - x0, y1 - y0
        denom = ex * ex + ey * ey
        if denom < 1e-12:
            continue
        wx, wy = px - x0, py - y0
        t = np.clip((wx * ex + wy * ey) / denom, 0.0, 1.0)
        dx, dy = wx - ex * t, wy - ey * t
        d2 = np.minimum(d2, dx * dx + dy * dy)
        if closed:
            cross = ((y0 > py) != (y1 > py)) & (px < (x1 - x0) * (py - y0) / (y1 - y0 + 1e-15) + x0)
            inside ^= cross
    dist = np.sqrt(d2).reshape(U.shape)
    if closed:
        return np.where(inside.reshape(U.shape), -dist, dist)
    return dist

def _morph_closed_rings(U, V, rings, seed, core_val, outside_val, ascending=True):
    """Exact distance-morphed scalar field between nested closed Catmull-Rom rings."""
    sdfs = [_poly_sdf_2d(U, V, _catmull_rom_closed(pts, 5), closed=True) for _t, pts in rings]
    ts = [float(t) for t, _pts in rings]
    field = np.full(U.shape, float(outside_val), dtype=np.float64)
    for i in range(len(rings) - 1):
        da, db = sdfs[i], sdfs[i + 1]
        ta, tb = ts[i], ts[i + 1]
        band = (da <= 0.0) & (db > 0.0)
        if bool(band.any()):
            wa = -da[band]
            wb = db[band]
            frac = wa / np.maximum(wa + wb, 1e-9)
            field[band] = ta + frac * (tb - ta)
    d_last = sdfs[-1]
    inner = d_last <= 0.0
    if bool(inner.any()):
        d_seed = np.hypot(U[inner] - float(seed[0]), V[inner] - float(seed[1]))
        frac = (-d_last[inner]) / np.maximum(-d_last[inner] + d_seed, 1e-9)
        field[inner] = ts[-1] + frac * (float(core_val) - ts[-1])
    d_out = sdfs[0]
    outer = d_out > 0.0
    if bool(outer.any()):
        if ascending:
            field[outer] = np.maximum(float(outside_val), ts[0] - 4.5 * d_out[outer])
        else:
            field[outer] = np.minimum(float(outside_val), ts[0] + 4.5 * d_out[outer])
    return np.clip(field, 0.0, 1.0)

def _canonical_spline_field(res=_SPLINE_FIELD_RES):
    """Build and cache the 4-layer exact analytical Catmull-Rom spline SDF field.

    Grid coordinates span canonical Blender-UV ``u in [0, 1]`` (0.5 = nose/chin
    midline) and ``v in [0, 1]`` (0.220 = chin, 0.444 = nose tip, 0.532 = eye
    center).  Values are stored in cosine-threshold space ``S_gi in [0, 1]``
    where ``T_gi = (1 - cos(theta)) / 2``; the baker converts to MMT's
    ``acos/pi`` space via exact bijection after high-precision bilinear lookup.
    """
    global _SPLINE_FIELD_CACHE
    if _SPLINE_FIELD_CACHE is not None and _SPLINE_FIELD_CACHE.shape == (res, res):
        return _SPLINE_FIELD_CACHE

    u_ax = np.linspace(0.0, 1.0, res, dtype=np.float64)
    v_ax = np.linspace(0.0, 1.0, res, dtype=np.float64)
    U, V = np.meshgrid(u_ax, v_ax)

    # Layer A: 20 strictly-monotonic PCHIP main face terminator contours
    main_ts = np.array([float(row[0]) for row in _MAIN_CURVE_TABLE], dtype=np.float64)
    curves_eval = np.array(
        [_pchip_eval(_MAIN_V_KNOTS, row[1], v_ax) for row in _MAIN_CURVE_TABLE],
        dtype=np.float64,
    )
    for i in range(1, len(main_ts)):
        curves_eval[i] = np.maximum(curves_eval[i], curves_eval[i - 1] + 1e-4)

    S_main = np.zeros((res, res), dtype=np.float64)
    for row_i in range(res):
        S_main[row_i] = np.interp(u_ax, curves_eval[:, row_i], main_ts)

    # Layer B: Under-eye cheek wing light island (shadowed side)
    S_cheek = _morph_closed_rings(
        U, V, _CHEEK_WING_RINGS, _CHEEK_WING_SEED,
        core_val=_CHEEK_WING_PEAK, outside_val=0.0, ascending=True,
    )
    # Layer C: Razor-slim curved nose-wing shadow (shadowed side)
    S_nose = _morph_closed_rings(
        U, V, _NOSE_SHADOW_RINGS, _NOSE_SHADOW_SEED,
        core_val=0.0, outside_val=1.0, ascending=False,
    )
    # Layer D: Detached vertical lit nose-bridge highlight (lit side)
    S_glint = _morph_closed_rings(
        U, V, _NOSE_GLINT_RINGS, _NOSE_GLINT_SEED,
        core_val=1.0, outside_val=0.0, ascending=True,
    )

    # Topological composition with strict midline gating:
    # 1) carve nose-wing shadow strictly on shadowed side (u < 0.502),
    # 2) union curved under-eye cheek wing on shadowed cheek (u < 0.485),
    # 3) union detached lit nose-bridge highlight strictly on lit side (u > 0.500).
    S_gi = np.where(U < 0.502, np.minimum(S_main, S_nose), S_main)
    S_gi = np.where(U < 0.485, np.maximum(S_gi, S_cheek), S_gi)
    S_gi = np.where(U > 0.500, np.maximum(S_gi, S_glint), S_gi)
    S_gi = np.clip(_blur(S_gi, 0.35), 0.0, 1.0).astype(np.float32)

    _SPLINE_FIELD_CACHE = S_gi
    return S_gi

def _sample_spline_field(field, u_canon, v_canon):
    """Bilinearly sample the cached canonical spline SDF at ``(u_canon, v_canon)``."""
    res = field.shape[0]
    fx = np.clip(u_canon, 0.0, 1.0) * float(res - 1)
    fy = np.clip(v_canon, 0.0, 1.0) * float(res - 1)
    x0 = np.floor(fx).astype(np.int32)
    y0 = np.floor(fy).astype(np.int32)
    x1 = np.minimum(x0 + 1, res - 1)
    y1 = np.minimum(y0 + 1, res - 1)
    wx = fx - x0
    wy = fy - y0
    v00 = field[y0, x0]
    v10 = field[y0, x1]
    v01 = field[y1, x0]
    v11 = field[y1, x1]
    top = v00 * (1.0 - wx) + v10 * wx
    bot = v01 * (1.0 - wx) + v11 * wx
    return top * (1.0 - wy) + bot * wy

def _vertex_normals(mesh, count):
    """Return mesh vertex normals ``(N, 3)`` or ``None`` if unavailable."""
    try:
        buf = np.empty(count * 3, dtype=np.float32)
        mesh.vertices.foreach_get("normal", buf)
        return buf.reshape(count, 3)
    except Exception:
        return None

def _analytical_frame(mesh, points, face_vidx, eyes, front):
    """Build a skull-centered cylindrical head frame + exact anatomical landmarks.

    Projects any 3D anime face mesh directly into canonical ``(u_canon, v_canon)``
    in ``[0, 1] x [0, 1]`` without relying on the mesh's own UV layout:
    - ``u_canon`` uses skull-centered cylindrical azimuth (axis at
      ``y_nose - 2.18 * rx``), auto-scaled by each model's visible front-to-side
      azimuth ``phi_max`` so chin, jaw, cheek, eye, and forehead align to the
      official anime face unwrap (~0.5% error, zero ear/back-of-head folding).
    - ``v_canon`` piecewise-aligns chin (0.220), 3D nose tip (0.444), and full
      eye-opening center including sclera ``白目`` (0.532), continuing smoothly
      at the anatomical slope above the eyes so tall hidden skull domes under
      bangs never shift eyebrows or compress the midface.
    """
    front = np.asarray(front, dtype=np.float64)
    side = np.asarray(right_of(front), dtype=np.float64)
    up = np.cross(front, side)
    up_len = float(np.linalg.norm(up))
    up = up / up_len if up_len > EPS else np.array((0.0, 0.0, 1.0), dtype=np.float64)

    face_pts = points[face_vidx]
    f_x_raw = face_pts @ side
    f_y_raw = face_pts @ front
    f_z_raw = face_pts @ up

    cx = float(0.5 * (np.percentile(f_x_raw, 1.0) + np.percentile(f_x_raw, 99.0)))
    z_chin = float(np.percentile(f_z_raw, 0.2))
    z_top = float(np.percentile(f_z_raw, 99.8))
    z_span = max(z_top - z_chin, 1e-5)

    fx = f_x_raw - cx
    fy = f_y_raw
    fz = f_z_raw

    vnorms = _vertex_normals(mesh, len(points))
    if vnorms is not None:
        f_ndotf = vnorms[face_vidx].astype(np.float64) @ front
    else:
        f_ndotf = np.ones(len(face_vidx), dtype=np.float64)

    rx = float(np.percentile(np.abs(fx), 99.0))
    rx = max(rx, 1e-4)

    # Full eye opening (iris + sclera / 白目), filtered to face head-box
    valid_eyes = None
    if eyes is not None and len(eyes) >= 4:
        ez_all = eyes @ up
        ex_all = (eyes @ side) - cx
        in_head = ((ez_all >= z_chin + 0.12 * z_span)
                   & (ez_all <= z_top - 0.04 * z_span)
                   & (np.abs(ex_all) <= 1.15 * rx))
        if int(in_head.sum()) >= 4:
            valid_eyes = eyes[in_head]

    if valid_eyes is not None:
        ez = valid_eyes @ up
        z_eye_bot = float(np.percentile(ez, 5.0))
        z_eye_top = float(np.percentile(ez, 95.0))
        z_eye_mid = float(np.median(ez))
        if z_eye_top - z_eye_bot < 0.06 * z_span:
            z_eye_bot = z_eye_mid - 0.09 * z_span
            z_eye_top = z_eye_mid + 0.09 * z_span
    else:
        z_eye_mid = z_chin + 0.44 * z_span
        z_eye_bot = z_eye_mid - 0.09 * z_span
        z_eye_top = z_eye_mid + 0.09 * z_span

    h_eye = max(z_eye_mid - z_chin, 0.22 * z_span)

    # Protruding 3D nose tip along front axis near midline below eyes
    nose_cand = ((np.abs(fx) < 0.16 * rx)
                 & (fz > z_chin + 0.20 * z_span)
                 & (fz < z_eye_mid))
    if int(nose_cand.sum()) >= 3:
        ni = int(np.argmax(fy[nose_cand]))
        y_nose = float(fy[nose_cand][ni])
        z_nose = float(fz[nose_cand][ni])
        z_nose = float(np.clip(z_nose, z_chin + 0.52 * h_eye, z_eye_mid - 0.12 * h_eye))
    else:
        y_nose = float(np.percentile(fy, 98.0))
        z_nose = z_chin + 0.70 * h_eye

    # Skull-centered cylindrical axis (behind the front face mask)
    fy_cyl = y_nose - 2.18 * rx
    f_phi = np.arctan2(fx, fy - fy_cyl)
    front_side = f_ndotf > -0.15
    if int(front_side.sum()) >= 20:
        phi_max = float(np.clip(np.percentile(np.abs(f_phi[front_side]), 99.2), 0.45, 1.45))
    else:
        phi_max = 0.85

    # Anatomical piecewise Z -> canonical V (chin=0.220, nose=0.450, eye_mid=0.546)
    # Above eye_mid, use the slightly gentler upper-head slope (0.275 / h_eye)
    # matching spherical forehead projection regardless of hidden skull dome height.
    v_slope_top = 0.275 / h_eye
    z_under = z_chin - (0.220 - 0.040) / max((0.450 - 0.220) / max(z_nose - z_chin, 1e-5), 1e-5)
    z_crown = z_eye_mid + (0.940 - 0.546) / v_slope_top
    z_knots = np.array((z_under, z_chin, z_nose, z_eye_mid, z_crown), dtype=np.float64)
    v_knots = np.array((0.040, 0.220, 0.450, 0.546, 0.940), dtype=np.float64)

    return {
        "front": front,
        "side": side,
        "up": up,
        "cx": cx,
        "fy_cyl": fy_cyl,
        "phi_max": phi_max,
        "z_knots": z_knots,
        "v_knots": v_knots,
    }

def _eval_anime_sdf(u_canon, v_canon):
    """Sample the 4-layer Catmull-Rom spline SDF and map to MMT ``acos/pi``."""
    field = _canonical_spline_field(_SPLINE_FIELD_RES)
    s_gi = _sample_spline_field(field, u_canon, v_canon)
    s_gi = np.where(u_canon < 0.015, 0.0, np.where(u_canon > 0.985, 1.0, s_gi))
    s_gi = np.clip(s_gi, 0.0, 1.0)
    # Exact bijection from Genshin (1 - cos(theta))/2 to MMT acos(dot)/pi
    return np.arccos(np.clip(1.0 - 2.0 * s_gi, -1.0, 1.0)) / math.pi

def _bleed_rg(red, green, covered, steps):
    """Expand valid SDF values outward across UV seams via 8-neighbor averaging."""
    if steps <= 0:
        return red, green, covered
    size = red.shape[0]
    cov = covered.copy()
    for _ in range(steps):
        r_acc = np.zeros_like(red)
        g_acc = np.zeros_like(green)
        cnt = np.zeros((size, size), dtype=np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                sy0, sy1 = max(0, -dy), size - max(0, dy)
                dy0, dy1 = max(0, dy), size - max(0, -dy)
                sx0, sx1 = max(0, -dx), size - max(0, dx)
                dx0, dx1 = max(0, dx), size - max(0, -dx)
                m = cov[sy0:sy1, sx0:sx1]
                r_acc[dy0:dy1, dx0:dx1] += np.where(m, red[sy0:sy1, sx0:sx1], 0.0)
                g_acc[dy0:dy1, dx0:dx1] += np.where(m, green[sy0:sy1, sx0:sx1], 0.0)
                cnt[dy0:dy1, dx0:dx1] += m
        grow = (~cov) & (cnt > 0.0)
        if not bool(grow.any()):
            break
        red[grow] = r_acc[grow] / cnt[grow]
        green[grow] = g_acc[grow] / cnt[grow]
        cov[grow] = True
    return red, green, cov

def _bake_analytical_uv(uvs, tri_vi, points, aframe, size, dilate):
    """Rasterise 3D ``(rel_x, rel_y, z)`` directly to UV pixels and evaluate SDF.

    Front-facing triangles are painted after back-facing triangles (sorted by
    increasing front depth), so overlapping hidden-mouth or inner-ear UVs can
    never overwrite the visible skin.  Enclosed interior UV holes (cut-out eye
    or mouth sockets) are smoothly filled before spline sampling so Cubic
    filtering near eyelids never reads black.
    """
    front = aframe["front"]
    side = aframe["side"]
    up = aframe["up"]
    cx = aframe["cx"]
    fy_cyl = aframe["fy_cyl"]
    phi_max = aframe["phi_max"]
    z_knots = aframe["z_knots"]
    v_knots = aframe["v_knots"]

    all_rx = ((points @ side) - cx).astype(np.float32)
    all_ry = ((points @ front) - fy_cyl).astype(np.float32)
    all_z = (points @ up).astype(np.float32)

    p0 = points[tri_vi[:, 0]]
    p1 = points[tri_vi[:, 1]]
    p2 = points[tri_vi[:, 2]]
    fn = np.cross(p1 - p0, p2 - p0)
    tri_ndotf = fn @ front
    tri_depth = (p0 @ front + p1 @ front + p2 @ front) / 3.0
    order = np.lexsort((tri_depth, tri_ndotf > 0.0))

    scale = float(size - 1)
    xs_all = uvs[:, :, 0] * scale
    ys_all = uvs[:, :, 1] * scale
    seam_limit = 0.5 * float(size)

    buf_rx = np.zeros((size, size), dtype=np.float32)
    buf_ry = np.zeros((size, size), dtype=np.float32)
    buf_z = np.zeros((size, size), dtype=np.float32)
    mask = np.zeros((size, size), dtype=bool)
    front_written = np.zeros((size, size), dtype=bool)
    skipped = 0

    for idx in order:
        u0, u1, u2 = float(xs_all[idx, 0]), float(xs_all[idx, 1]), float(xs_all[idx, 2])
        v0, v1, v2 = float(ys_all[idx, 0]), float(ys_all[idx, 1]), float(ys_all[idx, 2])
        if (max(abs(u0 - u1), abs(u1 - u2), abs(u2 - u0)) > seam_limit
                or max(abs(v0 - v1), abs(v1 - v2), abs(v2 - v0)) > seam_limit):
            skipped += 1
            continue
        x0 = max(0, int(math.floor(min(u0, u1, u2))))
        x1 = min(size - 1, int(math.ceil(max(u0, u1, u2))))
        y0 = max(0, int(math.floor(min(v0, v1, v2))))
        y1 = min(size - 1, int(math.ceil(max(v0, v1, v2))))
        if x1 < x0 or y1 < y0:
            continue
        area = (v1 - v2) * (u0 - u2) + (u2 - u1) * (v0 - v2)
        if abs(area) < 1e-6:
            continue
        gx = np.arange(x0, x1 + 1, dtype=np.float32)[None, :]
        gy = np.arange(y0, y1 + 1, dtype=np.float32)[:, None]
        w0 = ((v1 - v2) * (gx - u2) + (u2 - u1) * (gy - v2)) / area
        w1 = ((v2 - v0) * (gx - u2) + (u0 - u2) * (gy - v2)) / area
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not bool(inside.any()):
            continue
        is_front = bool(tri_ndotf[idx] > 0.0)
        sub_mask = mask[y0:y1 + 1, x0:x1 + 1]
        sub_fw = front_written[y0:y1 + 1, x0:x1 + 1]
        write_m = inside if is_front else (inside & ~sub_fw)
        if not bool(write_m.any()):
            continue
        i0, i1, i2 = int(tri_vi[idx, 0]), int(tri_vi[idx, 1]), int(tri_vi[idx, 2])
        buf_rx[y0:y1 + 1, x0:x1 + 1][write_m] = (
            w0 * all_rx[i0] + w1 * all_rx[i1] + w2 * all_rx[i2])[write_m]
        buf_ry[y0:y1 + 1, x0:x1 + 1][write_m] = (
            w0 * all_ry[i0] + w1 * all_ry[i1] + w2 * all_ry[i2])[write_m]
        buf_z[y0:y1 + 1, x0:x1 + 1][write_m] = (
            w0 * all_z[i0] + w1 * all_z[i1] + w2 * all_z[i2])[write_m]
        sub_mask[write_m] = True
        if is_front:
            sub_fw[write_m] = True

    if not bool(mask.any()):
        return None

    # Smoothly fill enclosed interior UV holes (cut-out eye / mouth sockets)
    enclosed = (
        np.maximum.accumulate(mask, axis=1)
        & np.maximum.accumulate(mask[:, ::-1], axis=1)[:, ::-1]
        & np.maximum.accumulate(mask, axis=0)
        & np.maximum.accumulate(mask[::-1, :], axis=0)[::-1, :]
    )
    holes = enclosed & ~mask
    solid = mask
    if bool(holes.any()):
        frx = buf_rx.astype(np.float64)
        fry = buf_ry.astype(np.float64)
        fz = buf_z.astype(np.float64)
        known = mask.copy()
        for sigma in (4.0, 12.0, 24.0):
            rem = holes & ~known
            if not bool(rem.any()):
                break
            w = _blur(known.astype(np.float64), sigma)
            hit = rem & (w > 1e-4)
            if bool(hit.any()):
                frx[hit] = _blur(frx * known, sigma)[hit] / w[hit]
                fry[hit] = _blur(fry * known, sigma)[hit] / w[hit]
                fz[hit] = _blur(fz * known, sigma)[hit] / w[hit]
                known = known | hit
        buf_rx = frx.astype(np.float32)
        buf_ry = fry.astype(np.float32)
        buf_z = fz.astype(np.float32)
        solid = mask | (holes & known)

    # Project directly to canonical Blender-UV (u_canon, v_canon) via skull-centered
    # cylindrical azimuth + piecewise landmark height, then sample 4-layer spline SDF.
    red_map = np.zeros((size, size), dtype=np.float32)
    green_map = np.zeros((size, size), dtype=np.float32)
    c_rx = buf_rx[solid].astype(np.float64)
    c_ry = buf_ry[solid].astype(np.float64)
    c_z = buf_z[solid].astype(np.float64)

    phi = np.arctan2(c_rx, c_ry)
    u_canon = np.clip(0.5 + 0.456 * (phi / max(phi_max, 1e-4)), 0.0, 1.0)
    # Match the spherical elevation rise of a cylindrical/spherical face unwrap
    # across the cheeks (+0.012 at mid-cheek, 0 at midline & upper forehead) so
    # the under-eye cheek wing sits at the exact 1:1 height below the eyelid.
    v_lin = np.interp(c_z, z_knots, v_knots)
    cheek_band = _smoothstep(0.24, 0.40, v_lin) * (1.0 - _smoothstep(0.56, 0.78, v_lin))
    v_canon = np.clip(v_lin + 0.080 * np.abs(u_canon - 0.5) * cheek_band, 0.0, 1.0)

    red_map[solid] = _eval_anime_sdf(u_canon, v_canon).astype(np.float32)
    green_map[solid] = _eval_anime_sdf(1.0 - u_canon, v_canon).astype(np.float32)

    bleed_steps = max(int(dilate), 6)
    red_map, green_map, _cov = _bleed_rg(red_map, green_map, solid, bleed_steps)
    red_map = np.clip(red_map, 0.0, 1.0)
    green_map = np.clip(green_map, 0.0, 1.0)
    return red_map, green_map, mask, skipped
