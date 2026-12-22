# -*- coding: utf-8 -*-
"""探测广东省招标投标监管网「公告类型」筛选项, 确认是否有招标计划/招标预告.

用法 (服务器): python _probe_gd_plan.py
输出重点:
  [4]/[5] 筛选项列表   -> 是否存在"招标计划/招标预告"
  [2]/[6] 请求 payload -> notice/search 的分类参数名与取值
"""
import json

from playwright.sync_api import sync_playwright

BASE = "http://zbtb.gd.gov.cn"
URL = BASE + "/#/jygg"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/110.0.0.0 Safari/537.36")


def main():
    reqs = []
    resps = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
        ])
        ctx = browser.new_context(user_agent=UA, viewport={"width": 1600, "height": 900},
                                  locale="zh-CN")
        page = ctx.new_page()

        def on_req(req):
            if "notice/search" in req.url:
                reqs.append(req.post_data)

        def on_resp(resp):
            if "notice/search" in resp.url:
                try:
                    j = resp.json()
                    d = j.get("data") or j
                    recs = d.get("records") or d.get("list") or d.get("data") or []
                    resps.append((len(recs) if isinstance(recs, list) else "?", list(recs[0].keys())[:12] if recs else []))
                except Exception as e:
                    resps.append(("ERR", str(e)[:40]))

        page.on("request", on_req)
        page.on("response", on_resp)

        print("[1] goto", URL)
        page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(8000)
        print("[2] notice/search 请求数:", len(reqs))
        for r in reqs[:2]:
            print("    payload:", str(r)[:400])
        print("[3] 响应:", resps[:2])

        body = page.inner_text("body")
        print("[4] body 前 500 字:", body[:500].replace("\n", " | "))

        info = page.evaluate("""() => {
            const out = {labels: [], selects: [], options: []};
            document.querySelectorAll('label,.el-form-item__label,.filter-label,.search-label,.el-input__inner').forEach(e=>{
                const t = (e.innerText || e.value || '').trim();
                if (t) out.labels.push(t.slice(0, 24));
            });
            document.querySelectorAll('.el-select,.el-cascader,select').forEach((el, i)=>{
                out.selects.push({i: i, cls: String(el.className).slice(0, 50), text: (el.innerText||'').trim().slice(0, 50)});
            });
            document.querySelectorAll('.el-select-dropdown__item,option').forEach(e=>{
                const t = (e.innerText||'').trim();
                if (t) out.options.push(t.slice(0, 20));
            });
            return out;
        }""")
        print("[5] 标签:", info["labels"][:30])
        print("[5] 下拉控件:", info["selects"][:10])
        print("[5] 可见选项:", info["options"][:40])

        # 逐个点击下拉, 打印真实选项
        n = page.locator(".el-select").count()
        print("[6] el-select 数量:", n)
        for i in range(min(n, 6)):
            try:
                page.locator(".el-select").nth(i).click()
                page.wait_for_timeout(1200)
                opts = page.evaluate(
                    """() => Array.from(document.querySelectorAll('.el-select-dropdown__item'))
                        .map(e => (e.innerText||'').trim()).filter(Boolean)"""
                )
                print(f"    下拉{i} 选项:", opts[:30])
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception as e:
                print(f"    下拉{i} 失败:", str(e)[:60])

        # 尝试点选"招标计划/招标预告", 观察请求参数变化
        before = len(reqs)
        for kw in ["招标计划", "招标预告", "计划"]:
            try:
                if page.locator(f"text={kw}").count() > 0:
                    print(f"[7] 点击 '{kw}'")
                    page.locator(f"text={kw}").first.click()
                    page.wait_for_timeout(5000)
                    break
            except Exception as e:
                print(f"[7] 点击 {kw} 失败:", str(e)[:60])
        print("[8] 点击后新增请求:", len(reqs) - before)
        for r in reqs[before:before + 3]:
            print("    payload:", str(r)[:500])
        print("[9] 点击后响应:", resps[before:before + 3])

        browser.close()
    print("[done]")


if __name__ == "__main__":
    main()
