#!/usr/bin/env bash
# 把仓库里已提交的文件同步到测试环境框架的 plugins/PB_ElainaBot/，并逐文件 SHA1 校验。
#
#   bash tools/sync_to_test.sh <测试环境框架的 plugins 目录>
#   TEST_PLUGINS=<测试环境框架的 plugins 目录> bash tools/sync_to_test.sh
#
# 目录只从参数或环境变量取，仓库里不写本机路径。
# 只同步 git 已跟踪的文件；.github/（CI 配置）运行用不到，tests/ 与 tools/ 也不同步：框架每 2 秒递归扫插件目录，任何不以 _ 开头的
# .py 增删改都会热重载整个插件（core/plugin/_watcher.py），测试文件留在运行目录里会让改一行用例就重载
# 一次插件。测试指向测试环境副本载入插件，用不着运行目录里那份。
# 测试环境的 data/ 运行数据原样保留；仓库里已删除的文件在测试目录一并删除。
# 路径含中文时 git 读取必须走 -z 并关掉 quotepath，否则会被转义成八进制。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="PB_ElainaBot"
TEST_PLUGINS="${1:-${TEST_PLUGINS:-}}"
if [ -z "$TEST_PLUGINS" ]; then
    echo "用法：bash tools/sync_to_test.sh <测试环境框架的 plugins 目录>（或设置环境变量 TEST_PLUGINS）" >&2
    exit 2
fi
[ -d "$TEST_PLUGINS" ] || { echo "目录不存在：$TEST_PLUGINS" >&2; exit 1; }
DEST="$TEST_PLUGINS/$NAME"
git_q() { git -C "$REPO" -c core.quotepath=false "$@"; }

if [ -n "$(git_q status --porcelain)" ]; then
    echo "⚠ 仓库有未提交改动，请先提交再同步：" >&2
    git_q status --short >&2
    exit 1
fi

mapfile -d '' -t tracked < <(git_q ls-files -z)
files=()
skipped=0
for rel in "${tracked[@]}"; do
    case "$rel" in tests/*|tools/*|.github/*) skipped=$((skipped + 1)); continue ;; esac
    files+=("$rel")
done

mkdir -p "$DEST"
# 先删掉测试目录里仓库已不存在的文件（data/、字节码缓存，以及面板「初始化为 git 仓库」建出的 .git/ 除外）
while IFS= read -r stale; do
    rel="${stale#"$DEST/"}"
    case "$rel" in data/*|.git/*|.git|*/__pycache__/*|__pycache__/*) continue ;; esac
    printf '%s\n' "${files[@]}" | grep -qxF "$rel" || { rm -f "$stale"; echo "  - 删除 $rel"; }
done < <(find "$DEST" -type f)
find "$DEST" -mindepth 1 -type d -empty -not -path "$DEST/data*" -not -path "$DEST/.git*" -delete 2>/dev/null || true

for rel in "${files[@]}"; do
    mkdir -p "$(dirname "$DEST/$rel")"
    cp -p "$REPO/$rel" "$DEST/$rel"
done

ok=0
for rel in "${files[@]}"; do
    a=$(sha1sum "$REPO/$rel" | cut -d' ' -f1)
    b=$(sha1sum "$DEST/$rel" | cut -d' ' -f1)
    if [ "$a" != "$b" ]; then
        echo "✗ SHA1 不一致: $rel（仓库 $a / 测试 $b）" >&2
        exit 1
    fi
    ok=$((ok + 1))
done
echo "✓ $NAME  ${ok}/${#files[@]} 个文件 SHA1 一致（tests/ tools/ .github/ 下 ${skipped} 个不同步）→ $DEST"
