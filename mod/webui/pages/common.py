"""各标签共用的小工具:时间格式化、群与机器人的展示信息。"""

from __future__ import annotations

import time

from ... import framework, store
from ...dispatcher import admission


def iso(ts: float | None) -> str:
    if not ts:
        return ''
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))


def served_bots() -> list[dict]:
    return [{'appid': a, 'name': framework.bot_name(a)} for a in sorted(framework.served_appids())]


async def known_groups() -> list[dict]:
    """记录过的群:已绑定群号的群、收到过消息的群与白名单里的群,附带群号、群名与全量、主动授权状态。"""
    from ... import config
    whitelist = config.get()['group_whitelist']
    rows: dict[tuple[str, str], dict] = {}
    for appid in sorted(framework.served_appids()):
        for g in store.groups(appid):
            rows[(appid, g['group_openid'])] = {'appid': appid, 'group_openid': g['group_openid'],
                                                'group_no': g['group_no'], 'group_name': g['group_name']}
        for r in store._rows('SELECT DISTINCT group_openid FROM members_seen WHERE appid=?', (appid,)):
            rows.setdefault((appid, r['group_openid']), {'appid': appid, 'group_openid': r['group_openid'],
                                                         'group_no': '', 'group_name': ''})
        for gid in whitelist:
            rows.setdefault((appid, gid), {'appid': appid, 'group_openid': gid, 'group_no': '', 'group_name': ''})
    out = []
    for row in rows.values():
        st = await admission.group_state(row['appid'], row['group_openid'], refresh=False)
        row.update(whitelisted=row['group_openid'] in whitelist, full=st['full'], proactive=st['proactive'])
        row['group_name'] = row['group_name'] or st['name']
        out.append(row)
    out.sort(key=lambda r: (not r['whitelisted'], not r['group_no'], r['group_name'] or r['group_openid']))
    return out
