"""MMS · MikuMikuShadow —— 节点组、材质接管、参数同步。

结构跟旧的 LDQ Penumbra 一样简单，只是换成两件事：
  · 身体阴影 = 真实光照方向上的双层分界（外层浅 / 内层深），不再依赖渐变贴图；
  · 脸部阴影 = 一张解析式烘焙出来的「阈值角」贴图（见 sdf_field / sdf_bake），
    在光照方位角空间里检索，所以转动光源时边线是等角的，不会被透视拉扁。
"""

import math

import bpy
from mathutils import Vector

BODY_GROUP = "MMS_BodyShadow"
OVERLAY_GROUP = "MMS_Overlay"
N_BODY = "MMS_BodyShadow"
N_FACE = "MMS_FaceMask"
N_OVERLAY = "MMS_Overlay"
N_LIT = "MMS_LitTint"
HEAD_REF_NAME = "MMS_HeadRef"

BODY_GROUP_VER = 5
OVERLAY_GROUP_VER = 3

IMAGE_PREFIX = "MMS_FaceSDF"

NODE_PREFIX = "MMS_"
TAG = "mms_node"

EDGE_HINTS = ("mmd_edge", "mmd_ton", "edgematerial", "描边", "outline")
EYE_HINTS = ("目", "瞳", "眼", "eye", "iris")
SKIP_HINTS = ("影", "shadow", "光照", "ライト")

FACE_HINTS = ("颜", "顔", "脸", "臉", "face", "kao")
_FACE_EXTRA = ("face", "head", "顔", "颜", "脸", "臉")
_FACE_NON = ("目", "瞳", "眉", "睫", "口", "舌", "齿", "歯", "髪", "发", "裙", "袜",
             "鞋", "饰", "影", "描边", "edge", "eye", "brow", "lash", "mouth", "teeth",
             "hair", "tongue")

TAKEOVER_BV = ("渐变强度", "暗部深浅", "反差", "分界暖边")
MMT_SHADOW_PROP = "mmt_shadow_toon"

PI = math.pi


# ---------------------------------------------------------------------------
# 基础节点小工具
# ---------------------------------------------------------------------------

def _sock(sockets, socket_type, index):
    typed = [s for s in sockets if s.type == socket_type]
    if typed and index < len(typed):
        return typed[index]
    return None


def mix_rgba(tree, blend="MIX", factor=1.0, label="", loc=(0, 0)):
    node = tree.nodes.new("ShaderNodeMix")
    node.data_type = "RGBA"
    node.blend_type = blend
    node.location = loc
    node.label = label
    _tag(node)
    factor_socket = _sock(node.inputs, "VALUE", 0)
    if factor_socket is not None:
        factor_socket.default_value = factor
    a = _sock(node.inputs, "RGBA", 0)
    b = _sock(node.inputs, "RGBA", 1)
    out = _sock(node.outputs, "RGBA", 0)
    if a is not None:
        a.default_value = (1.0, 1.0, 1.0, 1.0)
    return node, factor_socket, a, b, out


def mix_float(tree, factor=0.5, label="", loc=(0, 0)):
    node = tree.nodes.new("ShaderNodeMix")
    node.data_type = "FLOAT"
    node.location = loc
    node.label = label
    _tag(node)
    factor_socket = _sock(node.inputs, "VALUE", 0)
    if factor_socket is not None:
        factor_socket.default_value = factor
    a = _sock(node.inputs, "VALUE", 1)
    b = _sock(node.inputs, "VALUE", 2)
    out = _sock(node.outputs, "VALUE", 0)
    return node, factor_socket, a, b, out


def math_node(tree, op, label="", loc=(0, 0), v0=None, v1=None, clamp=False):
    node = tree.nodes.new("ShaderNodeMath")
    node.operation = op
    node.location = loc
    node.label = label
    node.use_clamp = clamp
    _tag(node)
    if v0 is not None:
        node.inputs[0].default_value = v0
    if v1 is not None:
        node.inputs[1].default_value = v1
    return node


def map_range(tree, label="", loc=(0, 0), fmin=0.0, fmax=1.0, tmin=0.0, tmax=1.0,
              clamp=True, interp="LINEAR"):
    node = tree.nodes.new("ShaderNodeMapRange")
    node.location = loc
    node.label = label
    try:
        node.interpolation_type = interp
        node.clamp = clamp
    except Exception:
        pass
    node.inputs["From Min"].default_value = float(fmin)
    node.inputs["From Max"].default_value = float(fmax)
    node.inputs["To Min"].default_value = float(tmin)
    node.inputs["To Max"].default_value = float(tmax)
    _tag(node)
    return node


def _tag(node):
    """占位：MMS 的节点全部以 NODE_PREFIX 开头，靠名字识别就够。"""
    return node


def _is_ours(node):
    """只靠名字判断 —— 绝不碰 node.get()/node.type，
    某些第三方着色器节点的 RNA 在 5.2 里读到就崩（EXCEPTION_ACCESS_VIOLATION）。"""
    try:
        return node.name.startswith(NODE_PREFIX)
    except Exception:
        return False


def _detach_node(tree, node):
    zone = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur is None or cur in zone:
            continue
        zone.append(cur)
        for socket in list(cur.inputs) + list(cur.outputs):
            for link in list(socket.links):
                other = link.from_node if link.to_node is cur else link.to_node
                if other is not None and _is_ours(other) and other not in zone:
                    stack.append(other)
    for cur in zone:
        for socket in list(cur.inputs) + list(cur.outputs):
            for link in list(socket.links):
                try:
                    tree.links.remove(link)
                except Exception:
                    pass
    for cur in zone:
        try:
            tree.nodes.remove(cur)
        except Exception:
            pass


def _tree_name(tree):
    """节点组名；Goo 工程里有非 UTF-8 的组名，直接比较会抛 UnicodeDecodeError。"""
    if tree is None:
        return ""
    try:
        return tree.name or ""
    except Exception:
        return ""


def _nodes(tree):
    """安全遍历节点：个别工程（Goo 的 shader blend）里有非 UTF-8 的节点，
    一读属性就抛 UnicodeDecodeError，坏节点直接跳过。"""
    try:
        items = list(tree.nodes)
    except Exception:
        return
    for node in items:
        try:
            node.type
        except Exception:
            continue
        yield node


def _outermost_source(tree):
    """沿「着色」口一路往里钻，跳过所有 MMS 节点，返回原始着色源。"""
    out = find_output(tree)
    if out is None or not out.inputs["Surface"].links:
        return out, None
    src = out.inputs["Surface"].links[0].from_socket
    for _ in range(16):
        if src is None or not _is_ours(src.node):
            break
        node = src.node
        nxt = None
        if "着色" in node.inputs and node.inputs["着色"].links:
            nxt = node.inputs["着色"].links[0].from_socket
        src = nxt
    return out, src


def remove_our_nodes(mat):
    """拆掉 MMS 的节点，并把原来的着色源接回材质输出。"""
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    tree = mat.node_tree
    _remove_lit_tint(tree)
    orig = mat.get("mms_lit_orig")
    if orig:
        node = tree.nodes.get(mat.get("mms_lit_node", ""))
        if node is not None:
            sock = node.inputs.get(mat.get("mms_lit_sock", ""))
            if sock is not None:
                try:
                    sock.default_value = tuple(orig)
                except Exception:
                    pass
        for key in ("mms_lit_orig", "mms_lit_node", "mms_lit_sock"):
            if key in mat:
                del mat[key]
    out, keep = _outermost_source(tree)
    ours = []
    for node in _nodes(tree):
        try:
            if _is_ours(node):
                ours.append(node)
        except Exception:
            continue
    for node in ours:
        try:
            for socket in list(node.inputs) + list(node.outputs):
                for link in list(socket.links):
                    tree.links.remove(link)
        except Exception:
            pass
    for node in ours:
        try:
            tree.nodes.remove(node)
        except Exception:
            pass
    if out is not None and not out.inputs["Surface"].links and keep is not None:
        try:
            tree.links.new(keep, out.inputs["Surface"])
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 材质识别 / 取口
# ---------------------------------------------------------------------------

def is_edge_material(mat):
    name = (mat.name or "").lower()
    for hint in EDGE_HINTS:
        if hint.lower() in name:
            return True
    if not mat.use_nodes or mat.node_tree is None:
        return False
    for n in _nodes(mat.node_tree):
        if n.type == "GROUP" and "MMDEdge" in _tree_name(n.node_tree):
            return True
    return False


BACKUP_PREFIX = "MMTBACKUP_"


def usable_material(mat):
    if mat is not None and mat.name.startswith(BACKUP_PREFIX):
        return False
    return (mat is not None and mat.node_tree is not None
            and not is_edge_material(mat))


def find_output(tree):
    for node in _nodes(tree):
        if node.type == "OUTPUT_MATERIAL" and node.is_active_output:
            return node
    for node in tree.nodes:
        if node.type == "OUTPUT_MATERIAL":
            return node
    return None


def base_tex_node(mat):
    tree = mat.node_tree
    for node in _nodes(tree):
        if node.type == "TEX_IMAGE" and node.image is not None:
            if node.image.colorspace_settings.name == "Non-Color":
                continue
            return node
    for node in tree.nodes:
        if node.type == "TEX_IMAGE":
            return node
    return None


def _upstream(socket):
    if socket is None or not socket.links:
        return None
    return socket.links[0].from_socket


def base_color_socket(mat):
    tree = mat.node_tree
    out = find_output(tree)
    if out is not None and out.inputs["Surface"].links:
        node = out.inputs["Surface"].links[0].from_node
        if node.type == "GROUP" and node.node_tree:
            for name in ("Base Color", "底色", "Color"):
                if name in node.inputs and node.inputs[name].links:
                    return node.inputs[name].links[0].from_socket
    for node in tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            sock = node.inputs["Base Color"]
            return sock.links[0].from_socket if sock.links else sock
    tex = base_tex_node(mat)
    if tex is not None:
        return tex.outputs["Color"]
    return None


def base_alpha_socket(mat):
    tree = mat.node_tree
    out = find_output(tree)
    if out is not None and out.inputs["Surface"].links:
        node = out.inputs["Surface"].links[0].from_node
        if node.type == "GROUP" and node.node_tree:
            for name in ("Alpha", "Base Alpha", "透明"):
                if name in node.inputs and node.inputs[name].links:
                    return node.inputs[name].links[0].from_socket
    for node in tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            sock = node.inputs["Alpha"]
            return sock.links[0].from_socket if sock.links else sock
    return None


def base_uv_socket(mat):
    tree = mat.node_tree
    out = find_output(tree)
    if out is not None and out.inputs["Surface"].links:
        node = out.inputs["Surface"].links[0].from_node
        if node.type == "GROUP" and node.node_tree:
            for name in ("Base UV", "UV"):
                if name in node.outputs and node.outputs[name].links:
                    return node.outputs[name].links[0].from_socket
    return None


# ---------------------------------------------------------------------------
# 双层阴影的着色块（身体组与脸部叠加层共用同一套颜色逻辑）
# ---------------------------------------------------------------------------

def _band_shadow(tree, gi, base_socket, alpha_socket, mask_out, mask_in, prefix=""):
    """返回 (阴影着色 socket)，输入是 1=暗 的两层遮罩。"""
    # 外层色：双边界关闭时等同阴影色，所以单边界与旧版完全一致
    out_col = mix_rgba(tree, "MIX", 0.0, prefix + "外层色启用", (0, 0))
    tree.links.new(gi.outputs["双边界"], out_col[1])
    tree.links.new(gi.outputs["阴影色"], out_col[2])
    tree.links.new(gi.outputs["外层色"], out_col[3])

    tint_out = mix_rgba(tree, "MIX", 0.5, prefix + "外层浓度", (0, 0))
    tree.links.new(gi.outputs["深浅"], tint_out[1])
    tint_out[2].default_value = (1.0, 1.0, 1.0, 1.0)
    tree.links.new(out_col[4], tint_out[3])

    tint_in = mix_rgba(tree, "MIX", 0.5, prefix + "内层浓度", (0, 0))
    tree.links.new(gi.outputs["深浅"], tint_in[1])
    tint_in[2].default_value = (1.0, 1.0, 1.0, 1.0)
    tree.links.new(gi.outputs["阴影色"], tint_in[3])

    shd_out = mix_rgba(tree, "MULTIPLY", 1.0, prefix + "外层基色", (0, 0))
    tree.links.new(base_socket, shd_out[2])
    tree.links.new(tint_out[4], shd_out[3])

    shd_in = mix_rgba(tree, "MULTIPLY", 1.0, prefix + "内层基色", (0, 0))
    tree.links.new(base_socket, shd_in[2])
    tree.links.new(tint_in[4], shd_in[3])

    both = mix_rgba(tree, "MIX", 0.0, prefix + "两层合成", (0, 0))
    tree.links.new(mask_in, both[1])
    tree.links.new(shd_out[4], both[2])
    tree.links.new(shd_in[4], both[3])

    darken = shadow_darken(prefix, tree, gi.outputs["强度"], (0, 0))

    em = tree.nodes.new("ShaderNodeEmission")
    em.label = prefix + "阴影自发光"
    _tag(em)
    tree.links.new(darken, em.inputs["Strength"])
    tree.links.new(both[4], em.inputs["Color"])

    ainv = math_node(tree, "SUBTRACT", "1-透明", v0=1.0)
    tree.links.new(gi.outputs["透明"], ainv.inputs[1])
    tr = tree.nodes.new("ShaderNodeBsdfTransparent")
    _tag(tr)
    ms_alpha = tree.nodes.new("ShaderNodeMixShader")
    _tag(ms_alpha)
    tree.links.new(ainv.outputs[0], ms_alpha.inputs[0])
    tree.links.new(em.outputs[0], ms_alpha.inputs[1])
    tree.links.new(tr.outputs[0], ms_alpha.inputs[2])
    return ms_alpha.outputs[0], darken


def shadow_darken(prefix, tree, strength_socket, loc=(0, 0)):
    """强度 1 → 亮度 1.0；>1 只压暗阴影本身，不改色相。"""
    s1 = math_node(tree, "MAXIMUM", prefix + "强度≥1", loc, v1=1.0)
    tree.links.new(strength_socket, s1.inputs[0])
    sub = math_node(tree, "SUBTRACT", prefix + "强度-1", (loc[0] + 160, loc[1]), v1=1.0)
    tree.links.new(s1.outputs[0], sub.inputs[0])
    mul = math_node(tree, "MULTIPLY", prefix + "×0.45", (loc[0] + 320, loc[1]), v1=0.45)
    tree.links.new(sub.outputs[0], mul.inputs[0])
    add = math_node(tree, "ADD", prefix + "1+", (loc[0] + 480, loc[1]), v1=1.0)
    tree.links.new(mul.outputs[0], add.inputs[0])
    div = math_node(tree, "DIVIDE", prefix + "亮度压暗", (loc[0] + 640, loc[1]), v0=1.0)
    tree.links.new(add.outputs[0], div.inputs[1])
    return div.outputs[0]


# ---------------------------------------------------------------------------
# 节点组接口
# ---------------------------------------------------------------------------

BODY_SOCKETS = (
    ("着色", "NodeSocketShader", None, None, None),
    ("底色", "NodeSocketColor", (1.0, 1.0, 1.0, 1.0), None, None),
    ("方向", "NodeSocketVector", (0.0, -0.92, 0.38), None, None),
    ("法线替换", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("固定法线", "NodeSocketVector", (0.0, -1.0, 0.0), None, None),
    ("软硬", "NodeSocketFloat", 0.08, 0.002, 0.9),
    ("阴影色", "NodeSocketColor", (0.70, 0.66, 0.80, 1.0), None, None),
    ("外层色", "NodeSocketColor", (0.92, 0.88, 0.96, 1.0), None, None),
    ("双边界", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("间距", "NodeSocketFloat", 0.25, 0.0, 0.9),
    ("深浅", "NodeSocketFloat", 0.55, 0.0, 1.0),
    ("强度", "NodeSocketFloat", 1.0, 0.0, 4.0),
    ("边缘光", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("AO", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("透明", "NodeSocketFloat", 1.0, 0.0, 1.0),
)

OVERLAY_SOCKETS = (
    ("着色", "NodeSocketShader", None, None, None),
    ("底色", "NodeSocketColor", (1.0, 1.0, 1.0, 1.0), None, None),
    ("遮罩外", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("遮罩内", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("阴影色", "NodeSocketColor", (0.72, 0.62, 0.78, 1.0), None, None),
    ("外层色", "NodeSocketColor", (0.90, 0.84, 0.94, 1.0), None, None),
    ("双边界", "NodeSocketFloat", 0.0, 0.0, 1.0),
    ("深浅", "NodeSocketFloat", 0.5, 0.0, 1.0),
    ("强度", "NodeSocketFloat", 1.0, 0.0, 4.0),
    ("透明", "NodeSocketFloat", 1.0, 0.0, 1.0),
)


def _add_socket(ng, name, in_out, stype, default=None, lo=None, hi=None):
    sock = ng.interface.new_socket(name, in_out=in_out, socket_type=stype)
    if default is not None and hasattr(sock, "default_value"):
        try:
            sock.default_value = default
        except Exception:
            pass
    if lo is not None and hasattr(sock, "min_value"):
        try:
            sock.min_value = lo
        except Exception:
            pass
    if hi is not None and hasattr(sock, "max_value"):
        try:
            sock.max_value = hi
        except Exception:
            pass
    return sock


def _fill_sockets(ng, sockets):
    shader = next(stype for name, stype, *_ in sockets if name == "着色")
    _add_socket(ng, "着色", "INPUT", shader)
    for name, stype, default, lo, hi in sockets:
        if name == "着色":
            continue
        _add_socket(ng, name, "INPUT", stype, default, lo, hi)
    _add_socket(ng, "着色", "OUTPUT", shader)


def _ensure_sockets(ng, sockets):
    try:
        have = {it.name for it in ng.interface.items_tree
                if getattr(it, "item_type", "SOCKET") == "SOCKET"}
    except Exception:
        return
    for name, stype, default, lo, hi in sockets:
        if name == "着色" or name in have:
            continue
        _add_socket(ng, name, "INPUT", stype, default, lo, hi)


def _sync_socket_ranges(ng, sockets):
    ranges = {name: (lo, hi) for name, _t, _d, lo, hi in sockets}
    try:
        items = ng.interface.items_tree
    except Exception:
        return
    for item in items:
        if getattr(item, "item_type", "SOCKET") != "SOCKET":
            continue
        lo, hi = ranges.get(item.name, (None, None))
        try:
            if lo is not None:
                item.min_value = lo
            if hi is not None:
                item.max_value = hi
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 节点组：身体阴影
# ---------------------------------------------------------------------------

_GROUPS = {"ready": False}


def ensure_groups():
    """注册期间 bpy.data 是受限的，节点组只能等第一次真正用到时再建。"""
    if _GROUPS["ready"]:
        return
    try:
        build_body_group()
        build_overlay_group()
        _GROUPS["ready"] = True
    except Exception:
        pass


def build_body_group():
    ng = bpy.data.node_groups.get(BODY_GROUP)
    if (ng is not None and ng.get("mms_ver") == BODY_GROUP_VER
            and _body_group_ok(ng)):
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(BODY_GROUP, "ShaderNodeTree")
        _fill_sockets(ng, BODY_SOCKETS)
    elif not ng.nodes:
        _fill_sockets(ng, BODY_SOCKETS)
    else:
        ng.nodes.clear()
        ng["mms_ver"] = 0
    _ensure_sockets(ng, BODY_SOCKETS)
    _sync_socket_ranges(ng, BODY_SOCKETS)

    tree = ng
    gi = tree.nodes.new("NodeGroupInput")
    gi.location = (-1500, 0)
    go = tree.nodes.new("NodeGroupOutput")
    go.location = (900, 0)

    geo = tree.nodes.new("ShaderNodeNewGeometry")
    geo.location = (-1500, -420)
    nsel = tree.nodes.new("ShaderNodeMix")
    nsel.data_type = "VECTOR"
    nsel.label = "法线（眼睛用恒定的）"
    nsel.location = (-1300, -560)
    _tag(nsel)
    tree.links.new(gi.outputs["法线替换"], nsel.inputs[0])
    tree.links.new(geo.outputs["Normal"], nsel.inputs[4])
    tree.links.new(gi.outputs["固定法线"], nsel.inputs[5])

    dot = tree.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    dot.label = "法线·方向"
    dot.location = (-1120, -420)
    _tag(dot)
    tree.links.new(nsel.outputs[1], dot.inputs[0])
    tree.links.new(gi.outputs["方向"], dot.inputs[1])

    ndl = _sock(dot.outputs, "VALUE", 0)

    # 分界做成厚半影：从 ndl = 0 往暗侧过渡，宽度 = 软边
    gap = math_node(tree, "MULTIPLY", "间距×双边界", (-1240, -640))
    tree.links.new(gi.outputs["间距"], gap.inputs[0])
    tree.links.new(gi.outputs["双边界"], gap.inputs[1])

    neg_soft = math_node(tree, "MULTIPLY", "−软边", (-1240, -520), v1=-1.0)
    tree.links.new(gi.outputs["软硬"], neg_soft.inputs[0])

    outer = map_range(tree, "外层分界", (-940, -420), fmin=0.0, fmax=1.0,
                      tmin=1.0, tmax=0.0, interp="SMOOTHSTEP")
    tree.links.new(ndl, outer.inputs["Value"])
    tree.links.new(neg_soft.outputs[0], outer.inputs["From Min"])
    outer.inputs["From Max"].default_value = 0.0

    soft_gap = math_node(tree, "ADD", "软边+间距", (-1240, -760))
    tree.links.new(gi.outputs["软硬"], soft_gap.inputs[0])
    tree.links.new(gap.outputs[0], soft_gap.inputs[1])
    neg_sg = math_node(tree, "MULTIPLY", "−(软边+间距)", (-1240, -880), v1=-1.0)
    tree.links.new(soft_gap.outputs[0], neg_sg.inputs[0])
    # 内层下界 = −(2×软边+间距)：外层色先铺一段「间距」宽的平台，再用同样的软边过渡到内层
    neg_2sg = math_node(tree, "ADD", "−(2软边+间距)", (-1080, -1000))
    tree.links.new(neg_soft.outputs[0], neg_2sg.inputs[0])
    tree.links.new(neg_sg.outputs[0], neg_2sg.inputs[1])

    inner = map_range(tree, "内层分界", (-940, -640), fmin=0.0, fmax=1.0,
                      tmin=1.0, tmax=0.0, interp="SMOOTHSTEP")
    tree.links.new(ndl, inner.inputs["Value"])
    tree.links.new(neg_2sg.outputs[0], inner.inputs["From Min"])
    tree.links.new(neg_sg.outputs[0], inner.inputs["From Max"])

    shader, darken = _band_shadow(
        tree, gi, base_socket=gi.outputs["底色"], alpha_socket=gi.outputs["透明"],
        mask_out=outer.outputs["Result"], mask_in=inner.outputs["Result"])

    # AO
    ao_socket = None
    try:
        ao = tree.nodes.new("ShaderNodeAmbientOcclusion")
        ao.location = (-700, -980)
        ao.inputs["Distance"].default_value = 0.08
        ao_mix = mix_rgba(tree, "MIX", 0.0, "AO", (-520, -980))
        ao_mix[2].default_value = (1.0, 1.0, 1.0, 1.0)
        tree.links.new(ao.outputs["Color"], ao_mix[3])
        tree.links.new(gi.outputs["AO"], ao_mix[1])
        ao_socket = ao_mix[4]
    except Exception:
        ao_socket = None

    if ao_socket is not None:
        # 阴影色 × AO：只把阴影层压暗一点
        em = next((n for n in tree.nodes if n.type == "EMISSION" and n.label == "阴影自发光"), None)
        if em is not None:
            mixed = mix_rgba(tree, "MULTIPLY", 1.0, "阴影×AO", (-380, -980))
            tree.links.new(em.inputs["Color"].links[0].from_socket, mixed[2])
            tree.links.new(ao_socket, mixed[3])
            tree.links.new(mixed[4], em.inputs["Color"])

    # 边缘光：Facing^2.5 × 边缘光，只加在受光侧
    lw = tree.nodes.new("ShaderNodeLayerWeight")
    lw.location = (-900, -1180)
    lw.inputs["Blend"].default_value = 0.5
    pw = math_node(tree, "POWER", "Facing^2.5", (-720, -1180), v1=2.5)
    tree.links.new(lw.outputs["Facing"], pw.inputs[0])
    rim_amt = math_node(tree, "MULTIPLY", "× 边缘光", (-560, -1180))
    tree.links.new(pw.outputs[0], rim_amt.inputs[0])
    tree.links.new(gi.outputs["边缘光"], rim_amt.inputs[1])

    fac = math_node(tree, "MULTIPLY", "× 强度", (-360, -420))
    tree.links.new(outer.outputs["Result"], fac.inputs[0])
    tree.links.new(gi.outputs["强度"], fac.inputs[1])
    fac_c = math_node(tree, "MINIMUM", "强度夹1", (-220, -460), v1=1.0)
    tree.links.new(fac.outputs[0], fac_c.inputs[0])

    ms = tree.nodes.new("ShaderNodeMixShader")
    ms.location = (560, 0)
    _tag(ms)
    tree.links.new(fac_c.outputs[0], ms.inputs[0])
    tree.links.new(gi.outputs["着色"], ms.inputs[1])
    tree.links.new(shader, ms.inputs[2])

    lit = math_node(tree, "SUBTRACT", "受光侧", (100, -1180), v0=1.0)
    tree.links.new(fac_c.outputs[0], lit.inputs[1])
    rim_lit = math_node(tree, "MULTIPLY", "受光侧边缘光", (260, -1180))
    tree.links.new(lit.outputs[0], rim_lit.inputs[0])
    tree.links.new(rim_amt.outputs[0], rim_lit.inputs[1])
    rim_a = math_node(tree, "MULTIPLY", "边缘光×alpha", (420, -1180))
    tree.links.new(rim_lit.outputs[0], rim_a.inputs[0])
    tree.links.new(gi.outputs["透明"], rim_a.inputs[1])
    rim_em = tree.nodes.new("ShaderNodeEmission")
    rim_em.location = (580, -1180)
    rim_em.label = "边缘光"
    _tag(rim_em)
    rim_em.inputs["Color"].default_value = (1.0, 0.96, 0.90, 1.0)
    tree.links.new(rim_a.outputs[0], rim_em.inputs["Strength"])
    add = tree.nodes.new("ShaderNodeAddShader")
    add.location = (760, -200)
    _tag(add)
    tree.links.new(ms.outputs[0], add.inputs[0])
    tree.links.new(rim_em.outputs[0], add.inputs[1])
    tree.links.new(add.outputs[0], go.inputs["着色"])
    ng["mms_ver"] = BODY_GROUP_VER
    return ng


def _body_group_ok(ng):
    try:
        dot = next((n for n in ng.nodes if n.label == "法线·方向"), None)
        if dot is None or not dot.inputs[0].links or not dot.inputs[1].links:
            return False
        if dot.outputs[1].links[0].to_socket.name != "Value":
            return False
        outer = next((n for n in ng.nodes if n.label == "外层分界"), None)
        if outer is None or not outer.inputs["Value"].links:
            return False
        em = next((n for n in ng.nodes if n.type == "EMISSION" and n.label == "阴影自发光"), None)
        if em is None or not em.inputs["Strength"].links:
            return False
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 节点组：脸部叠加层
# ---------------------------------------------------------------------------

def build_overlay_group():
    ng = bpy.data.node_groups.get(OVERLAY_GROUP)
    if (ng is not None and ng.get("mms_ver") == OVERLAY_GROUP_VER
            and _overlay_group_ok(ng)):
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(OVERLAY_GROUP, "ShaderNodeTree")
        _fill_sockets(ng, OVERLAY_SOCKETS)
    elif not ng.nodes:
        _fill_sockets(ng, OVERLAY_SOCKETS)
    else:
        ng.nodes.clear()
        ng["mms_ver"] = 0
    _ensure_sockets(ng, OVERLAY_SOCKETS)
    _sync_socket_ranges(ng, OVERLAY_SOCKETS)

    tree = ng
    gi = tree.nodes.new("NodeGroupInput")
    gi.location = (-1100, 0)
    go = tree.nodes.new("NodeGroupOutput")
    go.location = (700, 0)

    shader, _darken = _band_shadow(
        tree, gi, base_socket=gi.outputs["底色"], alpha_socket=gi.outputs["透明"],
        mask_out=gi.outputs["遮罩外"], mask_in=gi.outputs["遮罩内"])

    fac = math_node(tree, "MULTIPLY", "遮罩×强度", (100, 220))
    tree.links.new(gi.outputs["遮罩外"], fac.inputs[0])
    tree.links.new(gi.outputs["强度"], fac.inputs[1])
    fac_c = math_node(tree, "MINIMUM", "强度夹1", (240, 220), v1=1.0)
    tree.links.new(fac.outputs[0], fac_c.inputs[0])

    ms = tree.nodes.new("ShaderNodeMixShader")
    ms.location = (500, 60)
    _tag(ms)
    tree.links.new(fac_c.outputs[0], ms.inputs[0])
    tree.links.new(gi.outputs["着色"], ms.inputs[1])
    tree.links.new(shader, ms.inputs[2])
    tree.links.new(ms.outputs[0], go.inputs["着色"])
    ng["mms_ver"] = OVERLAY_GROUP_VER
    return ng


def _overlay_group_ok(ng):
    try:
        fac = next((n for n in ng.nodes if n.label == "遮罩×强度"), None)
        if fac is None or not fac.inputs[0].links:
            return False
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 插入 / 拆掉材质层
# ---------------------------------------------------------------------------

def surface_source(mat):
    out = find_output(mat.node_tree)
    if out is None or not out.inputs["Surface"].links:
        return None, None
    link = out.inputs["Surface"].links[0]
    return out, link.from_socket


def insert_layer(mat, group, name, label):
    tree = mat.node_tree
    out, src = surface_source(mat)
    if out is None:
        return None
    node = tree.nodes.new("ShaderNodeGroup")
    node.node_tree = group
    node.name = name
    node.label = label
    node.location = (out.location.x - 320, out.location.y - 160)
    if "着色" in node.inputs and src is not None:
        tree.links.new(src, node.inputs["着色"])
    for link in list(out.inputs["Surface"].links):
        tree.links.remove(link)
    tree.links.new(node.outputs["着色"], out.inputs["Surface"])
    return node


# ---------------------------------------------------------------------------
# 光照方向
# ---------------------------------------------------------------------------

def direction_from_angles(az, el):
    """方位角 / 仰角（弧度，角属性本来就是弧度）→ 单位方向。"""
    return (math.sin(az) * math.cos(el),
            -math.cos(az) * math.cos(el),
            math.sin(el))


def angles_from_direction(vec):
    x, y, z = float(vec[0]), float(vec[1]), float(vec[2])
    length = math.sqrt(x * x + y * y + z * z)
    if length < 1e-6:
        return 0.0, 0.0
    x, y, z = x / length, y / length, z / length
    return math.atan2(x, -y), math.asin(max(-1.0, min(1.0, z)))


def body_direction(ctx):
    vec = bound_light_direction(ctx)
    if vec is not None:
        return vec
    return direction_from_angles(ctx.body_az, ctx.body_el)


def body_angles(ctx):
    vec = bound_light_direction(ctx)
    if vec is not None:
        return angles_from_direction(vec)
    return ctx.body_az, ctx.body_el


def bound_light_direction(ctx):
    obj = getattr(ctx, "light_bind", None)
    if obj is None:
        return None
    try:
        if obj.type == "LIGHT":
            vec = -(obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0)))
        else:
            vec = obj.matrix_world.translation - character_center()
    except Exception:
        return None
    if vec.length < 1e-6:
        return None
    return tuple(vec.normalized())


def character_center():
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is not None:
        try:
            return ref.matrix_world.translation.copy()
        except Exception:
            pass
    for obj in bpy.context.scene.objects:
        if obj.type == "ARMATURE":
            return obj.matrix_world.translation.copy()
    return Vector((0.0, 0.0, 0.0))


def bind_signature(ctx):
    obj = getattr(ctx, "light_bind", None)
    if obj is None:
        return None
    try:
        return tuple(round(float(v), 4) for row in obj.matrix_world for v in row)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 脸部遮罩：SDF 贴图 + 光照方位角
# ---------------------------------------------------------------------------

def image_name(ctx=None):
    return IMAGE_PREFIX


def face_sdf_image(ctx=None):
    """优先取面板里绑定的图，没有就按名字找 —— 手动烘焙/换场景时也能接上。"""
    img = getattr(ctx, "face_sdf", None) if ctx is not None else None
    if img is not None:
        return img
    return bpy.data.images.get(IMAGE_PREFIX)


def _value_node(tree, name, value, loc=(0, 0)):
    node = tree.nodes.new("ShaderNodeValue")
    node.name = name
    node.label = name.replace(N_FACE + ".", "MMS ").replace(N_BODY + ".", "MMS ")
    node.location = loc
    node.outputs[0].default_value = float(value)
    _tag(node)
    return node


def build_face_mask(mat, ctx):
    """在材质树里建 SDF 采样 + 方位角 → 双层遮罩，返回 (遮罩外, 遮罩内)。"""
    tree = mat.node_tree
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.name = N_FACE + ".tex"
    tex.label = "MMS 脸部 SDF"
    tex.image = face_sdf_image(ctx)
    tex.interpolation = "Cubic"
    tex.extension = "EXTEND"
    tex.location = (-1500, -200)
    _tag(tex)

    uv = tree.nodes.new("ShaderNodeTexCoord")
    uv.name = N_FACE + ".uv"
    uv.location = (-1700, -200)
    _tag(uv)
    uv_src = base_uv_socket(mat)
    if uv_src is not None:
        tree.links.new(uv_src, tex.inputs["Vector"])
    else:
        tree.links.new(uv.outputs["UV"], tex.inputs["Vector"])

    sep = tree.nodes.new("ShaderNodeSeparateColor")
    sep.name = N_FACE + ".sep"
    sep.mode = "RGB"
    sep.location = (-1320, -200)
    _tag(sep)
    tree.links.new(tex.outputs["Color"], sep.inputs[0])
    red, green = sep.outputs[0], sep.outputs[1]

    yaw = _value_node(tree, N_FACE + ".yaw", 0.0, (-1500, -520))
    az = _value_node(tree, N_FACE + ".az", 0.0, (-1500, -620))
    off = _value_node(tree, N_FACE + ".os", 0.0, (-1500, -720))
    half = _value_node(tree, N_FACE + ".soft", 0.02, (-1500, -820))
    gap = _value_node(tree, N_FACE + ".gap", 0.0, (-1500, -920))

    follow = _value_node(tree, N_FACE + ".follow", 1.0, (-1500, -1020))
    yaw_f = math_node(tree, "MULTIPLY", "跟随头转", (-1280, -480))
    tree.links.new(yaw.outputs[0], yaw_f.inputs[0])
    tree.links.new(follow.outputs[0], yaw_f.inputs[1])
    theta1 = math_node(tree, "SUBTRACT", "头角-光角", (-1280, -520))
    tree.links.new(yaw_f.outputs[0], theta1.inputs[0])
    tree.links.new(az.outputs[0], theta1.inputs[1])
    theta = math_node(tree, "SUBTRACT", "θ", (-1120, -560))
    tree.links.new(theta1.outputs[0], theta.inputs[0])
    tree.links.new(off.outputs[0], theta.inputs[1])

    sin_t = math_node(tree, "SINE", "sinθ", (-960, -480))
    tree.links.new(theta.outputs[0], sin_t.inputs[0])
    cos_t = math_node(tree, "COSINE", "cosθ", (-960, -560))
    tree.links.new(theta.outputs[0], cos_t.inputs[0])
    wrapped = math_node(tree, "ARCTAN2", "θ wrap", (-800, -560))
    tree.links.new(sin_t.outputs[0], wrapped.inputs[0])
    tree.links.new(cos_t.outputs[0], wrapped.inputs[1])
    abs_t = math_node(tree, "ABSOLUTE", "|θ|", (-660, -560))
    tree.links.new(wrapped.outputs[0], abs_t.inputs[0])
    prog = math_node(tree, "DIVIDE", "θ/π", (-520, -560), v1=PI)
    tree.links.new(abs_t.outputs[0], prog.inputs[0])

    # 光在角色右侧（sinθ<0）→ 查 R；否则查 G
    right_side = math_node(tree, "LESS_THAN", "光在右侧", (-800, -400), v1=0.0)
    tree.links.new(sin_t.outputs[0], right_side.inputs[0])
    t_sel = mix_float(tree, 0.0, "选通 R/G", (-400, -300))
    tree.links.new(right_side.outputs[0], t_sel[1])
    tree.links.new(green, t_sel[2])
    tree.links.new(red, t_sel[3])

    # 外层：θ 越过 T 就进阴影；内层：再越过「间距」
    out_max = math_node(tree, "ADD", "T+half", (-240, -300))
    tree.links.new(t_sel[4], out_max.inputs[0])
    tree.links.new(half.outputs[0], out_max.inputs[1])
    outer = map_range(tree, "外层遮罩", (-60, -300), fmin=0.0, fmax=1.0, tmin=0.0, tmax=1.0)
    tree.links.new(prog.outputs[0], outer.inputs["Value"])
    tree.links.new(t_sel[4], outer.inputs["From Min"])
    tree.links.new(out_max.outputs[0], outer.inputs["From Max"])

    in_min = math_node(tree, "ADD", "T+gap", (-240, -420))
    tree.links.new(t_sel[4], in_min.inputs[0])
    tree.links.new(gap.outputs[0], in_min.inputs[1])
    in_max = math_node(tree, "ADD", "T+gap+half", (-80, -420))
    tree.links.new(in_min.outputs[0], in_max.inputs[0])
    tree.links.new(half.outputs[0], in_max.inputs[1])
    inner = map_range(tree, "内层遮罩", (60, -420), fmin=0.0, fmax=1.0, tmin=0.0, tmax=1.0)
    tree.links.new(prog.outputs[0], inner.inputs["Value"])
    tree.links.new(in_min.outputs[0], inner.inputs["From Min"])
    tree.links.new(in_max.outputs[0], inner.inputs["From Max"])

    return outer.outputs["Result"], inner.outputs["Result"]


# ---------------------------------------------------------------------------
# 头部朝向参照（空物体挂在头骨头上，driver 读它的世界 Z 旋转）
# ---------------------------------------------------------------------------

def ensure_head_ref(arm_obj, bone_name):
    if arm_obj is None:
        return None
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is None:
        ref = bpy.data.objects.new(HEAD_REF_NAME, None)
        ref.empty_display_type = "CIRCLE"
        ref.empty_display_size = 0.12
        bpy.context.scene.collection.objects.link(ref)
    try:
        ref.parent = arm_obj
        ref.parent_type = "BONE"
        ref.parent_bone = bone_name
        ref.matrix_parent_inverse.identity()
        ref.location = (0.0, 0.0, 0.0)
        ref.rotation_euler = (0.0, 0.0, 0.0)
    except Exception:
        return None
    try:
        ref.hide_viewport = True
        ref.hide_render = True
    except Exception:
        pass
    return ref


def head_ref_ok(arm_obj, bone_name):
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is None or arm_obj is None:
        return False
    return (ref.parent == arm_obj and ref.parent_type == "BONE"
            and ref.parent_bone == bone_name)


def build_head_driver(mat, arm_obj, bone_name):
    node = mat.node_tree.nodes.get(N_FACE + ".yaw")
    if node is None or arm_obj is None:
        return False
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is None:
        return False
    drv = node.outputs[0].driver_add("default_value").driver
    drv.type = "SCRIPTED"
    for var in list(drv.variables):
        drv.variables.remove(var)
    var = drv.variables.new()
    var.name = "yaw"
    var.type = "TRANSFORMS"
    target = var.targets[0]
    target.id = ref
    target.transform_type = "ROT_Z"
    target.transform_space = "WORLD_SPACE"
    drv.expression = "yaw"
    return True


def yaw_driver(mat):
    node = mat.node_tree.nodes.get(N_FACE + ".yaw")
    if node is None:
        return None
    try:
        ad = mat.node_tree.animation_data
        if ad is None:
            return None
        path = node.outputs[0].path_from_id("default_value")
        for drv in ad.drivers:
            if drv.data_path == path:
                return drv
    except Exception:
        pass
    return None


def yaw_driver_ok(drv):
    if drv is None or drv.driver is None:
        return False
    try:
        return any(t.transform_type == "ROT_Z" for t in drv.driver.variables[0].targets)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 材质层装配
# ---------------------------------------------------------------------------

def _link_or_default(tree, node, name, socket, default):
    """把取到的口接到组输入；取到的是输入口（常量）时直接把值抄过去。"""
    target = node.inputs.get(name)
    if target is None:
        return
    if socket is not None and getattr(socket, "is_output", True):
        try:
            tree.links.new(socket, target)
            return
        except Exception:
            pass
    value = default
    if socket is not None:
        raw = getattr(socket, "default_value", None)
        if raw is not None:
            try:
                value = tuple(raw) if hasattr(raw, "__len__") else raw
            except Exception:
                value = default
    try:
        target.default_value = value
    except Exception:
        pass


def apply_material(mat, ctx, arm_obj, want_body=True, face_materials=()):
    """给一个材质挂上身体阴影层（以及脸部 SDF 叠加层）。"""
    ensure_groups()
    if not usable_material(mat):
        return False
    remove_our_nodes(mat)
    tree = mat.node_tree
    base = base_color_socket(mat)
    alpha = base_alpha_socket(mat)
    is_face = mat.name in {m.name for m in face_materials} if face_materials else False
    if not want_body and not is_face:
        remove_our_nodes(mat)
        return False

    sdf_ready = face_sdf_image(ctx) is not None if is_face else False
    node = None
    if want_body and not sdf_ready:
        node = insert_layer(mat, build_body_group(), N_BODY, "MMS 身体阴影")
        if node is not None:
            _link_or_default(tree, node, "底色", base, (1.0, 1.0, 1.0, 1.0))
            _link_or_default(tree, node, "透明", alpha, 1.0)
            eye = is_eye_material(mat)
            if eye:
                node.inputs["法线替换"].default_value = 1.0
                nrm = eye_normal(mat)
                if nrm is not None:
                    node.inputs["固定法线"].default_value = nrm
            elif alpha is None:
                node.inputs["透明"].default_value = 1.0

    apply_lit_tint(mat, node)

    if is_face:
        overlay = insert_layer(mat, build_overlay_group(), N_OVERLAY, "MMS 脸部阴影")
        if overlay is not None:
            _link_or_default(tree, overlay, "底色", base, (1.0, 1.0, 1.0, 1.0))
            _link_or_default(tree, overlay, "透明", alpha, 1.0)
            mask_out, mask_in = build_face_mask(mat, ctx)
            tree.links.new(mask_out, overlay.inputs["遮罩外"])
            tree.links.new(mask_in, overlay.inputs["遮罩内"])
            if arm_obj is not None and ctx.face_head_bone:
                if ensure_head_ref(arm_obj, ctx.face_head_bone) is not None:
                    build_head_driver(mat, arm_obj, ctx.face_head_bone)

    _write_value(tree, N_FACE + ".follow", 1.0 if ctx.face_follow else 0.0)
    return node is not None or is_face


def _lit_target(mat, body=None):
    """找出「受光侧」那个原始着色器，再取它的底色输入口。"""
    tree = mat.node_tree
    shader = None
    if body is not None:
        try:
            links = body.inputs["着色"].links
            if links:
                shader = links[0].from_node
        except Exception:
            shader = None
    if shader is None:
        out = find_output(tree)
        if out is not None and out.inputs["Surface"].links:
            shader = out.inputs["Surface"].links[0].from_node
    if shader is None or _is_ours(shader):
        return None
    for name in ("Base Color", "底色", "Color"):
        sock = shader.inputs.get(name)
        if sock is not None and getattr(sock, "type", "") == "RGBA":
            return sock
    if shader.type == "BSDF_PRINCIPLED":
        return shader.inputs["Base Color"]
    return None


def apply_lit_tint(mat, body=None):
    """把受光侧乘上「亮面色」。受光侧才走原有着色器，所以只染亮面。"""
    tree = mat.node_tree
    if tree.nodes.get(N_LIT) is not None:
        return
    target = _lit_target(mat, body)
    if target is None:
        return
    mat["mms_lit_node"] = target.node.name
    mat["mms_lit_sock"] = target.name
    if not target.is_linked:
        mat["mms_lit_orig"] = list(target.default_value)
        return
    src = target.links[0].from_socket
    if src.node is None or _is_ours(src.node):
        return
    lit = mix_rgba(tree, "MULTIPLY", 1.0, "MMS 亮面色", (-1800, 620))
    lit[0].name = N_LIT
    lit[3].default_value = (1.0, 1.0, 1.0, 1.0)
    tree.links.new(src, lit[2])
    tree.links.new(lit[4], target)


def _remove_lit_tint(tree):
    node = tree.nodes.get(N_LIT)
    if node is None:
        return
    a = node.inputs[6] if len(node.inputs) > 6 else None
    src = a.links[0].from_socket if a is not None and a.links else None
    for sock in list(node.outputs[2].links):
        to_socket = sock.to_socket
        tree.links.remove(sock)
        if src is not None:
            tree.links.new(src, to_socket)
    tree.nodes.remove(node)


def _sync_lit(mat, ctx):
    color = getattr(ctx, "light_color", None) or (1.0, 1.0, 1.0, 1.0)
    tree = mat.node_tree
    node = tree.nodes.get(N_LIT)
    if node is not None:
        try:
            node.inputs[7].default_value = tuple(color)
        except Exception:
            pass
        return
    orig = mat.get("mms_lit_orig")
    if not orig:
        return
    target = None
    node = tree.nodes.get(mat.get("mms_lit_node", ""))
    if node is not None:
        target = node.inputs.get(mat.get("mms_lit_sock", ""))
    if target is None:
        return
    try:
        target.default_value = (
            orig[0] * color[0], orig[1] * color[1], orig[2] * color[2],
            orig[3] if len(orig) > 3 else 1.0)
    except Exception:
        pass


def _write_value(tree, name, value):
    node = tree.nodes.get(name)
    if node is not None:
        try:
            node.outputs[0].default_value = float(value)
        except Exception:
            pass


def sync_body_node(node, ctx, direction=None):
    ins = node.inputs
    if direction is None:
        direction = body_direction(ctx)
    ins["方向"].default_value = direction
    ins["软硬"].default_value = max(0.003, ctx.body_soft)
    ins["阴影色"].default_value = tuple(ctx.body_color)
    ins["外层色"].default_value = tuple(ctx.body_outer)
    ins["双边界"].default_value = 0.0 if ctx.body_single else 1.0
    ins["间距"].default_value = max(0.0, ctx.body_gap)
    ins["深浅"].default_value = ctx.body_depth
    ins["强度"].default_value = ctx.body_strength
    ins["边缘光"].default_value = ctx.body_rim
    ins["AO"].default_value = ctx.body_ao


def sync_overlay_node(node, ctx):
    ins = node.inputs
    ins["阴影色"].default_value = tuple(ctx.face_color)
    ins["外层色"].default_value = tuple(ctx.face_outer)
    ins["双边界"].default_value = 0.0 if ctx.face_single else 1.0
    ins["深浅"].default_value = ctx.face_depth
    ins["强度"].default_value = ctx.face_strength


def sync_values(scene=None, force=False):
    ensure_groups()
    scene = scene if scene is not None else bpy.context.scene
    ctx = getattr(scene, "mms", None)
    if ctx is None:
        return
    direction = body_direction(ctx)
    az, _el = body_angles(ctx)
    face_az = az + ctx.face_offset if ctx.face_follow else ctx.face_az
    gap = 0.0 if ctx.face_single else max(0.0, ctx.face_gap)
    for mat in our_materials():
        tree = mat.node_tree
        if tree is None:
            continue
        body = tree.nodes.get(N_BODY)
        if body is not None and body.type == "GROUP":
            sync_body_node(body, ctx, direction)
        overlay = tree.nodes.get(N_OVERLAY)
        if overlay is not None and overlay.type == "GROUP":
            sync_overlay_node(overlay, ctx)
        _write_value(tree, N_FACE + ".az", face_az)
        _write_value(tree, N_FACE + ".os", ctx.face_offset)
        _write_value(tree, N_FACE + ".soft", max(0.004, ctx.face_soft))
        _write_value(tree, N_FACE + ".gap", gap)
        _write_value(tree, N_FACE + ".follow", 1.0 if ctx.face_follow else 0.0)
        _sync_lit(mat, ctx)


def our_materials():
    out = []
    for mat in bpy.data.materials:
        if mat.node_tree is None:
            continue
        if mat.node_tree.nodes.get(N_BODY) or mat.node_tree.nodes.get(N_OVERLAY):
            out.append(mat)
    return out


def count_layers():
    body = face = 0
    for mat in our_materials():
        if mat.node_tree.nodes.get(N_BODY):
            body += 1
        if mat.node_tree.nodes.get(N_OVERLAY):
            face += 1
    return body, face


def clear_all(scene=None):
    for mat in our_materials():
        remove_our_nodes(mat)
    scene = scene if scene is not None else bpy.context.scene
    scene.mms.face_sdf = None


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------

def is_eye_material(mat):
    name = (mat.name or "").lower()
    return any(h.lower() in name for h in EYE_HINTS) and not is_edge_material(mat)


def eye_normal(mat):
    """眼睛整只眼朝向的近似：取该材质面片的面积加权法线（网格空间）。"""
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH" or obj.data is None:
            continue
        mesh = obj.data
        slots = [i for i, s in enumerate(obj.material_slots)
                 if s.material is not None and s.material.name == mat.name]
        if not slots:
            continue
        total = len(mesh.polygons)
        if not total:
            continue
        import numpy as np
        mats = np.empty(total, dtype=np.int32)
        mesh.polygons.foreach_get("material_index", mats)
        mask = np.isin(mats, slots)
        if not mask.any():
            continue
        normals = np.empty(total * 3, dtype=np.float32)
        mesh.polygons.foreach_get("normal", normals)
        areas = np.empty(total, dtype=np.float32)
        mesh.polygons.foreach_get("area", areas)
        avg = (normals.reshape(-1, 3)[mask] * areas[mask, None]).sum(axis=0)
        length = float((avg * avg).sum() ** 0.5)
        if length > 1e-6:
            n = avg / length
            try:
                mw = obj.matrix_world.to_3x3()
                world = (mw @ Vector((float(n[0]), float(n[1]), float(n[2]))))
                return tuple(world.normalized())
            except Exception:
                return (float(n[0]), float(n[1]), float(n[2]))
    return None


def face_materials(scene):
    return guess_face_materials(scene)


def guess_face_materials(scene):
    out = []
    for mat in bpy.data.materials:
        if not mat.users or not usable_material(mat):
            continue
        name = (mat.name or "").lower()
        if any(h in name for h in _FACE_NON):
            continue
        if any(h in name for h in FACE_HINTS + _FACE_EXTRA):
            out.append(mat)
    out.sort(key=lambda m: m.name)
    return out


def find_armature(scene=None, bone_name=""):
    scene = scene if scene is not None else bpy.context.scene
    ref = bpy.data.objects.get(HEAD_REF_NAME)
    if ref is not None and ref.parent is not None and ref.parent.type == "ARMATURE":
        return ref.parent
    armatures = [o for o in scene.objects if o.type == "ARMATURE"]
    if not armatures:
        return None
    for arm in armatures:
        if bone_name and arm.pose and arm.pose.bones.get(bone_name):
            return arm
    return armatures[0]


def takeover_toon(mat, enable):
    """把卡渲自身的明暗压掉，交给我们的阴影层。"""
    if not mat.use_nodes or mat.node_tree is None:
        return
    tree = mat.node_tree
    if enable:
        backup = []
        for node in _nodes(tree):
            if node.type != "GROUP" or node.node_tree is None:
                continue
            for name in TAKEOVER_BV:
                sock = node.inputs.get(name)
                if sock is not None and not sock.is_linked:
                    backup.append((node.name, name, sock.default_value))
                    try:
                        sock.default_value = 0.0
                    except Exception:
                        pass
        if backup:
            try:
                mat["mms_toon_backup"] = repr(backup)
            except Exception:
                pass
    else:
        raw = mat.get("mms_toon_backup")
        if not raw:
            return
        try:
            backup = eval(raw, {"__builtins__": {}}, {})
        except Exception:
            return
        for node_name, name, value in backup:
            node = tree.nodes.get(node_name)
            if node is None:
                continue
            sock = node.inputs.get(name)
            if sock is not None and not sock.is_linked:
                try:
                    sock.default_value = value
                except Exception:
                    pass
        try:
            del mat["mms_toon_backup"]
        except Exception:
            pass
