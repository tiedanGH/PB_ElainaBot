"""data/config.yaml 读写与校验。

字段顺序固定为 ``FIELDS`` 的顺序;写盘时每项带一行中文注释,框架「插件 → 配置」的原文编辑器里也看得懂。
读到非法值时该项回落默认值并记一条警告(面板配置页可见),不让一个手误拖垮整个插件;
面板保存走严格校验,有错就整份拒绝并逐项返回原因。
"""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass

import yaml

from . import framework, paths
from .store import QQ_RE


@dataclass(frozen=True)
class Field:
    key: str
    default: object
    kind: str        # bool / prefix / lines / qqs / paths / int / secret / str
    label: str
    help: str = ''
    min: int = 0
    max: int = 0


FIELDS: tuple[Field, ...] = (
    Field('dry_run', True, 'bool', '预演模式',
          '开启时照常审核，但不向官方真实发送任何消息，只写进面板的「预演记录」；正式启用前保持开启'),
    Field('pb_prefix', '#', 'prefix', 'PB 端指令前缀',
          '必须与 PB 所在 Mirai Console 的 commandPrefix 一致；用户发 /pb 时转给 PB 的是「此前缀 + pb」，PB 回复里的此前缀提示发出前改回 /'),
    Field('group_whitelist', [], 'lines', '群白名单',
          '每行一个 group_openid，行内 # 之后可写备注；只有白名单群（且已绑定群号、全量、已授权主动消息）提供 PB 服务'),
    Field('self_bind', True, 'bool', '自助绑定',
          '用户发送「/绑定 QQ号」，经第三方验证接口核对通过后自动绑定，核对时会把 appid、该用户的 openid 与所填 QQ 号发给接口；关闭后只能在面板绑定'),
    Field('protected_qq', [], 'qqs', '禁止自助绑定的 QQ 号',
          '每行一个，只能在面板绑定。验证只比对头像，换上别人的头像就能通过，而 PB 按 QQ 号认管理员：请填上全部 PB 管理员的 QQ 号'),
    Field('onebot_port', 18095, 'int', 'OneBot 端点端口',
          '只监听 127.0.0.1；Overflow 正向 WebSocket 的地址为 ws://127.0.0.1:<端口>/onebot/<appid>，修改后端点自动重启', 1, 65535),
    Field('onebot_token', '', 'secret', 'OneBot 端点 token',
          '留空时插件启动自动生成；Overflow 连接配置里的 token 填同一个值，修改后端点自动重启'),
    Field('audit_provider_id', '', 'str', '审核服务商',
          '中央 LLM（ai_llm）里的服务商 ID；留空用 ai_llm 的默认服务商'),
    Field('audit_model', '', 'str', '审核模型',
          '必须支持读图；留空用该服务商的默认模型'),
    Field('audit_timeout', 60, 'int', '审核超时（秒）', '超时一律拦截并回复「审核暂不可用」', 5, 300),
    Field('audit_concurrency', 2, 'int', '审核并发上限', '同时进行的审核请求数', 1, 16),
    Field('image_max_mb', 10, 'int', '单张图片上限（MB）', '超过先压缩再送审，压缩后仍超限则整条拦截', 1, 20),
    Field('image_total_mb', 15, 'int', '单条消息图片合计上限（MB）', '一次审核请求里全部图片的合计大小', 1, 50),
    Field('local_image_dirs', [], 'paths', '本地图片目录',
          'Overflow 装了 LocalFileService 时图片以 file:/// 本地路径传来：它的默认临时目录与 PB 的 cache、images 目录自动允许读取；'
          '其他目录（如改过的 LocalFileService 临时目录）每行填一个绝对路径'),
    Field('forward_single_height', 12000, 'int', '单条转发的图片高度上限（像素）',
          '转发消息里只有一条时排成一张长图，超过这个高度才分成多张', 2000, 20000),
    Field('forward_page_height', 8000, 'int', '多条转发的图片高度上限（像素）', '转发消息里有多条时每张图片的最大高度', 2000, 20000),
    Field('forward_max_images', 6, 'int', '转发图片张数上限', '一条转发消息最多排成几张图片，放不下的内容不显示并在末尾注明', 1, 10),
)
FIELD_MAP = {f.key: f for f in FIELDS}

_ID_RE = re.compile(r'^[0-9A-Za-z_-]{6,128}$')
_PREFIX_RE = re.compile(r'^[^\sA-Za-z0-9\u3400-\u9fff]{1,4}$')
_SECRET_RE = re.compile(r'^[\x21-\x7e]{0,256}$')
_STR_RE = re.compile(r'^[\x21-\x7e]{0,200}$')
_TRUE = {'1', 'true', 'yes', 'on', '是', '开'}
_FALSE = {'0', 'false', 'no', 'off', '否', '关', ''}

_cache: dict | None = None
_mtime: int | None = None
_warnings: list[str] = []


def defaults() -> dict:
    return {f.key: (list(f.default) if isinstance(f.default, list) else f.default) for f in FIELDS}


def _path() -> str:
    return paths.data_file(paths.CONFIG_FILE)


def split_lines(value) -> list[str]:
    """文本框 → id 列表:每行一个,行内 # 之后视为备注;也接受 YAML 列表与逗号分隔。"""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r'[\r\n,，]+', str(value))
    out = []
    for item in items:
        token = str(item).split('#', 1)[0].strip()
        if token:
            out.append(token)
    return out


def _parse(f: Field, value):
    if f.kind == 'bool':
        if isinstance(value, bool):
            return value, ''
        s = str(value).strip().lower()
        if s in _TRUE:
            return True, ''
        if s in _FALSE:
            return False, ''
        return f.default, '只能是 true / false'
    if f.kind == 'int':
        try:
            n = int(str(value).strip())
        except (TypeError, ValueError):
            return f.default, '必须是整数'
        if not f.min <= n <= f.max:
            return f.default, f'范围 {f.min} ~ {f.max}'
        return n, ''
    if f.kind == 'prefix':
        text = '' if value is None else str(value).strip()
        if not _PREFIX_RE.match(text):
            return f.default, '1~4 个符号，不能含空格、字母、数字或汉字'
        return text, ''
    if f.kind == 'secret':
        text = '' if value is None else str(value).strip()
        if not _SECRET_RE.match(text):
            return f.default, '只能是不含空格的字母、数字与符号，最长 256 个字符'
        return text, ''
    if f.kind == 'str':
        text = '' if value is None else str(value).strip()
        if not _STR_RE.match(text):
            return f.default, '只能是不含空格的字母、数字与符号，最长 200 个字符'
        return text, ''
    if f.kind == 'paths':
        dirs, bad = [], []
        items = value if isinstance(value, (list, tuple)) else re.split(r'[\r\n]+', str(value or ''))
        for item in items:
            path = str(item).strip()
            if not path:
                continue
            if not os.path.isabs(path) or len(path) > 500:
                bad.append(path[:60])
            elif path not in dirs:
                dirs.append(path)
        if bad:
            return dirs, '必须是绝对路径：' + '、'.join(bad)
        return dirs, ''
    if f.kind in ('lines', 'qqs'):
        qq = f.kind == 'qqs'
        ids, bad = [], []
        for token in split_lines(value):
            if not (QQ_RE if qq else _ID_RE).match(token):
                bad.append(token[:40])
            elif token not in ids:
                ids.append(token)
        if bad:
            return ids, f'以下内容不是合法的 {"QQ 号" if qq else "group_openid"}：' + '、'.join(bad)
        return ids, ''
    return value, ''


def validate(raw: dict) -> tuple[dict, dict]:
    """逐项解析;返回 (清洗后的完整配置, {字段: 错误})。缺的字段用默认值且不算错误。"""
    raw = raw if isinstance(raw, dict) else {}
    clean, errors = defaults(), {}
    for f in FIELDS:
        if f.key not in raw:
            continue
        value, err = _parse(f, raw[f.key])
        clean[f.key] = value
        if err:
            errors[f.key] = err
    return clean, errors


# ──────── 读 / 写 ────────────────────────────────────────────────────────

def _scalar(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def render(clean: dict) -> str:
    lines = ['# PB 官方机器人桥接 · 插件配置',
             '# 面板「配置」标签可视化编辑；直接改本文件保存后几秒内自动生效', '']
    for f in FIELDS:
        value = clean.get(f.key, f.default)
        lines.append(f'# {f.label}：{f.help}' if f.help else f'# {f.label}')
        if f.kind in ('lines', 'qqs', 'paths'):
            if value:
                lines.append(f'{f.key}:')
                lines.extend(f'  - {_scalar(v)}' for v in value)
            else:
                lines.append(f'{f.key}: []')
        else:
            lines.append(f'{f.key}: {_scalar(value)}')
        lines.append('')
    return '\n'.join(lines)


def _write(clean: dict) -> None:
    global _mtime
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(render(clean))
    os.replace(tmp, path)
    try:
        _mtime = os.stat(path).st_mtime_ns
    except OSError:
        _mtime = None


def load() -> dict:
    """读盘(不存在就写一份默认配置),非法项回落默认值并记警告;token 为空时生成一个并写回。"""
    global _cache, _mtime, _warnings
    path = _path()
    try:
        with open(path, encoding='utf-8') as f:
            raw = yaml.safe_load(f)
        _mtime = os.stat(path).st_mtime_ns
    except FileNotFoundError:
        raw = {}
    except (OSError, yaml.YAMLError) as e:
        try:
            _mtime = os.stat(path).st_mtime_ns
        except OSError:
            pass
        # 手改时写坏了语法:沿用上一次的有效配置,不让白名单等设置被清空
        kept = _cache is not None
        _warnings = [f'config.yaml 解析失败，{"继续使用上一次的有效配置" if kept else "全部使用默认值"}：{e}']
        framework.log.warning(_warnings[0])
        if not kept:
            _cache = defaults()
        return dict(_cache)
    clean, errors = validate(raw if isinstance(raw, dict) else {})
    _warnings = [f'{FIELD_MAP[k].label}：{msg}，已使用默认值' for k, msg in errors.items()]
    for w in _warnings:
        framework.log.warning(f'配置项有误 — {w}')
    need_write = not os.path.isfile(path)
    if not clean['onebot_token']:
        clean['onebot_token'] = secrets.token_hex(16)
        need_write = True
    if need_write:
        try:
            _write(clean)
        except OSError as e:
            framework.log.warning(f'写入配置失败: {e}')
    _cache = clean
    return dict(clean)


def get() -> dict:
    if _cache is None:
        load()
    return dict(_cache)


def warnings() -> list[str]:
    return list(_warnings)


def check_reload() -> tuple[dict, dict] | None:
    """文件被外部改过就重读;返回 (旧配置, 新配置),没变返回 None。"""
    try:
        mtime = os.stat(_path()).st_mtime_ns
    except OSError:
        return None
    if mtime == _mtime:
        return None
    old = get()
    new = load()
    return old, new


def save(raw: dict) -> tuple[bool, dict, dict]:
    """面板保存:严格校验,全部通过才写盘。返回 (成功, 错误, 新配置)。token 留空表示重新生成。"""
    global _cache, _warnings
    merged = get()
    merged.update(raw if isinstance(raw, dict) else {})
    clean, errors = validate(merged)
    if errors:
        return False, errors, clean
    if not clean['onebot_token']:
        clean['onebot_token'] = secrets.token_hex(16)
    _write(clean)
    _cache, _warnings = clean, []
    return True, {}, dict(clean)


def schema() -> list[dict]:
    return [{'key': f.key, 'kind': f.kind, 'label': f.label, 'help': f.help,
             'default': f.default, 'min': f.min, 'max': f.max} for f in FIELDS]
