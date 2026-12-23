"""出站管线:PB(经 Overflow)要发的消息与本插件自己的提示,都从这里出去。

  PB 的消息段 → 格式转换(指令提示改写、@ 标记全角替换、mqqapi:// 过滤、@ 段转官方 @、图片解码与压缩)
  → 白名单比对 → 中央 LLM 审核(文字 + 图片)→ 审核通过才上传图床 → 被动消息池取凭证(不够推主动)→ 发送

任何一环失败都拦截:审核不通过回分类提示并留档,审核不可用回「审核暂不可用」;语音、视频、动图换成对应的固定提示。
预演模式下照常转换与审核,但不上传图床、不调用官方发送接口,只写出站记录。

合并转发(含 PB 的长文本输出)排成长图发送:先排版确定会显示哪些内容,审核这些文字与原图,通过后才绘制(process_forward)。

PB 的引用回复(reply 段)转成官方的引用,引用的是触发指令的那条消息;换成的固定提示与拦截提示沿用同一个引用。

同一目标的消息按收到的顺序逐条处理(PB 的多条消息、过程提示要保持先后),不同目标互不阻塞。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field, replace

from .. import config, framework, paths, prompts, state, store
from ..audit import reviewer as audit
from ..audit import templates
from ..dispatcher import admission
from ..onebot import msgcache
from . import forward, media, outbox, pool
from .sanitize import sanitize_pb_text, segments

_IMG_TOKEN = '\x00IMG{}\x00'
_IMG_TOKEN_RE = re.compile(r'\x00IMG(\d+)\x00')
_UPLOAD_TIMEOUT = 60.0
_SEND_RETRIES = 3
_LENGTH_CODES = frozenset({40054007, 40054018})     # 平台判消息内容超长
_SERVER_ERRORS = 50_000_000     # 这个数以上是平台内部错误,消息可能已经发出
# 与引用、按钮无关的拒绝:去掉它们重发也不会成功,还会加重限频,或把同一条消息发两次
_FINAL_CODES = _LENGTH_CODES | {
    40034006, 40034120, 40054017, 304025, 304061, 1100101, 1100103, 3300006,    # 内容没有通过平台检查
    40034100, 40034133, 40073001, 1100100, 1100308,                             # 发送过于频繁
    40034014, 40034136, 40054005,                                               # 判为重复消息
}
_NO_BUTTON_PERMISSION = 304037
_BUTTON_RETRY_AFTER = 3600.0    # 平台说机器人没有按钮权限后,这么久之内不再带按钮
_EXTRA_NAMES = {'message_reference_id': '引用', 'buttons': '按钮'}     # 随消息附带的内容,键是框架发送接口的参数名
_MAX_THUMBS = 12


@dataclass
class Target:
    appid: str
    scope: str                  # group / private
    openid: str                 # group_openid 或用户 openid
    number: str = ''            # 群号或 QQ 号(展示与留档用)
    label: str = ''

    @property
    def key(self) -> str:
        return pool.group_key(self.openid) if self.scope == 'group' else pool.user_key(self.openid)


@dataclass(frozen=True)
class Quote:
    ref: str                    # 官方引用要用的标识(REFIDX)
    msg_id: str = ''            # 被引用消息的官方消息 ID,发送时优先用它的被动凭证


@dataclass
class Outgoing:
    kind: str = 'text'          # text / markdown / forward(转发消息转成的长图,按 Markdown 发送)
    text: str = ''              # 最终文字;markdown 里图片位置是占位符
    images: list = field(default_factory=list)
    pb_text: str = ''           # PB 自己的文字(转换后,不含本插件生成的 @),白名单与审核用这一份
    fixed: bool = False         # 本插件的固定提示
    origin: str = 'pb'          # pb / plugin
    command: str = ''           # 触发这条输出的指令(留档用)
    halves: list = field(default_factory=list)      # 平台判超长时改为依次发送的几段文字(图片占位符与 text 相同)
    buttons: list = field(default_factory=list)     # 消息下方的按钮,只有本插件的提示会带
    quote: Quote | None = None                      # 引用哪条消息


@dataclass
class Sent:
    ok: bool
    route: str                  # 用了哪种凭证,或失败原因(出站记录里显示)
    official: str = ''          # 官方消息 ID
    code: int | None = None     # 失败时的错误码
    attached: tuple = ()        # 随消息一起发出的附加内容(_EXTRA_NAMES 的键)


# ──────── 目标解析与准入 ────────────────────────────────────────────────

async def resolve_group(appid: str, group_no) -> tuple[Target | None, str]:
    """PB 要发往的群号 → 目标;群必须已绑定且服务已启用(决策 16)。"""
    binding = store.group_by_no(appid, group_no)
    if binding is None:
        return None, '群号未绑定'
    ok, reason = await admission.group_enabled(appid, binding['group_openid'])
    if not ok:
        return None, reason
    return Target(appid, 'group', binding['group_openid'], str(binding['group_no']),
                  binding.get('group_name') or str(binding['group_no'])), ''


def resolve_user(appid: str, qq) -> tuple[Target | None, str]:
    binding = store.user_by_qq(appid, qq)
    if binding is None:
        return None, 'QQ 号未绑定'
    return Target(appid, 'private', store.c2c_openid_of(binding), str(binding['qq']),
                  binding.get('nickname') or str(binding['qq'])), ''


# ──────── 格式转换 ──────────────────────────────────────────────────────

def quote_of(target: Target, message) -> Quote | None:
    """reply 段 → 要引用的官方消息。段里的 id 是本插件给收到的消息分配的整数 ID,从缓存里找回它的引用标识;
    不是发往这个会话的消息、缓存里已经没有、平台没给引用标识时不引用。"""
    for seg in segments(message):
        if seg.get('type') == 'reply' and isinstance(seg.get('data'), dict):
            rec = msgcache.get(seg['data'].get('id')) or {}
            if rec.get('_ref') and rec['_appid'] == target.appid and rec['_chat'] == target.key:
                return Quote(rec['_ref'], rec['_official'])
    return None


def _at_text(target: Target, qq: str) -> tuple[str, bool]:
    """at 段:群里转成官方 @(用绑定表找回该机器人下的 openid),找不到就退回昵称文字。"""
    binding = store.user_by_qq(target.appid, qq) if qq.isdigit() else None
    if binding and target.scope == 'group':
        return f'<qqbot-at-user id="{store.member_openid_of(binding)}" />', True
    name = (binding or {}).get('nickname') or qq
    return f'@{name} ', False


class Notice(str):
    """整条消息换成的固定提示;reason 是换掉的原因,只进日志与出站记录,不发给用户。"""
    reason: str = ''


def _notice(text: str, reason: str = '') -> Notice:
    n = Notice(text)
    n.reason = reason
    return n


async def compose(target: Target, message) -> Outgoing | Notice | None:
    """PB 的一条消息 → Outgoing;整条要换成固定提示时返回 Notice;没有可发内容返回 None。"""
    prefix = config.get()['pb_prefix']
    parts: list[str] = []
    pb_parts: list[str] = []
    raw_images: list[bytes] = []
    has_at = False
    for seg in segments(message):
        kind = str(seg.get('type') or '')
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if kind == 'text':
            text = sanitize_pb_text(str(data.get('text') or ''), prefix)
            parts.append(text)
            pb_parts.append(text)
        elif kind == 'at':
            qq = str(data.get('qq') or '').strip()
            if not qq or qq == 'all':
                continue        # AtAll 一律去掉
            text, real = _at_text(target, qq)
            has_at = has_at or real
            parts.append(text)
        elif kind == 'image':
            src = str(data.get('file') or data.get('url') or '')
            try:
                raw_images.append(await media.load(src, config.get()['local_image_dirs']))
            except media.ImageError as e:
                return _notice(prompts.IMAGE_FAILED, f'{e}（来源：{media.describe(src)}）')
            parts.append(_IMG_TOKEN.format(len(raw_images) - 1))
        elif kind in ('record', 'video'):
            return _notice(prompts.MEDIA_UNSUPPORTED, f'{kind} 段')
        elif kind in ('forward', 'node'):
            return _notice(prompts.FORWARD_UNSUPPORTED, f'{kind} 段')
        # reply 段由 quote_of 处理;face、markdown、json 等其余类型不发送
    images = []
    for data in raw_images:
        try:
            images.append(media.prepare(data))
        except media.ImageError as e:
            return _notice(prompts.GIF_UNSUPPORTED if e.kind == 'gif' else prompts.IMAGE_FAILED, str(e))
    cfg = config.get()
    try:
        images = media.fit_total(images, int(cfg['image_max_mb']) * 1024 * 1024, int(cfg['image_total_mb']) * 1024 * 1024)
    except media.ImageError as e:
        return _notice(prompts.IMAGE_TOO_LARGE if e.kind == 'too_large' else prompts.IMAGE_FAILED, str(e))
    text = ''.join(parts)
    if not _IMG_TOKEN_RE.sub('', text).strip() and not images:
        return None
    markdown = bool(images) or (has_at and target.scope == 'group')
    return Outgoing('markdown' if markdown else 'text', text, images, ''.join(pb_parts))


def render_text(out: Outgoing, urls: list | None = None) -> str:
    """把图片占位符换成 Markdown 图片。urls 为 None 时换成「[图片 宽×高]」(预演、留档与日志用);
    某张图上传图床失败(对应项为 None)时换成固定文字,同一条消息里的文字与其他图片照常发出。"""
    def repl(m):
        i = int(m.group(1))
        img = out.images[i] if i < len(out.images) else None
        if img is None:
            return ''
        if urls is None:
            body = f'[图片 {img.width}×{img.height}]'
        else:
            url = urls[i] if i < len(urls) else None
            body = media.markdown_image(url, img) if url else '（图片上传失败）'
        return '\n\n' + body + '\n\n'
    text = _IMG_TOKEN_RE.sub(repl, out.text)
    return re.sub(r'\n{3,}', '\n\n', text).strip('\n') if out.images else text


# ──────── 审核 ──────────────────────────────────────────────────────────

async def review(out: Outgoing) -> audit.Verdict:
    if out.fixed:
        store.count_audit('whitelist')
        return audit.Verdict('pass', source='whitelist')
    text = out.pb_text
    if text and not out.images and text in prompts.all_fixed():
        store.count_audit('whitelist')
        return audit.Verdict('pass', source='whitelist')
    hit = templates.match(text) if text else None
    if hit is not None:
        tid, values = hit
        if not values and not out.images:
            store.count_audit('whitelist')
            return audit.Verdict('pass', source='whitelist', reason=f'模板 {tid}')
        return await audit.review(values, out.images)
    return await audit.review([text] if text else [], out.images)


# ──────── 发送 ──────────────────────────────────────────────────────────

def _locks() -> dict:
    return state.slot('target_locks', dict)


def _lock(key: str) -> asyncio.Lock:
    locks = _locks()
    lock = locks.get(key)
    if lock is None:
        lock = locks[key] = asyncio.Lock()
    return lock


def _code(data) -> int | None:
    if not isinstance(data, dict):
        return None
    raw = data.get('err_code') or data.get('code')      # 两者可能不同,err_code 才是具体的业务错误码
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _official_id(data) -> str:
    if isinstance(data, dict):
        for k in ('id', 'msg_id', 'message_id'):
            if data.get(k):
                return str(data[k])
    return ''


async def _upload(target: Target, images) -> list[str | None]:
    hosting = framework.module('image_hosting')
    sender = framework.sender(target.appid)
    urls: list[str | None] = []
    for img in images:
        url = None
        if hosting is not None:
            try:
                url = await asyncio.wait_for(hosting.upload_any(img.data, f'pb_{img.sha[:16]}.{img.ext}', sender=sender),
                                             _UPLOAD_TIMEOUT)
            except Exception as e:
                framework.log.warning(f'[出站] 图床上传失败：{type(e).__name__}')
        urls.append(url if isinstance(url, str) and url.startswith('http') else None)
    return urls


async def _send(target: Target, content: str, markdown: bool, buttons: list | None = None,
                quote: Quote | None = None) -> Sent:
    """用被动凭证发送,凭证失效就换下一条;池里没有可用凭证时推主动消息。

    引用与按钮只是附加内容(按钮只能挂在 Markdown 消息下面,机器人还不一定有发送权限):带着它们失败过一次就去掉,
    不能因为它们丢掉消息。
    """
    sender = framework.sender(target.appid)
    if sender is None:
        return Sent(False, '找不到机器人')
    send = sender.send_to_group if target.scope == 'group' else sender.send_to_user
    extras, dropped = ({'message_reference_id': quote.ref} if quote else {}), ''
    no_buttons = state.slot('no_buttons', dict)      # appid → 什么时候可以再试
    if buttons and time.time() < no_buttons.get(target.appid, 0):
        dropped = '，未附带按钮（机器人没有按钮权限）'
    elif buttons:
        extras['buttons'] = buttons
    for _ in range(_SEND_RETRIES + 1):
        kwargs = {'msg_type': 2 if markdown or 'buttons' in extras else 0, 'skip_suffix': True, **extras}
        ref = pool.acquire(target.key, prefer=quote.msg_id if quote and extras else '')
        if ref is not None:
            kwargs['msg_id'] = ref['msg_id']
        try:
            with framework.own_failures():
                ret = await send(target.openid, content, **kwargs)
        except Exception as e:
            ret = (False, {'message': f'{type(e).__name__}: {e}', 'code': -1}, {})
        ok = bool(ret[0]) if isinstance(ret, (tuple, list)) and ret else False
        data = ret[1] if isinstance(ret, (tuple, list)) and len(ret) > 1 else {}
        if ok:
            if ref is None:
                store.count_active(f'{target.scope}:{target.number or target.openid}', True)
            return Sent(True, ('被动' if ref is not None else '主动') + dropped, _official_id(data), attached=tuple(extras))
        code = _code(data)
        retry_plain = bool(extras) and code is not None and 0 < code < _SERVER_ERRORS and code not in _FINAL_CODES
        if extras:
            extras, dropped = {}, f'，未附带{"与".join(_EXTRA_NAMES[k] for k in extras)}（错误码 {code}）'
        if code == _NO_BUTTON_PERMISSION:
            no_buttons[target.appid] = time.time() + _BUTTON_RETRY_AFTER
        if ref is not None and code in pool.DEAD_CODES:
            pool.drop(target.key, ref['msg_id'])
            continue
        if ref is None:
            store.count_active(f'{target.scope}:{target.number or target.openid}', False)
        if retry_plain:
            continue
        return Sent(False, f'发送失败（错误码 {code}）' if code else '发送失败', code=code)
    return Sent(False, '被动凭证连续失效')


async def _thumbs(images) -> list[str]:
    return await asyncio.to_thread(lambda: [outbox.thumbnail(img.data) for img in images[:_MAX_THUMBS]])


async def deliver(target: Target, out: Outgoing, verdict: audit.Verdict, *, int_id: int | None = None,
                  note: str = '') -> dict:
    """审核通过的内容(或本插件的固定提示)发往目标;预演模式只记录。note 写进出站记录(面板可见)。"""
    cfg = config.get()
    entry = {'appid': target.appid, 'target': f'{target.scope}:{target.openid}', 'note': note,
             'target_label': f'{"群" if target.scope == "group" else "私聊"} {target.label or target.number}',
             'kind': 'notice' if out.fixed else out.kind, 'origin': out.origin,
             'audit': {'whitelist': '免审', 'cache': '通过（缓存）', 'model': '通过', 'empty': '无需审核'}.get(verdict.source, '通过'),
             'quote': out.quote is not None, 'buttons': [b['text'] for row in out.buttons for b in row],
             'thumbs': await _thumbs(out.images)}
    if cfg['dry_run']:
        entry.update(status='dry_run', content=render_text(out),
                     route=f'池内剩余 {pool.remaining(target.key)} 次' if pool.remaining(target.key) else '池空（会推主动）')
        framework.log.info(f'[预演] {entry["target_label"]}：{entry["content"][:120]!r}')
        return outbox.record(entry)
    urls = await _upload(target, out.images) if out.images else []
    content = render_text(out, urls) if out.images else out.text
    markdown = out.kind in ('markdown', 'forward')
    sent = await _send(target, content, markdown, out.buttons, out.quote)
    if sent.code in _LENGTH_CODES and out.halves:
        for half in out.halves:
            sent = await _send(target, render_text(replace(out, text=half), urls), markdown)
            if not sent.ok:
                break
        sent.route += '，超长后分条发送'
    if sent.ok and int_id is not None and sent.official:
        msgcache.set_official(int_id, target.appid, sent.official)
    entry.update(status='sent' if sent.ok else 'failed', content=content, route=sent.route)
    entry['quote'] = 'message_reference_id' in sent.attached
    if 'buttons' not in sent.attached:
        entry['buttons'] = []
    if not sent.ok:
        framework.log.warning(f'[出站] {entry["target_label"]} {sent.route}')
    return outbox.record(entry)


async def send_notice(target: Target, text: str, *, buttons: list | None = None, quote: Quote | None = None) -> dict:
    """本插件自己的固定提示(逐字白名单,不审核)。"""
    out = Outgoing('text', text, [], text, fixed=True, origin='plugin', buttons=buttons or [], quote=quote)
    async with _lock(target.key):
        return await deliver(target, out, audit.Verdict('pass', source='whitelist'))


def _archive(target: Target, out: Outgoing, verdict: audit.Verdict, ctx: dict) -> None:
    files = []
    try:
        import os
        folder = paths.data_file(paths.ARCHIVE_DIR)
        os.makedirs(folder, exist_ok=True)
        room = int(config.get()['image_total_mb']) * 1024 * 1024     # 转发消息的图片合计可以超过这个数,只留前面的
        for img in out.images:
            room -= img.size
            if room < 0:
                break
            name = f'{int(time.time())}_{img.sha[:16]}.{img.ext}'
            with open(os.path.join(folder, name), 'wb') as f:
                f.write(img.data)
            files.append(name)
    except OSError as e:
        framework.log.warning(f'[审核] 留档图片保存失败：{e}')
    store.archive_add({
        'appid': target.appid, 'scope': target.scope,
        'group_openid': target.openid if target.scope == 'group' else '',
        'group_no': target.number if target.scope == 'group' else '',
        'user_openid': ctx.get('user_openid', '') or (target.openid if target.scope == 'private' else ''),
        'user_qq': ctx.get('user_qq', '') or (target.number if target.scope == 'private' else ''),
        'command': out.command or ctx.get('command', ''), 'category': verdict.category,
        'text': render_text(out), 'images': files, 'model': verdict.model, 'reason': verdict.reason,
    })


async def _replaced(target: Target, text: str, reason: str, int_id: int | None, quote: Quote | None = None) -> dict:
    """整条消息换成固定提示;原因只进日志与出站记录。"""
    if reason:
        framework.log.warning(f'[出站] 发往 {target.scope}:{target.number or target.openid} 的消息换成提示「{text}」：{reason}')
    out = Outgoing('text', str(text), [], str(text), fixed=True, origin='plugin', quote=quote)
    return await deliver(target, out, audit.Verdict('pass', source='whitelist'), int_id=int_id, note=reason)


async def _reject(target: Target, composed: Outgoing, verdict: audit.Verdict, ctx: dict) -> dict:
    """没通过审核:违规的留档,向目标发固定提示,再记一条「已拦截」。"""
    if verdict.status == 'block':
        _archive(target, composed, verdict, ctx)
        notice = prompts.block_notice(verdict.category)
    else:
        notice = prompts.AUDIT_UNAVAILABLE
    framework.log.info(f'[审核] 拦截发往 {target.scope}:{target.number or target.openid} 的消息：{verdict.status} '
                       f'{verdict.category} {verdict.reason[:80]}')
    out = Outgoing('text', notice, [], notice, fixed=True, origin='plugin', quote=composed.quote)
    entry = await deliver(target, out, audit.Verdict('pass', source='whitelist'))
    blocked = dict(entry)
    blocked.update(status='blocked', kind=composed.kind, content=render_text(composed), origin='pb',
                   audit=('拦截：' + prompts.CATEGORIES.get(verdict.category, verdict.category))
                   if verdict.status == 'block' else '审核不可用',
                   note=verdict.reason[:120], thumbs=await _thumbs(composed.images))
    blocked.pop('time', None)
    return outbox.record(blocked)


async def process(target: Target, message, *, int_id: int | None = None, ctx: dict | None = None) -> dict | None:
    """PB 的一条消息:转换 → 审核 → 发送(或换成提示)。同一目标串行。"""
    ctx = ctx or {}
    quote = quote_of(target, message)
    async with _lock(target.key):
        composed = await compose(target, message)
        if composed is None:
            return None
        if isinstance(composed, str):
            return await _replaced(target, composed, getattr(composed, 'reason', ''), int_id, quote)
        composed.command, composed.quote = ctx.get('command', ''), quote
        verdict = await review(composed)
        if verdict.status != 'pass':
            return await _reject(target, composed, verdict, ctx)
        return await deliver(target, composed, verdict, int_id=int_id)


# ──────── 合并转发 ──────────────────────────────────────────────────────

def _paragraphs(*parts: str) -> str:
    return '\n\n'.join(p for p in parts if p)


def _draw(fwd: forward.Converted) -> list[media.Image]:
    limit = int(config.get()['image_max_mb']) * 1024 * 1024
    return [media.compress(img, limit) for img in fwd.render()]


async def process_forward(target: Target, params: dict, *, int_id: int | None = None, ctx: dict | None = None) -> dict | None:
    """PB 的一条合并转发:排版 → 审核会显示的全部文字与每一张原图 → 画成长图 → 放进同一条 Markdown 发送。"""
    ctx = ctx or {}
    async with _lock(target.key):
        try:
            fwd = await forward.convert(target.appid, params)
            if fwd is None:
                return None
            source = Outgoing('forward', fwd.text(_IMG_TOKEN), fwd.images, fwd.audit_text, command=ctx.get('command', ''))
            verdict = await audit.review_all(source.pb_text, source.images)
            if verdict.status != 'pass':
                return await _reject(target, source, verdict, ctx)
            async with state.slot('render_lock', asyncio.Lock):     # 一次只画一条,免得占满 CPU 与内存
                images = await asyncio.to_thread(_draw, fwd)
        except Exception as e:
            reason = str(e) if isinstance(e, forward.ForwardError) else f'{type(e).__name__}: {e}'
            framework.report(f'[出站] 转发消息转换失败：{reason}', appid=target.appid)
            return await _replaced(target, prompts.FORWARD_FAILED, reason, int_id)
        blocks = [_IMG_TOKEN.format(i) for i in range(len(images))]
        footer = prompts.forward_footer(fwd.total, fwd.cut)
        half = (len(blocks) + 1) // 2
        out = Outgoing('forward', _paragraphs(fwd.lead, *blocks, footer), images,
                       halves=[_paragraphs(fwd.lead, *blocks[:half]), _paragraphs(*blocks[half:], footer)] if len(blocks) > 1 else [])
        note = f'转发消息 {fwd.total} 条，转成 {len(images)} 张图片'
        if fwd.problems:
            note += f'；{len(fwd.problems)} 张原图无法显示：{fwd.problems[0]}'
        return await deliver(target, out, verdict, int_id=int_id, note=note)
