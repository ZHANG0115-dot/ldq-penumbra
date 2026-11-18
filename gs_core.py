# -*- coding: utf-8 -*-
"""Goo Shadow Panel 2 —— 节点构建与材质接管核心。

设计原则（与旧版 goo_shadow_panel 的区别）：
1. **不删、不改写第三方卡渲节点**（BVToon_Shading / MikuMikuToon_Shading）。
   我们只在「卡渲输出 → 材质输出」这条线上插一个自己的阴影层节点，
   要还原只要把插进去的节点删掉、线接回去即可。
2. 身体阴影走 `D:\\GooKit\\Docs\\身体阴影配方.md` 的数学（dot(N,L) → MapRange →
   阴影色相乘 → Emission），但以「阴影层」的形式叠在现有着色上，而不是
   重建整条材质链，所以不会覆盖高光、描边、Alpha 等原有表现。
3. 脸部 SDF 阴影按 SDF_GUI_步骤.md 的解码规则在着色器里现场算：
   progress = |atan2(sin(hy+ar-az-os), cos(...))| / pi，取 R/G 通道由左右符号决定，
   B>0.5 当覆盖遮罩。头部朝向用一个简单表达式 driver 直接取骨骼旋转，不依赖
   「自动运行 Python 脚本」。
"""

import json
import math

from mathutils import Matrix

import bpy

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

BODY_GROUP = "GSB_BodyShadow"
OVERLAY_GROUP = "GSB_Overlay"

N_BODY = "GSB_BodyShadow"
N_FACE = "GSB_FaceMask"
N_OVERLAY = "GSB_Overlay"

BACKUP_KEY = "gsb_toon_backup"
MMT_BACKUP_KEY = "gsb_mmt_backup"

PI = math.pi

EDGE_HINTS = ("mmd_edge", "MMDEdge", "mmd_tools_rigid")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _sock(inputs_or_outputs, sock_type, index):
    pool = [s for s in inputs_or_outputs if s.type == sock_type]
    return pool[index] if index < len(pool) else None


def mix_rgba(tree, blend, factor=1.0, label="", loc=(0, 0)):
    """新建颜色混合节点，返回 (节点, Fac, A, B, 输出)。"""
    n = tree.nodes.new("ShaderNodeMix")
    n.data_type = "RGBA"
    n.blend_type = blend
    n.label = label
    n.location = loc
    fac = _sock(n.inputs, "VALUE", 0)
    if fac is not None:
        fac.default_value = float(factor)
    a = _sock(n.inputs, "RGBA", 0)
    b = _sock(n.inputs, "RGBA", 1)
    out = _sock(n.outputs, "RGBA", 0)
    _tag(n)
    return n, fac, a, b, out


def mix_float(tree, factor=0.5, label="", loc=(0, 0)):
    """新建浮点混合节点，返回 (节点, Fac, A, B, 输出)。"""
    n = tree.nodes.new("ShaderNodeMix")
    n.data_type = "FLOAT"
    n.label = label
    n.location = loc
    fac = _sock(n.inputs, "VALUE", 0)
    if fac is not None:
        fac.default_value = float(factor)
    a = _sock(n.inputs, "VALUE", 1)
    b = _sock(n.inputs, "VALUE", 2)
    out = _sock(n.outputs, "VALUE", 0)
    _tag(n)
    return n, fac, a, b, out


def math_node(tree, op, label="", loc=(0, 0), v0=None, v1=None, clamp=False):
    n = tree.nodes.new("ShaderNodeMath")
    n.operation = op
    n.label = label
    n.location = loc
    n.use_clamp = clamp
    if v0 is not None:
        n.inputs[0].default_value = float(v0)
    if v1 is not None:
        n.inputs[1].default_value = float(v1)
    _tag(n)
    return n


def map_range(tree, label="", loc=(0, 0), fmin=0.0, fmax=1.0, tmin=0.0, tmax=1.0,
              clamp=True):
    n = tree.nodes.new("ShaderNodeMapRange")
    n.label = label
    n.location = loc
    n.clamp = clamp
    n.interpolation_type = "LINEAR"
    try:
        n.data_type = "FLOAT"
    except Exception:
        pass
    n.inputs["From Min"].default_value = float(fmin)
    n.inputs["From Max"].default_value = float(fmax)
    n.inputs["To Min"].default_value = float(tmin)
    n.inputs["To Max"].default_value = float(tmax)
    _tag(n)
    return n


def _add_socket(ng, name, in_out, stype, default=None, lo=None, hi=None):
    s = ng.interface.new_socket(name, in_out=in_out, socket_type=stype)
    if default is not None and hasattr(s, "default_value"):
        try:
            s.default_value = default
        except Exception:
            pass
    if lo is not None and hasattr(s, "min_value"):
        try:
            s.min_value = lo
        except Exception:
            pass
    if hi is not None and hasattr(s, "max_value"):
        try:
            s.max_value = hi
        except Exception:
            pass
    return s


# ---------------------------------------------------------------------------
# 节点组：身体阴影层
# ---------------------------------------------------------------------------

BODY_SOCKETS = (
    # (名字, 类型, 默认值, 最小, 最大)
    ("着色", "NodeSocketShader", None, None, None),
    ("底色", "NodeSocketColor", (1.0, 1.0, 1.0, 1.0), None, None),
    ("方向", "NodeSocketVector", (0.0, -0.92, 0.38), None, None),
    ("软硬", "NodeSocketFloat", 0.06, 0.002, 1.0),
    ("阴影色", "NodeSocketColor", (0.70, 0.66, 0.80, 1.0), None, None),
    ("深浅", "NodeSocketFloat", 0.55, 0.0, 1.0),
    ("强度", "NodeSocketFloat", 1.0, 0.0, 1.0),
    ("边缘光", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("AO", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("透明", "NodeSocketFloat", 1.0, 0.0, 1.0),
)


def _fill_sockets(ng, sockets):
    """着色 既作输入（原来的着色）又作输出（叠加后的着色）。"""
    shader = None
    for name, stype, default, lo, hi in sockets:
        if name == "着色":
            shader = stype
            break
    _add_socket(ng, "着色", "INPUT", shader)
    for name, stype, default, lo, hi in sockets:
        if name == "着色":
            continue
        _add_socket(ng, name, "INPUT", stype, default, lo, hi)
    _add_socket(ng, "着色", "OUTPUT", shader)


BODY_GROUP_VER = 3


def build_body_group():
    ng = bpy.data.node_groups.get(BODY_GROUP)
    if ng is not None and ng.get("gsb_ver") == BODY_GROUP_VER:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(BODY_GROUP, "ShaderNodeTree")
        _fill_sockets(ng, BODY_SOCKETS)
    elif not ng.nodes:
        _fill_sockets(ng, BODY_SOCKETS)
    else:
        # 组还在被材质引用，不能删 datablock —— 就地清空重建
        ng.nodes.clear()
        ng["gsb_ver"] = 0

    tree = ng
    gi = tree.nodes.new("NodeGroupInput")
    gi.location = (-1500, 0)
    go = tree.nodes.new("NodeGroupOutput")
    go.location = (900, 0)

    # dot(N, L)
    geo = tree.nodes.new("ShaderNodeNewGeometry")
    geo.location = (-1500, -420)
    dot = tree.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    dot.label = "法线·方向"
    dot.location = (-1300, -420)
    tree.links.new(geo.outputs["Normal"], dot.inputs[0])
    tree.links.new(gi.outputs["方向"], dot.inputs[1])

    # 阴影遮罩：dot 低 → 1
    rng = map_range(tree, "阴影分界", (-1100, -420), fmin=0.0, fmax=1.0,
                    tmin=1.0, tmax=0.0)
    tree.links.new(dot.outputs["Value"], rng.inputs["Value"])
    tree.links.new(gi.outputs["软硬"], rng.inputs["From Max"])

    # 阴影色 = mix(白, 阴影色, 深浅)
    tint = mix_rgba(tree, "MIX", 0.5, "阴影色浓度", (-1100, -700))
    tree.links.new(gi.outputs["深浅"], tint[1])
    tint[2].default_value = (1.0, 1.0, 1.0, 1.0)
    tree.links.new(gi.outputs["阴影色"], tint[3])

    # shd = 底色 * tint
    shd = mix_rgba(tree, "MULTIPLY", 1.0, "阴影基色", (-900, -560))
    tree.links.new(gi.outputs["底色"], shd[2])
    tree.links.new(tint[4], shd[3])

    # AO（EEVEE / Cycles 才有，拿不到就跳过）
    ao_socket = None
    try:
        ao = tree.nodes.new("ShaderNodeAmbientOcclusion")
        ao.location = (-900, -900)
        ao.inputs["Distance"].default_value = 0.08
        ao_mix = mix_rgba(tree, "MIX", 0.0, "AO", (-700, -900))
        ao_mix[2].default_value = (1.0, 1.0, 1.0, 1.0)
        tree.links.new(ao.outputs["Color"], ao_mix[3])
        tree.links.new(gi.outputs["AO"], ao_mix[1])
        ao_shd = mix_rgba(tree, "MULTIPLY", 1.0, "× AO", (-540, -720))
        tree.links.new(shd[4], ao_shd[2])
        tree.links.new(ao_mix[4], ao_shd[3])
        ao_socket = ao_shd[4]
    except Exception:
        ao_socket = shd[4]

    # 边缘光强度：Facing^2.5 × 边缘光（真正的方向在最后按受光侧挑选）
    lw = tree.nodes.new("ShaderNodeLayerWeight")
    lw.location = (-900, -1100)
    lw.inputs["Blend"].default_value = 0.5
    pw = math_node(tree, "POWER", "Facing^2.5", (-700, -1100), v1=2.5)
    tree.links.new(lw.outputs["Facing"], pw.inputs[0])
    rim_amt = math_node(tree, "MULTIPLY", "× 边缘光", (-540, -1100))
    tree.links.new(pw.outputs[0], rim_amt.inputs[0])
    tree.links.new(gi.outputs["边缘光"], rim_amt.inputs[1])

    # 自发光（阴影色）
    em = tree.nodes.new("ShaderNodeEmission")
    em.location = (-80, -700)
    em.inputs["Strength"].default_value = 1.0
    tree.links.new(ao_socket, em.inputs["Color"])

    # 依据底色 Alpha 让阴影层跟随透明
    ainv = math_node(tree, "SUBTRACT", "1-透明", (-80, -900), v0=1.0)
    tree.links.new(gi.outputs["透明"], ainv.inputs[1])
    tr = tree.nodes.new("ShaderNodeBsdfTransparent")
    tr.location = (120, -900)
    ms_alpha = tree.nodes.new("ShaderNodeMixShader")
    ms_alpha.location = (320, -800)
    tree.links.new(ainv.outputs[0], ms_alpha.inputs[0])
    tree.links.new(em.outputs[0], ms_alpha.inputs[1])
    tree.links.new(tr.outputs[0], ms_alpha.inputs[2])

    # mask × 强度
    fac = math_node(tree, "MULTIPLY", "× 强度", (-300, -420))
    tree.links.new(rng.outputs["Result"], fac.inputs[0])
    tree.links.new(gi.outputs["强度"], fac.inputs[1])

    ms = tree.nodes.new("ShaderNodeMixShader")
    ms.location = (560, 0)
    tree.links.new(fac.outputs[0], ms.inputs[0])
    tree.links.new(gi.outputs["着色"], ms.inputs[1])
    tree.links.new(ms_alpha.outputs[0], ms.inputs[2])

    # 边缘光加在「受光侧」：× (1 - 阴影强度) × (1 - 透明)
    lit = math_node(tree, "SUBTRACT", "受光侧", (100, -1100), v0=1.0)
    tree.links.new(fac.outputs[0], lit.inputs[1])
    rim_lit = math_node(tree, "MULTIPLY", "受光侧边缘光", (260, -1100))
    tree.links.new(lit.outputs[0], rim_lit.inputs[0])
    tree.links.new(rim_amt.outputs[0], rim_lit.inputs[1])
    rim_a = math_node(tree, "MULTIPLY", "边缘光×alpha", (420, -1100))
    tree.links.new(rim_lit.outputs[0], rim_a.inputs[0])
    tree.links.new(gi.outputs["透明"], rim_a.inputs[1])
    rim_em = tree.nodes.new("ShaderNodeEmission")
    rim_em.location = (580, -1100)
    rim_em.label = "边缘光"
    rim_em.inputs["Color"].default_value = (1.0, 0.96, 0.90, 1.0)
    tree.links.new(rim_a.outputs[0], rim_em.inputs["Strength"])
    add = tree.nodes.new("ShaderNodeAddShader")
    add.location = (760, -200)
    tree.links.new(ms.outputs[0], add.inputs[0])
    tree.links.new(rim_em.outputs[0], add.inputs[1])
    tree.links.new(add.outputs[0], go.inputs["着色"])
    ng["gsb_ver"] = BODY_GROUP_VER
    return ng


# ---------------------------------------------------------------------------
# 节点组：通用阴影叠加层（脸部用）
# ---------------------------------------------------------------------------

OVERLAY_SOCKETS = (
    ("着色", "NodeSocketShader", None, None, None),
    ("底色", "NodeSocketColor", (1.0, 1.0, 1.0, 1.0), None, None),
    ("遮罩", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("阴影色", "NodeSocketColor", (0.72, 0.62, 0.78, 1.0), None, None),
    ("深浅", "NodeSocketFloat", 0.5, 0.0, 1.0),
    ("强度", "NodeSocketFloat", 1.0, 0.0, 1.0),
    ("透明", "NodeSocketFloat", 1.0, 0.0, 1.0),
)


def build_overlay_group():
    ng = bpy.data.node_groups.get(OVERLAY_GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(OVERLAY_GROUP, "ShaderNodeTree")
    _fill_sockets(ng, OVERLAY_SOCKETS)

    tree = ng
    gi = tree.nodes.new("NodeGroupInput")
    gi.location = (-900, 0)
    go = tree.nodes.new("NodeGroupOutput")
    go.location = (600, 0)

    tint = mix_rgba(tree, "MIX", 0.5, "阴影色浓度", (-700, -240))
    tree.links.new(gi.outputs["深浅"], tint[1])
    tint[2].default_value = (1.0, 1.0, 1.0, 1.0)
    tree.links.new(gi.outputs["阴影色"], tint[3])

    shd = mix_rgba(tree, "MULTIPLY", 1.0, "阴影基色", (-500, -160))
    tree.links.new(gi.outputs["底色"], shd[2])
    tree.links.new(tint[4], shd[3])

    em = tree.nodes.new("ShaderNodeEmission")
    em.location = (-280, -160)
    em.inputs["Strength"].default_value = 1.0
    tree.links.new(shd[4], em.inputs["Color"])

    ainv = math_node(tree, "SUBTRACT", "1-透明", (-280, -380), v0=1.0)
    tree.links.new(gi.outputs["透明"], ainv.inputs[1])
    tr = tree.nodes.new("ShaderNodeBsdfTransparent")
    tr.location = (-100, -380)
    ms_alpha = tree.nodes.new("ShaderNodeMixShader")
    ms_alpha.location = (100, -300)
    tree.links.new(ainv.outputs[0], ms_alpha.inputs[0])
    tree.links.new(em.outputs[0], ms_alpha.inputs[1])
    tree.links.new(tr.outputs[0], ms_alpha.inputs[2])

    fac = math_node(tree, "MULTIPLY", "遮罩×强度", (100, 120))
    tree.links.new(gi.outputs["遮罩"], fac.inputs[0])
    tree.links.new(gi.outputs["强度"], fac.inputs[1])

    ms = tree.nodes.new("ShaderNodeMixShader")
    ms.location = (380, 40)
    tree.links.new(fac.outputs[0], ms.inputs[0])
    tree.links.new(gi.outputs["着色"], ms.inputs[1])
    tree.links.new(ms_alpha.outputs[0], ms.inputs[2])
    tree.links.new(ms.outputs[0], go.inputs["着色"])
    return ng


# ---------------------------------------------------------------------------
# 材质识别
# ---------------------------------------------------------------------------

def is_edge_material(mat):
    name = (mat.name or "").lower()
    for hint in EDGE_HINTS:
        if hint.lower() in name:
            return True
    if not mat.use_nodes or mat.node_tree is None:
        return False
    for n in mat.node_tree.nodes:
        if n.type == "GROUP" and n.node_tree and "MMDEdge" in n.node_tree.name:
            return True
    return False


def usable_material(mat):
    if mat is None:
        return False
    if is_edge_material(mat):
        return False
    try:
        if not mat.use_nodes:
            return False
    except Exception:
        pass
    return mat.node_tree is not None


def toon_nodes(mat):
    """[(节点, 'bv'|'mmt')]，只看材质树里直接挂着的卡渲组节点。"""
    found = []
    if not usable_material(mat):
        return found
    for n in mat.node_tree.nodes:
        if n.type != "GROUP" or n.node_tree is None:
            continue
        name = n.node_tree.name
        if name.startswith("BVToon_Shading"):
            found.append((n, "bv"))
        elif name.startswith("MikuMikuToon_Shading"):
            found.append((n, "mmt"))
    return found


def classify(mat):
    kinds = {k for _, k in toon_nodes(mat)}
    if "bv" in kinds:
        return "bv"
    if "mmt" in kinds:
        return "mmt"
    return "plain"


def find_output(tree):
    for n in tree.nodes:
        if n.type == "OUTPUT_MATERIAL" and n.is_active_output:
            return n
    for n in tree.nodes:
        if n.type == "OUTPUT_MATERIAL":
            return n
    return None


def base_tex_node(mat):
    """找材质的底色贴图节点（BVToon 的 bv_base_tex / MMD 的 Diffuse 图）。"""
    if not usable_material(mat):
        return None
    tree = mat.node_tree
    cands = []
    for n in tree.nodes:
        if n.type != "TEX_IMAGE" or n.image is None:
            continue
        text = "%s %s" % (n.label or "", n.name)
        score = 0
        if any(k in text for k in ("底色", "Base", "base", "Diffuse", "diffuse")):
            score += 2
        img = (n.image.name or "").lower()
        if "diffuse" in img or "base" in img:
            score += 1
        if "toon" in img or "ramp" in img or "spa" in img:
            score -= 3
        cands.append((score, n))
    cands = [(s, n) for s, n in cands if s >= 0]
    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    return cands[0][1]


def base_color_socket(mat):
    node = base_tex_node(mat)
    if node is not None:
        return node.outputs["Color"]
    for n, kind in toon_nodes(mat):
        socket = n.outputs.get("颜色" if kind == "bv" else "Color")
        if socket is not None:
            return socket
    if usable_material(mat):
        for n in mat.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image is not None:
                return n.outputs["Color"]
    return None


def base_alpha_socket(mat):
    node = base_tex_node(mat)
    if node is not None:
        return node.outputs["Alpha"]
    return None


def base_uv_socket(mat):
    node = base_tex_node(mat)
    if node is not None and node.inputs["Vector"].links:
        return node.inputs["Vector"].links[0].from_socket
    return None


# ---------------------------------------------------------------------------
# 插入 / 移除
# ---------------------------------------------------------------------------

def _tag(node):
    node["gsb"] = 1
    return node


def _is_ours(node):
    return bool(node.get("gsb"))


def remove_our_nodes(mat):
    """删掉本插件插进去的节点，并把线接回去。"""
    if not usable_material(mat):
        return False
    tree = mat.node_tree
    ours = [n for n in tree.nodes if _is_ours(n)]
    if not ours:
        return False
    for node in ours:
        if node.name not in tree.nodes:
            continue
        src = None
        for inp in node.inputs:
            if inp.type == "SHADER" and inp.links:
                src = inp.links[0].from_socket
                break
        if src is None:
            for inp in node.inputs:
                if inp.links:
                    src = inp.links[0].from_socket
                    break
        outgoing = []
        for link in list(tree.links):
            if link.from_node == node:
                outgoing.append(link.to_socket)
        for to_socket in outgoing:
            if src is not None:
                tree.links.new(src, to_socket)
        tree.nodes.remove(node)
    return True


def surface_source(mat):
    out = find_output(mat.node_tree)
    if out is None:
        return None, None
    surfaced = out.inputs.get("Surface")
    if surfaced is None or not surfaced.links:
        return out, None
    return out, surfaced.links[0].from_socket


def insert_layer(mat, group_tree, name, label):
    """在 卡渲输shader → 材质输出 之间插一个组节点，返回节点。"""
    tree = mat.node_tree
    out, src = surface_source(mat)
    if out is None:
        return None
    node = tree.nodes.new("ShaderNodeGroup")
    node.node_tree = group_tree
    node.name = name
    node.label = label
    _tag(node)
    node.location = (out.location.x - 260, out.location.y - 260 - 120 * (1 if "Face" in name else 0))
    surfaced = out.inputs.get("Surface")
    if src is not None:
        tree.links.new(src, node.inputs["着色"])
    tree.links.new(node.outputs["着色"], surfaced)
    return node


# ---------------------------------------------------------------------------
# 同步参数
# ---------------------------------------------------------------------------

def direction_from_angles(az_deg, el_deg):
    az = math.radians(az_deg)
    el = math.radians(el_deg)
    return (math.sin(az) * math.cos(el),
            -math.cos(az) * math.cos(el),
            math.sin(el))


def body_node_of(mat):
    if not usable_material(mat):
        return None
    node = mat.node_tree.nodes.get(N_BODY)
    return node if node is not None and node.type == "GROUP" else None


def overlay_node_of(mat):
    if not usable_material(mat):
        return None
    node = mat.node_tree.nodes.get(N_OVERLAY)
    return node if node is not None and node.type == "GROUP" else None


def sync_body_node(node, ctx):
    ins = node.inputs
    ins["方向"].default_value = direction_from_angles(ctx.body_az, ctx.body_el)
    ins["软硬"].default_value = max(0.002, ctx.body_soft)
    ins["阴影色"].default_value = tuple(ctx.body_color)
    ins["深浅"].default_value = ctx.body_depth
    ins["强度"].default_value = ctx.body_strength
    ins["边缘光"].default_value = ctx.body_rim
    ins["AO"].default_value = ctx.body_ao


def sync_overlay_node(node, ctx):
    ins = node.inputs
    ins["阴影色"].default_value = tuple(ctx.face_color)
    ins["深浅"].default_value = ctx.face_depth
    ins["强度"].default_value = ctx.face_strength
    yaw = face_light_azimuth(ctx)
    _write_value(node.id_data, N_FACE + ".az", math.radians(yaw))
    _write_value(node.id_data, N_FACE + ".os", math.radians(ctx.head_offset))
    _write_value(node.id_data, N_FACE + ".flip", 1.0 if ctx.face_flip else 0.0)


def _write_value(tree, name, value):
    node = tree.nodes.get(name)
    if node is not None:
        node.outputs[0].default_value = float(value)


def face_light_azimuth(ctx):
    if ctx.face_follow_body:
        return ctx.body_az + ctx.face_az_offset
    return ctx.face_az


# ---------------------------------------------------------------------------
# 脸部遮罩（建在材质树里）
# ---------------------------------------------------------------------------

def build_face_mask(mat, ctx):
    """建脸部遮罩节点，返回 (遮罩 socket, 需要清理的节点列表)。"""
    tree = mat.node_tree
    for n in [n for n in tree.nodes if n.name.startswith(N_FACE)]:
        tree.nodes.remove(n)

    x0, y0 = -1500, 600
    made = []

    yaw = tree.nodes.new("ShaderNodeValue")
    yaw.name = N_FACE + ".yaw"
    yaw.label = "头部朝向 (driver)"
    yaw.location = (x0, y0)
    _tag(yaw)
    made.append(yaw)

    az = tree.nodes.new("ShaderNodeValue")
    az.name = N_FACE + ".az"
    az.label = "脸部光方位"
    az.location = (x0, y0 - 120)
    _tag(az)
    made.append(az)

    off = tree.nodes.new("ShaderNodeValue")
    off.name = N_FACE + ".os"
    off.label = "头部偏移"
    off.location = (x0, y0 - 240)
    _tag(off)
    made.append(off)

    d1 = math_node(tree, "SUBTRACT", "朝向-方位", (x0 + 200, y0 - 60))
    tree.links.new(yaw.outputs[0], d1.inputs[0])
    tree.links.new(az.outputs[0], d1.inputs[1])
    d2 = math_node(tree, "SUBTRACT", "- 偏移", (x0 + 360, y0 - 120))
    tree.links.new(d1.outputs[0], d2.inputs[0])
    tree.links.new(off.outputs[0], d2.inputs[1])
    made += [d1, d2]

    sin_n = math_node(tree, "SINE", "sin", (x0 + 520, y0 - 40))
    cos_n = math_node(tree, "COSINE", "cos", (x0 + 520, y0 - 160))
    tree.links.new(d2.outputs[0], sin_n.inputs[0])
    tree.links.new(d2.outputs[0], cos_n.inputs[0])
    ang = math_node(tree, "ARCTAN2", "归一化角", (x0 + 680, y0 - 100))
    tree.links.new(sin_n.outputs[0], ang.inputs[0])
    tree.links.new(cos_n.outputs[0], ang.inputs[1])
    made += [sin_n, cos_n, ang]

    absn = math_node(tree, "ABSOLUTE", "|角|", (x0 + 840, y0 - 100))
    tree.links.new(ang.outputs[0], absn.inputs[0])
    prog = math_node(tree, "DIVIDE", "progress", (x0 + 1000, y0 - 100), v1=PI)
    tree.links.new(absn.outputs[0], prog.inputs[0])
    side = math_node(tree, "GREATER_THAN", "侧向", (x0 + 840, y0 - 240), v1=0.0)
    tree.links.new(sin_n.outputs[0], side.inputs[0])
    flip = tree.nodes.new("ShaderNodeValue")
    flip.name = N_FACE + ".flip"
    flip.label = "左右互换"
    flip.location = (x0 + 840, y0 - 360)
    _tag(flip)
    made.append(flip)
    nside = math_node(tree, "SUBTRACT", "1-侧向", (x0 + 1000, y0 - 280), v1=1.0)
    tree.links.new(side.outputs[0], nside.inputs[0])
    swap = mix_float(tree, 0.0, "左右互换", (x0 + 1000, y0 - 400))
    tree.links.new(flip.outputs[0], swap[1])
    tree.links.new(side.outputs[0], swap[2])
    tree.links.new(nside.outputs[0], swap[3])
    made += [absn, prog, side, nside, swap[0]]

    # SDF 采样
    sdf = tree.nodes.new("ShaderNodeTexImage")
    sdf.name = N_FACE + ".sdf"
    sdf.label = "SDF"
    sdf.location = (x0, y0 - 480)
    sdf.extension = "EXTEND"
    sdf.interpolation = "Linear"
    sdf.image = ctx.face_sdf
    _tag(sdf)
    made.append(sdf)
    uv = base_uv_socket(mat)
    if uv is not None:
        tree.links.new(uv, sdf.inputs["Vector"])

    sep = tree.nodes.new("ShaderNodeSeparateColor")
    sep.mode = "RGB"
    sep.location = (x0 + 260, y0 - 480)
    tree.links.new(sdf.outputs["Color"], sep.inputs["Color"])
    _tag(sep)
    made.append(sep)

    # 约定（Anime SDF Gen / SDF_GUI_步骤.md）：R = 光在**人物左侧**时的阈值曲线，
    # G = 光在**人物右侧**时的阈值曲线。侧向 side = sin(头朝向 - 光方位) > 0
    # 表示光在人物右侧 → 取 G；否则取 R。
    pick = mix_float(tree, 0.0, "取 R/G", (x0 + 420, y0 - 500))
    tree.links.new(swap[4], pick[1])
    tree.links.new(sep.outputs["Red"], pick[2])
    tree.links.new(sep.outputs["Green"], pick[3])
    made.append(pick[0])

    gate = math_node(tree, "GREATER_THAN", "覆盖 B>0.5", (x0 + 420, y0 - 720), v1=0.5)
    tree.links.new(sep.outputs["Blue"], gate.inputs[0])
    made.append(gate)

    half = math_node(tree, "MULTIPLY", "柔化/2", (x0 + 580, y0 - 620), v1=0.5)
    tree.links.new(pick[4], half.inputs[0])
    half.inputs[1].default_value = max(0.001, ctx.face_soft) * 0.5
    fmin = math_node(tree, "SUBTRACT", "T-柔化/2", (x0 + 740, y0 - 600))
    tree.links.new(pick[4], fmin.inputs[0])
    tree.links.new(half.outputs[0], fmin.inputs[1])
    fmax = math_node(tree, "ADD", "T+柔化/2", (x0 + 740, y0 - 720))
    tree.links.new(pick[4], fmax.inputs[0])
    tree.links.new(half.outputs[0], fmax.inputs[1])
    made += [half, fmin, fmax]

    mr = map_range(tree, "progress 对阈值", (x0 + 900, y0 - 620))
    tree.links.new(prog.outputs[0], mr.inputs["Value"])
    tree.links.new(fmin.outputs[0], mr.inputs["From Min"])
    tree.links.new(fmax.outputs[0], mr.inputs["From Max"])
    made.append(mr)

    # T == 0 表示「这一块永远是暗部」（SDF_GUI_步骤.md 第 5 节）
    t0 = math_node(tree, "LESS_THAN", "T=0 → 恒暗", (x0 + 900, y0 - 780), v1=0.001)
    tree.links.new(pick[4], t0.inputs[0])
    always = math_node(tree, "MAXIMUM", "合并", (x0 + 1060, y0 - 700))
    tree.links.new(mr.outputs["Result"], always.inputs[0])
    tree.links.new(t0.outputs[0], always.inputs[1])
    made += [t0, always]

    masked = math_node(tree, "MULTIPLY", "× 覆盖", (x0 + 1220, y0 - 620))
    tree.links.new(always.outputs[0], masked.inputs[0])
    tree.links.new(gate.outputs[0], masked.inputs[1])
    made.append(masked)

    return masked.outputs[0], made


HEAD_REF_NAME = "GSB_HeadRef"


def ensure_head_ref(arm_obj, bone_name):
    """挂一个空物体到头部骨骼上，把「人物整体朝向」也带进来。

    空物体的世界旋转在创建时被对齐到骨架物体自身的旋转，
    之后无论转物体、转 全ての親 / センター、还是转头骨骼，
    读它的 ROT_Z(WORLD) 都是干净的 yaw（没有万向节问题）。
    """
    if arm_obj is None:
        return None
    if bone_name not in arm_obj.pose.bones:
        return None
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is None or ref.type != "EMPTY":
        ref = bpy.data.objects.new(HEAD_REF_NAME, None)
        ref.empty_display_type = "PLAIN_AXES"
        ref.empty_display_size = 0.06
        coll = arm_obj.users_collection[0] if arm_obj.users_collection else None
        (coll or bpy.context.scene.collection).objects.link(ref)
    ref.hide_render = True
    stale = (ref.parent != arm_obj or ref.parent_type != "BONE"
             or ref.parent_bone != bone_name
             or ref.get("gsb_ref_bone") != bone_name)
    if stale:
        # 只在真的不对时才重挂，重复赋值 parent_bone 会把世界矩阵挪掉
        ref.parent = arm_obj
        ref.parent_type = "BONE"
        ref.parent_bone = bone_name
        bpy.context.view_layer.update()
        # 放在头部骨骼的世界位置上，朝向取单位矩阵（这样读 ROT_Z 不会碰上万向节）
        pbone = arm_obj.pose.bones[bone_name]
        head_pos = (arm_obj.matrix_world @ pbone.matrix).to_translation()
        m = Matrix.Identity(4)
        m.translation = head_pos
        ref.matrix_world = m
        ref["gsb_ref_bone"] = bone_name
    return ref


def head_ref_ok(arm_obj, bone_name):
    """GSB_HeadRef 是否真的挂在头部骨骼上（挂错了就不会跟着人物转）。"""
    if arm_obj is None or bone_name not in arm_obj.pose.bones:
        return False
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is None or ref.type != "EMPTY":
        return False
    return (ref.parent == arm_obj
            and ref.parent_type == "BONE"
            and ref.parent_bone == bone_name
            and ref.get("gsb_ref_bone") == bone_name)


def build_head_driver(mat, arm_obj, bone_name, follow_object=True):
    """给 N_FACE.yaw 挂 driver。

    follow_object=True：读 GSB_HeadRef 空物体的世界 ROT_Z，
    人物整体旋转（物体或根骨骼）都会带动脸部阴影。
    False：只读头骨骼自身的局部 Y 旋转，转人物时脸部阴影不动。
    """
    tree = mat.node_tree
    node = tree.nodes.get(N_FACE + ".yaw")
    if node is None:
        return False
    socket = node.outputs[0]
    try:
        socket.driver_remove("default_value")
    except Exception:
        pass
    if arm_obj is None:
        return False
    try:
        fc = socket.driver_add("default_value")
    except Exception:
        return False
    drv = fc.driver
    drv.type = "SCRIPTED"
    while len(drv.variables):
        drv.variables.remove(drv.variables[0])
    ref = ensure_head_ref(arm_obj, bone_name) if follow_object else None
    if ref is not None:
        v = drv.variables.new()
        v.name = "hr"
        v.type = "TRANSFORMS"
        t = v.targets[0]
        t.id = ref
        t.transform_type = "ROT_Z"
        t.transform_space = "WORLD_SPACE"
        drv.expression = "hr"
    else:
        v = drv.variables.new()
        v.name = "hy"
        v.type = "TRANSFORMS"
        t = v.targets[0]
        t.id = arm_obj
        t.bone_target = bone_name
        t.transform_type = "ROT_Y"
        t.transform_space = "LOCAL_SPACE"
        drv.expression = "hy"
    return drv.is_valid


def refresh_face_drivers(scene):
    """改了「跟随人物旋转」开关后，只重建脸部 yaw 的 driver。"""
    ctx = scene.gsb2
    arm = find_armature(scene, ctx.face_head_bone)
    if arm is None:
        return False
    for mat in face_materials(scene):
        build_head_driver(mat, arm, ctx.face_head_bone, ctx.face_follow_object)
    return True


# ---------------------------------------------------------------------------
# 卡渲参数接管
# ---------------------------------------------------------------------------

TAKEOVER_BV = ("渐变强度", "暗部深浅", "反差", "分界暖边")
TAKEOVER_MMT_SHADOW = "mmt_shadow_toon"


def takeover_toon(mat, enable):
    """把第三方卡渲自带的阴影压掉，避免双重阴影。可还原。"""
    if not usable_material(mat):
        return
    nodes = toon_nodes(mat)
    bv = [n for n, k in nodes if k == "bv"]
    if not bv:
        return
    if enable:
        if mat.get(BACKUP_KEY):
            return
        backup = {}
        for n in bv:
            entry = {}
            for key in TAKEOVER_BV:
                s = n.inputs.get(key)
                if s is not None and not s.links:
                    entry[key] = float(s.default_value)
                    s.default_value = 0.0
            backup[n.name] = entry
        mat[BACKUP_KEY] = json.dumps(backup, ensure_ascii=False)
    else:
        raw = mat.get(BACKUP_KEY)
        if not raw:
            return
        try:
            backup = json.loads(raw)
        except Exception:
            backup = {}
        for name, entry in backup.items():
            n = mat.node_tree.nodes.get(name)
            if n is None:
                continue
            for key, value in entry.items():
                s = n.inputs.get(key)
                if s is not None and not s.links:
                    s.default_value = value
        try:
            del mat[BACKUP_KEY]
        except Exception:
            pass


def takeover_mmt_scene(scene, enable):
    if not hasattr(scene, "mmt_shadow_toon"):
        return
    if enable:
        if scene.get(MMT_BACKUP_KEY) is None:
            scene[MMT_BACKUP_KEY] = bool(scene.mmt_shadow_toon)
        scene.mmt_shadow_toon = False
    else:
        if scene.get(MMT_BACKUP_KEY) is not None:
            scene.mmt_shadow_toon = bool(scene[MMT_BACKUP_KEY])
            try:
                del scene[MMT_BACKUP_KEY]
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 总应用
# ---------------------------------------------------------------------------

def face_materials(scene):
    """脸部材质列表，跳过 MMT 自动生成的备份材质（MMTBACKUP_*，网格上根本没用到）。"""
    out = []
    for item in scene.gsb2_face_mats:
        mat = item.mat
        if mat is None or mat.name.startswith("MMTBACKUP_"):
            continue
        out.append(mat)
    return out


def armature_of(obj):
    if obj is None:
        return None
    for m in obj.modifiers:
        if m.type == "ARMATURE" and m.object is not None:
            return m.object
    if obj.parent is not None and obj.parent.type == "ARMATURE":
        return obj.parent
    if obj.parent is not None and obj.parent.type == "EMPTY":
        for child in obj.parent.children:
            if child.type == "ARMATURE":
                return child
    return None


FACE_VER = 5


def apply_material(mat, ctx, want_body, want_face, arm_obj):
    """按需要给单个材质挂阴影层。返回 (body?, face?)。"""
    if not usable_material(mat):
        return False, False
    remove_our_nodes(mat)
    did_body = did_face = False

    if want_face and ctx.face_sdf is not None:
        ov = build_overlay_group()
        node = insert_layer(mat, ov, N_OVERLAY, "脸部阴影")
        if node is not None:
            col = base_color_socket(mat)
            if col is not None:
                mat.node_tree.links.new(col, node.inputs["底色"])
            alpha = base_alpha_socket(mat)
            if alpha is not None:
                mat.node_tree.links.new(alpha, node.inputs["透明"])
            socket, _ = build_face_mask(mat, ctx)
            mat.node_tree.links.new(socket, node.inputs["遮罩"])
            sync_overlay_node(node, ctx)
            build_head_driver(mat, arm_obj, ctx.face_head_bone,
                                ctx.face_follow_object)
            mat["gsb_face_ver"] = FACE_VER
            did_face = True

    if want_body:
        body = build_body_group()
        node = insert_layer(mat, body, N_BODY, "身体阴影")
        if node is not None:
            col = base_color_socket(mat)
            if col is not None:
                mat.node_tree.links.new(col, node.inputs["底色"])
            alpha = base_alpha_socket(mat)
            if alpha is not None:
                mat.node_tree.links.new(alpha, node.inputs["透明"])
            sync_body_node(node, ctx)
            did_body = True

    takeover_toon(mat, bool(ctx.takeover) and (did_body or did_face))
    return did_body, did_face


def targets_from_selection(context):
    objs = [o for o in context.selected_objects if o.type == "MESH"]
    if objs:
        return objs
    arms = [o for o in context.selected_objects if o.type == "ARMATURE"]
    if not arms:
        obj = context.active_object
        if obj is not None and obj.type == "ARMATURE":
            arms = [obj]
    out = []
    for arm in arms:
        rigged = []
        for ob in bpy.data.objects:
            if ob.type != "MESH":
                continue
            for mod in ob.modifiers:
                if mod.type == "ARMATURE" and mod.object == arm:
                    rigged.append(ob)
                    break
        if rigged:
            for ob in rigged:
                if ob not in out:
                    out.append(ob)
        else:
            for child in arm.children:
                if child.type == "MESH" and child not in out:
                    out.append(child)
    return out


def materials_of(objs):
    mats = []
    seen = set()
    for obj in objs:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or mat.name in seen:
                continue
            seen.add(mat.name)
            mats.append(mat)
    return mats


def yaw_driver(mat):
    """取 N_FACE.yaw 上挂的 driver（没有就返回 None）。"""
    ad = mat.node_tree.animation_data
    if ad is None:
        return None
    path = 'nodes["%s.yaw"].outputs[0].default_value' % N_FACE
    for fc in ad.drivers:
        if fc.data_path == path:
            return fc.driver
    return None


def yaw_driver_ok(drv, follow_object, arm_obj=None, bone_name=None):
    """不光看变量名，还要看它到底指到哪个物体上。

    旧版本可能把 driver 指到一个已被改名的空物体（GSB_HeadRef.001 之类），
    名字对、值却永远不变 —— 表现就是「脸部阴影定在脸上」。
    """
    if drv is None:
        return False
    if follow_object:
        ref = bpy.data.objects.get(HEAD_REF_NAME)
        if ref is None:
            return False
        for v in drv.variables:
            if v.name == "hr" and v.type == "TRANSFORMS":
                t = v.targets[0]
                if (t.id == ref and t.transform_type == "ROT_Z"
                        and t.transform_space == "WORLD_SPACE"):
                    return True
        return False
    for v in drv.variables:
        if v.name == "hy" and v.type == "TRANSFORMS":
            t = v.targets[0]
            if (t.id == arm_obj and t.transform_type == "ROT_Y"
                    and t.transform_space == "LOCAL_SPACE"
                    and (not bone_name or t.bone_target == bone_name)):
                return True
    return False


def find_armature(scene, bone_name):
    for ob in scene.objects:
        if ob.type == "ARMATURE" and bone_name in ob.pose.bones:
            return ob
    return None


_SYNCING = False


def heal_face_layers(scene, ctx):
    """老版本建的脸部节点树 / driver 就地升级（不用用户手动重应用）。"""
    if ctx.face_sdf is None:
        return 0
    mats = [m for m in face_materials(scene) if usable_material(m)]
    if not mats:
        return 0
    arm = find_armature(scene, ctx.face_head_bone)
    fixed = 0
    # 跟随人物的锚点必须先挂对：旧版本可能留下一个没父级、停在原地的空物体
    ref_bad = bool(ctx.face_follow_object and arm is not None
                   and not head_ref_ok(arm, ctx.face_head_bone))
    if ref_bad:
        ensure_head_ref(arm, ctx.face_head_bone)
    for mat in mats:
        # 脸部材质一旦有了 SDF，就绝不能再挂身体那层（否则脸上两层阴影）
        if (ref_bad
                or body_node_of(mat) is not None
                or overlay_node_of(mat) is None
                or mat.get("gsb_face_ver") != FACE_VER):
            apply_material(mat, ctx, False, True, arm)
            fixed += 1
            continue
        if not yaw_driver_ok(yaw_driver(mat), ctx.face_follow_object,
                             arm, ctx.face_head_bone):
            build_head_driver(mat, arm, ctx.face_head_bone,
                              ctx.face_follow_object)
            fixed += 1
    return fixed


def sync_values(scene):
    """只把面板参数写进节点（不重建、不修补），每帧调用要够快。"""
    ctx = scene.gsb2
    for mat in bpy.data.materials:
        node = body_node_of(mat)
        if node is not None:
            sync_body_node(node, ctx)
        node = overlay_node_of(mat)
        if node is not None:
            sync_overlay_node(node, ctx)


def sync_all(scene):
    """把面板参数写进所有已经挂上去的节点。"""
    global _SYNCING
    ctx = scene.gsb2
    try:
        build_body_group()   # 版本不对就地重建（老的边缘光方向是反的）
    except Exception:
        pass
    sync_values(scene)
    if _SYNCING:
        return
    _SYNCING = True
    try:
        heal_face_layers(scene, ctx)
    finally:
        _SYNCING = False


def count_layers():
    body = face = 0
    for mat in bpy.data.materials:
        if body_node_of(mat) is not None:
            body += 1
        if overlay_node_of(mat) is not None:
            face += 1
    return body, face


def clear_all(scene):
    """还原所有材质与场景接管。"""
    count = 0
    for mat in bpy.data.materials:
        if remove_our_nodes(mat):
            count += 1
        takeover_toon(mat, False)
    takeover_mmt_scene(scene, False)
    return count


def register():
    # 节点组延迟到第一次应用时再建：插件可能在「打开文件」的过程中被启用，
    # 那时 bpy.data 是受限的（_RestrictData），不能新建 node_groups。
    pass


def unregister():
    for name in (BODY_GROUP, OVERLAY_GROUP):
        ng = bpy.data.node_groups.get(name)
        if ng is not None:
            ng.use_fake_user = False


def scan(scene):
    stats = {"bv": 0, "mmt": 0, "plain": 0, "edge": 0, "body": 0, "face": 0}
    face_mats = {m.name for m in face_materials(scene)}
    for mat in bpy.data.materials:
        if not mat.use_nodes:
            continue
        if is_edge_material(mat):
            stats["edge"] += 1
            continue
        stats[classify(mat)] += 1
        if body_node_of(mat) is not None:
            stats["body"] += 1
        if overlay_node_of(mat) is not None or mat.name in face_mats:
            stats["face"] += 1
    return stats
