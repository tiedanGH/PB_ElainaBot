"""插件自更新:在插件目录里用 git 检查与拉取远程更新。

推荐用 git clone 部署插件;用压缩包等方式部署的目录,可以先「初始化为 git 仓库」—— 按
``__plugin_meta__['github']`` 关联远程、HEAD 指向远端分支,工作区文件原样保留 —— 之后就能拉取。

  · 检查更新  git fetch 后比较 HEAD 与 origin/<分支>:待拉取的提交、远端 main.py 里的版本号、本地改动
  · 拉取更新  git pull --ff-only,只做快进,不产生合并提交、不覆盖本地修改;成功后框架的文件监视
              几秒内自动热重载本插件
  · 强制更新  git fetch + git reset --hard origin/<分支>,丢弃已跟踪文件的本地修改;
              data/ 等被 .gitignore 排除的运行数据不受影响

插件目录必须**自己就是**仓库根:插件放在框架目录里时框架本身可能也是 git 仓库,只看 git 命令
能不能跑的话,``git -C 插件目录`` 会作用到框架仓库上。git 命令都在工作线程里跑、带超时、关掉交互
提示(没有终端可用,凭据 / 主机指纹提示只会卡到超时);同一时间只跑一个,锁挂在 ``state.persistent()``,
热重载后仍然认得正在跑的那个。
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import threading
import time

from .. import framework, paths, state

REPO_DIR = paths.PLUGIN_DIR      # 测试会改指沙箱里的仓库
REMOTE = 'origin'
DEFAULT_BRANCH = 'main'
_INCOMING_MAX = 30


class Busy(Exception):
    pass


# ──────── 基础 ────────────────────────────────────────────────────────────

def _env() -> dict:
    env = dict(os.environ)
    env['GIT_TERMINAL_PROMPT'] = '0'
    env.setdefault('GIT_SSH_COMMAND', 'ssh -o BatchMode=yes')
    env['LC_ALL'] = 'C'          # 输出固定英文,失败原因的关键字才认得出
    return env


def git(*args: str, timeout: float = 60.0) -> tuple[int, str, str]:
    """在插件目录跑一条 git 命令,返回 (退出码, stdout, stderr);找不到 git / 超时也折算成退出码。"""
    try:
        p = subprocess.run(['git', '-C', REPO_DIR, '-c', 'core.quotepath=false', *args],
                           capture_output=True, timeout=timeout, env=_env())
    except FileNotFoundError:
        return 127, '', '未找到 git 命令，请先安装 git'
    except subprocess.TimeoutExpired:
        return 124, '', f'git {args[0]} 超时（{timeout:.0f} 秒）'
    # stdout 只去掉行尾:status --porcelain 每行开头的状态列可能是空格,不能 strip
    return (p.returncode, p.stdout.decode('utf-8', 'replace').rstrip(),
            p.stderr.decode('utf-8', 'replace').strip())


def _lock() -> threading.Lock:
    persist = state.persistent()
    lock = getattr(persist, 'update_lock', None)
    if lock is None:
        lock = persist.update_lock = threading.Lock()
    return lock


def busy() -> bool:
    return _lock().locked()


def _exclusive(fn):
    def wrapper(*a, **kw):
        lock = _lock()
        if not lock.acquire(blocking=False):
            return {'ok': False, 'message': '已有更新操作在进行中，请等它结束后再试'}
        try:
            return fn(*a, **kw)
        finally:
            lock.release()
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def plugin_meta(text: str | None = None) -> dict:
    """读 main.py 里的 ``__plugin_meta__`` 字面量;拿不到返回空 dict。

    读文件而不是读已加载的模块:拉取更新后、框架热重载之前,这里已经能看到新版本号。
    """
    if text is None:
        try:
            with open(os.path.join(REPO_DIR, 'main.py'), encoding='utf-8') as f:
                text = f.read()
        except OSError:
            return {}
    try:
        for node in ast.parse(text).body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == '__plugin_meta__'):
                meta = ast.literal_eval(node.value)
                return meta if isinstance(meta, dict) else {}
    except (SyntaxError, ValueError):
        pass
    return {}


def local_version() -> str:
    return str(plugin_meta().get('version') or '')


def repo_state() -> str:
    """``ok`` 插件目录就是仓库根 / ``not_repo`` 不是(含只在框架等上层仓库里) / ``no_git`` 没装 git。"""
    if not os.path.exists(os.path.join(REPO_DIR, '.git')):
        return 'not_repo'
    code, top, _ = git('rev-parse', '--show-toplevel', timeout=10)
    if code == 127:
        return 'no_git'
    if code != 0 or not top:
        return 'not_repo'
    try:
        same = os.path.samefile(top, REPO_DIR)
    except OSError:
        same = os.path.normcase(os.path.abspath(top)) == os.path.normcase(os.path.abspath(REPO_DIR))
    return 'ok' if same else 'not_repo'


def _branch() -> str:
    code, out, _ = git('rev-parse', '--abbrev-ref', 'HEAD', timeout=10)
    return out if code == 0 and out and out != 'HEAD' else DEFAULT_BRANCH


def _commit(ref: str) -> dict:
    code, out, _ = git('log', '-1', '--format=%H%x1f%s%x1f%cI', ref, timeout=10)
    if code != 0 or not out:
        return {}
    sha, subject, when = (out.split('\x1f') + ['', ''])[:3]
    return {'hash': sha, 'short': sha[:7], 'subject': subject, 'time': when}


# ──────── 查询 ────────────────────────────────────────────────────────────

def local_info() -> dict:
    """不联网的本地状态:版本、仓库状态、分支、HEAD、远程地址、已跟踪文件的本地改动。"""
    info = {'repo': repo_state(), 'version': local_version(), 'branch': '', 'head': {},
            'remote_url': '', 'dirty': [], 'github': str(plugin_meta().get('github') or '')}
    if info['repo'] != 'ok':
        return info
    info['branch'] = _branch()
    info['head'] = _commit('HEAD')
    code, out, _ = git('remote', 'get-url', REMOTE, timeout=10)
    info['remote_url'] = out if code == 0 else ''
    code, out, _ = git('status', '--porcelain', '--untracked-files=no', timeout=20)
    if code == 0 and out:
        info['dirty'] = [line[3:] for line in out.splitlines() if len(line) > 3][:50]
    return info


def cached_check() -> dict:
    return dict(getattr(state.persistent(), 'update_check', None) or {})


def _do_check(info: dict) -> dict:
    branch = info['branch'] or DEFAULT_BRANCH
    ref = f'{REMOTE}/{branch}'
    result = {**info, 'ok': False, 'checked_at': time.time(), 'behind': None, 'ahead': None,
              'remote_head': {}, 'remote_version': '', 'incoming': []}
    if not info['remote_url']:
        result['message'] = f'仓库没有名为 {REMOTE} 的远程'
        return result
    code, out, err = git('fetch', REMOTE, branch, timeout=90)
    if code != 0:
        result['message'] = f'git fetch 失败：{err or out}'
        return result
    code, out, _ = git('rev-list', '--left-right', '--count', f'HEAD...{ref}', timeout=20)
    if code == 0 and out:
        ahead, behind = (int(x) for x in out.split()[:2])
        result['ahead'], result['behind'] = ahead, behind
    result['remote_head'] = _commit(ref)
    code, out, _ = git('show', f'{ref}:main.py', timeout=20)
    if code == 0:
        result['remote_version'] = str(plugin_meta(out).get('version') or '')
    code, out, _ = git('log', f'-{_INCOMING_MAX}', '--format=%h%x1f%s%x1f%cI', f'HEAD..{ref}', timeout=20)
    if code == 0 and out:
        result['incoming'] = [dict(zip(('short', 'subject', 'time'), (line.split('\x1f') + ['', ''])[:3]))
                              for line in out.splitlines()]
    result['ok'] = True
    if result['behind']:
        result['message'] = f'远程有 {result["behind"]} 个新提交'
    elif result['ahead']:
        result['message'] = f'本地比远程多 {result["ahead"]} 个提交，无需拉取'
    else:
        result['message'] = '已是最新'
    return result


@_exclusive
def check() -> dict:
    """联网检查一次并缓存结果(缓存挂在 state.persistent(),热重载后仍可见)。"""
    info = local_info()
    if info['repo'] != 'ok':
        return {**info, 'ok': False, 'message': _not_repo_message(info['repo'])}
    result = _do_check(info)
    state.persistent().update_check = result
    return result


def _not_repo_message(repo: str) -> str:
    if repo == 'no_git':
        return '未找到 git 命令，请先在服务器上安装 git'
    return '插件目录不是 git 仓库：推荐用 git clone 部署；也可以点「初始化为 git 仓库」关联远程后再更新'


def _stage_list(stages: list) -> list[dict]:
    return [{'cmd': cmd, 'code': code, 'stdout': out, 'stderr': err} for cmd, code, out, err in stages]


# ──────── 更新 ────────────────────────────────────────────────────────────

@_exclusive
def pull() -> dict:
    """``git pull --ff-only origin <分支>``。"""
    repo = repo_state()
    if repo != 'ok':
        return {'ok': False, 'message': _not_repo_message(repo)}
    branch = _branch()
    before_version, before = local_version(), _commit('HEAD').get('hash', '')
    code, out, err = git('pull', '--ff-only', REMOTE, branch, timeout=120)
    stages = _stage_list([(f'git pull --ff-only {REMOTE} {branch}', code, out, err)])
    if code != 0:
        blocked = any(k in err for k in ('would be overwritten', 'Not possible to fast-forward', 'diverging'))
        msg = ('普通更新失败：本地有修改或与远程分叉，确认不需要保留本地改动后可以用「强制更新」'
               if blocked else f'git pull 失败：{(err or out).splitlines()[-1] if (err or out) else code}')
        return {'ok': False, 'message': msg, 'stages': stages, 'suggest_force': blocked}
    after_version, after = local_version(), _commit('HEAD').get('hash', '')
    state.persistent().update_check = None
    if before == after:
        return {'ok': True, 'changed': False, 'message': '已是最新，无需更新', 'stages': stages}
    framework.log.info(f'[更新] git pull 完成：v{before_version} → v{after_version}（{before[:7]} → {after[:7]}）')
    return {'ok': True, 'changed': True, 'stages': stages, 'version': after_version,
            'message': f'已更新到 v{after_version}（{after[:7]}），框架会在几秒内自动热重载本插件，之后刷新面板即可'}


@_exclusive
def force() -> dict:
    """``git fetch`` + ``git reset --hard origin/<分支>``,丢弃已跟踪文件的本地修改。"""
    repo = repo_state()
    if repo != 'ok':
        return {'ok': False, 'message': _not_repo_message(repo)}
    branch = _branch()
    stages = []
    code, out, err = git('fetch', REMOTE, branch, timeout=90)
    stages.append((f'git fetch {REMOTE} {branch}', code, out, err))
    if code != 0:
        return {'ok': False, 'message': f'git fetch 失败：{err or out}', 'stages': _stage_list(stages)}
    code, out, err = git('reset', '--hard', f'{REMOTE}/{branch}', timeout=60)
    stages.append((f'git reset --hard {REMOTE}/{branch}', code, out, err))
    if code != 0:
        return {'ok': False, 'message': f'git reset 失败：{err or out}', 'stages': _stage_list(stages)}
    state.persistent().update_check = None
    version = local_version()
    framework.log.warning(f'[更新] 强制更新到 {REMOTE}/{branch}（v{version}），已丢弃已跟踪文件的本地修改')
    return {'ok': True, 'changed': True, 'stages': _stage_list(stages), 'version': version,
            'message': f'已强制更新到 v{version}，本地修改已丢弃；框架会在几秒内自动热重载本插件'}


def remote_url_for_init() -> str:
    url = str(plugin_meta().get('github') or '').strip().rstrip('/')
    if url and not url.endswith('.git'):
        url += '.git'
    return url


@_exclusive
def init_repo() -> dict:
    """把非 git 部署的插件目录原地初始化成跟踪远程分支的仓库,工作区文件全部保留。

    ``git init`` → ``remote add`` → ``fetch`` → ``reset --mixed origin/main``(只动 HEAD 与 index,
    不动工作区)→ 设上游分支。中途失败就删掉刚建的 .git/,目录恢复原状,可以直接重试。
    """
    if os.path.exists(os.path.join(REPO_DIR, '.git')):
        return {'ok': False, 'message': '插件目录已经是 git 仓库，无需初始化'}
    code, _, err = git('--version', timeout=10)
    if code != 0:
        return {'ok': False, 'message': err or '未找到 git 命令，请先在服务器上安装 git'}
    url = remote_url_for_init()
    if not url:
        return {'ok': False, 'message': '__plugin_meta__ 里没有 github 地址，无法确定远程仓库'}
    branch = DEFAULT_BRANCH
    steps = [
        ('init',),
        ('symbolic-ref', 'HEAD', f'refs/heads/{branch}'),
        ('remote', 'add', REMOTE, url),
        ('fetch', REMOTE, branch, '--depth', '50'),
        ('reset', '--mixed', f'{REMOTE}/{branch}'),
        ('branch', f'--set-upstream-to={REMOTE}/{branch}', branch),
    ]
    stages = []
    for args in steps:
        code, out, err = git(*args, timeout=120 if args[0] == 'fetch' else 30)
        stages.append(('git ' + ' '.join(args), code, out, err))
        if code != 0:
            shutil.rmtree(os.path.join(REPO_DIR, '.git'), ignore_errors=True)
            return {'ok': False, 'message': f'git {args[0]} 失败：{err or out}，已撤销初始化',
                    'stages': _stage_list(stages)}
    framework.log.info(f'[更新] 插件目录已初始化为 git 仓库，跟踪 {REMOTE}/{branch}')
    return {'ok': True, 'stages': _stage_list(stages),
            'message': f'已初始化为 git 仓库并跟踪 {REMOTE}/{branch}，工作区文件全部保留；'
                       '与远程不一致的文件会显示为本地改动，需要时可用「强制更新」对齐'}


# ──────── 启动自检 ────────────────────────────────────────────────────────

CHECK_INTERVAL = 1800.0     # 距上次检查不足这么久就不再联网(热重载频繁时不反复 fetch)


def startup_check() -> None:
    """插件加载后在后台检查一次(只提示不动手);仓库状态不对或刚检查过就跳过。"""
    last = cached_check()
    if time.time() - float(last.get('checked_at') or 0) < CHECK_INTERVAL:
        return
    if repo_state() != 'ok':
        return
    result = check()
    if result.get('ok') and result.get('behind'):
        framework.log.info(f'[更新] 远程有 {result["behind"]} 个新提交'
                           + (f'（v{result["remote_version"]}）' if result.get('remote_version') else '')
                           + '，可在面板「更新」标签拉取')
