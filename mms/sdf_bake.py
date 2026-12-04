"""面部阴影 SDF 烘焙：解析式场 -> 模型 UV 的 float 贴图。

跟 MikuMikuToon 的 "Auto Bake & Use Face SDF" 同一套算法：
  1. 找到脸材质占用的三角面，取顶点在网格空间的坐标与 UV；
  2. 用面积加权的面法线定出脸的朝向 front，再用颅骨柱面标架把每个顶点
     投到 canonical (u, v)；
  3. 三角形按 "正面后画" 的顺序光栅化到 UV，逐像素反投影 + 采样 4 层场；
  4. R = T(u)，G = T(1-u)，写进 float32 Non-Color 图片并 pack。

没有 bpy.ops.object.bake，没有法线贴图，也不碰模型的 UV。
"""

import math

import numpy as np

from . import sdf_field as F

IMAGE_NAME = "MMS_FaceSDF"
EYE_HINTS = ("目", "瞳", "眼", "eye", "iris", "hilight")
SCLERA_HINTS = ("白目", "白眼", "眼白", "sclera", "eyewhite", "eye_white", "eye white")


# ---------------------------------------------------------------------------
# 网格取样小工具
# ---------------------------------------------------------------------------

def _slots(mesh, names):
    """材质名 -> 材质槽下标集合。"""
    wanted = set(names)
    found = set()
    for index, slot in enumerate(mesh.materials):
        if slot is not None and slot.name in wanted:
            found.add(index)
    return found


def _vertex_points(mesh):
    count = len(mesh.vertices)
    buf = np.empty(count * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", buf)
    return buf.reshape(count, 3).astype(np.float64)


def _loop_vertices(mesh):
    count = len(mesh.loops)
    buf = np.empty(count, dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", buf)
    return buf


def _polygon_slots(mesh):
    total = len(mesh.polygons)
    mats = np.empty(total, dtype=np.int32)
    mesh.polygons.foreach_get("material_index", mats)
    return mats


def _names_of(object_, hints):
    out = []
    for slot in getattr(object_, "material_slots", ()):
        mat = getattr(slot, "material", None)
        if mat is None:
            continue
        low = mat.name.lower()
        if any(h.lower() in low for h in hints):
            out.append(mat.name)
    return out


def _faces_of(object_, names):
    """某几个材质名占用的顶点坐标（去重后的点云）。"""
    mesh = object_.data
    slots = _slots(mesh, names)
    if not slots:
        return None
    mats = _polygon_slots(mesh)
    starts = np.empty(len(mesh.polygons), dtype=np.int32)
    counts = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", counts)
    loop_verts = _loop_vertices(mesh)
    points = _vertex_points(mesh)
    keep = np.zeros(len(points), dtype=bool)
    for index in range(len(mesh.polygons)):
        if int(mats[index]) not in slots:
            continue
        start = int(starts[index])
        keep[loop_verts[start:start + int(counts[index])]] = True
    if not bool(keep.any()):
        return None
    return points[keep]


def _front_fallback(face_points, eyes):
    """脸朝哪：脸皮点均值 - 眼点均值，取水平分量。"""
    if face_points is None or not len(face_points):
        return np.array((0.0, -1.0, 0.0), dtype=np.float64)
    face = np.asarray(face_points, dtype=np.float64).reshape(-1, 3).mean(axis=0)
    if eyes is not None and len(eyes) >= 4:
        eye = np.asarray(eyes, dtype=np.float64).mean(axis=0)
        front = face - eye
    else:
        front = face.copy()
    front[2] = 0.0
    length = float(np.linalg.norm(front))
    if length < 1e-6:
        return np.array((0.0, -1.0, 0.0), dtype=np.float64)
    return front / length


# ---------------------------------------------------------------------------
# 图片
# ---------------------------------------------------------------------------

def _create_image(size, name=IMAGE_NAME):
    import bpy

    image = bpy.data.images.get(name)
    if image is not None and (image.size[0] != size or image.size[1] != size):
        bpy.data.images.remove(image)
        image = None
    if image is None:
        image = bpy.data.images.new(name, size, size, alpha=True,
                                    float_buffer=True, is_data=True)
    else:
        image.generated_color = (0.0, 0.0, 0.0, 1.0)
    try:
        image.colorspace_settings.name = "Non-Color"
    except Exception:
        pass
    return image


def _fill_image(image, red, green):
    size = red.shape[0]
    buf = np.empty((size, size, 4), dtype=np.float32)
    buf[:, :, 0] = red
    buf[:, :, 1] = green
    buf[:, :, 2] = 0.0
    buf[:, :, 3] = 1.0
    image.pixels.foreach_set(buf.ravel())
    image.update()
    try:
        image.pack()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def bake(objects, face_materials, size=1024, dilate=4, name=IMAGE_NAME):
    """给 *objects* 里用 *face_materials* 的那个网格烘一张 SDF。

    返回 (image, 统计 dict)；找不到脸网格 / 没有 UV 时返回 (None, 原因)。
    """
    wanted = {m.name for m in face_materials if m is not None}
    if not wanted:
        return None, "没有脸部材质"

    result = None
    skipped = []
    stats = {"objects": 0, "triangles": 0, "pixels": 0}
    for obj in objects:
        if obj.type != "MESH" or obj.data is None:
            continue
        mesh = obj.data
        slots = _slots(mesh, wanted)
        if not slots:
            continue
        loop_verts, uvs = F._loop_data(mesh)
        if uvs is None:
            skipped.append(obj.name)
            continue
        tris = F._face_triangles(mesh, slots)
        if tris is None:
            continue
        points = _vertex_points(mesh)
        face_idx = np.unique(loop_verts[tris.ravel()])
        eyes = _faces_of(obj, _names_of(obj, EYE_HINTS + SCLERA_HINTS))
        face_pts = points[face_idx]
        front = F._face_front(mesh, slots, face_pts, eyes) if hasattr(F, "_face_front") else None
        if front is None:
            front = _front_fallback(face_pts, eyes)
        frame = F._analytical_frame(mesh, points, face_idx, eyes, front)
        tri_uv = F._wrap_uv(uvs[tris])
        red, green, mask, skipped_tris = F._bake_analytical_uv(tri_uv, loop_verts[tris], points, frame, size, dilate)
        if red is None:
            continue
        image = _create_image(size, name)
        _fill_image(image, red, green)
        result = image
        stats["objects"] += 1
        stats["triangles"] += int(len(tris))
        stats["pixels"] += int((red > 0.0).sum())
        break

    if result is None:
        if skipped:
            return None, "脸部网格没有 UV 数据（%s），先给脸展开 UV" % "、".join(skipped[:3])
        return None, "没找到用这些材质、且带 UV 的面部网格"
    stats["skipped"] = skipped
    return result, stats


def bake_for_scene(scene, ctx, size=1024):
    """按当前面板设置烘焙（供操作符调用）。"""
    import bpy

    from . import core

    mats = core.face_materials(scene)
    if not mats:
        return None, "没识别到脸部材质"
    objects = [o for o in scene.objects if o.type == "MESH"]
    image, stats = bake(objects, mats, size=size, dilate=4,
                        name=core.image_name(ctx))
    if image is None:
        return None, stats
    ctx.face_sdf = image
    return image, stats
