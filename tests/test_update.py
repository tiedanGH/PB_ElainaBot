"""插件自更新:用本地裸仓库模拟远程,验证检查 / 拉取 / 强制更新 / 初始化仓库,以及不会误操作上层仓库。
测试绝不对工作区或测试环境执行 git fetch / pull。"""

import json
import os
import shutil
import subprocess
import time

import pytest


def sh(cwd, *args):
    p = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'core.autocrlf=false', *args],
                       cwd=cwd, capture_output=True, text=True)
    assert p.returncode == 0, (args, p.stdout, p.stderr)
    return p.stdout.strip()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def main_py(version):
    return (f"__plugin_meta__ = {{\n    'name': '测试插件',\n    'version': '{version}',\n"
            f"    'github': 'https://github.com/example/demo',\n}}\n")


@pytest.fixture
def repos(env, tmp_path):
    if shutil.which('git') is None:
        pytest.skip('没有 git')
    updater = env.m('ops.updater')
    old_dir = updater.REPO_DIR
    remote = str(tmp_path / 'remote.git')
    src = str(tmp_path / 'src')
    sh(str(tmp_path), 'init', '-q', '--bare', '-b', 'main', remote)
    sh(str(tmp_path), 'clone', '-q', remote, src)
    sh(src, 'checkout', '-q', '-b', 'main')

    def commit(files, message):
        for rel, text in files.items():
            write(os.path.join(src, rel), text)
        sh(src, 'add', '-A')
        sh(src, 'commit', '-q', '-m', message)
        sh(src, 'push', '-q', 'origin', 'main')

    commit({'main.py': main_py('1.0.0'), 'mod.txt': 'v1\n', '.gitignore': 'data/\n'}, 'init')
    deploy = str(tmp_path / 'deploy')
    sh(str(tmp_path), 'clone', '-q', remote, deploy)
    updater.REPO_DIR = deploy
    yield {'remote': remote, 'src': src, 'deploy': deploy, 'commit': commit, 'tmp': str(tmp_path), 'updater': updater}
    updater.REPO_DIR = old_dir


def test_check_pull_and_force(env, repos):
    updater, update_page = repos['updater'], env.m('webui.pages.update')
    info = updater.local_info()
    assert (info['repo'], info['version'], info['branch'], info['dirty']) == ('ok', '1.0.0', 'main', [])
    r = updater.check()
    assert r['ok'] and r['behind'] == 0 and r['remote_version'] == '1.0.0'
    repos['commit']({'main.py': main_py('1.0.1')}, 'audit: tweak notice')
    r = updater.check()
    assert (r['behind'], r['remote_version'], [c['subject'] for c in r['incoming']]) == (1, '1.0.1', ['audit: tweak notice'])
    assert update_page.data()['check']['behind'] == 1
    r = updater.pull()
    assert r['ok'] and r['changed'] and r['version'] == '1.0.1'
    assert update_page.data()['check'] == {}, 'HEAD 变了就不再显示旧的对比结果'
    write(os.path.join(repos['deploy'], 'mod.txt'), 'local edit\n')
    write(os.path.join(repos['deploy'], 'data', 'keep.json'), '{}')
    repos['commit']({'mod.txt': 'v2 upstream\n'}, 'webui: change text')
    assert updater.local_info()['dirty'] == ['mod.txt']
    r = updater.pull()
    assert not r['ok'] and r.get('suggest_force')
    assert updater.force()['ok']
    with open(os.path.join(repos['deploy'], 'mod.txt'), encoding='utf-8') as f:
        assert f.read() == 'v2 upstream\n'
    assert os.path.isfile(os.path.join(repos['deploy'], 'data', 'keep.json')), 'data/ 运行数据保留'


def test_never_touches_parent_repo(env, repos):
    updater = repos['updater']
    parent = os.path.join(repos['tmp'], 'parent')
    sh(repos['tmp'], 'init', '-q', '-b', 'main', parent)
    write(os.path.join(parent, 'core.txt'), 'framework\n')
    sh(parent, 'add', '-A')
    sh(parent, 'commit', '-q', '-m', 'framework')
    head = sh(parent, 'rev-parse', 'HEAD')
    nested = os.path.join(parent, 'plugins', 'demo')
    write(os.path.join(nested, 'main.py'), main_py('1.0.0'))
    updater.REPO_DIR = nested
    assert updater.repo_state() == 'not_repo'
    assert not any(fn()['ok'] for fn in (updater.pull, updater.force, updater.check))
    assert sh(parent, 'rev-parse', 'HEAD') == head


def test_init_repo_keeps_files_and_rolls_back_on_failure(env, repos, monkeypatch):
    updater = repos['updater']
    plain = os.path.join(repos['tmp'], 'plain')
    for rel in ('main.py', 'mod.txt', '.gitignore'):
        with open(os.path.join(repos['src'], rel), encoding='utf-8') as f:
            write(os.path.join(plain, rel), f.read())
    write(os.path.join(plain, 'data', 'config.yaml'), 'x: 1\n')
    updater.REPO_DIR = plain
    monkeypatch.setattr(updater, 'remote_url_for_init', lambda: repos['remote'])
    r = updater.init_repo()
    assert r['ok'], r.get('message')
    info = updater.local_info()
    assert (info['repo'], info['branch'], info['dirty']) == ('ok', 'main', [])
    assert os.path.isfile(os.path.join(plain, 'data', 'config.yaml'))
    assert not updater.init_repo()['ok'], '已经是仓库时拒绝重复初始化'
    broken = os.path.join(repos['tmp'], 'broken')
    write(os.path.join(broken, 'main.py'), main_py('1.0.0'))
    updater.REPO_DIR = broken
    monkeypatch.setattr(updater, 'remote_url_for_init', lambda: os.path.join(repos['tmp'], 'missing.git'))
    r = updater.init_repo()
    assert not r['ok'] and not os.path.exists(os.path.join(broken, '.git'))


def test_lock_and_startup_check(env, repos, monkeypatch):
    updater = repos['updater']
    lock = updater._lock()
    lock.acquire()
    try:
        r = updater.check()
    finally:
        lock.release()
    assert not r['ok'] and '进行中' in r['message']
    calls = []
    monkeypatch.setattr(updater, 'check', lambda: calls.append(1) or {'ok': True, 'behind': 0})
    env.m('state').persistent().update_check = {'checked_at': time.time()}
    updater.startup_check()
    assert calls == []
    env.m('state').persistent().update_check = {'checked_at': 0}
    updater.startup_check()
    assert calls == [1]


async def test_update_routes(env, repos):
    from core.plugin import web_pages
    ui = env.m('webui.main')
    ui.register()
    try:
        entry = web_pages.match_route('GET', ui.ROUTE + '/update')
        data = json.loads((await entry['handler'](None)).text)
        assert data['repo'] == 'ok' and data['version'] == '1.0.0'

        class Req:
            query = {}

            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        post = web_pages.match_route('POST', ui.ROUTE + '/update')['handler']
        data = json.loads((await post(Req({'op': 'check'}))).text)
        assert data['ok'] and data['behind'] == 0
        assert (await post(Req({'op': 'nope'}))).status == 400
    finally:
        ui.unregister()
