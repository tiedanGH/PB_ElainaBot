"""路径常量。

其余模块一律以 ``paths.data_file(...)`` / ``paths.DATA_DIR`` 的属性形式在调用时取值,不要 from-import 成本地常量 ——
单测只需改这里的 ``DATA_DIR`` 就能把全部落盘重定向到沙箱。data/ 在第一次写文件时才创建。
"""

from __future__ import annotations

import os

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PLUGIN_DIR, 'data')

CONFIG_FILE = 'config.yaml'
DB_FILE = 'pb_bridge.db'              # 绑定、群号映射、成员记录、留档、统计
AUDIT_PROMPT_FILE = 'audit_prompt.md'  # 本地覆盖的审核口径(不入库);不存在时用 mod/audit/audit_prompt.md
ARCHIVE_DIR = 'archive'               # 拦截留档的图片


def data_file(name: str) -> str:
    return os.path.join(DATA_DIR, name)


def ensure_data_dir() -> str:
    os.makedirs(DATA_DIR, exist_ok=True)
    return DATA_DIR
