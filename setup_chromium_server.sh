#!/bin/bash
# ============================================================
# CentOS 7 上一次性修复 Chromium 运行环境
#   1. 修复损坏的 rpm 数据库 (yum 报 rpmdb open failed 时需要)
#   2. 安装 Chromium 运行时依赖的共享库
#   3. 安装 Chromium 浏览器到 PLAYWRIGHT_BROWSERS_PATH
#   4. 验证浏览器可正常启动
#
# 用法: bash setup_chromium_server.sh
# ============================================================
set -u

PROJECT_DIR="/www/wwwroot/biaoxunmanage.pandaorder.cn"
BROWSERS_PATH="${PROJECT_DIR}/.playwright-browsers"
# 国内服务器访问 azureedge 慢/不通, 优先用 npmmirror 镜像
# playwright 1.30 的 chromium revision=1045, 路径 builds/chromium/1045/chromium-linux.zip
NPQMIRROR_HOST="https://cdn.npmmirror.com/binaries/playwright"

echo "============================================================"
echo "Chromium 运行环境修复"
echo "  项目目录: ${PROJECT_DIR}"
echo "  浏览器目录: ${BROWSERS_PATH}"
echo "============================================================"

cd "${PROJECT_DIR}" || exit 1
source venv/bin/activate || exit 1

# ---------- 1. 修复 rpm 数据库 ----------
echo ""
echo "[1/4] 检查 rpm 数据库..."
if rpm -qa >/dev/null 2>&1; then
    echo "      rpmdb 正常, 跳过修复"
else
    echo "      rpmdb 异常, 开始修复..."
    rm -f /var/lib/rpm/__db*
    rpm --rebuilddb 2>&1 | tail -3
    yum clean all 2>&1 | tail -2
    if rpm -qa >/dev/null 2>&1; then
        echo "      rpmdb 修复成功"
    else
        echo "      警告: rpmdb 仍异常, 共享库安装可能失败"
    fi
fi

# ---------- 2. 安装共享库 ----------
echo ""
echo "[2/4] 安装 Chromium 运行时共享库..."
# 清单来自 chromium 110 二进制 ELF DT_NEEDED 实测结果
yum install -y nss nspr atk at-spi2-core at-spi2-atk cups-libs \
    libX11 libXcomposite libXdamage libXrandr libXext libXfixes libxcb \
    libxkbcommon libdrm mesa-libgbm alsa-lib pango cairo expat \
    glib2 dbus-libs
rc=$?
if [ "${rc}" -ne 0 ]; then
    echo "      批量安装失败, 逐包重试..."
    for p in nss nspr atk at-spi2-core at-spi2-atk cups-libs libX11 \
             libXcomposite libXdamage libXrandr libXext libXfixes libxcb \
             libxkbcommon libdrm mesa-libgbm alsa-lib pango cairo expat \
             glib2 dbus-libs; do
        yum install -y "${p}" >/dev/null 2>&1 || echo "      安装 ${p} 失败"
    done
fi

# 中文字体 (Chromium 渲染中文页面必需)
yum install -y wqy-zenhei-fonts fontconfig >/dev/null 2>&1 || echo "      中文字体安装失败(不影响启动)"

# ---------- 3. 安装浏览器 ----------
echo ""
echo "[3/4] 安装 Chromium 浏览器..."
export PLAYWRIGHT_BROWSERS_PATH="${BROWSERS_PATH}"
mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}"

# 先用 npmmirror 镜像下载, 失败再回落到官方 CDN
echo "      尝试 npmmirror 源..."
PLAYWRIGHT_DOWNLOAD_HOST="${NPQMIRROR_HOST}" python -m playwright install chromium 2>&1 | tail -5
if [ ! -d "${BROWSERS_PATH}/chromium-1045" ]; then
    echo "      镜像源未成功, 改用官方 CDN 重试..."
    python -m playwright install chromium 2>&1 | tail -5
fi

if [ ! -d "${BROWSERS_PATH}/chromium-1045" ]; then
    echo "      浏览器目录为空, 安装未成功"
    ls -la "${BROWSERS_PATH}" 2>/dev/null
else
    echo "      浏览器已安装:"
    ls "${BROWSERS_PATH}" 2>/dev/null | tr '\n' ' '
    echo ""
fi

# 服务以 www 用户运行, 浏览器目录需可读可执行
if id www >/dev/null 2>&1; then
    chown -R www:www "${BROWSERS_PATH}" 2>/dev/null
    chmod -R a+rX "${BROWSERS_PATH}" 2>/dev/null
fi

# ---------- 4. 验证 ----------
echo ""
echo "[4/4] 验证浏览器启动..."

# 先检查 systemd 服务是否设置了 LimitAS
# Chromium 启动时 PartitionAlloc 需预留 >=16GiB 连续 PROT_NONE 地址空间
# (Chromium 110: kPoolMaxSize = 16 GiB), 受 RLIMIT_AS 限制会触发
# partition_address_space.cc 的 PA_CHECK(false), 表现为浏览器秒退
for svc_file in /etc/systemd/system/bid-collector.service /etc/systemd/system/bid_collector.service; do
    if [ -f "${svc_file}" ] && grep -q "^LimitAS=" "${svc_file}"; then
        echo "      警告: ${svc_file} 设置了 $(grep '^LimitAS=' "${svc_file}")"
        echo "      Chromium 需要 >=16GiB 虚拟地址空间, 该限制会导致浏览器启动失败"
        echo "      请删除该行后执行: systemctl daemon-reload && systemctl restart bid-collector"
    fi
done

if python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); print('Chromium 版本:', b.version); b.close(); p.stop()" 2>&1 | tail -25; then
    echo ""
    echo "============================================================"
    echo "全部成功! 重启服务使配置生效:"
    echo "  systemctl restart bid-collector"
    echo "============================================================"
else
    echo ""
    echo "验证失败, 请把上面的报错发出来"
    echo "常见原因: 共享库缺失, 用下面命令看还缺哪些库:"
    echo "  ldd ${BROWSERS_PATH}/chromium-1045/chrome-linux/chrome | grep 'not found'"
fi
