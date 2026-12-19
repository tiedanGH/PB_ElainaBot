"""「绑定」标签:用户绑定的增删改查、最近触发的未绑定用户、群号映射编辑。"""

from __future__ import annotations

from ... import framework, store
from .common import known_groups, served_bots


async def data(query: dict | None = None) -> dict:
    q = str((query or {}).get('q') or '').strip()[:64]
    served = framework.served_appids()
    users = [u for u in store.users(query=q) if u['appid'] in served]
    groups = await known_groups()
    labels = {(g['appid'], g['group_openid']): g['group_name'] or g['group_no'] for g in groups}
    unbound = []
    for u in store.unbound(limit=100):
        if u['appid'] in served:
            u['group_label'] = labels.get((u['appid'], u['group_openid']), '') if u['group_openid'] else ''
            unbound.append(u)
    return {'appids': served_bots(), 'users': users, 'unbound': unbound, 'groups': groups}


async def action(body: dict) -> dict:
    act = str(body.get('action') or '')
    appid = str(body.get('appid') or '')
    if appid not in framework.served_appids():
        return {'ok': False, 'msg': '请选择本插件服务的机器人'}
    if act == 'bind_user':
        ok, err = store.bind_user(appid, str(body.get('openid') or '').strip(), str(body.get('qq') or '').strip(),
                                  force=bool(body.get('force')))
        if ok:
            framework.log.info(f'[绑定] 面板绑定用户 {body.get("openid")} → {body.get("qq")}')
        return {'ok': ok, 'msg': '已绑定' if ok else err}
    if act == 'unbind_user':
        ok = store.unbind_user(appid, str(body.get('openid') or ''))
        return {'ok': ok, 'msg': '已解除' if ok else '没有找到这条绑定'}
    if act == 'bind_group':
        ok, err = store.bind_group(appid, str(body.get('group_openid') or '').strip(),
                                   str(body.get('group_no') or '').strip(), force=bool(body.get('force')))
        return {'ok': ok, 'msg': '已保存' if ok else err}
    if act == 'unbind_group':
        ok = store.unbind_group(appid, str(body.get('group_openid') or ''))
        return {'ok': ok, 'msg': '已解除' if ok else '没有找到这条绑定'}
    return {'ok': False, 'msg': '未知操作'}
