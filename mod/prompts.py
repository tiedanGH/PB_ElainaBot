"""本插件自己发出的全部固定提示。

这些文字不回显任何用户输入(QQ 号除外,目前也没有用到),在出站管线里按逐字一致走白名单(outbound/pipeline.py),
所以只能在这里集中定义;拼接用户内容的提示一律不允许出现在这里。

违规分类在代码里只用中性的英文 ID 与对用户显示的 4 字名称;各分类的内部定义、细分与审核口径写在
mod/audit/audit_prompt.md(可用 data/audit_prompt.md 本地覆盖),bot 不会输出内部分类名与细分。
"""

from __future__ import annotations

# ──────── 绑定 ──────────────────────────────────────────────────────────
NEED_BIND = '你还没有绑定 QQ 号，暂时无法使用 PB。发送「/绑定 你的QQ号」即可绑定'
NEED_BIND_ADMIN = '你还没有绑定 QQ 号，暂时无法使用 PB；目前只能由管理员在后台绑定'
BIND_BUTTON = '绑定 QQ 号'
PROFILE_BUTTON = '个人信息'
BIND_USAGE = '请发送「/绑定 你的QQ号」，QQ 号为 5~12 位数字，会进行自动核对'
BIND_OK = '绑定成功，现在可以使用 PB 了'
BIND_ALREADY = '你已经绑定过 QQ 号，需要更换请联系管理员'
BIND_TAKEN = '该 QQ 号已被其他用户绑定，有疑问请联系管理员'
BIND_PROTECTED = '该 QQ 号不能自行绑定，请联系管理员'
BIND_MISMATCH = '验证未通过，请确认填写的是你当前使用的 QQ 号；多次不通过请联系管理员'
BIND_UNCLEAR = '该 QQ 号无法自动验证，请确认号码无误，或联系管理员绑定'
BIND_LIMITED = '你今天验证不通过的次数过多，请明天再试或联系管理员'
BIND_RUNNING = '上一次验证还没有完成，请稍候'
BIND_UNAVAILABLE = '验证服务暂时不可用，请稍后再试'
GROUP_BIND_OK = '已将本群绑定到指定的群号'
GROUP_BIND_BAD = '群号格式不正确，应为 5~12 位数字'
GROUP_BIND_CONFLICT = '该群号已绑定到其他群，请在面板中处理'
GROUP_BIND_FAILED = '群号绑定失败，请稍后再试'

# ──────── 拒绝服务(§0.1 第 5a 条) ─────────────────────────────────────
REFUSE_NOT_WHITELISTED = '本群暂未开通 PB 服务'
REFUSE_GROUP_UNBOUND = '本群尚未绑定群号，暂时无法使用 PB'
REFUSE_NOT_FULL = '本群没有开启接收全部消息，暂时无法使用 PB'
REFUSE_NO_PROACTIVE = '本群没有授权主动消息，暂时无法使用 PB'
REFUSE_STATE_UNKNOWN = '暂时无法确认本群的接入状态，请稍后再试'
PB_OFFLINE = 'PB 暂时离线，请稍后再试'

# ──────── 出站 ──────────────────────────────────────────────────────────
AUDIT_UNAVAILABLE = '审核暂不可用，本条消息未发送'
FORWARD_UNSUPPORTED = '内容过长或为合并转发消息，官方机器人暂不支持发送'
FORWARD_FAILED = '转发消息转换失败，本条消息未发送'
MEDIA_UNSUPPORTED = '因审核安全考虑，暂不支持发送语音和视频'
GIF_UNSUPPORTED = '动图尚未支持'
IMAGE_TOO_LARGE = '图片过大，本条消息未发送'
IMAGE_FAILED = '图片处理失败，本条消息未发送'
SEND_EMPTY = '（空消息）'

# ──────── 转发消息长图上的说明 ──────────────────────────────────────────
NOTE_ANIMATED = '（动图只显示第一帧）'
NOTE_RECORD = '（语音消息，暂不支持显示）'
NOTE_VIDEO = '（视频消息，暂不支持显示）'
NOTE_NESTED = '（内层聊天记录无法显示）'
NOTE_IMAGE_FAILED = '（图片处理失败，未能显示）'

# ──────── 违规分类:ID → 对用户显示的名称 ────────────────────────────────
CATEGORIES: dict[str, str] = {
    'sexual': '低俗内容',
    'violence': '暴力内容',
    'political': '敏感话题',
    'illegal': '违法违规',
    'abuse': '不当言论',
    'self_harm': '危险行为',
    'ads': '广告引流',
    'privacy': '隐私信息',
    'injection': '干扰审核',
    'other': '其他违规',
}
FALLBACK_CATEGORY = 'other'


def block_notice(category: str) -> str:
    name = CATEGORIES.get(category) or CATEGORIES[FALLBACK_CATEGORY]
    return f'该消息含有「{name}」，已被拦截'


def forward_footer(total: int, cut: bool) -> str:
    """转发消息转成图片后附在末尾的说明;total 是转发消息里的条数。"""
    return ('> 本条消息由转发消息转换' + (f'，共 {total} 条' if total > 1 else '')
            + ('，内容过长，后面的部分未显示' if cut else ''))


def all_fixed() -> frozenset[str]:
    """全部固定提示(含每个分类的拦截提示),供白名单逐字比对。"""
    texts = {v for k, v in globals().items() if k.isupper() and isinstance(v, str)}
    texts.update(block_notice(c) for c in CATEGORIES)
    return frozenset(texts)
