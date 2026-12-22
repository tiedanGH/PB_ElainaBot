"""PB 官方机器人桥接的功能模块。

顶层是各功能共用的基础:
  · framework / state / paths / config   框架门面、跨热重载状态、路径、配置
  · lifecycle                            启停编排
  · store / prompts                      本地数据库(绑定、成员、留档、统计)、本插件的固定提示

按功能划分的子包:
  · onebot/      OneBot v11 正向 WebSocket 端点(server)、action 处理(actions)、整数消息 ID 缓存(msgcache)
  · dispatcher/  消息入口拦截器与 /绑定、/绑定群(commands)、路由(inbound)、服务准入(admission)、指令识别(router)
  · outbound/    出站管线(pipeline)、PB 文字的安全转换(sanitize)、图片(media)、转发消息转长图(forward、longimg)、
                 被动消息池(pool)、出站记录(outbox)
  · audit/       出站审核(reviewer)、模板白名单(templates)、审核口径(audit_prompt.md)
  · webui/ ops/  Web 面板、在线更新
"""
