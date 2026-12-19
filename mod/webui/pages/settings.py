"""「配置」标签:可视化编辑 config.yaml,列出记录过的群(点击加入白名单)、审核服务商与模型、Overflow 连接配置。"""

from __future__ import annotations

from ... import config, framework
from ...audit import reviewer as audit
from ...onebot import server as onebot
from .common import known_groups


async def data(query: dict | None = None) -> dict:
    cfg = config.get()
    groups = await known_groups()
    labels = {g['group_openid']: g['group_name'] or g['group_no'] for g in groups if g['group_name'] or g['group_no']}
    connections = [{'enable': True, 'type': 'websocket', 'host': onebot.url_for(a), 'token': cfg['onebot_token'],
                    'no_platform': True} for a in sorted(framework.served_appids())]
    return {
        'values': cfg, 'schema': config.schema(), 'warnings': config.warnings(),
        'group_labels': {gid: labels[gid] for gid in cfg['group_whitelist'] if labels.get(gid)},
        'groups': groups, 'providers': audit.providers(), 'overflow_connections': connections,
    }
