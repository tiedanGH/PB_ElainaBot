#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PB 官方机器人桥接 —— 入口文件

把 PB 框架(mirai-compiler-framework,运行在 Mirai Console 上,经 Overflow 以 OneBot v11 接入)桥接到
QQ 官方机器人:本插件提供 OneBot v11 正向 WebSocket 端点给 Overflow 连接,把官方机器人收到的 PB 指令转给 PB,
PB 发出的每一条消息先经中央 LLM 审核,通过后才用官方接口发出。各功能拆在 mod/ 子包,本文件只负责:

  1. 声明插件元数据
  2. 在 module top-level 捕获 PluginContext(框架只在加载窗口期暴露)
  3. 触发子模块加载(@handler 注册)
  4. 实现 @on_load / @on_unload 生命周期
"""

__plugin_meta__ = {
    'name': 'PB 官方机器人桥接',
    'author': '铁蛋',
    'description': '把 PB 框架经 Overflow 桥接到 QQ 官方机器人：绑定与准入、指令转发、出站全量审核、被动消息池与 Web 面板',
    'version': '0.1.6',
    'github': 'https://github.com/tiedanGH/PB_ElainaBot',
}

from core.plugin import context as _ctx_mod
from core.plugin.decorators import on_load, on_unload

# 框架执行完本文件顶层代码就把 _ctx_mod.ctx 复位为 None,必须在这里捕获
from .mod import state as _state
_state.capture_ctx(_ctx_mod.ctx)

from .mod.dispatcher import commands  # noqa: E402,F401  消息入口、/绑定、/绑定群(拦截器与 @handler 注册)
from .mod import lifecycle  # noqa: E402


@on_load
async def _setup():
    await lifecycle.start()


@on_unload
async def _teardown():
    await lifecycle.stop()
