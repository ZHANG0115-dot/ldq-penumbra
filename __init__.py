# -*- coding: utf-8 -*-
"""LDQ Penumbra · 半影
给已上好卡渲（BVToon / MikuMikuToon）的模型叠加可控的身体阴影与脸部 SDF 阴影。
不删、不改写原卡渲节点，只在「着色 → 材质输出」之间加一层自己的组节点。
"""

bl_info = {
    "name": "LDQ Penumbra · 半影阴影",
    "author": "齐德龙东强 (LDQ)",
    "version": (2, 6, 1),
    "blender": (4, 2, 0),
    "location": "3D 视图 > 侧栏 > LDQ",
    "description": "身体阴影 + 脸部 SDF 阴影，方向/明暗/颜色可调，兼容 BVToon 与 MikuMikuToon",
    "category": "LDQ",
}

import importlib
import sys

if "bpy" in locals():
    for _mod in ("gs_core", "gs_ui"):
        _full = "%s.%s" % (__name__, _mod)
        if _full in sys.modules:
            importlib.reload(sys.modules[_full])

from . import gs_core, gs_ui  # noqa: E402


def register():
    gs_core.register()
    gs_ui.register()


def unregister():
    gs_ui.unregister()
    gs_core.unregister()
