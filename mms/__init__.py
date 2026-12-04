bl_info = {
    "name": "MikuMikuShadow (MMS)",
    "author": "LDQ",
    "version": (3, 3, 0),
    "blender": (4, 2, 0),
    "location": "3D 视图侧栏 › MMS",
    "description": "二次元面部 SDF 阴影 + 可分层的阴影边界",
    "warning": "",
    "doc_url": "",
    "category": "LDQ",
}

import bpy

from . import core, sdf_bake, sdf_field, ui

_SYNCING = {"busy": False}


def _sync_scene(scene=None):
    if _SYNCING["busy"]:
        return
    _SYNCING["busy"] = True
    try:
        core.sync_values(scene if scene is not None else bpy.context.scene)
    except Exception:
        pass
    finally:
        _SYNCING["busy"] = False


def _on_depsgraph(scene, depsgraph=None):
    _sync_scene(scene)


def _on_frame(scene, depsgraph=None):
    _sync_scene(scene)


def register():
    ui.register()
    # 注册期间 bpy.data 受限，节点组等到第一次用的时候再建
    try:
        core.ensure_groups()
    except Exception:
        pass
    if _on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    if _on_frame not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_on_frame)


def unregister():
    for handler in (_on_depsgraph, _on_frame):
        try:
            if handler in bpy.app.handlers.depsgraph_update_post:
                bpy.app.handlers.depsgraph_update_post.remove(handler)
            if handler in bpy.app.handlers.frame_change_post:
                bpy.app.handlers.frame_change_post.remove(handler)
        except Exception:
            pass
    ui.unregister()
