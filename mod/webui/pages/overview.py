"""「概览」标签:发送模式、服务机器人与 Overflow 连接、审核状态、长图字体、被动消息池与今日统计。"""

from __future__ import annotations

import asyncio

from ... import config, framework, store
from ...audit import reviewer as audit
from ...audit import templates
from ...onebot import server as onebot
from ...outbound import longimg, pool


def _pool_label(key: str) -> str:
    kind, _, oid = key.partition(':')
    for appid in framework.served_appids():
        if kind == 'g':
            g = store.group_by_openid(appid, oid)
            if g:
                return f'群 {g["group_name"] or g["group_no"]}（{g["group_no"]}）'
        else:
            u = store.user_by_openid(appid, oid)
            if u:
                return f'私聊 {u["nickname"] or u["qq"]}（{u["qq"]}）'
    return ('群 ' if kind == 'g' else '私聊 ') + oid[:12]


async def data(query: dict | None = None) -> dict:
    cfg = config.get()
    ob = onebot.status()
    conns = ob.get('connections', {})
    bots = []
    for appid in sorted(framework.served_appids()):
        c = conns.get(appid) or {}
        bots.append({'appid': appid, 'name': framework.bot_name(appid), 'robot_qq': framework.robot_qq(appid),
                     'connected': bool(c), 'connected_at': c.get('connected_at'), 'url': onebot.url_for(appid)})
    today = store.today()
    audit_today = {r['kind']: r['n'] for r in store.audit_stats(1) if r['day'] == today}
    active = {'ok': 0, 'fail': 0}
    for r in store.active_stats(1):
        if r['day'] == today:
            active['ok'] += r['ok']
            active['fail'] += r['fail']
    warnings = list(config.warnings())
    if not bots:
        warnings.append('本插件还没有绑定机器人：在框架「插件管理 → 机器人绑定」里把本插件绑定到 PB 专用的机器人，绑定前不处理任何消息')
    if any(not b['robot_qq'] for b in bots):
        warnings.append('有机器人没有配置 robot_qq：Overflow 把它当作 bot 账号，未配置的机器人拒绝连接')
    if cfg['self_bind'] and not cfg['protected_qq']:
        warnings.append('自助绑定已开启，但「禁止自助绑定的 QQ 号」还是空的：验证只比对头像，换上别人的头像就能通过，'
                        '请在「配置」页填上全部 PB 管理员的 QQ 号')
    st = audit.status()
    if not st['prompt_ok']:
        warnings.append('缺少审核口径（mod/audit/audit_prompt.md 与 data/audit_prompt.md 都缺失或为空）：PB 的输出将全部拦截')
    if not st['llm_available']:
        warnings.append('中央 LLM 不可用：PB 的输出将全部拦截并回复「审核暂不可用」')
    await asyncio.to_thread(longimg.load_fonts)
    fonts = longimg.font_status()
    if not fonts['name']:
        warnings.append('系统里没有可用的中文字体：转发消息（含 PB 的长文本输出）无法转成图片发送，请安装 fonts-noto-cjk 等中文字体')
    pools = [dict(p, label=_pool_label(p['key'])) for p in pool.snapshot()]
    return {
        'version': framework.plugin_version(), 'dry_run': cfg['dry_run'], 'pb_prefix': cfg['pb_prefix'],
        'bots': bots, 'endpoint': {k: v for k, v in ob.items() if k != 'connections'},
        'audit': dict(st, templates=len(templates.templates())), 'fonts': fonts, 'pool': pools,
        'today': {'audit': audit_today, 'active': active}, 'warnings': warnings,
    }
