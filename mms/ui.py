"""MMS 面板与操作符 —— 只留必要的控件，其余收进「高级」。"""

import math
import os

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)

from . import core, sdf_bake


def ColorProperty(**kwargs):
    """bpy.props 没有 ColorProperty，颜色就是带 subtype 的四维浮点。"""
    kwargs.pop("subtype", None)
    kwargs.setdefault("size", 4)
    kwargs.setdefault("min", 0.0)
    kwargs.setdefault("max", 1.0)
    return FloatVectorProperty(subtype="COLOR", **kwargs)


def _touch(self, context):
    """任何参数改动都立刻同步到节点（拖动滑块时是实时的）。"""
    try:
        core.sync_values(context.scene)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 属性
# ---------------------------------------------------------------------------

class MMS_Properties(bpy.types.PropertyGroup):
    # 光照
    body_az: FloatProperty(name="方位角", subtype="ANGLE", default=0.0,
                           min=-math.pi * 2, max=math.pi * 2, update=_touch)
    body_el: FloatProperty(name="仰角", subtype="ANGLE", default=0.35,
                           min=-math.pi, max=math.pi, update=_touch)
    light_bind: PointerProperty(name="绑定光源", type=bpy.types.Object, update=_touch)
    light_color: ColorProperty(name="亮面色", default=(1.0, 1.0, 1.0, 1.0), update=_touch,
                               description="受光面乘上的颜色，白色 = 不染色")

    # 身体
    body_single: BoolProperty(name="单边界", default=True, update=_touch,
                              description="关掉后阴影分成两层：外层浅、内层深")
    body_gap: FloatProperty(name="间距", default=0.25, min=0.0, max=0.9, update=_touch)
    body_color: ColorProperty(name="阴影色", default=(0.70, 0.66, 0.80, 1.0), update=_touch)
    body_outer: ColorProperty(name="外层色", default=(0.92, 0.88, 0.96, 1.0), update=_touch)
    body_depth: FloatProperty(name="深浅", default=0.55, min=0.0, max=1.0, update=_touch)
    body_soft: FloatProperty(name="软边", default=0.08, min=0.003, max=0.9, update=_touch,
                             description="分界过渡的宽度，越大越接近 mmtoon 那种厚半影")
    body_strength: FloatProperty(name="强度", default=1.0, min=0.0, max=4.0, update=_touch)
    body_rim: FloatProperty(name="边缘光", default=0.0, min=0.0, max=1.0, update=_touch)
    body_ao: FloatProperty(name="AO", default=0.0, min=0.0, max=1.0, update=_touch)

    # 脸部
    face_follow: BoolProperty(name="跟随头部", default=True, update=_touch)
    face_az: FloatProperty(name="脸部方位角", subtype="ANGLE", default=0.0,
                           min=-math.pi * 2, max=math.pi * 2, update=_touch)
    face_offset: FloatProperty(name="偏移", subtype="ANGLE", default=0.0,
                               min=-math.pi, max=math.pi, update=_touch)
    face_single: BoolProperty(name="单边界", default=True, update=_touch)
    face_gap: FloatProperty(name="间距", default=0.04, min=0.0, max=0.5, update=_touch)
    face_color: ColorProperty(name="脸部阴影色", default=(0.72, 0.62, 0.78, 1.0), update=_touch)
    face_outer: ColorProperty(name="脸部外层色", default=(0.90, 0.84, 0.94, 1.0), update=_touch)
    face_depth: FloatProperty(name="脸部深浅", default=0.5, min=0.0, max=1.0, update=_touch)
    face_soft: FloatProperty(name="脸部软边", default=0.02, min=0.004, max=0.4, update=_touch)
    face_strength: FloatProperty(name="脸部强度", default=1.0, min=0.0, max=4.0, update=_touch)
    face_head_bone: StringProperty(name="头部骨骼", default="頭", update=_touch)
    face_sdf: PointerProperty(name="SDF 贴图", type=bpy.types.Image, update=_touch)


# ---------------------------------------------------------------------------
# 操作符
# ---------------------------------------------------------------------------

def _context(scene):
    return scene.mms


def _targets(context):
    objects = [o for o in context.selected_objects if o.type == "MESH"]
    if not objects:
        objects = [o for o in context.scene.objects if o.type == "MESH"]
    return objects


def _materials_of(objects):
    seen = []
    for obj in objects:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is not None and mat not in seen:
                seen.append(mat)
    return seen


def _apply(context, objects=None, scene=None):
    scene = scene if scene is not None else context.scene
    ctx = _context(scene)
    objects = objects if objects is not None else _targets(context)
    mats = _materials_of(objects)
    faces = core.face_materials(scene)
    arm = core.find_armature(scene, ctx.face_head_bone)
    done = 0
    for mat in mats:
        if core.apply_material(mat, ctx, arm, True, faces):
            done += 1
    core.sync_values(scene)
    return done, len(mats), len(faces)


class MMS_OT_apply(bpy.types.Operator):
    bl_idname = "mms.apply"
    bl_label = "应用阴影"
    bl_description = "给选中物体（没选就是全部）的材质挂上 MMS 阴影层"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        done, total, faces = _apply(context)
        self.report({"INFO"}, "已应用 %d / %d 个材质（脸部 %d 个）" % (done, total, faces))
        return {"FINISHED"}


class MMS_OT_clear(bpy.types.Operator):
    bl_idname = "mms.clear"
    bl_label = "清除阴影"
    bl_description = "把 MMS 的节点从所有材质上拆掉，材质恢复原样"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        core.clear_all(context.scene)
        self.report({"INFO"}, "已清除")
        return {"FINISHED"}


class MMS_OT_recognize(bpy.types.Operator):
    bl_idname = "mms.recognize"
    bl_label = "识别材质"
    bl_description = "扫描工程里的材质，列出会挂脸部 SDF 的那几个"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        faces = core.face_materials(context.scene)
        body, face = core.count_layers()
        msg = "脸部：%s" % ("、".join(m.name for m in faces) if faces else "无")
        print("[MMS] " + msg)
        self.report({"INFO"}, "%s；已有阴影层 %d/%d" % (msg, body, face))
        return {"FINISHED"}


class MMS_OT_bake(bpy.types.Operator):
    bl_idname = "mms.bake_sdf"
    bl_label = "烘焙脸部 SDF"
    bl_description = "用解析式场按模型的 UV 现场烘一张阈值角贴图（不需要 Cycles）"
    bl_options = {"REGISTER", "UNDO"}

    size: IntProperty(name="尺寸", default=1024, min=256, max=4096)

    def execute(self, context):
        scene = context.scene
        ctx = _context(scene)
        image, stats = sdf_bake.bake_for_scene(scene, ctx, size=self.size)
        if image is None:
            self.report({"ERROR"}, "烘焙失败：%s" % stats)
            return {"CANCELLED"}
        objects = _targets(context)
        done, total, faces = _apply(context, objects, scene)
        self.report({"INFO"}, "SDF 已烘焙 %d² / %d 个三角面 / %d 像素；%d 个材质已应用"
                    % (image.size[0], stats["triangles"], stats["pixels"], done))
        return {"FINISHED"}


def _make_copy(img, fmt, name):
    import numpy as np
    w, h = img.size
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    tmp = bpy.data.images.new(name, w, h, alpha=False,
                              float_buffer=(fmt != "PNG"), is_data=True)
    tmp.colorspace_settings.name = "Non-Color"
    tmp.pixels.foreach_set(buf)
    tmp.file_format = "PNG" if fmt == "PNG" else "OPEN_EXR"
    return tmp


def _save_copy(img, path, fmt, name):
    tmp = _make_copy(img, fmt, name)
    tmp.filepath_raw = path
    tmp.save()
    bpy.data.images.remove(tmp)


def _save_channel(img, path, fmt, name, channel, split_rgb=False):
    import numpy as np
    w, h = img.size
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    buf = buf.reshape(-1, 4)
    out = np.zeros_like(buf)
    out[:, :3] = buf[:, channel:channel + 1]
    out[:, 3] = 1.0
    tmp = bpy.data.images.new(name, w, h, alpha=False,
                              float_buffer=(fmt != "PNG"), is_data=True)
    tmp.colorspace_settings.name = "Non-Color"
    tmp.pixels.foreach_set(out.reshape(-1))
    tmp.file_format = "PNG" if fmt == "PNG" else "OPEN_EXR"
    tmp.filepath_raw = path
    tmp.save()
    bpy.data.images.remove(tmp)


class MMS_OT_export_sdf(bpy.types.Operator):
    """把阈值角 SDF 导成图片，拿到别的软件里用：
    R = 光在角色右侧时的阈值角，G = 光在左侧（对称侧），值 = θ/π，
    1 = 全受光，0 = 全暗。"""

    bl_idname = "mms.export_sdf"
    bl_label = "导出 SDF"
    bl_description = "导出 SDF 贴图：PNG（8bit，引擎通用）或 EXR（float）；也可把 R/G 拆成两张灰度图"
    bl_options = {"REGISTER"}

    filepath: StringProperty(name="文件", subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.png;*.exr", options={"HIDDEN"})
    fmt: EnumProperty(name="格式", items=(
        ("PNG", "PNG 8bit", "最常见的贴图格式，R/G 两个通道"),
        ("EXR", "EXR float", "浮点精度，方便再加工"),
    ), default="PNG")
    split: BoolProperty(name="R/G 分成两张", default=False,
                        description="拆成 _R 和 _G 两张灰度图，给只支持单通道的地方用")
    only: EnumProperty(name="导出内容", items=(
        ("BOTH", "R+G", "一张图里两个通道（默认）"),
        ("R", "只有 R", "光从角色右侧来的那一侧"),
        ("G", "只有 G", "光从角色左侧来的那一侧"),
    ), default="BOTH")

    def invoke(self, context, event):
        ctx = _context(context.scene)
        img = core.face_sdf_image(ctx)
        if img is None:
            self.report({"ERROR"}, "还没有烘焙 SDF")
            return {"CANCELLED"}
        if not self.filepath:
            folder = bpy.path.abspath("//") or bpy.app.tempdir
            ext = ".exr" if self.fmt == "EXR" else ".png"
            self.filepath = os.path.join(folder, img.name + ext)
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        ctx = _context(context.scene)
        img = core.face_sdf_image(ctx)
        if img is None:
            self.report({"ERROR"}, "还没有烘焙 SDF")
            return {"CANCELLED"}
        path = bpy.path.ensure_ext(self.filepath, ".exr" if self.fmt == "EXR" else ".png")
        root, ext = os.path.splitext(path)
        try:
            if self.split or self.only != "BOTH":
                made = []
                if self.only in ("BOTH", "R"):
                    _save_channel(img, root + "_R" + ext, self.fmt, img.name + "_R", 0)
                    made.append(root + "_R" + ext)
                if self.only in ("BOTH", "G"):
                    _save_channel(img, root + "_G" + ext, self.fmt, img.name + "_G", 1)
                    made.append(root + "_G" + ext)
                self.report({"INFO"}, "已导出 %s" % "、".join(os.path.basename(p) for p in made))
            else:
                _save_copy(img, path, self.fmt, img.name + "_out")
                self.report({"INFO"}, "已导出 %s" % os.path.basename(path))
        except Exception as exc:
            self.report({"ERROR"}, "导出失败：%s" % exc)
            return {"CANCELLED"}
        return {"FINISHED"}


class MMS_OT_bind_light(bpy.types.Operator):
    bl_idname = "mms.bind_light"
    bl_label = "绑定选中光源"
    bl_description = "把选中物体当作光源方向来源（灯或空物体都行）"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        ctx = _context(context.scene)
        ctx.light_bind = context.active_object
        core.sync_values(context.scene)
        self.report({"INFO"}, "光源绑定 → %s" % (context.active_object.name
                                                 if context.active_object else "无"))
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# 面板
# ---------------------------------------------------------------------------

def _layer_rows(box, ctx, single, gap, color, outer, depth):
    row = box.row(align=True)
    row.prop(ctx, single, text="单边界", toggle=True)
    if not getattr(ctx, single):
        sub = box.row(align=True)
        sub.prop(ctx, gap, text="间距")
        sub = box.row(align=True)
        sub.prop(ctx, outer, text="")
        sub.label(text="外层")
    stack = box.column(align=True)
    row = stack.row(align=True)
    row.prop(ctx, color, text="")
    row.label(text="阴影色")
    stack.prop(ctx, depth, text="深浅", slider=True)


class MMS_PT_main(bpy.types.Panel):
    bl_label = "MikuMikuShadow"
    bl_idname = "MMS_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MMS"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        ctx = scene.mms
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator("mms.apply", icon="SHADING_RENDERED")
        row.operator("mms.clear", text="", icon="X")

        row = layout.row(align=True)
        row.operator("mms.bake_sdf", icon="RENDER_STILL")
        row.operator("mms.recognize", text="", icon="VIEWZOOM")

        sdf = ctx.face_sdf
        row = layout.row(align=True)
        row.label(text="SDF：%s" % (sdf.name if sdf else "未烘焙"),
                  icon="IMAGE_DATA" if sdf else "ERROR")
        sub = row.row(align=True)
        sub.enabled = core.face_sdf_image(ctx) is not None
        sub.operator("mms.export_sdf", text="", icon="EXPORT")

        box = layout.box()
        col = box.column(align=True)
        col.prop(ctx, "body_az", text="方位", slider=True)
        col.prop(ctx, "body_el", text="仰角", slider=True)
        row = col.row(align=True)
        row.label(text="亮面色")
        row.prop(ctx, "light_color", text="")
        row = col.row(align=True)
        row.prop(ctx, "light_bind", text="")
        row.operator("mms.bind_light", text="", icon="OUTLINER_OB_LIGHT")


class MMS_PT_shade(bpy.types.Panel):
    bl_label = "阴影"
    bl_idname = "MMS_PT_shade"
    bl_parent_id = "MMS_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MMS"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        ctx = context.scene.mms
        body = self.layout.box()
        body.label(text="身体", icon="MESH_DATA")
        _layer_rows(body, ctx, "body_single", "body_gap", "body_color",
                    "body_outer", "body_depth")

        face = self.layout.box()
        face.label(text="脸部", icon="USER")
        row = face.row(align=True)
        row.prop(ctx, "face_follow", text="跟头", toggle=True)
        row.prop(ctx, "face_offset", text="偏移")
        _layer_rows(face, ctx, "face_single", "face_gap", "face_color",
                    "face_outer", "face_depth")


class MMS_PT_advanced(bpy.types.Panel):
    bl_label = "高级"
    bl_idname = "MMS_PT_advanced"
    bl_parent_id = "MMS_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MMS"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        ctx = context.scene.mms
        col = self.layout.column(align=True)
        col.label(text="身体")
        col.prop(ctx, "body_soft", text="软边")
        col.prop(ctx, "body_strength", text="强度")
        col.prop(ctx, "body_rim", text="边缘光")
        col.prop(ctx, "body_ao", text="AO")
        col.separator()
        col.label(text="脸部")
        col.prop(ctx, "face_soft", text="软边")
        col.prop(ctx, "face_strength", text="强度")
        col.prop(ctx, "face_head_bone", text="头部骨骼")
        col.separator()
        col.prop(ctx, "face_sdf", text="贴图")


CLASSES = (
    MMS_Properties,
    MMS_OT_apply,
    MMS_OT_clear,
    MMS_OT_recognize,
    MMS_OT_bake,
    MMS_OT_export_sdf,
    MMS_OT_bind_light,
    MMS_PT_main,
    MMS_PT_shade,
    MMS_PT_advanced,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mms = PointerProperty(type=MMS_Properties)


def unregister():
    del bpy.types.Scene.mms
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
