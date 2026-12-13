#!/bin/bash
# ==============================================================================
# 服务器端代码更新脚本 (配合 setup_server_git.sh 使用)
#
# 用途: 一条命令完成"拉代码 -> 重启服务 -> 验证"
#
# 用法:
#   bash update_server.sh          # 拉代码 + 重启服务
#   bash update_server.sh --no-restart
#   bash update_server.sh --check  # 只检查是否有更新, 不改动
#
# 设计要点:
#   1. 更新前自动备份当前代码 (可回滚)
#   2. 拉取失败自动回滚到上一个 commit, 不让服务处于半更新状态
#   3. 重启后自动验证服务状态
# ==============================================================================

set -e

PROJECT_DIR="${PROJECT_DIR:-/www/wwwroot/biaoxunmanage.pandaorder.cn}"
SERVICE_NAME="${SERVICE_NAME:-bid-collector}"
BACKUP_DIR="${BACKUP_DIR:-/www/backup}"
REMOTE="${REMOTE:-gitee}"
BRANCH="${BRANCH:-master}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log()  { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"; }
info() { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()   { echo -e "${GREEN}[OK]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()  { echo -e "${RED}[ERROR]${NC} $1"; }

DO_RESTART=1
CHECK_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --no-restart) DO_RESTART=0 ;;
        --check)      CHECK_ONLY=1 ;;
        *) err "未知参数: $arg"; exit 1 ;;
    esac
done

cd "$PROJECT_DIR"

if [ ! -d ".git" ]; then
    err "当前目录不是 git 仓库, 请先执行: bash setup_server_git.sh"
    exit 1
fi

# ---------- 检查是否有更新 ----------
info "拉取远程信息..."
# git 1.8 (CentOS 7 自带) 下 "fetch <remote> <branch>" 不建立 refs/remotes/<remote>/<branch>,
# 后续比较与 reset 都依赖该引用, 故用不带分支名的 fetch
git fetch "$REMOTE"

LOCAL=$(git rev-parse HEAD)
REMOTE_SHA=$(git rev-parse "${REMOTE}/${BRANCH}")

echo ""
info "本地:     ${LOCAL:0:8}  $(git log -1 --format=%s "$LOCAL")"
info "远程:     ${REMOTE_SHA:0:8}  $(git log -1 --format=%s "$REMOTE_SHA")"
echo ""

if [ "$LOCAL" = "$REMOTE_SHA" ]; then
    ok "代码已是最新, 无需更新"
    exit 0
fi

if [ "$CHECK_ONLY" = "1" ]; then
    info "待更新的提交:"
    git log --oneline "${LOCAL}..${REMOTE_SHA}"
    exit 0
fi

# ---------- 备份当前版本 ----------
info "备份当前代码..."
mkdir -p "$BACKUP_DIR"
STAMP=$(date '+%Y%m%d_%H%M%S')
BACKUP_PATH="${BACKUP_DIR}/code_${STAMP}"
mkdir -p "$BACKUP_PATH"
tar -czf "${BACKUP_PATH}/code.tar.gz" \
    --exclude=venv --exclude=.venv --exclude=.playwright-browsers \
    --exclude=chromium-libs --exclude=attachments --exclude=logs \
    --exclude=.git --exclude='*.log' --exclude='*.log.*' \
    --exclude=deepseek_cache \
    -C "$PROJECT_DIR" .
# 记录回滚点
echo "$LOCAL" > "${BACKUP_PATH}/rollback_commit.txt"
ok "备份完成: ${BACKUP_PATH}/code.tar.gz (回滚点 ${LOCAL:0:8})"

# ---------- 拉取 ----------
info "拉取代码..."
if ! git reset --hard "${REMOTE}/${BRANCH}"; then
    err "拉取失败, 回滚到 ${LOCAL:0:8}"
    git reset --hard "$LOCAL"
    exit 1
fi
ok "已更新到 $(git rev-parse --short HEAD)"

# ---------- 语法快检: 关键 Python 文件能否编译 ----------
info "校验 Python 语法..."
# 逐个 ast.parse, 不生成 __pycache__, 不产生任何副作用
if python - << 'PYEOF' >/dev/null 2>&1
import ast, pathlib, sys
bad = []
for p in pathlib.Path("bid_collector").rglob("*.py"):
    try:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
    except SyntaxError as e:
        bad.append(f"{p}: {e}")
if bad:
    print("\n".join(bad))
    sys.exit(1)
PYEOF
then
    ok "语法检查通过"
else
    warn "语法检查未通过, 回滚"
    git reset --hard "$LOCAL"
    err "已回滚到 ${LOCAL:0:8}"
    exit 1
fi

# ---------- 重启服务 ----------
if [ "$DO_RESTART" = "1" ]; then
    info "重启服务..."
    systemctl restart "$SERVICE_NAME"
    sleep 5

    if systemctl is-active --quiet "$SERVICE_NAME"; then
        ok "服务运行中"
        systemctl status "$SERVICE_NAME" --no-pager | head -6
    else
        err "服务启动失败! 正在回滚代码..."
        git reset --hard "$LOCAL"
        systemctl restart "$SERVICE_NAME"
        sleep 3
        err "已回滚到 ${LOCAL:0:8}, 日志: journalctl -u ${SERVICE_NAME} -n 50 --no-pager"
        exit 1
    fi
fi

echo ""
echo "============================================================"
echo "更新完成!"
echo "  当前版本: $(git rev-parse --short HEAD)"
echo "  回滚方法: cd ${PROJECT_DIR} && git reset --hard $(cat "${BACKUP_PATH}/rollback_commit.txt")"
echo "============================================================"
