# -*- coding: utf-8 -*-
"""LDQ Penumbra · 半影 —— 属性、面板与操作符。"""

import os
import subprocess

import bpy
import numpy as np
from mathutils import kdtree
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup

from . import gs_core as core

try:  # 面板上显示版本号，方便确认装的是哪一版
    from . import bl_info as _BL_INFO
    VERSION = ".".join(str(x) for x in _BL_INFO.get("version", (0, 0, 0)))
except Exception:
    VERSION = "?"

FACE_HINTS = ("面", "顔", "颜", "臉", "脸", "face", "Face", "FACE", "kao")
# 嘴唇在 SDF 里是单独一块 UV（被完全覆盖），不一起加就会出现「阴影绕着嘴走一圈」
MOUTH_HINTS = ("唇", "くちびる", "lip", "Lip", "LIP")
FACE_EXCLUDE = ("目", "眉", "睫", "口内", "二重", "hi", "edge", "disabled")


# ---------------------------------------------------------------------------
# 属性
# ---------------------------------------------------------------------------

def _follow_object_changed(self, context):
    core.refresh_face_drivers(context.scene)


def _ensure_handlers():
    """文件加载会把我们挂的 handler 清掉，凡是能拿到机会就补挂回去。"""
    try:
        if _on_load not in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.append(_on_load)
        if _on_frame not in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.append(_on_frame)
    except Exception:
        pass


def _sync(self, context):
    scene = self.id_data
    if not isinstance(scene, bpy.types.Scene):
        return
    _ensure_handlers()
    core.sync_all(scene)


# 时间线上改了「方位角」这类动画属性时，Blender 不会调用属性 update 回调，
# 所以每帧把面板值推进节点一次（只有真挂了阴影层才会写，很快）。
def _on_frame(scene, depsgraph=None):
    try:
        core.sync_values(scene)
    except Exception:
        pass


KEY_PROPS = ("body_az", "body_el", "face_az", "face_az_offset")


def _dir_fcurves(scene):
    ad = scene.animation_data
    if ad is None or ad.action is None:
        return []
    return [fc for fc in ad.action.fcurves
            if any(("gsb2." + n) in fc.data_path for n in KEY_PROPS)]


def _apply_interp(scene, mode):
    """把方向曲线的插值方式改成线性 / 平滑（缓入缓出）/ 贝塞尔。"""
    count = 0
    for fc in _dir_fcurves(scene):
        for kp in fc.keyframe_points:
            if mode == "LINEAR":
                kp.interpolation = "LINEAR"
            else:
                kp.interpolation = "BEZIER"
                kind = "AUTO_CLAMPED" if mode == "SMOOTH" else "AUTO"
                kp.handle_left_type = kind
                kp.handle_right_type = kind
            count += 1
        try:
            fc.update()
        except Exception:
            pass
    return count


def _on_interp_change(self, context):
    scene = self.id_data
    if not isinstance(scene, bpy.types.Scene):
        return
    _apply_interp(scene, self.key_interp)


class GSB2_FaceMat(PropertyGroup):
    mat: PointerProperty(name="材质", type=bpy.types.Material)


class GSB2_Props(PropertyGroup):
    # ---- 身体阴影 ----
    # 开关已从界面移除：应用即启用，取消阴影用「还原」
    body_az: FloatProperty(name="方位角", description="0 = 正前方，正数向左转",
                           default=-35.0, min=-180.0, max=180.0, update=_sync)
    body_el: FloatProperty(name="仰角", description="0 = 平射，90 = 顶光",
                           default=25.0, min=-89.0, max=89.0, update=_sync)
    body_soft: FloatProperty(name="分界软硬", description="越小越硬边（三渲二一般 0.02~0.08）",
                             default=0.06, min=0.002, max=1.0, update=_sync)
    body_depth: FloatProperty(name="阴影深浅", description="0 = 不压暗，1 = 完全用阴影色",
                              default=0.55, min=0.0, max=1.0, update=_sync)
    body_strength: FloatProperty(name="阴影强度", default=1.0, min=0.0, max=1.0,
                                 update=_sync)
    body_color: FloatVectorProperty(name="阴影色", subtype="COLOR", size=4,
                                    default=(0.70, 0.66, 0.80, 1.0),
                                    min=0.0, max=1.0, update=_sync)
    body_rim: FloatProperty(name="边缘光", description="暗部轮廓的补光强度",
                            default=0.0, min=0.0, max=1.0, update=_sync)
    body_ao: FloatProperty(name="AO 参与", description="把 EEVEE 环境光遮蔽压进阴影（0 = 关）",
                           default=0.0, min=0.0, max=1.0, update=_sync)

    # ---- 脸部 SDF ----

    face_sdf: PointerProperty(name="SDF 贴图", type=bpy.types.Image, update=_sync)
    face_follow_object: BoolProperty(
        name="跟随人物旋转",
        description="人物整体转动（转物体 / 全ての親 / センター）时，脸部阴影跟着一起转",
        default=True,
        update=_follow_object_changed,
    )
    face_follow_body: BoolProperty(name="方向跟随身体阴影", default=True, update=_sync)
    face_az: FloatProperty(name="脸部光方位角", default=-35.0, min=-180.0, max=180.0,
                           update=_sync)
    face_az_offset: FloatProperty(name="相对身体偏移", default=0.0,
                                  min=-180.0, max=180.0, update=_sync)
    face_soft: FloatProperty(name="边界柔化", default=0.03, min=0.002, max=1.0,
                             update=_sync)
    face_depth: FloatProperty(name="阴影深浅", default=0.50, min=0.0, max=1.0,
                              update=_sync)
    face_strength: FloatProperty(name="阴影强度", default=1.0, min=0.0, max=1.0,
                                 update=_sync)
    face_color: FloatVectorProperty(name="阴影色", subtype="COLOR", size=4,
                                    default=(0.72, 0.62, 0.78, 1.0),
                                    min=0.0, max=1.0, update=_sync)
    face_flip: BoolProperty(name="左右通道互换", description="阴影落在错误一侧时勾上（正常情况不需要）",
                            default=False, update=_sync)
    face_head_bone: StringProperty(name="头部骨骼", default="頭", update=_sync)
    head_offset: FloatProperty(name="头部朝向偏移", description="校正面朝方向用（度）",
                               default=0.0, min=-180.0, max=180.0, update=_sync)

    key_interp: EnumProperty(
        name="插值",
        description="方向关键帧之间的过渡方式",
        items=[
            ("SMOOTH", "平滑（缓入缓出）", "贝塞尔 + 自动钳制手柄，起停柔和，不会过冲"),
            ("LINEAR", "线性", "匀速转动，适合规整的匀速扫光"),
            ("BEZIER", "贝塞尔（默认）", "Blender 默认手柄，可能会过冲（转过头再回来）"),
        ],
        default="SMOOTH",
        update=_on_interp_change,
    )

    # ---- 接管 ----
    takeover: BoolProperty(name="压掉原卡渲阴影", description=(
        "把 BVToon / MMT 自带的阴影强度归零，避免和我们叠加成双重阴影。"
        "原值会记下来，点「还原」时全部还回去"), default=True, update=_sync)

    # ---- SDF 工具 ----
    sdf_blender: StringProperty(
        name="5.2 的 Blender", subtype="FILE_PATH",
        default=r"D:\GooKit\blender-5.2.4-windows-x64\blender.exe")
    sdf_scene: StringProperty(
        name="SDF 工程", subtype="FILE_PATH",
        default=r"D:\GooKit\Projects\Lumine_SDF_52.blend")
    sdf_addon: StringProperty(
        name="插件模块名", default="bl_ext.user_default.anime_sdf_gen")


class GSB2_Scene(PropertyGroup):
    pass


# ---------------------------------------------------------------------------
# 操作符
# ---------------------------------------------------------------------------

def _face_set(scene):
    return {item.mat.name for item in scene.gsb2_face_mats if item.mat is not None}


def _apply(scene, objs, do_body, do_face_only):
    ctx = scene.gsb2
    mats = core.materials_of(objs)
    arm = None
    for obj in objs:
        arm = core.armature_of(obj)
        if arm is not None:
            break
    face_set = _face_set(scene)
    body_n = face_n = 0
    for mat in mats:
        has_sdf_face = (ctx.face_sdf is not None and mat.name in face_set)
        if do_face_only:
            want_face = has_sdf_face
            # 脸部材质一旦有了 SDF 层，就不该再叠身体那层（会变成两重阴影）
            want_body = (not has_sdf_face) and core.body_node_of(mat) is not None
        else:
            want_face = has_sdf_face
            want_body = not has_sdf_face
        if not want_body and not want_face:
            continue
        b, f = core.apply_material(mat, ctx, want_body, want_face, arm)
        body_n += 1 if b else 0
        face_n += 1 if f else 0
    core.takeover_mmt_scene(scene, bool(ctx.takeover))
    return body_n, face_n


class GSB_OT_apply_body(Operator):
    bl_idname = "gsb.apply_body"
    bl_label = "应用 / 更新阴影"
    bl_description = "给选中模型的所有材质加身体阴影层（必要时连带脸部 SDF 层）"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        objs = core.targets_from_selection(context)
        if not objs:
            self.report({"WARNING"}, "先选中一个网格模型")
            return {"CANCELLED"}
        body_n, face_n = _apply(scene, objs, True, False)
        if body_n == 0 and face_n == 0:
            self.report({"WARNING"}, "没有可用材质（描边/刚体材质会跳过）")
            return {"CANCELLED"}
        self.report({"INFO"}, "身体阴影 %d 个材质，脸部阴影 %d 个材质" % (body_n, face_n))
        return {"FINISHED"}


class GSB_OT_apply_face(Operator):
    bl_idname = "gsb.apply_face"
    bl_label = "只更新脸部 SDF"
    bl_description = "在「脸部材质」列表里的材质上重建 SDF 阴影层，身体阴影保持不变"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        ctx = context.scene.gsb2
        if ctx.face_sdf is None:
            self.report({"WARNING"}, "还没选 SDF 贴图")
            return {"CANCELLED"}
        objs = core.targets_from_selection(context)
        if not objs:
            objs = [o for o in context.scene.objects if o.type == "MESH"]
        _, face_n = _apply(context.scene, objs, False, True)
        if face_n == 0:
            self.report({"WARNING"}, "选中的模型上没有「脸部材质」，先去列表里加")
            return {"CANCELLED"}
        self.report({"INFO"}, "脸部阴影已更新：%d 个材质" % face_n)
        return {"FINISHED"}


class GSB_OT_remove(Operator):
    bl_idname = "gsb.remove_all"
    bl_label = "还原（移除全部阴影层）"
    bl_description = "删掉本插件插进去的节点，把卡渲原来的参数还回去"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        n = core.clear_all(context.scene)
        self.report({"INFO"}, "已还原 %d 个材质" % n)
        return {"FINISHED"}


def _guess_face_materials(scene):
    """按材质名 / 贴图名猜面部皮肤材质，写进列表并返回。"""
    scene.gsb2_face_mats.clear()
    found = []
    for mat in bpy.data.materials:
        if not core.usable_material(mat):
            continue
        name = mat.name
        if any(x in name for x in FACE_EXCLUDE):
            continue
        score = 0
        if any(h in name for h in FACE_HINTS):
            score += 2
        if any(h in name for h in MOUTH_HINTS):
            score += 2
        tex = core.base_tex_node(mat)
        if tex is not None and tex.image is not None and "face" in tex.image.name.lower():
            score += 1
        if score >= 2:
            found.append(mat)
    for mat in found:
        item = scene.gsb2_face_mats.add()
        item.mat = mat
    return found


class GSB_OT_face_auto(Operator):
    bl_idname = "gsb.face_auto"
    bl_label = "自动识别面部材质"
    bl_description = "按材质名和贴图名猜出面部皮肤材质"

    def execute(self, context):
        found = _guess_face_materials(context.scene)
        if not found:
            self.report({"WARNING"}, "没猜出来，手动把面部材质加进列表")
            return {"CANCELLED"}
        self.report({"INFO"}, "识别到 %d 个：%s" % (
            len(found), "、".join(m.name for m in found)))
        return {"FINISHED"}


class GSB_OT_face_add(Operator):
    bl_idname = "gsb.face_add"
    bl_label = "加当前材质"
    bl_description = "把当前对象的激活材质加进「脸部材质」列表"

    def execute(self, context):
        scene = context.scene
        obj = context.active_object
        mat = None
        if obj is not None and obj.type == "MESH" and obj.active_material is not None:
            mat = obj.active_material
        if mat is None:
            self.report({"WARNING"}, "当前对象没有激活材质")
            return {"CANCELLED"}
        for item in scene.gsb2_face_mats:
            if item.mat == mat:
                self.report({"INFO"}, "已经在列表里了")
                return {"CANCELLED"}
        item = scene.gsb2_face_mats.add()
        item.mat = mat
        self.report({"INFO"}, "已加入：%s" % mat.name)
        return {"FINISHED"}


class GSB_OT_import_sdf(Operator):
    bl_idname = "gsb.import_sdf"
    bl_label = "导入 SDF 贴图…"
    bl_description = "从 Anime SDF Gen 导出的贴图里选一张（R=左 G=右 B=覆盖）"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.png;*.tga;*.tif;*.tiff;*.exr;*.jpg;*.jpeg",
                                options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        scene = context.scene
        ctx = scene.gsb2
        path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(path):
            self.report({"ERROR"}, "找不到文件：%s" % path)
            return {"CANCELLED"}
        img = bpy.data.images.load(path, check_existing=True)
        img.colorspace_settings.name = "Non-Color"
        ctx.face_sdf = img
        self.report({"INFO"}, "已载入 %s (%dx%d)" % (img.name, img.size[0], img.size[1]))
        if not _face_set(scene):
            _guess_face_materials(scene)
        # 整个场景的网格一起更新：脸部材质改挂 SDF 层，同时把脸上的身体层摘掉
        meshes = [o for o in scene.objects if o.type == "MESH"]
        if meshes:
            _, face_n = _apply(scene, meshes, False, True)
            self.report({"INFO"},
                        "已更新 %d 个脸部材质（脸上原有的身体阴影已移除）" % face_n)
        return {"FINISHED"}


class GSB_OT_key_direction(Operator):
    bl_idname = "gsb.key_direction"
    bl_label = "插入方向关键帧"
    bl_description = ("在当前帧给阴影方向（身体方位角/仰角、脸部方位角/偏移）打关键帧；"
                      "之后拖时间线，阴影方向会跟着变")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        ctx = scene.gsb2
        frame = scene.frame_current
        _ensure_handlers()
        for name in KEY_PROPS:
            ctx.keyframe_insert(name, frame=frame)
        _apply_interp(scene, ctx.key_interp)
        core.sync_values(scene)
        self.report({"INFO"}, "已在第 %d 帧插入方向关键帧（%s）"
                    % (frame, ctx.key_interp))
        return {"FINISHED"}


class GSB_OT_key_clear(Operator):
    bl_idname = "gsb.key_clear"
    bl_label = "删除方向关键帧"
    bl_description = "把所有阴影方向的关键帧删掉（方向改回面板上的固定值）"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        ad = scene.animation_data
        removed = 0
        if ad is not None and ad.action is not None:
            action = ad.action
            for fc in list(action.fcurves):
                if any(("gsb2." + n) in fc.data_path for n in KEY_PROPS):
                    action.fcurves.remove(fc)
                    removed += 1
        core.sync_values(scene)
        self.report({"INFO"}, "删掉 %d 条方向曲线" % removed)
        return {"FINISHED"}


class GSB_OT_check_follow(Operator):
    bl_idname = "gsb.check_follow"
    bl_label = "检查脸部跟随"
    bl_description = "打印脸部阴影的锚点 / driver / 当前 yaw，用来排查「转人物脸不动」"

    def execute(self, context):
        scene = context.scene
        ctx = scene.gsb2
        arm = core.find_armature(scene, ctx.face_head_bone)
        ref = bpy.data.objects.get(core.HEAD_REF_NAME)
        lines = []
        lines.append("跟随物体=%s" % ("开" if ctx.face_follow_object else "关"))
        lines.append("骨架=%s" % (arm.name if arm else "无"))
        if ref is None:
            lines.append("锚点=不存在")
        else:
            lines.append("锚点=%s 父级=%s/%s 挂在=%s" % (
                ref.name,
                ref.parent.name if ref.parent else "无",
                ref.parent_type,
                ref.parent_bone or "-"))
            lines.append("锚点世界Z=%.4f" % ref.matrix_world.to_euler().z)
        ok_mats = bad_mats = 0
        sample = ""
        for mat in core.face_materials(scene):
            drv = core.yaw_driver(mat)
            good = core.yaw_driver_ok(drv, ctx.face_follow_object, arm,
                                      ctx.face_head_bone)
            ok_mats += 1 if good else 0
            bad_mats += 0 if good else 1
            if not sample and drv is not None:
                vs = []
                for v in drv.variables:
                    t = v.targets[0]
                    vs.append("%s->%s.%s/%s" % (
                        v.name,
                        t.id.name if t.id else "None",
                        t.transform_type, t.transform_space))
                sample = "%s: %s | %s" % (mat.name, drv.expression,
                                          ",".join(vs))
        lines.append("driver 正常 %d / 异常 %d" % (ok_mats, bad_mats))
        if sample:
            lines.append(sample)
        msg = " | ".join(lines)
        print("[GSB] " + msg)
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class GSB_OT_scan(Operator):
    bl_idname = "gsb.scan"
    bl_label = "统计材质"
    bl_description = "看看这个工程里有多少 BVToon / MMT / 普通材质"

    def execute(self, context):
        st = core.scan(context.scene)
        self.report({"INFO"},
                    "BVToon %d，MMT %d，普通 %d，描边 %d；已挂身体阴影 %d，脸部 %d"
                    % (st["bv"], st["mmt"], st["plain"], st["edge"],
                       st["body"], st["face"]))
        return {"FINISHED"}


class GSB_OT_check_sdf(Operator):
    bl_idname = "gsb.check_sdf"
    bl_label = "检查 SDF 贴图"
    bl_description = "按 SDF_GUI_步骤.md 的规格检查：尺寸、色彩空间、B 通道覆盖"

    def execute(self, context):
        ctx = context.scene.gsb2
        img = ctx.face_sdf
        if img is None:
            self.report({"WARNING"}, "还没选 SDF 贴图")
            return {"CANCELLED"}
        lines = []
        w, h = img.size
        lines.append("%dx%d" % (w, h))
        if w != h:
            lines.append("不是正方形")
        cs = img.colorspace_settings.name
        lines.append("色彩空间=%s" % cs)
        if cs != "Non-Color":
            if img.source == "FILE" and img.filepath:
                img.colorspace_settings.name = "Non-Color"
                img.reload()
                lines.append("已改成 Non-Color")
            else:
                lines.append("请手动设成 Non-Color（生成图无法自动改，改了会把像素清零）")
        try:
            import numpy as np
            buf = np.empty(w * h * 4, dtype="f")
            img.pixels.foreach_get(buf)
            px = buf.reshape(-1, 4)
            b = px[:, 2]
            lines.append("B 最大 %.2f，>0.5 占比 %.1f%%" % (b.max(), 100.0 * (b > 0.5).mean()))
            lines.append("R %.2f~%.2f，G %.2f~%.2f"
                         % (px[:, 0].min(), px[:, 0].max(),
                            px[:, 1].min(), px[:, 1].max()))
        except Exception as exc:
            lines.append("像素统计失败：%s" % exc)
        self.report({"INFO"}, " | ".join(lines))
        return {"FINISHED"}


class GSB_OT_rebuild(Operator):
    bl_idname = "gsb.rebuild_groups"
    bl_label = "重建节点组"
    bl_description = "参数改过以后、或者节点组坏了，重建并重新应用到选中模型"

    def execute(self, context):
        for name in (core.BODY_GROUP, core.OVERLAY_GROUP):
            old = bpy.data.node_groups.get(name)
            if old is not None:
                old.use_fake_user = False
                bpy.data.node_groups.remove(old)
        core.build_body_group()
        core.build_overlay_group()
        self.report({"INFO"}, "已重建节点组，重新应用一次即可")
        return {"FINISHED"}


class GSB_OT_relink(Operator):
    bl_idname = "gsb.relink_images"
    bl_label = "修复丢失的贴图路径"
    bl_description = ("扫一遍文件里找不到的贴图，按文件名在工程目录 / E:\\Work / E:\\tex 里找回来。"
                      "（这是工程自身的问题，与本插件无关，顺手修一下）")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        blend_dir = ""
        if bpy.data.filepath:
            blend_dir = os.path.dirname(bpy.data.filepath)
        roots = [r for r in (blend_dir, r"E:\Work", r"E:\tex", r"E:\Work\Model") if r]
        missing = []
        for img in bpy.data.images:
            if img.source != "FILE" or not img.filepath:
                continue
            path = bpy.path.abspath(img.filepath)
            if not os.path.isfile(path):
                missing.append(img)
        if not missing:
            self.report({"INFO"}, "没有丢失的贴图")
            return {"CANCELLED"}

        wanted = {os.path.basename(bpy.path.abspath(i.filepath)).lower(): i for i in missing}
        found = {}
        seen = 0
        for root in roots:
            if not os.path.isdir(root) or len(found) == len(wanted):
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                seen += len(filenames)
                for name in filenames:
                    key = name.lower()
                    if key in wanted and key not in found:
                        found[key] = os.path.join(dirpath, name)
                if seen > 400000 or len(found) == len(wanted):
                    break
        fixed = 0
        for key, path in found.items():
            img = wanted[key]
            img.filepath = path
            try:
                img.reload()
            except Exception:
                pass
            if tuple(img.size) != (0, 0):
                fixed += 1
        self.report({"INFO"}, "丢失 %d 张，找回 %d 张（扫描 %d 个文件）"
                    % (len(missing), fixed, seen))
        return {"FINISHED"}


class GSB_OT_open_sdf(Operator):
    bl_idname = "gsb.open_sdf"
    bl_label = "打开 SDF 制作工具（5.2.4）"
    bl_description = "启动 Blender 5.2.4 + Anime SDF Gen 并打开 SDF 工程，剩下你来画"

    def execute(self, context):
        ctx = context.scene.gsb2
        exe = bpy.path.abspath(ctx.sdf_blender)
        if not os.path.isfile(exe):
            self.report({"ERROR"}, "找不到 Blender：%s" % exe)
            return {"CANCELLED"}
        scene_path = bpy.path.abspath(ctx.sdf_scene)
        expr = ("import bpy; bpy.ops.preferences.addon_enable(module='%s'); "
                "print('GSB: Anime SDF Gen enabled')" % ctx.sdf_addon)
        args = [exe, "--python-expr", expr]
        if os.path.isfile(scene_path):
            args.append(scene_path)
        try:
            subprocess.Popen(args)
        except Exception as exc:
            self.report({"ERROR"}, "启动失败：%s" % exc)
            return {"CANCELLED"}
        self.report({"INFO"}, "已启动 5.2.4：%s" % (scene_path if os.path.isfile(scene_path) else exe))
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# 面板
# ---------------------------------------------------------------------------

def _face_mat_names(scene):
    return [i.mat.name for i in scene.gsb2_face_mats if i.mat is not None]


class GSB_PT_main(Panel):
    bl_idname = "GSB_PT_main"
    bl_label = "LDQ · 半影阴影"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "LDQ"

    def draw(self, context):
        scene = context.scene
        ctx = scene.gsb2
        lt = self.layout

        tip = lt.row()
        tip.label(text="版本 %s @齐德龙东强" % VERSION, icon="INFO")

        col = lt.column(align=True)
        col.scale_y = 1.7
        col.operator("gsb.apply_body", text="应用 / 更新阴影", icon="SHADING_SOLID")
        lt.operator("gsb.remove_all", text="还原（移除全部阴影层）", icon="LOOP_BACK")

        body_n, face_n = core.count_layers()
        box = lt.box()
        box.label(text="已挂：身体 %d · 脸部 %d 个材质" % (body_n, face_n),
                  icon="NODETREE")
        if ctx.face_sdf is None:
            box.label(text="还没导入 SDF 贴图", icon="ERROR")
        else:
            img = ctx.face_sdf
            box.label(text="SDF：%s  %dx%d" % (img.name, img.size[0], img.size[1]),
                      icon="IMAGE_DATA")
        mats = _face_mat_names(scene)
        box.label(text="脸部材质：" + ("、".join(mats) if mats else "（未指定）"))


class GSB_PT_body(Panel):
    bl_idname = "GSB_PT_body"
    bl_label = "身体阴影"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "LDQ"
    bl_parent_id = "GSB_PT_main"

    def draw(self, context):
        ctx = context.scene.gsb2
        lt = self.layout
        lt.use_property_split = True
        lt.use_property_decorate = False
        col = lt.column()
        col.prop(ctx, "body_az", slider=True)
        col.prop(ctx, "body_el", slider=True)

        box_k = col.box()
        box_k.label(text="时间线动画", icon="KEYTYPE_KEYFRAME_VEC")
        r = box_k.row(align=True)
        r.operator("gsb.key_direction", text="插入方向关键帧", icon="KEYFRAME_HLT")
        r.operator("gsb.key_clear", text="", icon="X")
        box_k.prop(ctx, "key_interp")
        box_k.label(text="第 %d 帧" % context.scene.frame_current, icon="TIME")
        col.prop(ctx, "body_soft")
        col.prop(ctx, "body_depth", slider=True)
        col.prop(ctx, "body_strength", slider=True)
        row = col.row()
        row.use_property_split = False
        row.prop(ctx, "body_color")
        adv = col.column(align=True)
        adv.use_property_split = True
        adv.prop(ctx, "body_rim", slider=True)
        adv.prop(ctx, "body_ao", slider=True)


class GSB_PT_face(Panel):
    bl_idname = "GSB_PT_face"
    bl_label = "脸部 SDF 阴影"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "LDQ"
    bl_parent_id = "GSB_PT_main"

    def draw(self, context):
        scene = context.scene
        ctx = scene.gsb2
        lt = self.layout
        lt.use_property_split = True
        lt.use_property_decorate = False
        col = lt.column()

        row = col.row(align=True)
        row.prop(ctx, "face_sdf", text="")
        row.operator("gsb.import_sdf", text="导入…", icon="FILEBROWSER")

        col.separator()
        row = col.row(align=True)
        row.prop(ctx, "face_follow_body")
        if ctx.face_follow_body:
            col.prop(ctx, "face_az_offset", slider=True)
        else:
            col.prop(ctx, "face_az", slider=True)

        col.prop(ctx, "face_soft")
        col.prop(ctx, "face_depth", slider=True)
        col.prop(ctx, "face_strength", slider=True)
        r = col.row()
        r.use_property_split = False
        r.prop(ctx, "face_color")

        col.separator()
        box = col.box()
        box.label(text="方向修正", icon="ORIENTATION_GLOBAL")
        box.prop(ctx, "face_flip")
        box.prop(ctx, "face_follow_object")

        col.separator()
        box2 = col.box()
        box2.use_property_split = True
        box2.label(text="脸部材质")
        if not scene.gsb2_face_mats:
            box2.label(text="（空，点下面的“识别”）", icon="ERROR")
        for i, item in enumerate(scene.gsb2_face_mats):
            r = box2.row(align=True)
            r.label(text=item.mat.name if item.mat else "—")
            op = r.operator("gsb.face_remove", text="", icon="X")
            op.index = i
        r = box2.row(align=True)
        r.operator("gsb.face_auto", text="识别", icon="VIEWZOOM")
        r.operator("gsb.face_add", text="加当前材质", icon="ADD")


class GSB_PT_tool(Panel):
    bl_idname = "GSB_PT_tool"
    bl_label = "制作 SDF 贴图"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "LDQ"
    bl_parent_id = "GSB_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        ctx = context.scene.gsb2
        lt = self.layout
        lt.use_property_split = True
        lt.label(text="打开 5.2.4 + Anime SDF Gen，画完导出，", icon="INFO")
        lt.label(text="再回上面的「脸部 SDF 阴影」导入。")
        lt.scale_y = 1.4
        lt.operator("gsb.open_sdf", icon="PLAY")
        lt.separator()
        lt.prop(ctx, "sdf_blender")
        lt.prop(ctx, "sdf_scene")
        lt.prop(ctx, "sdf_addon")


class GSB_PT_more(Panel):
    bl_idname = "GSB_PT_more"
    bl_label = "维护 / 检查"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "LDQ"
    bl_parent_id = "GSB_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        ctx = context.scene.gsb2
        lt = self.layout
        lt.use_property_split = True
        row = lt.row(align=True)
        row.operator("gsb.check_follow", icon="DRIVER")
        row.operator("gsb.check_sdf", text="检查 SDF", icon="CHECKMARK")
        row.operator("gsb.scan", text="统计材质", icon="INFO")
        lt.operator("gsb.relink_images", text="修复丢失的贴图路径", icon="FILE_REFRESH")
        lt.operator("gsb.rebuild_groups", text="重建阴影节点组", icon="NODETREE")
        lt.separator()
        lt.label(text="高级")
        lt.prop(ctx, "takeover")
        lt.prop(ctx, "face_head_bone")
        lt.prop(ctx, "head_offset", slider=True)


class GSB_OT_face_remove(Operator):
    bl_idname = "gsb.face_remove"
    bl_label = "移除"
    index: IntProperty(default=-1)

    def execute(self, context):
        scene = context.scene
        if 0 <= self.index < len(scene.gsb2_face_mats):
            scene.gsb2_face_mats.remove(self.index)
        return {"FINISHED"}


def _guard_panels():
    """给每个面板的 draw 包一层 try/except。

    背景：一个不合法的 icon 名（例如 5.1 里不存在的 INSERTKEY）会让
    layout.operator() 在 draw 中途抛 TypeError，Blender 只会把这条
    异常打到控制台，面板里**这个控件之后的所有行都不再绘制**，看起来
    就像"功能被删了"。所以这里兜一层：出错照旧打印堆栈，同时在面板里
    显示一行红字，用户能立刻知道是绘制报错，而不是功能丢失。
    """
    def wrap(cls):
        orig = getattr(cls, "draw", None)
        if orig is None or getattr(orig, "_gsb_guarded", False):
            return

        def draw(self, context):
            try:
                orig(self, context)
            except Exception as ex:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                try:
                    self.layout.label(text="面板绘制出错：%s" % ex, icon="ERROR")
                except Exception:
                    pass

        draw._gsb_guarded = True
        cls.draw = draw

    for cls in (GSB_PT_main, GSB_PT_body, GSB_PT_face, GSB_PT_tool, GSB_PT_more):
        wrap(cls)


_guard_panels()


CLASSES = (
    GSB2_FaceMat,
    GSB2_Props,
    GSB_OT_apply_body,
    GSB_OT_apply_face,
    GSB_OT_remove,
    GSB_OT_face_auto,
    GSB_OT_face_add,
    GSB_OT_face_remove,
    GSB_OT_import_sdf,
    GSB_OT_relink,
    GSB_OT_check_follow,
    GSB_OT_key_direction,
    GSB_OT_key_clear,
    GSB_OT_scan,
    GSB_OT_check_sdf,
    GSB_OT_rebuild,
    GSB_OT_open_sdf,
    GSB_PT_main,
    GSB_PT_body,
    GSB_PT_face,
    GSB_PT_tool,
    GSB_PT_more,
)


def _heal_all():
    try:
        core.build_body_group()   # 组内部结构升级（边缘光方向修正）就地重建
    except Exception:
        pass
    n = 0
    for scene in bpy.data.scenes:
        ctx = getattr(scene, "gsb2", None)
        if ctx is None:
            continue
        try:
            n += core.heal_face_layers(scene, ctx)
        except Exception:
            pass
    return n


def _on_load(_dummy=None):
    """打开文件后自检一次：把旧版本留下的脸部节点 / driver 升级掉。"""
    _heal_all()


def _heal_timer():
    """保险：文件加载会清掉 load_post，这里重新挂上并顺手自检。"""
    try:
        handlers = bpy.app.handlers.load_post
        if _on_load not in handlers:
            handlers.append(_on_load)
        frames = bpy.app.handlers.frame_change_post
        if _on_frame not in frames:
            frames.append(_on_frame)
    except Exception:
        pass
    _heal_all()
    return 2.0


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    handlers = bpy.app.handlers.load_post
    if _on_load not in handlers:
        handlers.append(_on_load)
    frames = bpy.app.handlers.frame_change_post
    if _on_frame not in frames:
        frames.append(_on_frame)
    if not bpy.app.timers.is_registered(_heal_timer):
        bpy.app.timers.register(_heal_timer, first_interval=1.5, persistent=True)
    bpy.types.Scene.gsb2 = PointerProperty(type=GSB2_Props)
    bpy.types.Scene.gsb2_face_mats = CollectionProperty(type=GSB2_FaceMat)
    print("LDQ Penumbra %s 已加载（侧栏 LDQ 页签）" % VERSION)


def unregister():
    handlers = bpy.app.handlers.load_post
    while _on_load in handlers:
        handlers.remove(_on_load)
    frames = bpy.app.handlers.frame_change_post
    while _on_frame in frames:
        frames.remove(_on_frame)
    if bpy.app.timers.is_registered(_heal_timer):
        bpy.app.timers.unregister(_heal_timer)
    del bpy.types.Scene.gsb2
    del bpy.types.Scene.gsb2_face_mats
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
