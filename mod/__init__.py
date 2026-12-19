"""PB 官方机器人桥接的功能模块。

  · framework / state / paths / config  框架门面、跨热重载状态、路径、配置
  · onebot / actions                    OneBot v11 正向 WebSocket 端点与 action 处理(Overflow 连进来)
  · commands / inbound / router         消息入口(拦截器)、/绑定、/绑定群、PB 指令识别与前缀改写
  · admission / store                   服务准入、绑定与留档的本地数据库
  · outbound / sanitize / media / pool  出站管线、PB 文字的安全转换、图片处理、被动消息池
  · audit / templates / prompts         出站审核、模板白名单、本插件的固定提示
  · msgcache / outbox                   整数消息 ID 与近期消息缓存、出站记录
  · webui / ops                         Web 面板、在线更新
"""
