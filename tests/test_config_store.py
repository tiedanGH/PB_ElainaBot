"""配置读写校验与本地绑定库。"""

import os

import yaml

from conftest import APPID


def test_config_defaults_generate_token_and_write_file(env):
    config = env.m('config')
    cfg = config.load()
    assert cfg['dry_run'] is True and cfg['pb_prefix'] == '#' and cfg['group_whitelist'] == []
    assert len(cfg['onebot_token']) == 32
    path = os.path.join(env.m('paths').DATA_DIR, 'config.yaml')
    with open(path, encoding='utf-8') as f:
        on_disk = yaml.safe_load(f)
    assert on_disk['onebot_token'] == cfg['onebot_token']
    assert config.load()['onebot_token'] == cfg['onebot_token'], '再次载入不重新生成'


def test_config_bad_values_fall_back_with_warning(env):
    config = env.m('config')
    path = os.path.join(env.m('paths').DATA_DIR, 'config.yaml')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('pb_prefix: "ab"\nonebot_port: 99999\ngroup_whitelist: ["ok_group_1", "bad id"]\ndry_run: maybe\n')
    cfg = config.load()
    assert cfg['pb_prefix'] == '#' and cfg['onebot_port'] == 18095 and cfg['dry_run'] is True
    assert cfg['group_whitelist'] == ['ok_group_1']
    assert len(config.warnings()) == 4


def test_config_forward_settings(env):
    config = env.m('config')
    cfg = config.load()
    assert (cfg['forward_single_height'], cfg['forward_page_height'], cfg['forward_max_images']) == (12000, 8000, 6)
    ok, errors, _ = config.save({'forward_single_height': 1000, 'forward_page_height': 30000, 'forward_max_images': 0})
    assert not ok and set(errors) == {'forward_single_height', 'forward_page_height', 'forward_max_images'}


def test_config_save_is_strict(env):
    config = env.m('config')
    ok, errors, _ = config.save({'pb_prefix': '/', 'onebot_port': 'x'})
    assert not ok and set(errors) == {'onebot_port'}
    ok, errors, new = config.save({'pb_prefix': '/', 'group_whitelist': 'GROUPOPENID0001  # 备注\nGROUPOPENID0002'})
    assert ok and new['pb_prefix'] == '/' and new['group_whitelist'] == ['GROUPOPENID0001', 'GROUPOPENID0002']
    ok, _, new2 = config.save({'onebot_token': ''})
    assert ok and len(new2['onebot_token']) == 32 and new2['onebot_token'] != ''


def test_user_binding_is_one_to_one(env):
    store = env.m('store')
    assert store.bind_user(APPID, 'OPENA', '10001') == (True, '')
    assert store.bind_user(APPID, 'OPENB', '10001') == (False, '该 QQ 号已绑定到其他用户')
    assert store.bind_user(APPID, 'OPENA', '10002')[0] is False, '改绑需要强制'
    assert store.bind_user(APPID, 'OPENA', '10002', force=True) == (True, '')
    assert store.user_by_qq(APPID, '10002')['openid'] == 'OPENA' and store.user_by_qq(APPID, '10001') is None
    assert store.bind_user(APPID, 'OPENB', '10002', force=True) == (True, '')
    assert store.user_by_openid(APPID, 'OPENA') is None, '强制改绑解除了原持有者'
    assert store.bind_user(APPID, 'OPENC', '12ab')[0] is False
    assert store.unbind_user(APPID, 'OPENB') and store.user_by_qq(APPID, '10002') is None


def test_user_lookup_by_union_openid(env):
    store = env.m('store')
    store.bind_user(APPID, 'RAWOPEN', '10001', union_openid='UNIONOPEN')
    assert store.user_by_openid(APPID, 'UNIONOPEN')['qq'] == '10001'


def test_group_binding_and_reverse_mapping(env):
    store = env.m('store')
    assert store.bind_group(APPID, 'G1', '123456') == (True, '')
    assert store.bind_group(APPID, 'G2', '123456') == (False, '该群号已绑定到其他群')
    assert store.bind_group(APPID, 'G1', '654321') == (True, ''), '本群改绑新群号'
    assert store.group_by_no(APPID, '654321')['group_openid'] == 'G1'
    store.set_group_name(APPID, 'G1', '测试群')
    assert store.group_by_openid(APPID, 'G1')['group_name'] == '测试群'
    assert store.bind_group(APPID, 'G1', '1234')[0] is False


def test_unbound_seen_dedupes_and_clears_on_bind(env):
    store = env.m('store')
    store.note_unbound(APPID, 'OPENX', '甲', 'G1')
    store.note_unbound(APPID, 'OPENX', '', 'G2')
    rows = store.unbound(APPID)
    assert len(rows) == 1 and rows[0]['count'] == 2 and rows[0]['nickname'] == '甲' and rows[0]['group_openid'] == 'G2'
    store.bind_user(APPID, 'OPENX', '10001')
    assert store.unbound(APPID) == []
    assert store.user_by_openid(APPID, 'OPENX')['nickname'] == '甲', '绑定时带上记录过的昵称'


def test_bound_members_only_lists_bound_users(env):
    store = env.m('store')
    store.note_member(APPID, 'G1', 'OPENA', '甲', 'admin')
    store.note_member(APPID, 'G1', 'OPENB', '乙')
    store.bind_user(APPID, 'OPENA', '10001')
    members = store.bound_members(APPID, 'G1')
    assert [(m['qq'], m['nickname'], m['role']) for m in members] == [('10001', '甲', 'admin')]


def test_archive_query_filters(env):
    store = env.m('store')
    a = store.archive_add({'appid': APPID, 'scope': 'group', 'group_openid': 'G1', 'group_no': '123456',
                           'user_qq': '10001', 'category': 'ads', 'text': '加群领福利', 'images': ['x.png']})
    store.archive_add({'appid': APPID, 'scope': 'private', 'user_qq': '10002', 'category': 'abuse', 'text': '另一条'})
    total, rows = store.archive_query(keyword='福利')
    assert total == 1 and rows[0]['id'] == a and rows[0]['images'] == ['x.png']
    assert store.archive_query(category='abuse')[0] == 1
    assert store.archive_query(group='123456')[0] == 1 and store.archive_query(user='10002')[0] == 1
    assert store.archive_get(a)['category'] == 'ads'


def test_group_and_private_openids_are_linked(env):
    store = env.m('store')
    store.note_member(APPID, 'G1', 'MEMBEROPEN', '甲', union_openid='UNION1')
    assert store.bind_user(APPID, 'MEMBEROPEN', '10001') == (True, '')
    row = store.user_by_qq(APPID, '10001')
    assert (row['member_openid'], row['union_openid'], row['c2c_openid']) == ('MEMBEROPEN', 'UNION1', '')
    assert store.c2c_openid_of(row) == 'MEMBEROPEN'
    found = store.user_for_event(APPID, 'C2COPEN', 'UNION1', 'private')
    assert found['qq'] == '10001' and found['c2c_openid'] == 'C2COPEN'
    row = store.user_by_qq(APPID, '10001')
    assert store.c2c_openid_of(row) == 'C2COPEN' and store.member_openid_of(row) == 'MEMBEROPEN'
    assert store.user_by_openid(APPID, 'C2COPEN')['qq'] == '10001'
    assert store.user_for_event(APPID, 'STRANGER', '', 'private') is None
    store.note_member(APPID, 'G2', 'OTHERMEMBER', '甲', union_openid='UNION1')
    assert [m['qq'] for m in store.bound_members(APPID, 'G2')] == ['10001'], '同一个人在别的群按 union_openid 认出'


def test_binding_from_private_seen_user_sets_c2c(env):
    store = env.m('store')
    store.note_unbound(APPID, 'C2CONLY', '乙', '', 'UNION2')
    store.bind_user(APPID, 'C2CONLY', '10002')
    row = store.user_by_qq(APPID, '10002')
    assert (row['c2c_openid'], row['member_openid'], row['union_openid']) == ('C2CONLY', '', 'UNION2')


def test_local_image_dirs_must_be_absolute(env):
    config = env.m('config')
    ok, errors, _ = config.save({'local_image_dirs': 'relative/dir'})
    assert not ok and 'local_image_dirs' in errors
    ok, _, new = config.save({'local_image_dirs': '/srv/mcl/lfs\n/srv/mcl/lfs\n\n/opt/images'})
    assert ok and new['local_image_dirs'] == ['/srv/mcl/lfs', '/opt/images']
    with open(os.path.join(env.m('paths').DATA_DIR, 'config.yaml'), encoding='utf-8') as f:
        assert yaml.safe_load(f)['local_image_dirs'] == ['/srv/mcl/lfs', '/opt/images']
