# -*- coding: utf-8 -*-
"""探测甘肃省公共资源交易平台 (ggzyjy.gansu.gov.cn) 栏目结构 + 招标计划入口.

用法 (服务器): python _probe_gs_pw.py
重点看:
  [2] 页面标题/正文  -> WAF 是否放行
  [3] 捕获的 XHR     -> 列表接口地址与 payload
  [4] 含"计划"的链接 -> 招标计划栏目入口
"""
import json

from playwright.sync_api import sync_playwright

BASE = "https://ggzyjy.gansu.gov.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/110.0.0.0 Safari/537.36")


def main():
    xhr = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
        ])
        ctx = browser.new_context(user_agent=UA, viewport={"width": 1600, "height": 900},
                                  locale="zh-CN")
        page = ctx.new_page()

        def on_req(req):
            u = req.url
            if any(k in u for k in ("search", "FullText", "getList", "jyxx", "categorynum")):
                xhr.append((req.method, u[:160], str(req.post_data)[:400]))

        page.on("request", on_req)

        print("[1] goto", BASE)
        try:
            resp = page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
            print("    HTTP", resp.status if resp else "?", "| title:", page.title()[:60])
        except Exception as e:
            print("    goto 失败:", str(e)[:100])
        page.wait_for_timeout(8000)

        print("[2] 最终 URL:", page.url[:120])
        body = page.inner_text("body")
        print("    body 长度:", len(body))
        print("    body 前 400:", body[:400].replace("\n", " | "))

        print("[3] 捕获 XHR", len(xhr), "个:")
        for m, u, d in xhr[:8]:
            print(f"    {m} {u}")
            if d and d != "None":
                print("      payload:", d)

        print("[4] 含'计划/预告'的链接:")
        links = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('a').forEach(a => {
                const t = (a.innerText || '').trim();
                if (t && (t.includes('计划') || t.includes('预告') || t.includes('意向'))) {
                    out.push([t.slice(0, 30), (a.getAttribute('href') || '').slice(0, 120)]);
                }
            });
            return out.slice(0, 15);
        }""")
        for t, h in links:
            print(f"    [{t}] {h}")

        print("[5] 全部导航文本:")
        navs = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('nav a, .nav a, .menu a, .header a').forEach(a => {
                const t = (a.innerText || '').trim();
                if (t && t.length <= 12) out.push(t);
            });
            return Array.from(new Set(out)).slice(0, 40);
        }""")
        print("   ", navs)

        print("[6] 交易信息栏目探测: 尝试打开 工程建设 列表")
        for text in ["工程建设", "交易信息", "招标公告"]:
            try:
                loc = page.locator(f"text={text}")
                if loc.count() > 0:
                    before = len(xhr)
                    loc.first.click()
                    page.wait_for_timeout(5000)
                    print(f"    点击 '{text}' -> URL: {page.url[:120]} 新增XHR={len(xhr) - before}")
                    for m, u, d in xhr[before:before + 3]:
                        print(f"      {m} {u}")
                        if d and d != "None":
                            print("        payload:", d)
                    break
            except Exception as e:
                print(f"    点击 {text} 失败:", str(e)[:60])

        browser.close()
    print("[done]")


if __name__ == "__main__":
    main()
