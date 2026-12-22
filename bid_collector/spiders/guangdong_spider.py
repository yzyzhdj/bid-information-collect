"""广东省招标投标监管网爬虫 (http://zbtb.gd.gov.cn/#/jygg).

技术特点:
1. 网站是 Vue SPA + jiasule WAF + DGI 网关签名, 必须用 Playwright headless Chrome
2. 反检测脚本注入 (隐藏 webdriver 标志、模拟 chrome 对象等)
3. 列表 API: POST /ztbjg-portal/center/notice/search
4. 详情 API: GET /ztbjg-portal/center/trading-notice/detail
5. 自定义 run() 一次性抓所有列表页再抓详情 (避免页面切换问题)
"""
import json
import os
import re
import time
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from playwright.sync_api import sync_playwright
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import REQUEST_DELAY


# 反检测脚本: 通过 jiasule WAF + DGI 网关签名验证
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = { runtime: {} };
Object.defineProperty(navigator, 'plugins', {
  get: () => [{ name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer' }]
});
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
const getParameter = WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter = function(p) {
  if (p === 37445) return 'Intel Inc.';
  if (p === 37446) return 'Intel Iris OpenGL Engine';
  return getParameter.call(this, p);
};
"""

# noticeSecondType (交易大类) → 采购分类
NOTICE_SECOND_TYPE_CATEGORY = {
    "A": "工程类",  # 工程建设
    "B": "其他类",  # 土地矿业
    "C": "其他类",  # 国有产权
    "D": None,      # 政府采购 (根据标题推断)
    "G": "其他类",  # 林权交易
    "K": "其他类",  # 无形资产
    "L": "其他类",  # 用能权
    "R": "服务类",  # 中介超市
    "Z": "其他类",  # 其他交易
}

# noticeThirdType (公告小类) → bid_type (工程建设类公告类型代码表)
NOTICE_THIRD_TYPE_BID_TYPE = {
    "2": "意见征集",    # 资格预审公告
    "3": "意见征集",    # 资格预审文件
    "4": "意见征集",    # 资格预审申请文件
    "5": "候选人公示",  # 资格结果公示(预审/后审)
    "6": "招标公告",    # 招标公告
    "7": "招标公告",    # 招标文件
    "8": "招标公告",    # 投标文件
    "9": "开标公示",    # 评标报告
    "10": "候选人公示", # 中标候选人公示
    "12": "中标通知",   # 中标结果
    "13": "合同公告",   # 项目合同及履行公示
    "14": "招标预告",   # 招标计划
}

# 政府采购 (D) 的 noticeThirdType → bid_type
ZFCG_THIRD_TYPE_BID_TYPE = {
    "1": "招标预告",    # 采购需求
    "2": "招标公告",    # 采购公告
    "3": "意见征集",    # 资格预审公告
    "4": "开标公示",    # 开标信息
    "5": "开标公示",    # 评标报告
    "6": "中标通知",    # 中标（成交）结果公告
    "7": "信息变更",    # 更正公告
    "8": "废标公告",    # 终止公告
}


# Chromium 110 所需的系统共享库 -> CentOS/RHEL yum 包名
# 清单来自 chromium 110 二进制 ELF DT_NEEDED 实测结果
# 注意: Playwright 输出缺失库名时统一转小写, 故此处键名也用小写
_LIB_TO_YUM_PACKAGE = {
    "libatk-1.0.so.0": "atk",
    "libatk-bridge-2.0.so.0": "at-spi2-atk",
    "libatspi.so.0": "at-spi2-core",
    "libxkbcommon.so.0": "libxkbcommon",
    "libpango-1.0.so.0": "pango",
    "libpangocairo-1.0.so.0": "pango",
    "libcairo.so.2": "cairo",
    "libcups.so.2": "cups-libs",
    "libdrm.so.2": "libdrm",
    "libgbm.so.1": "mesa-libgbm",
    "libasound.so.2": "alsa-lib",
    "libnss3.so": "nss",
    "libnssutil3.so": "nss",
    "libsmime3.so": "nss",
    "libnspr4.so": "nspr",
    "libxcomposite.so.1": "libXcomposite",
    "libxdamage.so.1": "libXdamage",
    "libxrandr.so.2": "libXrandr",
    "libxext.so.6": "libXext",
    "libxfixes.so.3": "libXfixes",
    "libx11.so.6": "libX11",
    "libxcb.so.1": "libxcb",
    "libdbus-1.so.3": "dbus-libs",
    "libexpat.so.1": "expat",
    "libglib-2.0.so.0": "glib2",
    "libgio-2.0.so.0": "glib2",
    "libgobject-2.0.so.0": "glib2",
}


def _is_missing_libs_error(exc):
    """判断异常是否为 Playwright 的"缺少系统共享库"错误"""
    text = str(exc)
    return "missing dependencies to run browsers" in text or "Missing libraries:" in text


def _is_address_space_error(exc):
    """判断异常是否为 Chromium 预留虚拟地址空间失败.

    Chromium 启动时 PartitionAlloc 要一次性预留 >=16GiB 连续 PROT_NONE 地址空间
    (Chromium 110: kPoolMaxSize = 16 GiB)。若进程的 RLIMIT_AS (systemd 的 LimitAS)
    小于该值, 预留失败会命中 partition_address_space.cc 的 PA_CHECK(false),
    表现为浏览器进程立刻退出, 报错含 "Check failed: false"。
    """
    text = str(exc)
    return "Check failed: false" in text and "partition_address_space" in text


def _format_address_space_error(spider_name, exc):
    """把地址空间预留失败翻译成可执行的排查步骤"""
    return (
        f"[{spider_name}] 浏览器启动失败: Chromium 无法预留虚拟地址空间。\n"
        f"  原因: PartitionAlloc 启动时需预留 >=16GiB 连续地址空间, "
        f"而进程的虚拟内存上限 (RLIMIT_AS) 太小。\n"
        f"  处理: 1) 编辑 systemd 服务文件 (如 /etc/systemd/system/bid-collector.service)\n"
        f"          删除其中的 LimitAS= 行 (不要用 MemoryMax 限制虚拟内存, "
        f"它是 RSS 限制, 可保留)\n"
        f"        2) systemctl daemon-reload && systemctl restart bid-collector\n"
        f"        3) 若非 systemd 环境, 检查 ulimit -v, 执行 ulimit -v unlimited"
    )


def _format_missing_libs_error(spider_name, exc):
    """把 Playwright 的缺失库错误转成可直接执行的 yum 命令"""
    text = str(exc)
    missing = re.findall(r"\b(lib[\w.+-]*\.so[\w.]*)\b", text)
    # 去掉 Playwright 自带目录里的 so (chromium 内部库, 非系统库)
    packages = []
    for lib in missing:
        # Playwright 不同版本输出的大小写不一致 (ldd 输出保留原样, 内部解析会转小写)
        pkg = _LIB_TO_YUM_PACKAGE.get(lib) or _LIB_TO_YUM_PACKAGE.get(lib.lower())
        if pkg and pkg not in packages:
            packages.append(pkg)
    if not packages:
        return f"[{spider_name}] 浏览器启动失败 (缺少系统共享库): {text[:500]}"
    return (
        f"[{spider_name}] 浏览器启动失败, 系统缺少共享库。"
        f"请在服务器执行: yum install -y {' '.join(packages)}"
    )


class GuangdongSpider(BaseSpider):
    """广东省招标投标监管网爬虫"""

    SOURCE = "广东省招标投标监管网"
    BASE_URL = "http://zbtb.gd.gov.cn"
    # 标题为项目名, base 类的 _extract_buyer_from_title 误提取率高, 禁用
    _skip_buyer_title_fallback = True

    def __init__(self):
        super().__init__(self.SOURCE)
        self._pw = None
        self._browser = None
        self._page = None
        self._list_api_body = None  # 从 page 1 请求中捕获的 API body
        self._current_third_type = ''  # 当前 thirdType 筛选 (工程类别)

    # ------------------------------------------------------------------
    # Playwright 浏览器管理
    # ------------------------------------------------------------------

    def _ensure_browser(self):
        """lazy init Playwright 浏览器"""
        if self._page is not None:
            return
        self._pw = self._start_playwright()
        try:
            self._browser = self._launch_browser()
            ctx = self._browser.new_context(
                user_agent=self._build_user_agent(),
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
            ctx.add_init_script(STEALTH_JS)
            self._page = ctx.new_page()
            # 监听请求, 捕获列表 API 的请求 body (用于后续 fetch 重放)
            self._page.on("request", self._capture_list_request)
        except Exception:
            # 浏览器启动失败时回收已拉起的驱动, 避免重试堆积 node 进程
            self._close_browser()
            raise

    def _build_user_agent(self):
        """按实际浏览器版本构造 UA.

        必须与真实内核版本一致: 服务器上 playwright 1.30 配套的是 Chromium 110,
        若 UA 写死 Chrome/120, 则 JS 指纹 (navigator.userAgent / features) 与 UA 矛盾,
        会被 WAF 识别为自动化工具。取不到版本时退回 Chromium 110。
        """
        version = ""
        try:
            version = self._browser.version or ""
        except Exception:
            version = ""
        # version 形如 "110.0.5481.38", 取主版本号
        major = "110"
        m = re.match(r"(\d+)\.", version.strip())
        if m:
            major = m.group(1)
        return (
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )

    def _launch_browser(self):
        """启动浏览器.

        优先用系统 Chrome (channel="chrome"), 没有则回落到 playwright 自带的 chromium.
        两条路径都要把"缺少系统共享库"错误翻译成可执行的 yum 命令, 否则用户只看到
        一堆 "Missing libraries" 而不知道该装什么包。
        """
        args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        try:
            browser = self._pw.chromium.launch(headless=True, channel="chrome", args=args)
            logger.info(f"[{self.name}] 使用系统 Chrome 启动")
            return browser
        except Exception as e:
            if _is_missing_libs_error(e):
                raise RuntimeError(_format_missing_libs_error(self.name, e)) from e
            if _is_address_space_error(e):
                raise RuntimeError(_format_address_space_error(self.name, e)) from e
            logger.info(f"[{self.name}] 系统 Chrome 不可用 ({str(e)[:120]}), 改用 chromium")

        try:
            browser = self._pw.chromium.launch(headless=True, args=args)
            logger.info(f"[{self.name}] 使用 chromium 启动")
            return browser
        except Exception as e:
            if _is_missing_libs_error(e):
                raise RuntimeError(_format_missing_libs_error(self.name, e)) from e
            if _is_address_space_error(e):
                raise RuntimeError(_format_address_space_error(self.name, e)) from e
            raise

    def _start_playwright(self):
        """启动 Playwright 驱动.

        sync_playwright().start() 在驱动握手失败时抛的是
        AttributeError: 'PlaywrightContextManager' object has no attribute '_playwright',
        真实原因 (node 驱动启动失败/浏览器缺失) 写进了 stderr 且被丢弃。
        这里捕获后包装成可读异常, 便于定位。
        """
        try:
            return sync_playwright().start()
        except AttributeError as e:
            if "has no attribute '_playwright'" not in str(e):
                raise
            browsers_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
            hint = []
            if browsers_path:
                if not os.path.isdir(browsers_path):
                    hint.append(f"PLAYWRIGHT_BROWSERS_PATH 指向的目录不存在: {browsers_path}")
                elif not os.listdir(browsers_path):
                    hint.append(f"PLAYWRIGHT_BROWSERS_PATH 目录为空 (浏览器未安装): {browsers_path}")
            hint.append("请在服务器上执行: bash setup_chromium_server.sh (装共享库+浏览器+自检)")
            hint.append("或分步执行: python -m playwright install chromium")
            hint.append("注意: playwright install-deps 仅支持 apt, CentOS 上无效")
            msg = (
                f"[{self.name}] Playwright 驱动握手失败 (node 驱动未能启动或浏览器未安装)。"
                f"排查: {'; '.join(hint)}"
            )
            logger.error(msg)
            raise RuntimeError(msg) from e

    def _close_browser(self):
        """关闭浏览器"""
        for obj, close_fn in [
            (self._page, "close"),
            (self._browser, "close"),
            (self._pw, "stop"),
        ]:
            if obj:
                try:
                    getattr(obj, close_fn)()
                except Exception:
                    pass
        self._page = None
        self._browser = None
        self._pw = None

    def _wait_for_response(self, url_pattern, action, timeout=30000):
        """等待匹配 url_pattern 的响应; action 是触发请求的回调"""
        with self._page.expect_response(
            lambda r: url_pattern in r.url, timeout=timeout
        ) as resp_info:
            action()
        return resp_info.value.json()

    def _capture_list_request(self, request):
        """捕获 notice/search 请求的 body, 用于后续 fetch 重放"""
        if "notice/search" in request.url and request.method == "POST":
            try:
                self._list_api_body = request.post_data
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """返回列表 JSON 字符串.

        翻页策略 (绕过网站每会话 5 次 API 调用限制):
        - 组 1: page 1 (goto 加载) + page 2,3,4,5 (jump-to) = 5 次 API
        - 组 2+: page N (重启浏览器 + goto page 1 + jump-to N) + page N+1,N+2,N+3 (jump-to) = 5 次 API
        - 重启点: page == 6, 10, 14, 18... (即 page >= 6 且 (page-6) % 4 == 0)
        """
        self._ensure_browser()
        try:
            # 判断是否需要重启浏览器 (新会话组的首页)
            need_restart = page >= 6 and (page - 6) % 4 == 0
            if need_restart:
                logger.info(f"[{self.name}] page={page}, 重启浏览器绕过 5 次 API 限制")
                self._close_browser()
                self._ensure_browser()
                # 加载列表页 (触发第 1 次 API, 返回 page 1 数据, 但我们不要这个)
                self._wait_for_response(
                    "notice/search",
                    lambda: self._page.goto(
                        f"{self.BASE_URL}/#/jygg",
                        wait_until="domcontentloaded",
                        timeout=60000,
                    ),
                    timeout=60000,
                )
                # 等待分页组件渲染
                time.sleep(2)
                # jump-to 目标页 (第 2 次 API)
                data = self._jump_to_page(page)
                return json.dumps(data, ensure_ascii=False) if data else ""

            if page == 1:
                # page 1: 直接 goto 列表页
                data = self._wait_for_response(
                    "notice/search",
                    lambda: self._page.goto(
                        f"{self.BASE_URL}/#/jygg",
                        wait_until="domcontentloaded",
                        timeout=60000,
                    ),
                    timeout=60000,
                )
                return json.dumps(data, ensure_ascii=False)

            # page 2-5, 7-9, 11-13...: jump-to
            data = self._jump_to_page(page)
            return json.dumps(data, ensure_ascii=False) if data else ""
        except Exception as e:
            logger.error(f"[{self.name}] fetch_list page={page} 失败: {e}")
            return ""

    def _jump_to_page(self, page_num):
        """通过分页组件 jump-to 输入框跳转到指定页.

        gd-pagination 组件结构:
          <div class="gd-pagination">
            <button>上一页</button>
            <div class="gd-pagination-to">
              <input type="number" min="1">  <-- 跳转输入框
              <span>/ 1422</span>
              <button>跳转</button>           <-- 跳转按钮
            </div>
            <button>下一页</button>
          </div>
        """
        try:
            # 移除可能的 mask/loading 遮罩层 (多次导航后会出现)
            self._page.evaluate(
                "document.querySelectorAll"
                + "('.mask, .el-loading-mask, .v-overlay, .gd-page-loading, .gd-page-loading-mask')"
                + ".forEach(e => e.remove())"
            )
            # 找到 jump-to 输入框 (gd-pagination-to 内的 input, type=number)
            jump_input = self._page.wait_for_selector(
                ".gd-pagination-to input",
                timeout=10000,
            )
            if not jump_input:
                logger.error(f"[{self.name}] 未找到 jump-to 输入框")
                return None
            # 清空并输入页码 (type=number 需用 fill)
            jump_input.click()
            jump_input.fill("")
            jump_input.fill(str(page_num))

            # 找到跳转按钮 (gd-pagination-to 内的 button, 文本含 "跳转")
            jump_btn = None
            # 优先: .gd-pagination-to button
            btns = self._page.query_selector_all(".gd-pagination-to button")
            for btn in btns:
                try:
                    txt = btn.inner_text()
                    if "跳转" in txt:
                        jump_btn = btn
                        break
                except Exception:
                    continue
            if not jump_btn:
                # 兜底: 遍历所有按钮
                buttons = self._page.query_selector_all("button")
                for btn in buttons:
                    try:
                        txt = btn.inner_text()
                        if "跳转" in txt:
                            jump_btn = btn
                            break
                    except Exception:
                        continue
            if not jump_btn:
                logger.error(f"[{self.name}] 未找到跳转按钮")
                return None

            # 点击跳转按钮, 等待 notice/search 响应
            data = self._wait_for_response(
                "notice/search",
                lambda: jump_btn.click(),
                timeout=30000,
            )
            return data
        except Exception as e:
            logger.error(f"[{self.name}] jump-to page={page_num} 失败: {e}")
            return None

    def _switch_third_type(self, third_type):
        """点击工程类别 (thirdType) 筛选标签, 切换数据集.

        页面 ul 里有: 全部/房屋建筑/市政/公路/铁路/.../其他工程 (共 28 个选项)
        点击后会触发新的 notice/search 请求, 返回该类别的 page 1 数据.

        Returns:
            dict: notice/search 响应 JSON (page 1 数据), 失败返回 None
        """
        if not third_type:
            return None
        try:
            # 移除可能的 mask/loading 遮罩层
            self._page.evaluate(
                "document.querySelectorAll"
                + "('.mask, .el-loading-mask, .v-overlay, .gd-page-loading, .gd-page-loading-mask')"
                + ".forEach(e => e.remove())"
            )
            # 找到工程类别 ul 里的目标 li (文本精确匹配)
            target_li = None
            lis = self._page.query_selector_all("li")
            for li in lis:
                try:
                    txt = li.inner_text().strip()
                    if txt == third_type:
                        target_li = li
                        break
                except Exception:
                    continue
            if not target_li:
                logger.error(f"[{self.name}] 未找到 thirdType 标签: {third_type}")
                return None

            data = self._wait_for_response(
                "notice/search",
                lambda: target_li.click(),
                timeout=30000,
            )
            self._current_third_type = third_type
            logger.info(f"[{self.name}] 切换 thirdType='{third_type}', total={data.get('data', {}).get('total')}")
            return data
        except Exception as e:
            logger.error(f"[{self.name}] 切换 thirdType={third_type} 失败: {e}")
            return None

    def _switch_notice_type(self, name="招标计划"):
        """点击「公告类型」筛选项 (实测: 招标计划 → API thirdType=14).

        Returns:
            dict: notice/search 响应 JSON (page 1 数据), 失败返回 None
        """
        try:
            self._page.evaluate(
                "document.querySelectorAll"
                + "('.mask, .el-loading-mask, .v-overlay, .gd-page-loading, .gd-page-loading-mask')"
                + ".forEach(e => e.remove())"
            )
            loc = self._page.locator(f"text={name}")
            if loc.count() == 0:
                logger.warning(f"[{self.name}] 未找到公告类型筛选项: {name}")
                return None
            data = self._wait_for_response(
                "notice/search",
                lambda: loc.first.click(),
                timeout=30000,
            )
            logger.info(
                f"[{self.name}] 切换公告类型='{name}', "
                f"total={data.get('data', {}).get('total')}"
            )
            return data
        except Exception as e:
            logger.error(f"[{self.name}] 切换公告类型={name} 失败: {e}")
            return None

    def fetch_detail(self, url):
        """返回详情 JSON 字符串

        关键: 该站是 Vue SPA, hash 路由. 若用 window.location.hash 修改,
        Vue Router 会复用组件 (相同 path 模式), 不重新触发详情请求.
        解决方案: 先 goto about:blank 清空页面, 再 goto 完整 URL, 强制浏览器
        重新加载, Vue Router 重新挂载组件并发起详情请求.
        """
        self._ensure_browser()
        try:
            # 构造完整 URL (url 可能是 hash URL 或完整 URL)
            if url.startswith("http"):
                full_url = url
            else:
                full_url = f"{self.BASE_URL}/{url.lstrip('/')}"

            # 先清空页面 (about:blank), 再加载目标 URL, 强制重新加载
            try:
                self._page.goto("about:blank", wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass

            data = self._wait_for_response(
                "trading-notice/detail",
                lambda: self._page.goto(
                    full_url, wait_until="domcontentloaded", timeout=30000
                ),
                timeout=30000,
            )
            return json.dumps(data, ensure_ascii=False)
        except Exception as e:
            logger.error(f"[{self.name}] fetch_detail 失败: {e}")
            return ""

    def parse_list(self, html):
        """解析列表 JSON, 返回 items"""
        if not html:
            return []
        try:
            data = json.loads(html)
        except Exception:
            return []
        if data.get("errcode") != 0:
            return []

        items = []
        for record in data.get("data", {}).get("pageData", []) or []:
            try:
                item = self._parse_list_item(record)
                if item:
                    items.append(item)
            except Exception as e:
                logger.debug(f"[{self.name}] 解析列表项失败: {e}")
        return items

    def parse_detail(self, html, url):
        """解析详情 JSON, 返回 dict"""
        if not html:
            return {}
        try:
            data = json.loads(html)
        except Exception:
            return {}
        if data.get("errcode") != 0:
            return {}

        records = data.get("data") or []
        # records 是 [[{...}]] (外层标段组, 内层标段列表), 取第一条
        if not records or not records[0]:
            return {}
        record = records[0][0] if records[0] else {}
        return self._parse_detail_record(record)

    # ------------------------------------------------------------------
    # 字段解析
    # ------------------------------------------------------------------

    def _parse_list_item(self, record):
        """解析列表项"""
        title = record.get("noticeTitle")
        if not title:
            return None

        notice_id = record.get("noticeId", "")
        project_code = record.get("projectCode", "")
        notice_second_type = record.get("noticeSecondType", "")
        trading_process = record.get("tradingProcess", "")
        pub_service_plat = record.get("pubServicePlat") or "广东省招标投标监管网"
        edition = record.get("edition", "v2")
        # 强制用 v2 (v0 是老版本, 接口结构不同)
        if edition not in ("v0", "v1", "v2"):
            edition = "v2"

        # 构造详情 URL (hash URL, 详情 API 实际只需 projectCode/tradingType/tradingProcess/siteCode,
        # 但 Vue Router 路由需要 siteName 参数; rowGuid 不需要)
        detail_url = (
            f"{self.BASE_URL}/#/jygg/{edition}/{project_code}/{notice_second_type}/{trading_process}"
            f"?siteName={pub_service_plat}"
        )

        publish_date = self._parse_gd_date(record.get("publishDate"))

        # bid_type / bid_phase
        # 中标阶段包括: 候选人公示, 中标通知, 合同公告 (合同签订意味着中标已确定)
        notice_third_type = str(record.get("noticeThirdType", ""))
        if notice_second_type == "D":  # 政府采购
            bid_type = ZFCG_THIRD_TYPE_BID_TYPE.get(notice_third_type)
        else:
            bid_type = NOTICE_THIRD_TYPE_BID_TYPE.get(notice_third_type)
        bid_phase = "中标" if bid_type in ("候选人公示", "中标通知", "合同公告") else "招标"

        # category
        category = NOTICE_SECOND_TYPE_CATEGORY.get(notice_second_type, "其他类")

        # city (siteName 是地市名, 如 "茂名市")
        city = record.get("siteName")

        return {
            "title": title,
            "url": detail_url,
            "publish_date": publish_date,
            "bid_type": bid_type,
            "bid_phase": bid_phase,
            "category": category,
            "province": "广东",
            "city": city,
            "project_number": project_code,
            "buyer": None,
            "buyer_contact": None,
            "agent": None,
            "agent_contact": None,
            "deadline": None,
            "budget": None,
            "notice_nature": "正常公告",
            "open_bid_time": None,
            "content": None,
            "transaction_result": None,
            "sections": [],
        }

    def _parse_detail_record(self, record):
        """解析详情记录.

        该站详情数据结构因公告类型而异:
        - 招标公告 (noticeThirdType=6/A06): noticeContent, tendererName, controlledPrice, bidDocReferEndTime, bidOpenTime
        - 中标候选人公示 (noticeThirdType=10/A010): publicityContent, winCandidateName, bidPrice, publicityReferTime
        - 招标文件 (noticeThirdType=7/A07): 字段结构特殊, 无 noticeContent
        - 中标结果 (noticeThirdType=12): 类似中标候选人公示
        统一处理: 优先取 noticeContent, 兜底用 publicityContent/templateContent/evaluationStatus
        """
        # 1. content: 多字段兜底
        #    contractContent: 合同公告专用 (noticeThirdType=13)
        #    evaluationResult: 评标报告专用 (noticeThirdType=9)
        content_html = (
            record.get("noticeContent")
            or record.get("publicityContent")
            or record.get("templateContent")
            or record.get("evaluationStatus")
            or record.get("contractContent")
            or record.get("evaluationResult")
            or ""
        )
        content = self._clean_html_content(content_html)

        # 提取纯文本用于字段提取
        plain_text = self._html_to_plain_text(content)
        # 兜底: 若 content 为空, 用其他文本字段拼接构造结构化内容
        # 适用场景: 评标报告/开标记录/资格审查/合同公告 等无 noticeContent 的公告类型
        if not plain_text:
            structured = self._build_structured_content(record)
            if structured:
                plain_text = structured
                content = content or structured
            else:
                # 诊断: 记录所有非空字段 (用于发现新的 content 字段)
                non_empty = {k: type(v).__name__ for k, v in record.items() if v}
                if non_empty:
                    logger.warning(
                        f"[{self.name}] content 为空, non_empty fields: {non_empty}"
                    )

        # 2. budget: controlledPrice + priceUnit (招标公告)
        #    controlledPrice=0 视为未披露, 从正文提取最高投标限价兜底
        #    bidPrice 不作为 budget (那是中标价, 仅用于 win_amount)
        budget = self._format_budget(record.get("controlledPrice"), record.get("priceUnit"))
        if not budget:
            budget = self._extract_budget_from_text(plain_text)

        # 2b. max_price: controlledPrice 是最高投标限价, 同时填充 max_price
        #     正文兜底: 从"最高限价"/"最高投标限价"关键词提取
        max_price = self._format_budget(record.get("controlledPrice"), record.get("priceUnit"))
        if not max_price:
            max_price = self._extract_max_price_from_text(plain_text)

        # 3. deadline: bidDocReferEndTime (招标公告) 或 publicityReferTime/publicityEndTime (中标公示)
        deadline = self._parse_gd_datetime(record.get("bidDocReferEndTime"))
        if not deadline:
            deadline = self._parse_gd_datetime(record.get("publicityReferTime"))
        if not deadline:
            deadline = self._parse_gd_datetime(record.get("publicityEndTime"))

        # 4. open_bid_time: bidOpenTime (可能是 20260723093000 或 2026-07-23 09:30:00)
        #    兜底: 从正文提取"开标日期"/"开标时间" (适用于定标候选人公示等公告类型)
        open_bid_time = self._parse_gd_datetime(record.get("bidOpenTime"))
        if not open_bid_time:
            open_bid_time = self._parse_gd_datetime(record.get("bidOpeningTime"))
        if not open_bid_time:
            open_bid_time = self._parse_gd_compact_datetime(record.get("bidOpenTime"))
        if not open_bid_time and plain_text:
            open_bid_time = self._extract_open_bid_time_from_text(plain_text)

        # 5. deadline 兜底: 开标时间即为投标截止日期 (定标候选人公示等公告常用)
        if not deadline and open_bid_time:
            deadline = open_bid_time

        # 6. winner / win_amount
        #    来源优先级:
        #    a) winCandidateName (中标候选人公示专用字段)
        #    b) bidderName (开标记录/合同公告, 投标人即中标人)
        #    c) publicityContent HTML 表格提取
        #    win_amount 来源: bidPrice > contractPrice > HTML 表格
        winner = record.get("winCandidateName") or record.get("bidderName")
        win_amount = None
        if record.get("bidPrice") is not None:
            win_amount = self._format_budget(record.get("bidPrice"), record.get("priceUnit"))
        if not win_amount and record.get("contractPrice") is not None:
            win_amount = self._format_budget(record.get("contractPrice"), record.get("priceUnit"))
        if not winner:
            html_winner, html_win_amount = self._extract_winner_from_html(content_html)
            if html_winner:
                winner = html_winner
            if html_win_amount and not win_amount:
                win_amount = html_win_amount

        # 6. buyer: tendererName (通用), 兜底从 content HTML 提取
        buyer = record.get("tendererName")
        buyer_address = record.get("tendererAddress")
        buyer_contact = record.get("tendererContactor")
        # tendererName 为空时, 从 content HTML 提取 (支持"招   标   人"空格分隔模式)
        if not buyer and content_html:
            buyer = self._extract_buyer_from_html(content_html) or None

        # 7. agent: tenderAgencyName (招标公告专用), 兜底 bulletinDuty (招标代理机构/责任单位)
        #    再兜底: 从 content HTML 提取 (适用于定标候选人公示等公告类型)
        agent = record.get("tenderAgencyName") or record.get("bulletinDuty")
        agent_address = record.get("tenderAgencyAddress")
        agent_contact = record.get("tenderAgencyContactor")
        if not agent and content_html:
            agent = self._extract_agent_from_html(content_html) or None

        # 8. project_number: tenderProjectCode (通用)
        project_number = record.get("tenderProjectCode")

        # 9. supervise_dept (监督机构, 中标公示常有)
        supervise_dept = record.get("superviseDeptName")

        # 10. bidding_method: 从正文/标题提取, 工程类招标公告默认公开招标
        bidding_method = self._extract_bidding_method(plain_text)
        if not bidding_method:
            title_for_method = (
                record.get("noticeName")
                or record.get("publicityName")
                or record.get("tenderProjectName")
                or ""
            )
            bidding_method = self._extract_bidding_method_from_title(title_for_method)
            # 兜底: 工程建设类 (noticeSecondType=A) 默认公开招标
            # (工程类招标/中标/评标/合同等公告通常都是公开招标, 邀请招标会明确标注)
            if not bidding_method and record.get("noticeSecondType") == "A":
                bidding_method = "公开招标"

        # 11. doc_get_time: docGetStartTime (招标公告)
        doc_get_time = self._parse_gd_datetime(record.get("docGetStartTime"))

        result = {
            "content": content,
            "buyer": buyer,
            "buyer_address": buyer_address,
            "buyer_contact": buyer_contact,
            "agent": agent,
            "agent_address": agent_address,
            "agent_contact": agent_contact,
            "budget": budget,
            "max_price": max_price,
            "deadline": deadline,
            "open_bid_time": open_bid_time,
            "project_number": project_number,
            "bidding_method": bidding_method,
            "doc_get_time": doc_get_time,
        }
        # winner/win_amount/supervise_dept 仅在有值时加入 (避免覆盖列表项的 None)
        if winner:
            result["winner"] = winner
        if win_amount:
            result["win_amount"] = win_amount
        if supervise_dept:
            result["supervise_dept"] = supervise_dept

        # 12. 附件: 从 content_html 中提取 PDF/Word/Excel 等链接
        if content_html:
            attachments = self._extract_attachments_from_html(content_html)
            if attachments:
                result["attachments"] = attachments

        return result

    def _extract_attachments_from_html(self, html_str):
        """从 content HTML 中提取附件链接 (PDF/Word/Excel/压缩包)"""
        if not html_str:
            return []
        attachments = []
        seen = set()
        try:
            soup = BeautifulSoup(html_str, "lxml")
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith("#") or href.startswith("javascript:"):
                    continue
                if not any(href.lower().endswith(ext) for ext in
                           [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx"]):
                    continue
                # 拼接相对路径
                if href.startswith("//"):
                    full_url = "https:" + href
                elif href.startswith("http"):
                    full_url = href
                elif href.startswith("/"):
                    full_url = "https://zbtb.gd.gov.cn" + href
                else:
                    from urllib.parse import urljoin
                    full_url = urljoin("https://zbtb.gd.gov.cn/", href)
                if full_url in seen:
                    continue
                seen.add(full_url)
                name = a.get_text(strip=True) or full_url.split("/")[-1].split("?")[0] or "附件"
                attachments.append({"url": full_url, "name": name[:200]})
        except Exception as e:
            logger.debug(f"[{self.name}] 提取附件失败: {e}")
        return attachments

    def _build_structured_content(self, record):
        """根据 record 字段构造结构化内容 (兜底, 当 noticeContent 等字段为空时使用).

        适用场景 (诊断日志发现的 4 种无 content 公告类型):
        - 评标报告 (noticeThirdType=9): evaluationName/startTime/endTime/evaluationResult
        - 开标记录 (noticeThirdType=8): bidderName/bidManager/bidOpenTime/bidOpenMethod/docName/otherBidPrice
        - 资格审查 (noticeThirdType=5): passedApplicantList/qualificationExaminationTime/qualificationExaminationReason
        - 合同公告 (noticeThirdType=13): contractName/contractPrice/contractSignName/contractSignTime

        Returns:
            str: 构造的纯文本内容, 无可用字段时返回空字符串
        """
        lines = []

        # 项目基本信息 (通用)
        project_name = record.get("tenderProjectName") or record.get("bidSectionName")
        if project_name:
            lines.append(f"项目名称: {project_name}")
        section_name = record.get("bidSectionName")
        if section_name and section_name != project_name:
            lines.append(f"标段名称: {section_name}")
        notice_name = record.get("noticeName") or record.get("publicityName")
        if notice_name:
            lines.append(f"公告名称: {notice_name}")

        # 评标报告
        evaluation_name = record.get("evaluationName")
        if evaluation_name:
            lines.append(f"评标委员会: {evaluation_name}")
        start_time = record.get("startTime")
        end_time = record.get("endTime")
        if start_time and end_time:
            lines.append(f"评标时间: {start_time} 至 {end_time}")
        evaluation_result = record.get("evaluationResult")
        if evaluation_result and isinstance(evaluation_result, str) and len(evaluation_result) > 5:
            lines.append(f"评标结果: {evaluation_result}")

        # 开标记录
        bidder_name = record.get("bidderName")
        if bidder_name:
            lines.append(f"投标人: {bidder_name}")
        bid_manager = record.get("bidManager")
        if bid_manager:
            lines.append(f"投标代表: {bid_manager}")
        bid_open_time = record.get("bidOpenTime")
        if bid_open_time:
            parsed = self._parse_gd_datetime(bid_open_time) or self._parse_gd_compact_datetime(bid_open_time)
            lines.append(f"开标时间: {parsed or bid_open_time}")
        bid_open_method = record.get("bidOpenMethod")
        if bid_open_method:
            lines.append(f"开标方式: {bid_open_method}")
        other_bid_price = record.get("otherBidPrice")
        if other_bid_price:
            price_str = self._format_budget(other_bid_price, record.get("priceUnit"))
            if price_str:
                lines.append(f"投标报价: {price_str}")
        doc_name = record.get("docName")
        if doc_name:
            lines.append(f"文件名称: {doc_name}")

        # 资格审查
        passed_applicants = record.get("passedApplicantList")
        if passed_applicants:
            lines.append(f"通过资格审查的申请人: {passed_applicants}")
        exam_time = record.get("qualificationExaminationTime")
        if exam_time:
            lines.append(f"审查时间: {exam_time}")
        exam_reason = record.get("qualificationExaminationReason")
        if exam_reason:
            lines.append(f"审查情况: {exam_reason}")
        notice_bid_num = record.get("noticeBidNum")
        if notice_bid_num:
            lines.append(f"投标人数: {notice_bid_num}")

        # 合同公告
        contract_name = record.get("contractName")
        if contract_name:
            lines.append(f"合同名称: {contract_name}")
        contract_price = record.get("contractPrice")
        if contract_price is not None:
            price_str = self._format_budget(contract_price, record.get("priceUnit"))
            if price_str:
                lines.append(f"合同金额: {price_str}")
        contract_sign_name = record.get("contractSignName")
        if contract_sign_name:
            lines.append(f"合同签订人: {contract_sign_name}")
        contract_sign_time = record.get("contractSignTime")
        if contract_sign_time:
            parsed = self._parse_gd_datetime(contract_sign_time) or self._parse_gd_compact_datetime(contract_sign_time)
            lines.append(f"合同签订时间: {parsed or contract_sign_time}")

        # 通用补充字段
        tenderer_name = record.get("tendererName")
        if tenderer_name and tenderer_name != bidder_name:
            lines.append(f"招标人: {tenderer_name}")
        bulletin_duty = record.get("bulletinDuty")
        if bulletin_duty:
            lines.append(f"责任单位: {bulletin_duty}")
        notice_media = record.get("noticeMedia")
        if notice_media:
            lines.append(f"发布媒体: {notice_media}")
        notice_send_time = record.get("noticeSendTime") or record.get("publishingTime")
        if notice_send_time:
            lines.append(f"发布时间: {notice_send_time}")

        return "\n".join(lines) if lines else ""

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _clean_html_content(self, html_str):
        """清洗 HTML content"""
        if not html_str:
            return ""
        try:
            soup = BeautifulSoup(html_str, "lxml")
            return clean_content(soup)
        except Exception:
            return html_str

    def _html_to_plain_text(self, html_str):
        """HTML 转纯文本"""
        if not html_str:
            return ""
        try:
            soup = BeautifulSoup(html_str, "lxml")
            return soup.get_text(separator="\n", strip=True)
        except Exception:
            return html_str

    def _parse_gd_date(self, date_str):
        """解析日期 20260703 / 2026-07-03 → datetime"""
        if not date_str:
            return None
        s = str(date_str).strip()
        m = re.match(r"(\d{4})(\d{2})(\d{2})$", s)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except Exception:
                return None
        m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except Exception:
                return None
        return self._parse_date(s)

    def _parse_gd_datetime(self, date_str):
        """解析日期时间 '2026-07-23 09:30:00' → 原字符串"""
        if not date_str:
            return None
        s = str(date_str).strip()
        m = re.match(r"(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}(:\d{1,2})?)", s)
        if m:
            return m.group(1)
        return None

    def _parse_gd_compact_datetime(self, date_str):
        """解析紧凑日期时间 20260723093000 → '2026-07-23 09:30:00'"""
        if not date_str:
            return None
        s = str(date_str).strip()
        m = re.match(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", s)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}:{m.group(6)}"
        return None

    def _format_budget(self, price, price_unit):
        """格式化预算金额

        priceUnit: 0=元, 1=万元, 其他=按元处理 (bidPrice 常为科学计数法的元值)
        返回: 'X万元' 格式字符串
        controlledPrice=0 视为未披露, 返回 None
        """
        if price is None or price == "":
            return None
        try:
            amount = float(price)
        except Exception:
            return str(price)
        # 0 视为未披露
        if amount == 0:
            return None

        unit = str(price_unit) if price_unit is not None else "0"
        if unit == "1":  # 万元
            return f"{amount:.4f}".rstrip("0").rstrip(".") + "万元"
        else:  # "0"=元, "其他"=按元处理
            wan = amount / 10000
            return f"{wan:.4f}".rstrip("0").rstrip(".") + "万元"

    def _extract_budget_from_text(self, text):
        """从正文中提取预算/最高投标限价.

        典型模式:
        - "本招标项目最高投标限价7417300.00元"
        - "最高投标限价：7417300.00元"
        - "项目预算：123.45万元"
        - "预算金额：100万元"
        """
        if not text:
            return None
        # 优先: 最高投标限价/最高限价/投标限价 + 金额(元)
        patterns = [
            r"最高投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"最高限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"预算[金额]*[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"预算[金额]*[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"项目[总投资金额]*[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"项目[总投资金额]*[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    val = float(m.group(1))
                    if val <= 0:
                        continue
                    if "万元" in pat:
                        return f"{val:g}万元"
                    else:
                        return f"{val/10000:g}万元"
                except Exception:
                    continue
        return None

    def _extract_max_price_from_text(self, text):
        """从正文中提取最高限价/最高投标限价 (用于 max_price 字段).

        典型模式:
        - "本招标项目最高投标限价7417300.00元"
        - "最高投标限价：7417300.00元"
        - "最高限价：123.45万元"
        """
        if not text:
            return None
        patterns = [
            r"最高投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"最高投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"最高限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"最高限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"投标限价[：:]*\s*([0-9]+(?:\.[0-9]+)?)\s*元",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    val = float(m.group(1))
                    if val <= 0:
                        continue
                    if "万元" in pat:
                        return f"{val:g}万元"
                    else:
                        return f"{val/10000:g}万元"
                except Exception:
                    continue
        return None

    def _extract_open_bid_time_from_text(self, text):
        """从正文中提取开标时间 (open_bid_time).

        典型模式:
        - "开标日期：2026年07月02日"
        - "开标时间：2026年7月2日 9:30"
        - "开标日期\n\n2026年07月02日"
        - "开标时间：2026-07-02 09:30:00"
        """
        if not text:
            return None

        patterns = [
            r"开标日期[：:]*\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?",
            r"开标时间[：:]*\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2}):(\d{1,2})(:\d{1,2})?",
            r"开标日期[^0-9]*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?",
            r"开标时间[^0-9]*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2}):(\d{1,2})(:\d{1,2})?",
        ]

        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    year = m.group(1)
                    month = m.group(2).zfill(2)
                    day = m.group(3).zfill(2)
                    if len(m.groups()) >= 5:
                        hour = m.group(4).zfill(2)
                        minute = m.group(5).zfill(2)
                        second = m.group(6) if m.group(6) else "00"
                        return f"{year}-{month}-{day} {hour}:{minute}:{second}"
                    else:
                        return f"{year}-{month}-{day} 00:00:00"
                except Exception:
                    continue
        return None

    def _extract_buyer_from_html(self, html_str):
        """从 content HTML 提取招标人/采购人 (buyer).

        适用于 tendererName 字段为空但正文 HTML 含招标人信息的场景.
        注意: 必须避免匹配 "招标人代表"/"招标人代理" 等非 buyer 词汇.

        典型模式 (从实际数据发现):
        - "招标人)：广州城港旅游发展有限公司"
        - "招标人：XXX"
        - "采购人：XXX"
        - "建设单位：XXX"
        - "招   标   人：XXX" (空格分隔)
        """
        if not html_str:
            return None
        try:
            soup = BeautifulSoup(html_str, "lxml")
            text = soup.get_text(separator=" ", strip=True)
        except Exception:
            text = html_str

        if not text:
            return None

        # 关键词列表 (注意: "招标人代表"/"招标人代理" 不是 buyer)
        # 使用 lookbehind 排除 "代表"/"代理"/"名称" 等后缀
        keywords = [
            "招标人", "采购人", "建设单位", "项目业主", "发包人",
            "业主单位", "项目法人", "委托方", "建设方",
        ]
        for kw in keywords:
            # 关键词后跟 )：或 ：或 : 或 ）, 然后是机构名
            # 支持空格分隔的关键词如"招   标   人"
            # 排除 "代表"/"代理"/"名称" 紧跟的情况
            pattern = (
                kw[0] + r"\s*" + kw[1] + r"\s*" + kw[2]
                + r"(?!代表|代理|名称|联系人)"
                + r"[）)：:\s]*"
                + r"\s*([^\s<,，；;。\n]{2,60})"
            )
            m = re.search(pattern, text)
            if m:
                candidate = m.group(1).strip().rstrip("：:）)")
                # 过滤: 纯数字/太短/含路径分隔符
                if (
                    candidate
                    and len(candidate) >= 4
                    and not candidate.isdigit()
                    and "/" not in candidate
                    and "\\" not in candidate
                ):
                    return candidate
        return None

    def _extract_agent_from_html(self, html_str):
        """从 content HTML 提取招标代理机构 (agent).

        典型模式:
        - "招标代理机构：广东科瑞工程管理有限公司"
        - "招标代理：XXX"
        - "采购代理机构：XXX"
        - "代理机构：XXX"
        """
        if not html_str:
            return None
        try:
            soup = BeautifulSoup(html_str, "lxml")
            text = soup.get_text(separator=" ", strip=True)
        except Exception:
            text = html_str

        if not text:
            return None

        keywords = [
            "招标代理机构", "招标代理", "采购代理机构", "代理机构",
            "招标代理公司", "采购代理",
        ]
        for kw in keywords:
            pattern = kw + r"[：:\s]*\s*([^\s<,，；;。\n]{2,60})"
            m = re.search(pattern, text)
            if m:
                candidate = m.group(1).strip().rstrip("：:）)")
                if (
                    candidate
                    and len(candidate) >= 4
                    and not candidate.isdigit()
                    and "/" not in candidate
                    and "\\" not in candidate
                ):
                    return candidate
        return None

    def _extract_winner_from_html(self, html_str):
        """从中标候选人公示 HTML 表格提取第一中标候选人及投标报价.

        表格结构有两种模式:
        模式1 (行式): "第一中标候选人/中标候选人一" 行 → 下一单元格是名称
                      "投标报价" 行 → 下一单元格是金额
        模式2 (表格式): 表头含 "中标候选人" 列, 找 排名=1 或序号=1 的行

        返回: (winner, win_amount)
        """
        if not html_str:
            return (None, None)
        try:
            soup = BeautifulSoup(html_str, "html.parser")
        except Exception:
            return (None, None)

        winner = None
        win_amount = None

        # 模式0: 查找 "中标人名称" 所在行 (中标结果公示, 非候选人列表)
        # 典型: "中标人名称 ：xxx公司" 或 "中标人名称：xxx公司中标价：..."
        # 需从包含 "中标人名称" 的单元格中提取公司名
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if len(cells) < 1:
                continue
            labels = [c.get_text(strip=True) for c in cells]
            label_text = "".join(labels)
            if re.search(r"中标人名称", label_text):
                # 从包含 "中标人名称" 的单元格中提取公司名
                for cell in cells:
                    val = cell.get_text(strip=True)
                    if val and "中标人名称" in val:
                        # 提取 "中标人名称" 后面的公司名 (到 "中标价"/"抽取"/"合格"/end)
                        m = re.search(
                            r"中标人名称\s*[：:]\s*(.+?)(?=[\s；;]*中标价|[\s；;]*抽取|[\s；;]*合格|$)",
                            val,
                        )
                        if m:
                            winner = m.group(1).strip()
                            break
                # 同行查找中标价
                for cell in cells:
                    val = cell.get_text(strip=True)
                    if val and re.search(r"中标价|总价", val):
                        win_amount = self._parse_price_text(val)
                        break
                if winner:
                    break

        # 模式1: 查找 "第一中标候选人" / "中标候选人一" 所在行
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            labels = [c.get_text(strip=True) for c in cells]
            label_text = "".join(labels)
            # 匹配 "第一中标候选人" / "中标候选人一" / "第一中标候选人（...）"
            if re.search(r"第一中标候选人|中标候选人一", label_text):
                # 取该行最后一个非标签单元格作为 winner
                for cell in reversed(cells):
                    val = cell.get_text(strip=True)
                    # 排除标签本身
                    if val and not re.search(r"第一中标候选人|中标候选人一|适用于", val):
                        winner = val
                        break
                if winner:
                    break

        # 模式2: 表头含 "中标候选人" 列, 找排名/序号为1的行
        # 优先匹配含 "投标报价" 列的表 (避免匹配评标得分表)
        if not winner:
            for tbl in soup.find_all("table"):
                rows = tbl.find_all("tr")
                if len(rows) < 2:
                    continue
                # 找表头行
                header_row = None
                cand_col = -1
                rank_col = -1
                price_col = -1
                for ri, tr in enumerate(rows):
                    cells = tr.find_all(["td", "th"])
                    labels = [c.get_text(strip=True) for c in cells]
                    if any("中标候选人" in l for l in labels) and any(
                        "排名" in l or "序号" in l for l in labels
                    ):
                        header_row = ri
                        for ci, lab in enumerate(labels):
                            if "中标候选人" in lab and "名称" not in lab:
                                cand_col = ci
                            elif "中标候选人名称" in lab:
                                cand_col = ci
                            if "排名" in lab:
                                rank_col = ci
                            if "序号" in lab:
                                rank_col = ci if rank_col < 0 else rank_col
                            # 只匹配 "投标报价", 不匹配 "报价评审" (评标得分)
                            if "投标报价" in lab:
                                price_col = ci
                        break
                if header_row is not None and cand_col >= 0:
                    # 找排名=1 或 序号=1 的数据行
                    for tr in rows[header_row + 1:]:
                        cells = tr.find_all("td")
                        if len(cells) <= max(cand_col, rank_col):
                            continue
                        rank_val = cells[rank_col].get_text(strip=True) if rank_col >= 0 else ""
                        if rank_val == "1":
                            winner = cells[cand_col].get_text(strip=True)
                            if price_col >= 0 and price_col < len(cells):
                                price_text = cells[price_col].get_text(strip=True)
                                win_amount = self._parse_price_text(price_text)
                            break
                    if winner:
                        break

        # 提取 win_amount: 在包含 winner 的行中查找价格, 或查找 "投标报价" 标签行
        if winner and not win_amount:
            for tr in soup.find_all("tr"):
                cells = tr.find_all(["td", "th"])
                if len(cells) < 2:
                    continue
                labels = [c.get_text(strip=True) for c in cells]
                label_text = "".join(labels)
                # winner 所在行: 查找行内的价格单元格
                if winner in label_text:
                    for cell in cells:
                        val = cell.get_text(strip=True)
                        if val and val != winner and re.search(r"\d", val):
                            parsed = self._parse_price_text(val)
                            if parsed:
                                win_amount = parsed
                                break
                    if win_amount:
                        break

        # 兜底: 查找 winner 后续的 "投标报价" 标签行 (模式1 结构)
        if winner and not win_amount:
            found_winner = False
            for tr in soup.find_all("tr"):
                cells = tr.find_all(["td", "th"])
                if len(cells) < 2:
                    continue
                labels = [c.get_text(strip=True) for c in cells]
                label_text = "".join(labels)
                if winner in label_text:
                    found_winner = True
                    continue
                if found_winner and re.search(r"投标报价", label_text):
                    # 用 _parse_price_text 扫描所有单元格 (值可能含 "投标报价:" 前缀)
                    for cell in cells:
                        val = cell.get_text(strip=True)
                        if val and re.search(r"\d", val):
                            parsed = self._parse_price_text(val)
                            if parsed:
                                win_amount = parsed
                                break
                    if win_amount:
                        break

        return (winner, win_amount)

    def _parse_price_text(self, text):
        """解析价格文本 '9235480.00元' → '923.548万元'"""
        if not text:
            return None
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*元", text)
        if m:
            try:
                val = float(m.group(1))
                if val > 0:
                    return f"{val/10000:g}万元"
            except Exception:
                pass
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*万元", text)
        if m:
            try:
                val = float(m.group(1))
                if val > 0:
                    return f"{val:g}万元"
            except Exception:
                pass
        return None

    def _extract_bidding_method(self, text):
        """从正文提取招标方式"""
        if not text:
            return None
        methods = ["公开招标", "邀请招标", "竞争性磋商", "竞争性谈判", "单一来源", "询价"]
        for m in methods:
            if m in text:
                return m
        return None

    def _extract_bidding_method_from_title(self, title):
        """从标题/项目名推断招标方式.

        工程建设项目招标公告默认公开招标 (邀请招标会明确标注).
        中标公告/候选人公示/合同公告 也默认公开招标 (工程类惯例).
        """
        if not title:
            return None
        # 明确标注的方法
        if "邀请招标" in title:
            return "邀请招标"
        if "竞争性磋商" in title:
            return "竞争性磋商"
        if "竞争性谈判" in title:
            return "竞争性谈判"
        if "单一来源" in title:
            return "单一来源"
        if "询价" in title:
            return "询价"
        # 工程类招标公告默认公开招标
        if "招标公告" in title or "招标" in title:
            return "公开招标"
        # 中标公告/候选人公示/合同公告 默认公开招标 (工程类惯例)
        if any(kw in title for kw in ["中标", "公示", "成交", "合同公告", "评标"]):
            return "公开招标"
        return None

    # ------------------------------------------------------------------
    # 自定义 run() - 一次性抓所有列表页, 再抓所有详情
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """自定义采集流程

        多会话 + thirdType 切换策略 (绕过网站限制):
        - 网站每会话限制 5 次 API 调用, 且 jump-to page 6+ 失败 (Vue 组件限制)
        - 单会话最多采集 5 页 (50 条): goto(page 1) + jump-to 2,3,4,5
        - 切换 thirdType (工程类别) 会触发新 API 调用, 返回该类别的 page 1 数据
        - 多会话策略: 每个 thirdType 一个会话, 重启浏览器绕过 5 次限制
          - 会话 1: 默认(全部), 5 页 → 50 条
          - 会话 2: 市政, 4 页 → 40 条 (goto + 切换 + jump-to 2,3,4)
          - 会话 3: 公路, 4 页 → 40 条
          总共 130 条, 去重后 100+ 条
        """
        self._ensure_browser()
        logger.info(f"[{self.name}] 开始采集, max_pages={max_pages}")

        # cutoff_date
        cutoff_date = None
        if start_date:
            try:
                if isinstance(start_date, str):
                    cutoff_date = datetime.strptime(start_date, "%Y-%m-%d").date()
                else:
                    cutoff_date = start_date
            except Exception:
                pass

        # 多会话策略: max_pages > 5 时启用 thirdType 切换
        if max_pages <= 5:
            sessions = [("", max_pages)]
        else:
            # 会话 1: 默认, 5 页; 会话 2: 市政, 4 页; 会话 3: 公路, 4 页
            sessions = [("", 5), ("市政", 4), ("公路", 4)]

        # 1. 抓所有列表页 (多会话)
        all_items = []
        for session_idx, (third_type, pages) in enumerate(sessions):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 终止列表抓取")
                break

            # 会话 2+ : 重启浏览器绕过 5 次 API 限制
            if session_idx > 0:
                logger.info(f"[{self.name}] 会话 {session_idx + 1}: thirdType='{third_type}', 重启浏览器")
                self._close_browser()
                self._ensure_browser()
                self._current_third_type = ''
            else:
                logger.info(f"[{self.name}] 会话 1: thirdType='{third_type or '全部'}', pages={pages}")

            # goto 加载列表页 (第 1 次 API, 返回默认 page 1 数据)
            html = ""
            try:
                data = self._wait_for_response(
                    "notice/search",
                    lambda: self._page.goto(
                        f"{self.BASE_URL}/#/jygg",
                        wait_until="domcontentloaded",
                        timeout=60000,
                    ),
                    timeout=60000,
                )
                time.sleep(2)

                # 切换 thirdType (如果需要, 第 2 次 API, 返回该类别 page 1 数据)
                if third_type:
                    data = self._switch_third_type(third_type)
                    if not data:
                        logger.warning(f"[{self.name}] thirdType='{third_type}' 切换失败, 跳过该会话")
                        continue

                html = json.dumps(data, ensure_ascii=False)
            except Exception as e:
                logger.error(f"[{self.name}] 会话 {session_idx + 1} goto 失败: {e}")
                continue

            if not html:
                continue

            # 解析 page 1
            items = self.parse_list(html)
            if cutoff_date:
                items = self._filter_by_date(items, cutoff_date)
            all_items.extend(items)
            logger.info(f"[{self.name}] thirdType='{third_type or '全部'}' page 1: {len(items)} 条, 累计 {len(all_items)} 条")

            # jump-to page 2..pages (第 3,4,5 次 API)
            for page_num in range(2, pages + 1):
                if self._should_stop():
                    break
                time.sleep(2)
                data = self._jump_to_page(page_num)
                if not data:
                    logger.warning(f"[{self.name}] thirdType='{third_type}' page {page_num} 失败, 跳过")
                    continue
                html = json.dumps(data, ensure_ascii=False)
                items = self.parse_list(html)
                if cutoff_date:
                    items = self._filter_by_date(items, cutoff_date)
                all_items.extend(items)
                logger.info(f"[{self.name}] thirdType='{third_type}' page {page_num}: {len(items)} 条, 累计 {len(all_items)} 条")

        # 招标计划专项: 公告类型=招标计划 (实测 API thirdType=14 → bid_type=招标预告)
        plan_pages = min(max_pages, 4)
        logger.info(f"[{self.name}] 招标计划专项: 重启浏览器, 采集 {plan_pages} 页")
        try:
            self._close_browser()
            self._ensure_browser()
            self._current_third_type = ''
            self._wait_for_response(
                "notice/search",
                lambda: self._page.goto(
                    f"{self.BASE_URL}/#/jygg",
                    wait_until="domcontentloaded",
                    timeout=60000,
                ),
                timeout=60000,
            )
            time.sleep(2)
            plan_data = self._switch_notice_type("招标计划")
            if not plan_data:
                logger.warning(f"[{self.name}] 招标计划筛选切换失败, 跳过专项采集")
            else:
                items = self.parse_list(json.dumps(plan_data, ensure_ascii=False))
                if cutoff_date:
                    items = self._filter_by_date(items, cutoff_date)
                all_items.extend(items)
                logger.info(f"[{self.name}] 招标计划 page 1: {len(items)} 条")
                for page_num in range(2, plan_pages + 1):
                    if self._should_stop():
                        break
                    time.sleep(2)
                    d2 = self._jump_to_page(page_num)
                    if not d2:
                        logger.warning(f"[{self.name}] 招标计划 page {page_num} 失败")
                        continue
                    its = self.parse_list(json.dumps(d2, ensure_ascii=False))
                    if cutoff_date:
                        its = self._filter_by_date(its, cutoff_date)
                    all_items.extend(its)
                    logger.info(f"[{self.name}] 招标计划 page {page_num}: {len(its)} 条")
        except Exception as e:
            logger.error(f"[{self.name}] 招标计划专项采集失败: {e}")

        if not all_items:
            logger.warning(f"[{self.name}] 无列表数据")
            self._close_browser()
            return 0

        # 去重 (按 url_hash, 多会话可能有重复)
        seen_hashes = set()
        unique_items = []
        for item in all_items:
            h = item.get("url_hash")
            if not h:
                # 兜底: 用 url 计算 hash
                import hashlib
                h = hashlib.sha256(item.get("url", "").encode()).hexdigest()
                item["url_hash"] = h
            if h not in seen_hashes:
                seen_hashes.add(h)
                unique_items.append(item)
        if len(unique_items) < len(all_items):
            logger.info(f"[{self.name}] 去重: {len(all_items)} → {len(unique_items)} 条")
        all_items = unique_items

        # 2. 抓详情并入库
        saved = 0
        skipped = 0
        for i, item in enumerate(all_items, 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 终止详情抓取")
                break

            # 脏数据过滤 (标题)
            skip_result = self._should_skip_item(item)
            if isinstance(skip_result, tuple):
                skip, reason = skip_result
            else:
                skip, reason = bool(skip_result), str(skip_result)
            if skip:
                skipped += 1
                logger.warning(f"[{self.name}] 跳过(标题) {i}/{len(all_items)}: {reason}")
                continue

            try:
                # 详情抓取重试 (Playwright 偶尔会超时)
                detail_html = ""
                for attempt in range(1, 3):
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        break
                    if attempt < 2:
                        logger.debug(f"[{self.name}] 详情第 {i} 条第 {attempt} 次失败, 重试...")
                        time.sleep(3)

                if not detail_html:
                    skipped += 1
                    logger.warning(f"[{self.name}] 跳过(详情空) {i}/{len(all_items)}: {item.get('title', '')[:40]}")
                    continue

                detail = self.parse_detail(detail_html, item["url"])

                # 合并
                merged = {**item, **detail}

                # bidding_method 兜底: 用列表标题 (含"招标公告"等后缀) 重新提取
                # 详情记录的 noticeName 常为项目名, 缺少公告类型后缀
                if not merged.get("bidding_method"):
                    bm = self._extract_bidding_method_from_title(merged.get("title", ""))
                    if bm:
                        merged["bidding_method"] = bm
                    elif merged.get("category") == "工程类":
                        # 工程建设类默认公开招标 (邀请招标等会明确标注)
                        merged["bidding_method"] = "公开招标"

                # 内容过滤
                # 招标计划类公告详情页本身无正文 (只有 标题 + 招标人), 豁免正文长度校验
                if merged.get("bid_type") == "招标预告":
                    skip_result = self._should_skip_item(merged)
                else:
                    skip_result = self._should_skip_item(merged, detail.get("content", ""))
                if isinstance(skip_result, tuple):
                    skip, reason = skip_result
                else:
                    skip, reason = bool(skip_result), str(skip_result)
                if skip:
                    skipped += 1
                    logger.warning(f"[{self.name}] 跳过(内容) {i}/{len(all_items)}: {reason}")
                    continue

                if self.save_bid(merged):
                    saved += 1

                if i % 10 == 0:
                    logger.info(f"[{self.name}] 进度 {i}/{len(all_items)}, 已保存 {saved}")

            except Exception as e:
                logger.error(f"[{self.name}] 详情抓取失败 ({i}/{len(all_items)}): {e}")

            time.sleep(REQUEST_DELAY)

        logger.info(f"[{self.name}] 采集完成, 保存 {saved} 条, 跳过 {skipped} 条")

        self._close_browser()
        return saved
