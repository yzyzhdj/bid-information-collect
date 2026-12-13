"""服务器上跑: Playwright Chromium 110 打开 Vue SPA, 拦 API 响应"""
"""
单行部署 (服务器上):
cd /www/wwwroot/biaoxunmanage.pandaorder.cn && source venv/bin/activate && export PLAYWRIGHT_BROWSERS_PATH=/www/wwwroot/biaoxunmanage.pandaorder.cn/.playwright-browsers && timeout 180 python -c "import urllib.request; urllib.request.urlretrieve('https://raw.githubusercontent.com/xxx/ceb/main/_ceb_server_probe.py', '/tmp/_ceb_probe.py')" && python /tmp/_ceb_probe.py
"""
import json, time, sys, re
sys.stdout.reconfigure(encoding='utf-8')
from playwright.sync_api import sync_playwright

# 屏蔽干扰, 让真正的业务请求跑通
BLOCKED_PATTERNS = [
    "vaptcha.com",           # vaptcha 验证 (先不拦, 让真实页面跑)
    "alicdn.com",            # 阿里 CDN
    "baidustatic.com",       # 百度统计
    "google-analytics",
]

CAPTURED_XHR = []
CAPTURED_RESP = {}

def on_request(req):
    if req.resource_type in ("xhr", "fetch"):
        # 只关心 cebpub/cutominfo/ctbpsp 的
        if any(d in req.url for d in ['cutominfoapi', 'cebpubservice', 'ctbpsp.com']):
            CAPTURED_XHR.append({
                "url": req.url,
                "method": req.method,
                "post_data": req.post_data,
            })

def on_response(resp):
    if resp.request.resource_type in ("xhr", "fetch"):
        url = resp.url
        if not any(d in url for d in ['cutominfoapi', 'cebpubservice', 'ctbpsp.com']):
            return
        try:
            text = resp.text()[:30000]
            if text.strip():
                CAPTURED_RESP[url] = {
                    "status": resp.status,
                    "content_type": resp.headers.get("content-type", ""),
                    "text": text,
                }
        except: pass

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ],
    )
    
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/110.0.0.0 Safari/537.36",
        viewport={"width": 1920, "height": 1080},
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        java_script_enabled=True,
    )
    
    # 注入 stealth
    ctx.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
        Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
        window.chrome = {runtime: {connect: function(){}}};
        Object.defineProperty(navigator, 'platform', {get: () => 'Win32'});
        const originalQuery = window.navigator.permissions.query;
        window.navigator.permissions.query = (parameters) => (
            parameters.name === 'notifications' ?
                Promise.resolve({ state: Notification.permission }) :
                originalQuery(parameters)
        );
    """)
    
    page = ctx.new_page()
    page.on("request", on_request)
    page.on("response", on_response)

    print("=" * 70)
    print("[1] 打开 Vue SPA 搜索引擎")
    print("=" * 70)
    
    # 先让 headless 检测失效
    try:
        page.goto("about:blank")
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    except: pass
    
    # 访问 ctbpsp.com (Vue SPA 搜索引擎)
    page.goto("https://ctbpsp.com/#/bulletin_index", timeout=60000, wait_until="networkidle")
    print(f"title: {page.title()}")
    print(f"url: {page.url}")
    
    # 等 Vue 渲染
    print("\n[2] 等待页面加载 + 滚动触发数据加载")
    for i in range(6):
        time.sleep(3)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.3 * " + str(i+1) + "/6)")
        print(f"  滚动 {i+1}/6, 已抓 XHR: {len(CAPTURED_XHR)}")
    
    # 截图看实际渲染
    try:
        page.screenshot(path="/tmp/ceb_screenshot.png", full_page=False)
        print("\n截图: /tmp/ceb_screenshot.png")
    except: pass
    
    # 扫页面文本
    page_text = page.evaluate("() => document.body.innerText.substring(0, 2000)")
    print(f"\n[3] 页面文本 (前 2000):\n{page_text[:2000]}")
    
    # 看有没有公告标题
    biz_lines = [l.strip() for l in page_text.split('\n') 
                 if any(k in l for k in ['招标', '公告', '中标', '成交', '废标', '变更', '更正']) 
                 and len(l.strip()) > 10]
    print(f"\n[4] 公告标题 ({len(biz_lines)} 条):")
    for l in biz_lines[:20]:
        print(f"  ✅ {l[:70]}")
    
    print(f"\n[5] 抓到 XHR/fetch ({len(CAPTURED_XHR)} 个):")
    for r in CAPTURED_XHR:
        print(f"  {r['method']:4s} {r['url'][:160]}")
        if r['post_data']:
            print(f"    POST: {r['post_data'][:200]}")
    
    print(f"\n[6] 响应分析 ({len(CAPTURED_RESP)} 个):")
    success_count = 0
    for url, info in CAPTURED_RESP.items():
        text = info['text']
        is_waf = 'function M()' in text or 'aliyun_waf' in text or 'renderData' in text
        
        if is_waf:
            print(f"  ❌ WAF: {url[:120]}")
        else:
            try:
                j = json.loads(text)
                print(f"  ✅ [{info['status']}] {url[:120]}")
                print(f"     JSON keys: {list(j.keys())[:15]}")
                
                def find_list(obj, depth=0, path=""):
                    if depth > 5: return False
                    if isinstance(obj, list):
                        if obj and isinstance(obj[0], dict):
                            print(f"     {path} list[{len(obj)}] first keys: {list(obj[0].keys())[:20]}")
                            for i, item in enumerate(obj[:5]):
                                title = item.get("title") or item.get("bulletinTitle") or item.get("tenderName") or ""
                                date = item.get("publishTime") or item.get("createTime") or item.get("bulletinDate") or ""
                                url_f = item.get("bulletinUrl") or item.get("uuid") or item.get("bulletinUuid") or ""
                                province = item.get("province") or item.get("area") or ""
                                print(f"       [{i}] {str(title)[:60]} | {date} | {province}")
                                if url_f: print(f"            → {str(url_f)[:80]}")
                            return True
                        else:
                            print(f"     {path} list[{len(obj)}]")
                            return True
                    if isinstance(obj, dict):
                        for k, v in obj.items():
                            if find_list(v, depth+1, f"{path}.{k}"): return True
                    return False
                
                found = find_list(j)
                if found:
                    success_count += 1
            except json.JSONDecodeError:
                # 不是 JSON
                if len(text) < 500:
                    print(f"  [{info['status']}] {url[:120]} → {text[:200]}")
                else:
                    txt = re.sub(r'<[^>]+>', ' ', text)[:200]
                    print(f"  [{info['status']}] {url[:120]} → {txt}")
    
    print(f"\n[7] 成功突破 WAF 的 API 数量: {success_count}")
    
    # 看 cookie
    cookies = ctx.cookies()
    waf_cookies = [c for c in cookies if 'acw' in c['name'] or 'ssx' in c['name'] or 'aliyun' in c.get('name', '').lower()]
    print(f"\n[8] WAF cookies ({len(waf_cookies)}):")
    for c in waf_cookies:
        print(f"  {c['name']:30s} domain={c['domain']:25s} value={str(c.get('value',''))[:60]}")
    
    # 也试试直接 fetch bulletin.cebpubservice.com (首页那个有真实公告的 iframe)
    print(f"\n{'='*70}")
    print("[9] 试 bulletin.cebpubservice.com 子域")
    print(f"{'='*70}")
    
    CAPTURED_XHR.clear()
    CAPTURED_RESP.clear()
    
    page.goto("https://bulletin.cebpubservice.com/", timeout=60000, wait_until="networkidle")
    print(f"title: {page.title()}")
    
    # 看 vaptcha overlay
    vaptcha = page.query_selector("#vaptcha_iframe_overlay")
    print(f"vaptcha overlay: {vaptcha is not None}")
    
    time.sleep(5)
    
    # 扫真实业务链接
    content = page.content()
    links = re.findall(r'href=["\']([^"\']+)["\'][^>]*>([^<]{10,150})', content)
    biz = [(h, re.sub(r'<[^>]+>', '', t).strip()) for h, t in links 
           if any(k in re.sub(r'<[^>]+>', '', t) for k in ['招标', '公告', '中标', '成交', '废标', '变更']) 
           and len(re.sub(r'<[^>]+>', '', t).strip()) > 8
           and 'javascript' not in h.lower()]
    print(f"\n真实公告链接 (非 js): {len(biz)} 条")
    for h, t in biz[:10]:
        print(f"  ✅ {t[:60]} → {h[:80]}")
    
    # 扫首页 iframe src
    iframes = page.evaluate("""() => {
        const results = [];
        document.querySelectorAll('iframe').forEach((f, i) => {
            results.push({
                index: i, id: f.id, name: f.name,
                src: f.src || f.getAttribute('src') || '',
            });
        });
        return results;
    }""")
    print(f"\n首页 iframes:")
    for f in iframes:
        print(f"  [{f['index']}] id={f['id']}, src={f['src'][:100]}")
    
    # 首页里那个 Vue iframe (ctbpsp.com/#/bulletin_index) 才是真正的数据源
    # 试试进入那个 iframe context 里拿内容
    print(f"\n[10] 进入 Vue iframe 拿数据")
    for frame in page.frames:
        if 'ctbpsp' in frame.url:
            print(f"  Vue iframe url: {frame.url}")
            try:
                fc = frame.content()
                biz2 = re.findall(r'href=["\']([^"\']+)["\'][^>]*>([^<]{10,150})', fc)
                biz2 = [(h, re.sub(r'<[^>]+>', '', t).strip()) for h, t in biz2
                        if any(k in re.sub(r'<[^>]+>', '', t) for k in ['招标', '公告', '中标', '成交', '废标', '变更'])
                        and len(re.sub(r'<[^>]+>', '', t).strip()) > 8]
                print(f"  iframe 内公告链接: {len(biz2)} 条")
                for h, t in biz2[:10]:
                    print(f"    ✅ {t[:60]} → {h[:80]}")
                
                # 看 iframe 内的文本
                ft = frame.evaluate("() => document.body.innerText.substring(0, 1500)")
                print(f"\n  iframe 文本:\n{ft[:1500]}")
            except Exception as e:
                print(f"  iframe 读失败: {e}")
    
    browser.close()
    print("\n✅ 探测完成")
