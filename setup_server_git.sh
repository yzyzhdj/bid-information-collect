#!/bin/bash
# ==============================================================================
# 服务器端 Git 同步初始化脚本
# 用途: 把生产目录从"手动拷贝部署"改造为"git pull 部署"
#
# 背景:
#   服务器上 /www/wwwroot/biaoxunmanage.pandaorder.cn 原本不是 git 仓库,
#   代码靠宝塔面板手工上传, 容易出现"本地改了服务器没改"的版本漂移。
#   本脚本用 Gitee 部署公钥 (deploy key, 只读) 打通 pull 能力。
#
# 安全性:
#   1. 不覆盖 .env / venv/ / .playwright-browsers/ / logs/ / attachments/
#      (这些都在 .gitignore 中, git 不会碰未跟踪文件)
#   2. 执行前自动备份当前代码目录
#   3. 用 git checkout 而不是覆盖式拷贝, 出问题可用 git 回滚
#
# 用法:
#   bash setup_server_git.sh
#
# 交互点:
#   脚本会生成 SSH 密钥对并打印公钥, 需要手动到 Gitee 仓库页面添加,
#   添加完再重新运行一次本脚本即可完成初始化。
# ==============================================================================

set -e

PROJECT_DIR="${PROJECT_DIR:-/www/wwwroot/biaoxunmanage.pandaorder.cn}"
GITEE_REPO="${GITEE_REPO:-git@gitee.com:dianqijun/bid-information-collector.git}"
KEY_PATH="${KEY_PATH:-${HOME}/.ssh/gitee_deploy_key}"
SSH_CONFIG="${HOME}/.ssh/config"
BACKUP_DIR="${BACKUP_DIR:-/www/backup}"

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

# ---------- 检查运行环境 ----------
info "检查运行环境..."
if ! command -v git >/dev/null 2>&1; then
    err "未找到 git, 请先执行: yum install -y git"
    exit 1
fi
ok "git 版本: $(git --version)"

if [ ! -d "$PROJECT_DIR" ]; then
    err "项目目录不存在: $PROJECT_DIR"
    exit 1
fi
ok "项目目录: $PROJECT_DIR"

# ---------- 生成 SSH 密钥 ----------
mkdir -p "${HOME}/.ssh"
chmod 700 "${HOME}/.ssh"

if [ ! -f "$KEY_PATH" ]; then
    info "生成部署公钥 (ed25519, 无密码, 只用于本仓库拉取)..."
    ssh-keygen -t ed25519 -N "" -C "bid-collector-server-deploy" -f "$KEY_PATH"
    ok "密钥已生成: $KEY_PATH"
else
    ok "密钥已存在, 复用: $KEY_PATH"
fi
chmod 600 "$KEY_PATH"
chmod 644 "${KEY_PATH}.pub"

# ---------- 配置 SSH config, 让 gitee.com 使用这把专用密钥 ----------
if ! grep -q "gitee.com" "$SSH_CONFIG" 2>/dev/null; then
    info "写入 ${SSH_CONFIG} ..."
    cat >> "$SSH_CONFIG" << EOF

# gitee 部署公钥 (bid-collector 服务器拉取用, 只读)
Host gitee.com
    User git
    HostName gitee.com
    Port 22
    IdentityFile ${KEY_PATH}
    IdentitiesOnly yes
EOF
    chmod 600 "$SSH_CONFIG"
    ok "SSH config 已配置"
else
    ok "SSH config 已包含 gitee.com 配置"
fi

# ---------- 首次运行: 等待用户把公钥加到 Gitee ----------
PUBKEY=$(cat "${KEY_PATH}.pub")

# 预置 gitee.com 的 host key, 避免首次连接时交互式询问 yes/no
# CentOS 7 的 OpenSSH 7.4 不支持 StrictHostKeyChecking=accept-new (7.6+ 才有),
# 且该选项出错时退出码仍为 0, 会导致误判, 因此这里改用 ssh-keyscan 预置
if ! grep -q "gitee.com" "${HOME}/.ssh/known_hosts" 2>/dev/null; then
    info "预置 gitee.com 的 host key (ssh-keyscan)..."
    ssh-keyscan -H gitee.com >> "${HOME}/.ssh/known_hosts" 2>/dev/null
    ok "host key 已写入 known_hosts"
else
    ok "known_hosts 已包含 gitee.com"
fi

# 认证探测: 不能只看退出码
#   - OpenSSH 7.4 不支持 accept-new, 报 unsupported option 时退出码仍是 0
#   - Gitee 的 git 账号没有 shell 权限, 认证成功时输出 "successfully authenticated"
#     但退出码是 1 (与 GitHub 行为一致)
# 因此必须同时看输出内容和退出码
SSH_OUT=$(ssh -o ConnectTimeout=10 -T git@gitee.com 2>&1)
SSH_RC=$?
echo "${SSH_OUT}" | head -3 | sed 's/^/      /'

if echo "${SSH_OUT}" | grep -q "successfully authenticated"; then
    ok "Gitee 认证通过"
elif [ ${SSH_RC} -eq 0 ] && echo "${SSH_OUT}" | grep -q "Hi "; then
    ok "Gitee 认证通过"
else
    warn "尚未通过 Gitee 认证, 请按下面步骤操作:"
    echo ""
    echo "  1) 打开仓库页面 (用浏览器登录 Gitee):"
    echo "     https://gitee.com/dianqijun/bid-information-collector"
    echo "  2) 进入「管理」→「部署公钥管理」→「添加部署公钥」"
    echo "  3) 标题填: bid-collector-server"
    echo "  4) 公钥粘贴下面这一整行:"
    echo ""
    echo "     ${PUBKEY}"
    echo ""
    echo "  5) 添加完成后, 重新执行本脚本即可完成初始化"
    echo ""
    echo "  如果已经添加过仍提示未认证, 请手动执行下面命令看详细报错:"
    echo "     ssh -vT git@gitee.com"
    echo ""
    exit 1
fi

# ---------- 备份现有代码 ----------
info "备份当前代码目录..."
mkdir -p "$BACKUP_DIR"
STAMP=$(date '+%Y%m%d_%H%M%S')
BACKUP_PATH="${BACKUP_DIR}/bid-collector_code_${STAMP}"
mkdir -p "$BACKUP_PATH"
# 只备份代码, 不备份 venv/浏览器/数据 (太大且会变)
tar -czf "${BACKUP_PATH}/code.tar.gz" \
    --exclude=venv \
    --exclude=.venv \
    --exclude=.playwright-browsers \
    --exclude=chromium-libs \
    --exclude=attachments \
    --exclude=logs \
    --exclude=.git \
    --exclude='*.log' \
    --exclude='*.log.*' \
    --exclude=deepseek_cache \
    -C "$PROJECT_DIR" .
ok "备份完成: ${BACKUP_PATH}/code.tar.gz"

# ---------- 初始化 git 仓库 ----------
cd "$PROJECT_DIR"

if [ -d ".git" ]; then
    info "已存在 git 仓库, 检查 remote..."
else
    info "初始化 git 仓库..."
    git init -q
    ok "git init 完成"
fi

# 配置 remote (幂等)
if git remote get-url gitee >/dev/null 2>&1; then
    CURRENT=$(git remote get-url gitee)
    if [ "$CURRENT" != "$GITEE_REPO" ]; then
        warn "更新 remote: ${CURRENT} -> ${GITEE_REPO}"
        git remote set-url gitee "$GITEE_REPO"
    else
        ok "remote gitee 已正确配置"
    fi
else
    git remote add gitee "$GITEE_REPO"
    ok "已添加 remote: $GITEE_REPO"
fi

# ---------- 拉取代码 ----------
info "拉取代码 (fetch)..."
# 注意: git 1.8 (CentOS 7 自带 1.8.3.1) 下 "git fetch <remote> <branch>" 只写 FETCH_HEAD,
# 不会创建 refs/remotes/<remote>/<branch>。后续 checkout 需要该远程跟踪引用,
# 因此这里必须用不带分支名的 "git fetch <remote>",让它按 refspec 建立跟踪引用。
git fetch gitee

# 关键: 必须先让 .gitignore 生效, 否则 .env / venv / 浏览器 等会被 git 视为
# untracked 文件, 导致 git status 长期脏, 且将来 git clean -fd 会误删生产数据。
# 做法: 先 checkout .gitignore 单个文件, 再整体 checkout。
info "先落地 .gitignore, 确保本地文件不会被 git 误管..."
git checkout gitee/master -- .gitignore 2>/dev/null || \
    git show gitee/master:.gitignore > .gitignore
ok ".gitignore 已生效"

info "对齐到 master (保留本地未跟踪文件)..."
# 服务器上已存在的同名代码文件 (内容与仓库不同) 会让 checkout 报
# "Please move or remove them before you can switch branches" 而中止。
# 这些文件就是"要被仓库版本替换掉的旧代码", 所以这里用 -f 强制覆盖。
# 注意: -f 只影响"仓库里存在的文件", 不会删除 .env / venv / 浏览器等未跟踪文件
# (那些已被 .gitignore 排除, 不在 checkout 目标里)。
git checkout -f -B master gitee/master
ok "代码已对齐到 gitee/master"

git reset --hard gitee/master
ok "工作区已与远程一致 (git status 应为干净)"

# ---------- 配置后续 pull 行为 ----------
# 部署场景统一用 rebase=false + 自动 stash, 避免本地临时改动导致 pull 失败
git config pull.rebase false
git config user.name "bid-collector-deploy"
git config user.email "deploy@localhost"
ok "git pull 行为已配置 (pull.rebase=false)"

# ---------- 结果校验 ----------
echo ""
info "当前状态:"
git log --oneline -3
echo ""
git status --short | head -20
echo ""

# 关键本地文件必须还在 (git 不该动它们)
for f in .env venv .playwright-browsers; do
    if [ -e "${PROJECT_DIR}/${f}" ]; then
        ok "保留: ${f}"
    else
        warn "缺失: ${f} (若本该存在请检查)"
    fi
done

echo ""
echo "============================================================"
echo "初始化完成! 以后更新代码只需:"
echo "  cd ${PROJECT_DIR} && git pull gitee master"
echo "  systemctl restart bid-collector"
echo "============================================================"
