# -*- coding: utf-8 -*-
"""甘肃省站二次探测: 隐形指纹 + 代理 IP 双模式.

用法 (服务器): python _probe_gs_pw2.py
判定:
  body 长度 > 500 且含"交易" -> 突破成功
  仍是 412 挑战页/空 body -> 放弃
"""
import sys
import time

sys.path.insert(0, ".")

from playwright.sync_api import sync_playwright

BASE = "https://ggzyjy.gansu.gov.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/110.0.0.0 Safari/537.36")

# 复用广东爬虫的隐形脚本
try:
    from bid_collector.spiders.guangdong_spider import STEALTH_JS
except Exception:
    STEALTH_JS = ""


def try_open(label, proxy=None):
    print(f"\n===== 模式: {label} (proxy={proxy}) =====")
    kw = {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage",
                                     "--disable-gpu", "--disable-blink-features=AutomationControlled"]}
    if proxy:
        kw["proxy"] = {"server": proxy}
    with sync_playwright() as p:
        browser = p.chromium.launch(**kw)
        ctx = browser.new_context(
            user_agent=UA, viewport={"width": 1600, "height": 900},
            locale="zh-CN", timezone_id="Asia/Shanghai",
            extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9"},
        )
        if STEALTH_JS:
            ctx.add_init_script(STEALTH_JS)
            print("  已注入 STEALTH_JS")
        page = ctx.new_page()
        status = None
        try:
            resp = page.goto(BASE + "/", wait_until="commit", timeout=60000)
            status = resp.status if resp else None
        except Exception as e:
            print("  goto 异常:", str(e)[:90])

        body = ""
        for i in range(10):   # 最多等 30s, 挑战通常需要多次跳转
            page.wait_for_timeout(3000)
            try:
                body = page.inner_text("body")
            except Exception:
                body = ""
            print(f"  [{i + 1}] url={page.url[:80]} status={status} body_len={len(body)}")
            if len(body) > 500:
                break

        print("  最终 body 前 200:", body[:200].replace("\n", " | "))
        cookies = ctx.cookies()
        print("  cookie 数:", len(cookies))
        ok = len(body) > 500 and ("交易" in body or "招标" in body)
        print("  判定:", "✅ 突破" if ok else "❌ 仍被拦截")
        browser.close()
        return ok


ok1 = try_open("隐形指纹, 直连")

ok2 = False
try:
    from bid_collector.utils.proxy import ProxyRotator
    pr = ProxyRotator()
    info = pr.get_proxy()
    if info:
        host = getattr(info, "ip", None) or getattr(info, "host", None)
        port = getattr(info, "port", None)
        if host and port:
            ok2 = try_open("隐形指纹 + 代理池", f"http://{host}:{port}")
        else:
            print("\n代理对象缺少 ip/port 字段:", info)
    else:
        print("\n代理池未取到可用代理, 跳过代理模式")
except Exception as e:
    print("\n代理模式失败:", str(e)[:120])

print("\n===== 结论 =====")
print("直连:", "突破" if ok1 else "被拦")
print("代理:", "突破" if ok2 else "被拦/未测")
