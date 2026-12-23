"""本地 SQLite(data/pb_bridge.db):用户绑定、群号绑定、最近触发的未绑定用户、群成员记录、拦截留档与统计。

绑定是权限:PB 按 QQ 号认管理员、按 QQ 号存数据,所以同一 appid 下 QQ 号与用户、群号与 group_openid
都一一对应(唯一索引兜底),冲突时拒绝,只有面板的强制改绑会先解除旧绑定。source 记录绑定来自面板(panel)还是用户自助(self)。

同一个人在群里的 member_openid 与私聊的 user_openid 是两个不同的 ID(union_openid 才跨场景一致):
绑定记录保存面板里填的 openid,另外分别记住群聊与私聊的 openid,收到消息时按任一 openid 或 union_openid 认人,
并顺手补全另一种;@ 他人用群聊 openid,私聊发送用私聊 openid。
连接在首次使用时打开;所有语句都很小,直接在事件循环线程里执行,用一把锁串行化。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time

from . import paths

QQ_RE = re.compile(r'^[1-9][0-9]{4,11}\Z')     # 只认半角数字:全角数字会让同一个号存成两条绑定

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS user_bindings (
    appid TEXT NOT NULL, openid TEXT NOT NULL, qq TEXT NOT NULL,
    union_openid TEXT NOT NULL DEFAULT '', member_openid TEXT NOT NULL DEFAULT '',
    c2c_openid TEXT NOT NULL DEFAULT '', nickname TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL, updated REAL NOT NULL, source TEXT NOT NULL DEFAULT 'panel',
    PRIMARY KEY (appid, openid));
CREATE UNIQUE INDEX IF NOT EXISTS user_bindings_qq ON user_bindings(appid, qq);
CREATE TABLE IF NOT EXISTS group_bindings (
    appid TEXT NOT NULL, group_openid TEXT NOT NULL, group_no TEXT NOT NULL,
    group_name TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
    PRIMARY KEY (appid, group_openid));
CREATE UNIQUE INDEX IF NOT EXISTS group_bindings_no ON group_bindings(appid, group_no);
CREATE TABLE IF NOT EXISTS unbound_seen (
    appid TEXT NOT NULL, openid TEXT NOT NULL, nickname TEXT NOT NULL DEFAULT '',
    group_openid TEXT NOT NULL DEFAULT '', union_openid TEXT NOT NULL DEFAULT '',
    last REAL NOT NULL, count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (appid, openid));
CREATE TABLE IF NOT EXISTS members_seen (
    appid TEXT NOT NULL, group_openid TEXT NOT NULL, openid TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '', union_openid TEXT NOT NULL DEFAULT '',
    last REAL NOT NULL, PRIMARY KEY (appid, group_openid, openid));
CREATE TABLE IF NOT EXISTS active_stats (
    day TEXT NOT NULL, target TEXT NOT NULL, ok INTEGER NOT NULL DEFAULT 0, fail INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, target));
CREATE TABLE IF NOT EXISTS audit_stats (
    day TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, kind));
CREATE TABLE IF NOT EXISTS archive (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, appid TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '', group_openid TEXT NOT NULL DEFAULT '', group_no TEXT NOT NULL DEFAULT '',
    user_openid TEXT NOT NULL DEFAULT '', user_qq TEXT NOT NULL DEFAULT '', command TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', images TEXT NOT NULL DEFAULT '[]',
    model TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS archive_ts ON archive(ts);
'''

_UNBOUND_KEEP = 300
_MEMBERS_PER_GROUP = 2000

_conn: sqlite3.Connection | None = None
_conn_path = ''
_lock = threading.RLock()


def _db() -> sqlite3.Connection:
    global _conn, _conn_path
    path = paths.data_file(paths.DB_FILE)
    if _conn is not None and _conn_path == path:
        return _conn
    close()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript(_SCHEMA)
    if 'source' not in {r['name'] for r in conn.execute('PRAGMA table_info(user_bindings)')}:
        conn.execute("ALTER TABLE user_bindings ADD COLUMN source TEXT NOT NULL DEFAULT 'panel'")
    _conn, _conn_path = conn, path
    return conn


def close() -> None:
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn, _conn_path = None, ''


def _rows(sql: str, params=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in _db().execute(sql, tuple(params))]


def _one(sql: str, params=()) -> dict | None:
    rows = _rows(sql, params)
    return rows[0] if rows else None


def _exec(sql: str, params=()) -> int:
    with _lock:
        cur = _db().execute(sql, tuple(params))
        return cur.lastrowid if sql.lstrip().upper().startswith('INSERT') else cur.rowcount


def today(ts: float | None = None) -> str:
    return time.strftime('%Y-%m-%d', time.localtime(ts or time.time()))


# ──────── 用户绑定 ──────────────────────────────────────────────────────

def user_by_openid(appid: str, openid: str) -> dict | None:
    """按任一 openid(面板填的、群聊、私聊)或 union_openid 找绑定。"""
    if not openid:
        return None
    return _one('SELECT * FROM user_bindings WHERE appid=? AND (openid=? OR member_openid=? OR c2c_openid=? '
                'OR (union_openid<>\'\' AND union_openid=?))', (str(appid), openid, openid, openid, openid))


def user_for_event(appid: str, openid: str, union_openid: str = '', scope: str = 'group') -> dict | None:
    """消息发送者的绑定:先按 openid,再按 union_openid;找到后补全该场景的 openid 与 union_openid。"""
    row = user_by_openid(appid, openid) or (user_by_openid(appid, union_openid) if union_openid else None)
    if row is None:
        return None
    col = 'c2c_openid' if scope == 'private' else 'member_openid'
    updates = {}
    if openid and row.get(col) != openid:
        updates[col] = openid
    if union_openid and not row.get('union_openid'):
        updates['union_openid'] = union_openid
    if updates:
        sets = ', '.join(f'{k}=?' for k in updates)
        _exec(f'UPDATE user_bindings SET {sets} WHERE appid=? AND openid=?', (*updates.values(), str(appid), row['openid']))
        row.update(updates)
    return row


def member_openid_of(binding: dict) -> str:
    return binding.get('member_openid') or binding['openid']


def c2c_openid_of(binding: dict) -> str:
    return binding.get('c2c_openid') or binding['openid']


def user_by_qq(appid: str, qq) -> dict | None:
    return _one('SELECT * FROM user_bindings WHERE appid=? AND qq=?', (str(appid), str(qq)))


def users(appid: str | None = None, query: str = '', limit: int = 500) -> list[dict]:
    sql, params = 'SELECT * FROM user_bindings WHERE 1=1', []
    if appid:
        sql += ' AND appid=?'
        params.append(str(appid))
    if query:
        like = f'%{query}%'
        sql += ' AND (openid LIKE ? OR qq LIKE ? OR nickname LIKE ? OR union_openid LIKE ?)'
        params += [like, like, like, like]
    sql += ' ORDER BY updated DESC LIMIT ?'
    params.append(int(limit))
    return _rows(sql, params)


def bind_user(appid: str, openid: str, qq, *, union_openid: str = '', nickname: str = '',
              force: bool = False, source: str = 'panel') -> tuple[bool, str]:
    """绑定用户;冲突时返回 (False, 原因)。force=True 先解除这个 QQ 号与这个 openid 的旧绑定。"""
    appid, openid, qq = str(appid), str(openid or '').strip(), str(qq or '').strip()
    if not appid or not openid:
        return False, '缺少 appid 或 openid'
    if not QQ_RE.match(qq):
        return False, 'QQ 号应为 5~12 位数字'
    now = time.time()
    with _lock:
        holder = user_by_qq(appid, qq)
        if holder and holder['openid'] != openid:
            if not force:
                return False, '该 QQ 号已绑定到其他用户'
            _exec('DELETE FROM user_bindings WHERE appid=? AND qq=?', (appid, qq))
        old = _one('SELECT * FROM user_bindings WHERE appid=? AND openid=?', (appid, openid))
        if old and old['qq'] != qq and not force:
            return False, '该用户已绑定其他 QQ 号，需要强制改绑'
        nickname = nickname or (old or {}).get('nickname', '') or _seen_nickname(appid, openid)
        seen = _one('SELECT group_openid, union_openid FROM unbound_seen WHERE appid=? AND openid=?', (appid, openid))
        in_group = _one('SELECT union_openid FROM members_seen WHERE appid=? AND openid=? LIMIT 1', (appid, openid))
        union_openid = (union_openid or (old or {}).get('union_openid', '') or (seen or {}).get('union_openid', '')
                        or (in_group or {}).get('union_openid', ''))
        member = (old or {}).get('member_openid', '') or (openid if in_group or (seen and seen['group_openid']) else '')
        c2c = (old or {}).get('c2c_openid', '') or (openid if seen and not seen['group_openid'] and not in_group else '')
        _exec('INSERT INTO user_bindings (appid, openid, qq, union_openid, member_openid, c2c_openid, nickname, created, '
              'updated, source) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(appid, openid) DO UPDATE SET qq=excluded.qq, '
              'union_openid=excluded.union_openid, member_openid=excluded.member_openid, c2c_openid=excluded.c2c_openid, '
              'nickname=excluded.nickname, updated=excluded.updated, source=excluded.source',
              (appid, openid, qq, union_openid, member, c2c, nickname, (old or {}).get('created', now), now, source))
        _exec('DELETE FROM unbound_seen WHERE appid=? AND openid=?', (appid, openid))
    return True, ''


def unbind_user(appid: str, openid: str) -> bool:
    return _exec('DELETE FROM user_bindings WHERE appid=? AND openid=?', (str(appid), str(openid))) > 0


def touch_user(appid: str, openid: str, nickname: str) -> None:
    """已绑定用户的昵称跟着最新消息更新。"""
    if nickname and openid:
        _exec('UPDATE user_bindings SET nickname=? WHERE appid=? AND (openid=? OR member_openid=? OR c2c_openid=?) '
              'AND nickname<>?', (nickname, str(appid), openid, openid, openid, nickname))


# ──────── 群号绑定 ──────────────────────────────────────────────────────

def group_by_openid(appid: str, group_openid: str) -> dict | None:
    if not group_openid:
        return None
    return _one('SELECT * FROM group_bindings WHERE appid=? AND group_openid=?', (str(appid), group_openid))


def group_by_no(appid: str, group_no) -> dict | None:
    return _one('SELECT * FROM group_bindings WHERE appid=? AND group_no=?', (str(appid), str(group_no)))


def groups(appid: str | None = None) -> list[dict]:
    if appid:
        return _rows('SELECT * FROM group_bindings WHERE appid=? ORDER BY updated DESC', (str(appid),))
    return _rows('SELECT * FROM group_bindings ORDER BY updated DESC')


def bind_group(appid: str, group_openid: str, group_no, *, name: str = '', force: bool = False) -> tuple[bool, str]:
    """群号绑定:本群已绑定时改为新群号;群号被别的群占用时拒绝(force=True 先解除对方)。"""
    appid, group_openid, group_no = str(appid), str(group_openid or '').strip(), str(group_no or '').strip()
    if not appid or not group_openid:
        return False, '缺少 appid 或 group_openid'
    if not QQ_RE.match(group_no):
        return False, '群号应为 5~12 位数字'
    now = time.time()
    with _lock:
        holder = group_by_no(appid, group_no)
        if holder and holder['group_openid'] != group_openid:
            if not force:
                return False, '该群号已绑定到其他群'
            _exec('DELETE FROM group_bindings WHERE appid=? AND group_no=?', (appid, group_no))
        old = group_by_openid(appid, group_openid)
        _exec('INSERT INTO group_bindings (appid, group_openid, group_no, group_name, created, updated) '
              'VALUES (?,?,?,?,?,?) ON CONFLICT(appid, group_openid) DO UPDATE SET group_no=excluded.group_no, '
              'group_name=CASE WHEN excluded.group_name<>\'\' THEN excluded.group_name ELSE group_bindings.group_name END, '
              'updated=excluded.updated',
              (appid, group_openid, group_no, name or '', (old or {}).get('created', now), now))
    return True, ''


def unbind_group(appid: str, group_openid: str) -> bool:
    return _exec('DELETE FROM group_bindings WHERE appid=? AND group_openid=?', (str(appid), str(group_openid))) > 0


def set_group_name(appid: str, group_openid: str, name: str) -> None:
    if name:
        _exec('UPDATE group_bindings SET group_name=? WHERE appid=? AND group_openid=? AND group_name<>?',
              (name, str(appid), group_openid, name))


# ──────── 最近触发的未绑定用户 ──────────────────────────────────────────

def note_unbound(appid: str, openid: str, nickname: str = '', group_openid: str = '', union_openid: str = '') -> None:
    now = time.time()
    _exec('INSERT INTO unbound_seen (appid, openid, nickname, group_openid, union_openid, last, count) VALUES (?,?,?,?,?,?,1) '
          'ON CONFLICT(appid, openid) DO UPDATE SET nickname=CASE WHEN excluded.nickname<>\'\' THEN excluded.nickname '
          'ELSE unbound_seen.nickname END, group_openid=excluded.group_openid, union_openid=CASE WHEN '
          'excluded.union_openid<>\'\' THEN excluded.union_openid ELSE unbound_seen.union_openid END, '
          'last=excluded.last, count=unbound_seen.count+1',
          (str(appid), openid, nickname or '', group_openid or '', union_openid or '', now))
    _exec('DELETE FROM unbound_seen WHERE rowid NOT IN (SELECT rowid FROM unbound_seen ORDER BY last DESC LIMIT ?)',
          (_UNBOUND_KEEP,))


def unbound(appid: str | None = None, limit: int = 100) -> list[dict]:
    if appid:
        return _rows('SELECT * FROM unbound_seen WHERE appid=? ORDER BY last DESC LIMIT ?', (str(appid), int(limit)))
    return _rows('SELECT * FROM unbound_seen ORDER BY last DESC LIMIT ?', (int(limit),))


# ──────── 群成员记录(群成员列表接口与昵称缓存用) ────────────────────────

def note_member(appid: str, group_openid: str, openid: str, nickname: str = '', role: str = '',
                union_openid: str = '') -> None:
    if not group_openid or not openid:
        return
    _exec('INSERT INTO members_seen (appid, group_openid, openid, nickname, role, union_openid, last) VALUES (?,?,?,?,?,?,?) '
          'ON CONFLICT(appid, group_openid, openid) DO UPDATE SET nickname=CASE WHEN excluded.nickname<>\'\' '
          'THEN excluded.nickname ELSE members_seen.nickname END, role=CASE WHEN excluded.role<>\'\' '
          'THEN excluded.role ELSE members_seen.role END, union_openid=CASE WHEN excluded.union_openid<>\'\' '
          'THEN excluded.union_openid ELSE members_seen.union_openid END, last=excluded.last',
          (str(appid), group_openid, openid, nickname or '', role or '', union_openid or '', time.time()))


def member(appid: str, group_openid: str, openid: str) -> dict | None:
    return _one('SELECT * FROM members_seen WHERE appid=? AND group_openid=? AND openid=?',
                (str(appid), group_openid, openid))


def bound_members(appid: str, group_openid: str) -> list[dict]:
    """群里记录过、且已绑定的成员(群成员列表接口只返回这些)。"""
    return _rows('SELECT DISTINCT m.openid, m.nickname, m.role, m.last, u.qq FROM members_seen m '
                 'JOIN user_bindings u ON u.appid=m.appid AND (u.openid=m.openid OR u.member_openid=m.openid '
                 'OR (u.union_openid<>\'\' AND u.union_openid=m.union_openid)) '
                 'WHERE m.appid=? AND m.group_openid=? ORDER BY m.last DESC LIMIT ?',
                 (str(appid), group_openid, _MEMBERS_PER_GROUP))


def member_groups(appid: str, openid: str) -> list[str]:
    return [r['group_openid'] for r in _rows('SELECT group_openid FROM members_seen WHERE appid=? AND openid=?',
                                             (str(appid), openid))]


def _seen_nickname(appid: str, openid: str) -> str:
    row = _one('SELECT nickname FROM members_seen WHERE appid=? AND openid=? AND nickname<>\'\' ORDER BY last DESC LIMIT 1',
               (str(appid), openid))
    if row:
        return row['nickname']
    row = _one('SELECT nickname FROM unbound_seen WHERE appid=? AND openid=?', (str(appid), openid))
    return (row or {}).get('nickname', '')


def nickname_of(appid: str, openid: str) -> str:
    row = _one('SELECT nickname FROM user_bindings WHERE appid=? AND openid=?', (str(appid), openid))
    return (row or {}).get('nickname') or _seen_nickname(appid, openid)


# ──────── 统计 ──────────────────────────────────────────────────────────

def count_active(target: str, ok: bool) -> None:
    col = 'ok' if ok else 'fail'
    _exec(f'INSERT INTO active_stats (day, target, {col}) VALUES (?,?,1) '
          f'ON CONFLICT(day, target) DO UPDATE SET {col}=active_stats.{col}+1', (today(), target))


def active_stats(days: int = 14) -> list[dict]:
    since = today(time.time() - (days - 1) * 86400)
    return _rows('SELECT * FROM active_stats WHERE day>=? ORDER BY day DESC, target', (since,))


def count_audit(kind: str, n: int = 1) -> None:
    _exec('INSERT INTO audit_stats (day, kind, n) VALUES (?,?,?) '
          'ON CONFLICT(day, kind) DO UPDATE SET n=audit_stats.n+excluded.n', (today(), kind, int(n)))


def audit_stats(days: int = 14) -> list[dict]:
    since = today(time.time() - (days - 1) * 86400)
    return _rows('SELECT * FROM audit_stats WHERE day>=? ORDER BY day DESC, kind', (since,))


# ──────── 拦截留档 ──────────────────────────────────────────────────────

def archive_add(record: dict) -> int:
    fields = ('ts', 'appid', 'scope', 'group_openid', 'group_no', 'user_openid', 'user_qq', 'command',
              'category', 'text', 'images', 'model', 'reason')
    values = []
    for k in fields:
        v = record.get(k, time.time() if k == 'ts' else '')
        if k == 'images':
            v = json.dumps(v or [], ensure_ascii=False)
        values.append(v)
    return int(_exec(f'INSERT INTO archive ({", ".join(fields)}) VALUES ({", ".join("?" * len(fields))})', values))


def _archive_row(row: dict) -> dict:
    try:
        row['images'] = json.loads(row.get('images') or '[]')
    except ValueError:
        row['images'] = []
    return row


def archive_get(archive_id: int) -> dict | None:
    row = _one('SELECT * FROM archive WHERE id=?', (int(archive_id),))
    return _archive_row(row) if row else None


def archive_query(*, keyword: str = '', category: str = '', group: str = '', user: str = '',
                  since: float = 0, until: float = 0, limit: int = 100, offset: int = 0) -> tuple[int, list[dict]]:
    sql, params = ' FROM archive WHERE 1=1', []
    if keyword:
        sql += ' AND (text LIKE ? OR command LIKE ?)'
        params += [f'%{keyword}%', f'%{keyword}%']
    if category:
        sql += ' AND category=?'
        params.append(category)
    if group:
        sql += ' AND (group_openid=? OR group_no=?)'
        params += [group, group]
    if user:
        sql += ' AND (user_openid=? OR user_qq=?)'
        params += [user, user]
    if since:
        sql += ' AND ts>=?'
        params.append(float(since))
    if until:
        sql += ' AND ts<?'
        params.append(float(until))
    total = (_one('SELECT COUNT(*) AS n' + sql, params) or {}).get('n', 0)
    rows = _rows('SELECT *' + sql + ' ORDER BY ts DESC LIMIT ? OFFSET ?', params + [int(limit), int(offset)])
    return int(total), [_archive_row(r) for r in rows]
