"""「更新」标签:版本与仓库状态、上次检查结果,以及检查 / 拉取 / 强制更新 / 初始化仓库四个动作。

git 命令会阻塞几十毫秒到几十秒,路由一律放进工作线程跑;这里只组装数据,不改共享的可变状态。
"""

from __future__ import annotations

from ...ops import updater
from .common import iso


def _commit_view(c: dict) -> dict:
    if not c:
        return {}
    return {**c, 'time': c.get('time', '').replace('T', ' ')[:19]}


def data() -> dict:
    info = updater.local_info()
    check = updater.cached_check()
    # 上次检查之后 HEAD 变了(拉取过 / 手动改过)就不再用旧的对比结果
    if check and check.get('head', {}).get('hash') != info.get('head', {}).get('hash'):
        check = {}
    view = {
        'repo': info['repo'],
        'version': info['version'],
        'branch': info['branch'],
        'head': _commit_view(info.get('head') or {}),
        'remote_url': info['remote_url'],
        'github': info['github'],
        'dirty': info['dirty'],
        'busy': updater.busy(),
        'check': {},
    }
    if check:
        view['check'] = {
            'ok': check.get('ok'), 'message': check.get('message', ''),
            'checked_at': iso(check.get('checked_at')),
            'behind': check.get('behind'), 'ahead': check.get('ahead'),
            'remote_version': check.get('remote_version', ''),
            'remote_head': _commit_view(check.get('remote_head') or {}),
            'incoming': [_commit_view(c) for c in check.get('incoming') or []],
        }
    return view


OPS = {
    'check': updater.check,
    'pull': updater.pull,
    'force': updater.force,
    'init': updater.init_repo,
}
