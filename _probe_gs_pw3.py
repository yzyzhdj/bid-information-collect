# -*- coding: utf-8 -*-
"""甘肃省站三次探测: 多代理 x (requests / Playwright) 双通道.

用法 (服务器): python _probe_gs_pw3.py
判定:
  任一代理下 Playwright body_len>500 且含"交易/招标" -> 代理方案可行
  全部 412/chrome-error -> 瑞数指纹检测, 代理无效, 放弃
"""
import sys
import time

import requests
import urllib3

sys.path.insert(0, ".")
urllib3.disable_warnings()

from playwright.sync_api import sync_playwright

TARGET = "https://ggzyjy.gansu.gov.cn/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/110.0.0.0 Safari/537.36")

try:
    from bid_collector.spiders.guangdong_spider import STEALTH_JS
except Exception:
    STEALTH_JS = ""


def test_requests(proxy_url):
    """requests 通道: 判断代理是否支持 HTTPS CONNECT"""
    try:
        r = requests.get(TARGET, proxies={"http": proxy_url, "https": proxy_url},
                         headers={"User-Agent": UA}, timeout=20, verify=False)
        return f"HTTP {r.status_code} len={len(r.text)}"
    except Exception as e:
        return f"ERR {str(e)[:60]}"


def test_pw(proxy_url):
    """Playwright 通道: 看能否过瑞数挑战"""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, proxy={"server": proxy_url}, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
        ])
        ctx = browser.new_context(user_agent=UA, viewport={"width": 1600, "height": 900},
                                  locale="zh-CN", timezone_id="Asia/Shanghai")
        if STEALTH_JS:
            ctx.add_init_script(STEALTH_JS)
        page = ctx.new_page()
        status = None
        try:
            resp = page.goto(TARGET, wait_until="commit", timeout=60000)
            status = resp.status if resp else None
        except Exception as e:
            status = f"goto_err:{str(e)[:40]}"
        body = ""
        for _ in range(7):
            page.wait_for_timeout(3000)
            try:
                body = page.inner_text("body")
            except Exception:
                body = ""
            if len(body) > 500:
                break
        url = page.url
        browser.close()
        ok = len(body) > 500 and ("交易" in body or "招标" in body)
        return ok, f"status={status} url={url[:50]} body_len={len(body)}"


def main():
    from bid_collector.utils.proxy import ProxyRotator
    pr = ProxyRotator()
    pr.enable()
    print("[代理] 已启用, 开始取 IP")

    proxies = []
    for i in range(8):
        info = pr.get_proxy(force_new=True, wait_timeout=15)
        if not info:
            time.sleep(3)
            continue
        if info.url in proxies:
            continue
        proxies.append(info.url)
        if len(proxies) >= 4:
            break

    print("取到代理:", proxies if proxies else "无")
    if not proxies:
        print("池子取不到 IP, 结束")
        return

    ok_any = False
    for px in proxies:
        print(f"\n===== 代理 {px} =====")
        print("  requests:", test_requests(px))
        ok, msg = test_pw(px)
        print("  playwright:", msg, "|", "✅ 突破" if ok else "❌")
        ok_any = ok_any or ok
        if ok:
            break
        time.sleep(1)

    print("\n===== 结论 =====")
    print("代理 + 浏览器:", "✅ 可突破" if ok_any else "❌ 不可突破")


if __name__ == "__main__":
    main()
