"""跨模块共享的可变状态。

热重载时 ``plugins.<插件名>.*`` 整体销毁重建,模块级变量随之清零。需要跨重载存活、新代码加载时
必须先清理掉的旧对象(OneBot 端点的 runner 与连接、消息 ID 映射、被动消息池、更新锁)挂在
``persistent()`` 返回的独立模块上 —— 它不在 ``plugins.`` 前缀下,框架卸载插件时不会把它从 sys.modules 清掉。
"""

from __future__ import annotations

import sys
import types

# 框架里的插件名(= 目录名);加载时以 PluginContext 为准,单测里保持默认值
PLUGIN_NAME = 'PB_ElainaBot'
_PERSIST_KEY = '_pb_elainabot_persistent'


def capture_ctx(ctx) -> None:
    """记下框架分配的插件名(插件机器人绑定按它查)。"""
    global PLUGIN_NAME
    name = getattr(ctx, 'name', '') if ctx is not None else ''
    if name:
        PLUGIN_NAME = name


def persistent() -> types.ModuleType:
    """跨热重载存活的属性容器。"""
    mod = sys.modules.get(_PERSIST_KEY)
    if mod is None:
        mod = types.ModuleType(_PERSIST_KEY)
        sys.modules[_PERSIST_KEY] = mod
    return mod


def slot(name: str, factory):
    """取 persistent() 上的一个容器,没有就用 factory() 建一个挂上去。"""
    persist = persistent()
    value = getattr(persist, name, None)
    if value is None:
        value = factory()
        setattr(persist, name, value)
    return value
