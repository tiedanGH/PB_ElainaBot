"""PB 文字的安全转换:@ 标记全角替换(N24)、mqqapi:// 过滤,以及与 N23 的组合。"""

import pytest


@pytest.fixture
def sanitize(env):
    return env.m('outbound.sanitize')


@pytest.mark.parametrize('src, want', [
    ('<qqbot-at-user id="abc" />', '＜qqbot-at-user id="abc" /＞'),
    ('<QQBOT-AT-EVERYONE/>', '＜QQBOT-AT-EVERYONE/＞'),
    ('< qqbot-at-everyone />', '＜ qqbot-at-everyone /＞'),
    ('前<qqbot-at-user id="x">后', '前＜qqbot-at-user id="x"＞后'),
    ('</qqbot-at-user>', '＜/qqbot-at-user＞'),
    ('<@abc123>', '＜@abc123＞'),
    ('<@!abc>', '＜@!abc＞'),
    ('<@everyone>', '＜@everyone＞'),
    ('<qqbot-at-everyone', '＜qqbot-at-everyone'),
])
def test_neutralize_mentions(sanitize, src, want):
    assert sanitize.neutralize_mentions(src) == want


@pytest.mark.parametrize('src', ['a < b > c', '@everyone 大家好', '<div>html</div>', '<qqbot-cmd-input text="x" />', 'x<y'])
def test_neutralize_mentions_keeps_other_text(sanitize, src):
    assert sanitize.neutralize_mentions(src) == src


def test_filter_mqqapi(sanitize):
    assert sanitize.filter_mqqapi('点 mqqapi://card/show') == '点 mqqapi：//card/show'
    assert sanitize.filter_mqqapi('MQQAPI : //x') == 'MQQAPI ： //x'
    assert sanitize.filter_mqqapi('https://example.com') == 'https://example.com'


def test_sanitize_pb_text_combines_all_rules(sanitize):
    src = '用 #pb help <qqbot-at-everyone /> mqqapi://x #f8f9fa'
    assert sanitize.sanitize_pb_text(src, '#') == '用 /pb help ＜qqbot-at-everyone /＞ mqqapi：//x #f8f9fa'
