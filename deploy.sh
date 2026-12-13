#!/bin/bash
# ==============================================================================
# 招标信息采集系统 - 部署脚本
# 版本: 1.0.0
# 用途: 自动化部署/更新系统
# ==============================================================================

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# 配置参数
APP_NAME="bid-collector"
PROJECT_DIR="/www/wwwroot/biaoxunmanage.pandaorder.cn"
GIT_REPO="https://gitee.com/dianqijun/bid-information-collector.git"
VENV_DIR="$PROJECT_DIR/venv"
REQUIREMENTS_FILE="$PROJECT_DIR/bid_collector/requirements.txt"
LOG_FILE="/var/log/${APP_NAME}_deploy.log"
PID_FILE="/var/run/${APP_NAME}.pid"

# 服务管理命令
SERVICE_NAME="bid-collector"

# 日志函数
log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

# 成功消息
success() {
    echo -e "${GREEN}[SUCCESS] $1${NC}" | tee -a "$LOG_FILE"
}

# 错误消息
error() {
    echo -e "${RED}[ERROR] $1${NC}" | tee -a "$LOG_FILE"
}

# 警告消息
warning() {
    echo -e "${YELLOW}[WARNING] $1${NC}" | tee -a "$LOG_FILE"
}

# 信息消息
info() {
    echo -e "${BLUE}[INFO] $1${NC}" | tee -a "$LOG_FILE"
}

# 检查命令是否存在
check_command() {
    if ! command -v "$1" &> /dev/null; then
        error "命令 $1 未找到，请先安装"
        exit 1
    fi
}

# 检查是否为 root 用户
check_root() {
    if [ "$(id -u)" -ne 0 ]; then
        error "请使用 root 用户运行此脚本"
        exit 1
    fi
}

# 初始化项目目录
init_project() {
    info "初始化项目目录..."
    if [ ! -d "$PROJECT_DIR" ]; then
        info "创建项目目录: $PROJECT_DIR"
        mkdir -p "$PROJECT_DIR"
    fi
    
    if [ ! -d "$(dirname $LOG_FILE)" ]; then
        mkdir -p "$(dirname $LOG_FILE)"
    fi
}

# 拉取代码
pull_code() {
    info "拉取最新代码..."
    
    cd "$PROJECT_DIR"
    
    if [ ! -d ".git" ]; then
        info "首次部署，克隆仓库..."
        git clone "$GIT_REPO" .
        if [ $? -ne 0 ]; then
            error "克隆仓库失败"
            exit 1
        fi
    else
        info "更新现有代码..."
        git stash
        git pull origin master
        if [ $? -ne 0 ]; then
            error "拉取代码失败"
            exit 1
        fi
        git stash pop
    fi
    
    success "代码拉取完成"
}

# 安装依赖
# CentOS/RHEL 下的 Chromium 系统依赖
# playwright 自带的 install-deps 只支持 apt (Ubuntu/Debian), CentOS 上会静默失败
# 这里用 yum 手动安装 Chromium 110 实际需要的 so
# 清单来自 chromium 110 二进制的 ELF DT_NEEDED 实测结果, 非猜测:
#   libatk-1.0.so.0      -> atk
#   libatk-bridge-2.0.so.0 -> at-spi2-atk
#   libatspi.so.0        -> at-spi2-core
#   libxkbcommon.so.0    -> libxkbcommon
#   libpango-1.0.so.0    -> pango
#   libXcomposite.so.1   -> libXcomposite
#   libXrandr.so.2       -> libXrandr
#   libXdamage.so.1      -> libXdamage
#   libXext.so.6         -> libXext
#   libXfixes.so.3       -> libXfixes
#   libX11.so.6          -> libX11
#   libxcb.so.1          -> libxcb
#   libnss3/libnssutil3  -> nss
#   libnspr4.so          -> nspr
#   libcups.so.2         -> cups-libs
#   libdrm.so.2          -> libdrm
#   libgbm.so.1          -> mesa-libgbm
#   libasound.so.2       -> alsa-lib
#   libcairo.so.2        -> cairo
#   libexpat.so.1        -> expat
install_centos_chromium_deps() {
    if ! command -v yum >/dev/null 2>&1 && ! command -v dnf >/dev/null 2>&1; then
        warning "未找到 yum/dnf, 跳过 Chromium 系统依赖安装"
        return 1
    fi
    local PKG_MGR="yum"
    command -v dnf >/dev/null 2>&1 && PKG_MGR="dnf"

    info "使用 $PKG_MGR 安装 Chromium 系统依赖..."
    # 清单来自 chromium 110 二进制 ELF DT_NEEDED 实测结果 (21 个系统库):
    #   atk -> libatk-1.0.so.0 / at-spi2-atk -> libatk-bridge-2.0.so.0
    #   at-spi2-core -> libatspi.so.0 / libxkbcommon -> libxkbcommon.so.0
    #   pango -> libpango-1.0.so.0 / cairo -> libcairo.so.2
    #   libXcomposite/libXdamage/libXrandr/libXext/libXfixes/libX11/libxcb
    #   nss -> libnss3.so/libnssutil3.so/libsmime3.so / nspr -> libnspr4.so
    #   cups-libs -> libcups.so.2 / libdrm -> libdrm.so.2
    #   mesa-libgbm -> libgbm.so.1 / alsa-lib -> libasound.so.2
    #   glib2 -> libglib-2.0.so.0/libgio-2.0.so.0/libgobject-2.0.so.0
    #   dbus-libs -> libdbus-1.3.so.3 / expat -> libexpat.so.1
    # 不加 2>/dev/null: 保留真实错误输出, 否则 yum 失败时看不到原因
    $PKG_MGR install -y \
        nss nspr atk at-spi2-core at-spi2-atk cups-libs \
        libX11 libXcomposite libXdamage libXrandr libXext libXfixes libxcb \
        libxkbcommon libdrm mesa-libgbm alsa-lib pango cairo expat \
        glib2 dbus-libs
    local rc=$?

    if [ $rc -ne 0 ]; then
        warning "批量安装失败 (rc=$rc), 改用逐包安装以定位问题..."
        for p in nss nspr atk at-spi2-core at-spi2-atk cups-libs \
                 libX11 libXcomposite libXdamage libXrandr libXext libXfixes \
                 libxcb libxkbcommon libdrm mesa-libgbm alsa-lib pango cairo \
                 expat glib2 dbus-libs; do
            $PKG_MGR install -y "$p" || warning "  安装 $p 失败"
        done
    fi

    # 中文字体: Chromium 渲染中文页面必需, 否则页面文字显示为方框
    $PKG_MGR install -y wqy-zenhei-fonts fontconfig || warning "中文字体安装失败"

    if [ $rc -ne 0 ]; then
        warning "部分依赖安装失败, 浏览器可能无法启动"
        return 1
    fi
    success "Chromium 系统依赖安装完成"
}

# yum/rpmdb 不可用时的兜底: 手动下载 rpm 并解包, 绕过 rpm 数据库
# 用法: install_chromium_libs_fallback
install_chromium_libs_fallback() {
    local SCRIPT="$PROJECT_DIR/install_chromium_libs_manual.py"
    local LIB_DIR="$PROJECT_DIR/chromium-libs"
    if [ ! -f "$SCRIPT" ]; then
        warning "未找到 $SCRIPT, 无法使用手动安装兜底"
        return 1
    fi

    info "手动安装 Chromium 共享库 (绕过 rpmdb)..."
    PROJECT_DIR="$PROJECT_DIR" python "$SCRIPT"
    if [ $? -ne 0 ]; then
        error "手动安装 Chromium 共享库失败"
        return 1
    fi

    # 写入 .env, 让服务启动时能找到这些库
    if [ -f "$PROJECT_DIR/.env" ]; then
        if grep -q "^LD_LIBRARY_PATH=" "$PROJECT_DIR/.env"; then
            sed -i "s|^LD_LIBRARY_PATH=.*|LD_LIBRARY_PATH=$LIB_DIR|" "$PROJECT_DIR/.env"
        else
            echo "LD_LIBRARY_PATH=$LIB_DIR" >> "$PROJECT_DIR/.env"
        fi
        success "已写入 .env: LD_LIBRARY_PATH=$LIB_DIR"
    fi

    # 服务以 www 用户运行, 需确保 www 可读
    if id www >/dev/null 2>&1; then
        chown -R www:www "$LIB_DIR" 2>/dev/null
        chmod -R a+rX "$LIB_DIR" 2>/dev/null
    fi

    # 再次自检
    export LD_LIBRARY_PATH="$LIB_DIR"
    if python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); b.close(); p.stop()" >/dev/null 2>&1; then
        success "Chromium 启动自检通过 (LD_LIBRARY_PATH=$LIB_DIR)"
        return 0
    fi
    error "Chromium 仍无法启动, 请查看日志手动排查"
    return 1
}

install_dependencies() {
    info "安装/更新依赖..."
    
    # 检查虚拟环境
    if [ ! -d "$VENV_DIR" ]; then
        info "创建虚拟环境..."
        python3 -m venv "$VENV_DIR"
    fi
    
    # 激活虚拟环境并安装依赖
    source "$VENV_DIR/bin/activate"
    pip install --upgrade pip
    
    if [ -f "$REQUIREMENTS_FILE" ]; then
        # 关键步骤: greenlet 必须精确匹配 playwright 1.30.0 要求的 ==2.0.1
        # playwright 1.30.0 的 Requires-Dist 为 greenlet(==2.0.1), 版本不一致会导致 pip 反复重解析
        info "安装 greenlet (预编译 wheel 版本)..."
        pip install --only-binary :all: greenlet==2.0.1
        if [ $? -ne 0 ]; then
            error "greenlet 2.0.1 安装失败 (playwright 1.30.0 强依赖该版本)"
            exit 1
        fi
        success "greenlet 2.0.1 安装成功"

        # 安装其他依赖 (复用已安装的 greenlet)
        info "安装其他依赖..."
        pip install -r "$REQUIREMENTS_FILE"
        if [ $? -ne 0 ]; then
            error "安装依赖失败"
            exit 1
        fi
        success "依赖安装完成"
        
        # 安装 playwright 浏览器 (广东采集器需要)
        # 路径必须与 .env 中的 PLAYWRIGHT_BROWSERS_PATH 一致, 否则驱动启动后找不到浏览器
        PLAYWRIGHT_BROWSERS_PATH="$PROJECT_DIR/.playwright-browsers"
        export PLAYWRIGHT_BROWSERS_PATH
        mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
        info "安装 playwright 浏览器 (路径: $PLAYWRIGHT_BROWSERS_PATH)..."

        # 校验: playwright 内置 node 驱动能否在当前 glibc 上启动
        # node 一旦因 glibc 缺失而无法启动, Python 侧只会抛
        # AttributeError: 'PlaywrightContextManager' object has no attribute '_playwright'
        # 这里真正拉起一次驱动做自检, 避免装完才发现驱动跑不起来
        if ! python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); p.stop()" >/dev/null 2>&1; then
            error "playwright 驱动无法启动 (node 二进制与当前 glibc 不兼容)."
            error "  playwright 1.30.0 内置 node 16.18.0, 要求 glibc >= 2.17."
            error "  若已升级到 1.38+, 请降级: pip install playwright==1.30.0 greenlet==2.0.1 pyee==9.0.4"
            exit 1
        fi
        success "playwright 驱动自检通过"

        python -m playwright install chromium
        if [ $? -ne 0 ]; then
            warning "playwright 浏览器安装失败, 尝试安装系统依赖后重试..."
            install_centos_chromium_deps
            python -m playwright install chromium
            if [ $? -ne 0 ]; then
                warning "playwright 浏览器安装失败, 广东采集器将无法工作"
            else
                success "playwright 浏览器安装完成"
            fi
        else
            success "playwright 浏览器安装完成"
        fi

        # 浏览器启动自检: 缺少系统共享库时 playwright 会在 launch() 阶段报错
        if ! python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); b.close(); p.stop()" >/dev/null 2>&1; then
            warning "Chromium 启动自检失败, 尝试用手动方式补齐系统共享库..."
            install_chromium_libs_fallback
        fi
    else
        warning "未找到 requirements.txt，跳过依赖安装"
    fi
    
    deactivate
    success "依赖安装完成"
}

# 创建/更新 systemd 服务
setup_systemd() {
    info "配置 systemd 服务..."
    
    SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
    
    cat > "$SERVICE_FILE" << EOF
[Unit]
Description=招标信息采集系统
After=network.target mysqld.service

[Service]
Type=simple
User=www
Group=www
WorkingDirectory=$PROJECT_DIR
Environment="PATH=$VENV_DIR/bin:/usr/local/bin:/usr/bin"
EnvironmentFile=$PROJECT_DIR/.env
# Chromium 运行时共享库 (yum 不可用时由 install_chromium_libs_manual.py 解包到此处)
# LD_LIBRARY_PATH 必须由动态链接器在进程启动前读取, 不能在 Python 运行时设置
Environment=LD_LIBRARY_PATH=$PROJECT_DIR/chromium-libs
ExecStart=$VENV_DIR/bin/gunicorn -c gunicorn_config.py wsgi:app
Restart=always
RestartSec=5
StandardOutput=journal+console
StandardError=journal+console
# 资源限制: 只限 RSS (cgroup), 不限虚拟地址空间
# 绝不能设 LimitAS (= RLIMIT_AS): Chromium 启动时 PartitionAlloc 需预留
# >=16GiB 连续 PROT_NONE 地址空间 (Chromium 110 kPoolMaxSize=16GiB),
# 受限会触发 partition_address_space.cc 的 PA_CHECK(false) 导致浏览器秒退
MemoryMax=4G
LimitNOFILE=65535
# Playwright 需要写临时目录, 放开 PrivateTmp
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=$PROJECT_DIR/logs $PROJECT_DIR/data $PROJECT_DIR/.playwright-browsers

[Install]
WantedBy=multi-user.target
EOF
    
    systemctl daemon-reload
    success "systemd 服务配置完成"
}

# 停止服务
stop_service() {
    info "停止服务..."
    
    if systemctl is-active --quiet "$SERVICE_NAME"; then
        systemctl stop "$SERVICE_NAME"
        if [ $? -ne 0 ]; then
            warning "停止服务时出现问题"
        fi
    else
        info "服务未运行"
    fi
    
    sleep 2
}

# 启动服务
start_service() {
    info "启动服务..."
    
    systemctl start "$SERVICE_NAME"
    if [ $? -ne 0 ]; then
        error "启动服务失败"
        exit 1
    fi
    
    # 等待服务启动
    sleep 3
    
    if systemctl is-active --quiet "$SERVICE_NAME"; then
        success "服务启动成功"
        info "查看服务状态:"
        systemctl status "$SERVICE_NAME"
    else
        error "服务启动失败，查看日志:"
        journalctl -u "$SERVICE_NAME" -n 20
        exit 1
    fi
}

# 检查服务状态
check_status() {
    info "检查服务状态..."
    systemctl status "$SERVICE_NAME"
}

# 显示帮助
show_help() {
    echo "使用方法: $0 [选项]"
    echo ""
    echo "选项:"
    echo "  -h, --help      显示此帮助信息"
    echo "  -i, --install   首次安装部署"
    echo "  -u, --update    更新代码并重启服务"
    echo "  -s, --status    查看服务状态"
    echo "  -start          启动服务"
    echo "  -stop           停止服务"
    echo "  -restart        重启服务"
    echo ""
    echo "示例:"
    echo "  $0 -u           # 更新代码并重启"
    echo "  $0 -i           # 首次安装"
}

# 主函数
main() {
    # 初始化日志
    echo "==============================================" > "$LOG_FILE"
    echo "$APP_NAME 部署脚本 - $(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
    echo "==============================================" >> "$LOG_FILE"
    
    # 检查必要命令
    check_command git
    check_command python3
    check_command pip3
    check_command systemctl
    
    # 解析参数
    case "$1" in
        -h|--help)
            show_help
            exit 0
            ;;
        -i|--install)
            check_root
            init_project
            pull_code
            install_dependencies
            setup_systemd
            start_service
            ;;
        -u|--update)
            info "执行更新操作..."
            pull_code
            install_dependencies
            stop_service
            start_service
            ;;
        -s|--status)
            check_status
            ;;
        -start)
            start_service
            ;;
        -stop)
            stop_service
            ;;
        -restart)
            stop_service
            start_service
            ;;
        *)
            show_help
            exit 1
            ;;
    esac
}

# 执行主函数
main "$@"
