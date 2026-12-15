import requests, re, time, json

TIER3 = [
    ("中国移动", "https://b2b.10086.cn/"),
    ("中国电信", "https://caigou.chinatelecom.com.cn/"),
    ("国家电网", "https://ecp.sgcc.com.cn/"),
    ("工商银行", "https://jc.icbc.com.cn/"),
    ("建设银行", "https://ibuy.ccb.com/"),
    ("农业银行", "https://jc.abchina.com.cn/"),
    ("交通银行", "https://bocom-gys.bankcomm.com/"),
    ("中铁鲁班", "https://www.crecgec.com/"),
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
}

def probe_pw(name, url):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(user_agent=HEADERS["User-Agent"], viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(4000)
                status = resp.status if resp else "timeout"
                title = page.title()[:60]
                # 核心: 拿所有 a 标签 (只 text>8 字符的)
                all_links = page.evaluate("""() => {
                    const as = document.querySelectorAll('a');
                    const res = [];
                    for (let a of as) {
                        const t = (a.innerText || '').trim();
                        if (t.length > 8) {
                            res.push({t: t.substring(0, 80), h: (a.href || '').substring(0, 150)});
                        }
                    }
                    return res;
                }""")
                # 过滤: t 含公告/招标/中标/采购/notice/bid
                kw_links = [l for l in all_links if re.search(r'(公告|招标|中标|采购|询价|谈判|比选|notice|bid)', l["t"] + " " + l["h"], re.I)]
                h1 = page.evaluate("""() => {
                    const el = document.querySelector('h1') || document.querySelector('h2') || document.querySelector('.title') || document.querySelector('.head');
                    return el ? el.innerText.trim().substring(0, 80) : '';
                }""")
                body_text_sample = page.evaluate("""() => document.body.innerText.substring(0, 500)""")
                result = {"name": name, "url": url, "status": status,
                          "title": title, "all_links": len(all_links), "kw_links": len(kw_links),
                          "h1": h1, "kw_samples": kw_links[:4],
                          "body_preview": body_text_sample[:300]}
            finally:
                browser.close()
        return result
    except Exception as e:
        return {"name": name, "url": url, "error": "PW: " + str(e)[:120]}

def main():
    results = []
    print("Phase 2 v2: Playwright render Tier3 (FIXED selector)")
    print("=" * 70)
    for i, (n, u) in enumerate(TIER3, 1):
        print("[%02d] %s..." % (i, n), end=" ", flush=True)
        r = probe_pw(n, u)
        results.append(r)
        if "error" in r:
            print("FAIL: " + r["error"])
        else:
            print("status=%s all_a=%d kw_a=%d h1=%s title=%s" % (
                r["status"], r["all_links"], r["kw_links"], bool(r["h1"]), r["title"]))
            for s in r.get("kw_samples", [])[:3]:
                print("    -> " + s["t"])
                print("      " + s["h"])
            if r["kw_links"] == 0:
                print("    body: " + r.get("body_preview", "")[:200])
        time.sleep(1)

    print("\nSUMMARY:")
    print("=" * 70)
    doable = [r for r in results if r.get("kw_links", 0) > 0 and "error" not in r]
    no_kw = [r for r in results if r.get("kw_links", 0) == 0 and "error" not in r]
    fail = [r for r in results if "error" in r]
    print("\n[GREEN] PW can get kw links (%d)" % len(doable))
    for r in doable:
        print("  %-12s kw=%d h1=%s -> %s" % (r["name"], r["kw_links"], bool(r.get("h1")), r["url"]))
    print("\n[YELLOW] PW render but NO kw links (%d)" % len(no_kw))
    for r in no_kw:
        print("  %-12s all_a=%d -> %s" % (r["name"], r["all_links"], r["url"]))
    print("\n[RED] PW FAIL (%d)" % len(fail))
    for r in fail:
        print("  %-12s -> %s" % (r["name"], r["error"]))

    with open("/tmp/probe_results2.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    print("\nSaved -> /tmp/probe_results2.json")

if __name__ == "__main__":
    main()
