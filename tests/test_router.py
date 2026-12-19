"""PB 指令识别、前缀改写(D18)与 PB 输出里指令提示的改写(N23)。"""

import pytest


@pytest.fixture
def router(env):
    return env.m('dispatcher.router')


@pytest.mark.parametrize('text, cmd', [
    ('/pb help', 'pb'), ('/PB help', 'PB'), ('/pastebin list', 'pastebin'), ('/代码 info x', '代码'),
    ('/run 项目', 'run'), ('/运行 项目', '运行'), ('/bk get', 'bk'), ('/存储库', '存储库'), ('/img', 'img'),
    ('/图片 list', '图片'), ('/Glot py', 'Glot'), ('/jcc', 'jcc'), ('/f run x', 'f'), ('/fav', 'fav'),
    ('/收藏 list', '收藏'), ('/favorite\nadd', 'favorite'),
])
def test_match_command_accepts_pb_names(router, text, cmd):
    assert router.match_command(text) == cmd


@pytest.mark.parametrize('text', [
    'pb help', '#pb help', '##项目', 'run python print(1)', '/pbx', '/fxx', '/绑定', '/other cmd', ' /pb', '/ pb',
    '//pb', '/run项目',
])
def test_match_command_rejects_others(router, text):
    assert router.match_command(text) is None


def test_rewrite_prefix_only_changes_leading_slash(router):
    assert router.rewrite_prefix('/pb help /x', '#') == '#pb help /x'
    assert router.rewrite_prefix('/run 项目', '/') == '/run 项目'


def test_strip_leading_mentions_skips_bot_but_not_users(router):
    assert router.strip_leading_mentions('<@BOTVIRTUAL> /pb help', {'USER1'}) == ('/pb help', True)
    assert router.strip_leading_mentions('<@!BOT>  <@BOT2> /run x', set()) == ('/run x', True)
    assert router.strip_leading_mentions('<@USER1> /pb help', {'USER1'}) == ('<@USER1> /pb help', False)
    assert router.strip_leading_mentions('/pb <@USER1>', {'USER1'}) == ('/pb <@USER1>', False)


def test_own_commands(router):
    assert router.is_own_command('/绑定') and router.is_own_command('绑定群 123456')
    assert not router.is_own_command('/绑定用户') and not router.is_own_command('/pb')


@pytest.mark.parametrize('src, want', [
    ('使用 #pb help 查看帮助', '使用 /pb help 查看帮助'),
    ('「#run 项目」', '「/run 项目」'),
    ('执行 #f run 名称 或 #F', '执行 /f run 名称 或 /F'),
    ('#收藏 list\n#bk get', '/收藏 list\n/bk get'),
    ('输入（#run）', '输入（/run）'),
    ('末尾 #pb', '末尾 /pb'),
])
def test_rewrite_hints_changes_command_hints(router, src, want):
    assert router.rewrite_hints(src, '#') == want


@pytest.mark.parametrize('src', [
    '#glot-ssr-data', 'color: #f8f9fa;', '#fff', '##项目', 'a#pb help', '1#run', '#pbx', '#runner', 'x##pb',
    '#run项目',
])
def test_rewrite_hints_leaves_other_hashes(router, src):
    assert router.rewrite_hints(src, '#') == src


def test_rewrite_hints_noop_when_prefix_is_slash(router):
    assert router.rewrite_hints('#pb help', '/') == '#pb help'
