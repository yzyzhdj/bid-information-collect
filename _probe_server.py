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
TIER4 = [
    ("中国联通", "https://chinaunicombidding.cn/"),
    ("南方电网", "https://bidding.csg.cn/"),
    ("中国华能", "https://ec.chng.com.cn/"),
    ("国能e招", "https://chnenergybidding.com.cn/"),
    ("中国石油", "https://cnpcbidding.com/"),
    ("中国石化", "https://bidding.sinopec.com/"),
    ("易派客", "https://www.epec.com/"),
    ("中国大唐", "https://www.cdtecp.com/"),
    ("中国国电", "https://gd.cbex.com.cn/"),
    ("中国银行", "https://ec.boc.cn/"),
    ("招商银行", "https://ecmp.cmbchina.com/"),
    ("云筑网", "https://yzw.csadkj.com/"),
    ("中交集团", "https://ec.ccccltd.cn/"),
    ("中国五矿", "https://ec.mcc.com.cn/"),
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

def probe_req(name, url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        links = len(re.findall(r'href=["\']([^"\']*(?:bid|notice|gg|zb|cg|公告|招标)[^"\']*)["\']', r.text, re.I))
        ssr = any(k in r.text for k in ["__INITIAL_STATE__", "__NUXT__", "window.pageData"])
        return {"name": name, "url": url, "status": r.status_code, "size": len(r.text), "links": links, "ssr": ssr}
    except Exception as e:
        return {"name": name, "url": url, "error": str(e)[:80]}

def probe_pw(name, url):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(user_agent=HEADERS["User-Agent"], viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(3000)
                status = resp.status if resp else "timeout"
                links = page.evaluate("""() => {
                    const as = document.querySelectorAll('a');
                    const res = [];
                    for (let a of as) {
                        const t = (a.innerText || '').trim();
                        if (t.length > 10 && /(bid|notice|gg|zb|cg|公告|招标|中标|采购)/i.test(t)) {
                            res.push({t: t.substring(0, 60), h: (a.href || '').substring(0, 100)});
                        }
                    }
                    return res;
                }""")
                page_info = page.evaluate("""() => {
                    const txt = document.body.innerText.substring(0, 3000);
                    const m = txt.match(/(?:共|总)\\s*[:：]?\\s*(\\d+)\\s*(?:页|条)/);
                    const hasNext = !!document.querySelector('a.next, .next-btn, button:has-text("下一页"), a:has-text("下一页")');
                    return {total: m ? m[1] : null, hasNext};
                }""")
                h1 = page.evaluate("""() => {
                    const h = document.querySelector('h1, h2, .detail-title, .notice-title');
                    return h ? h.innerText.trim().substring(0, 60) : '';
                }""")
                result = {"name": name, "url": url, "status": status,
                          "pw_links": len(links), "page_info": page_info,
                          "h1": h1, "title": page.title()[:60], "samples": links[:3]}
            finally:
                browser.close()
        return result
    except Exception as e:
        return {"name": name, "url": url, "error": "PW: " + str(e)[:100]}

def main():
    results = []
    print("Phase 1: requests bare probe for 22 platforms")
    print("=" * 70)
    for i, (n, u) in enumerate(TIER3 + TIER4, 1):
        print("[%02d] %s..." % (i, n), end=" ", flush=True)
        r = probe_req(n, u)
        results.append(r)
        if "error" in r:
            print("FAIL: " + r["error"])
        else:
            print("status=%s size=%dB links=%d ssr=%s" % (r["status"], r["size"], r["links"], r["ssr"]))
        time.sleep(0.5)

    print("\nPhase 2: Playwright render for Tier3 (8 platforms)")
    print("=" * 70)
    for i, (n, u) in enumerate(TIER3, 1):
        print("[%02d] %s..." % (i, n), end=" ", flush=True)
        r = probe_pw(n, u)
        results.append(r)
        if "error" in r:
            print("FAIL: " + r["error"])
        else:
            pl = r.get("pw_links", 0)
            ph = bool(r.get("h1"))
            pn = r.get("page_info", {})
            pn2 = pn.get("hasNext", False) if isinstance(pn, dict) else False
            print("status=%s pw_links=%d h1=%s next=%s" % (r["status"], pl, ph, pn2))
            for s in r.get("samples", [])[:2]:
                print("    -> " + s["t"])
                print("      " + s["h"])
        time.sleep(1)

    print("\nSUMMARY:")
    print("=" * 70)
    t1 = [r for r in results if r.get("status") == 200 and r.get("links", 0) > 0 and "error" not in r]
    t2 = [r for r in results if r.get("pw_links", 0) > 0]
    t4 = [r for r in results if r.get("status") != 200 and "error" not in r]
    print("\n[GREEN] SSR direct (%d)" % len(t1))
    for r in t1:
        print("  %-12s %dB links=%d -> %s" % (r["name"], r["size"], r["links"], r["url"]))
    print("\n[YELLOW] Playwright render (%d)" % len(t2))
    for r in t2:
        print("  %-12s pw_links=%d h1=%s -> %s" % (r["name"], r["pw_links"], bool(r.get("h1")), r["url"]))
    print("\n[RED] unreachable (%d)" % len(t4))
    for r in t4:
        print("  %-12s status=%s -> %s" % (r["name"], r.get("status"), r["url"]))

    with open("/tmp/probe_results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    print("\nFull results saved -> /tmp/probe_results.json")

if __name__ == "__main__":
    main()
