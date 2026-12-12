import os
# Playwright 浏览器路径 (避免沙箱限制默认 C:\Users\...\AppData\Local\ms-playwright)
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "E:\\bid-information-collect\\.playwright-browsers")
# 代理池 token 兜底 (生产环境由 systemd/部署脚本设置)
os.environ.setdefault("PROXY_TOKEN", "dummy_token")
os.environ['WERKZEUG_DEBUG_PIN'] = 'off'
from bid_collector.web.app import app

# 启用模板自动重载 (生产模式下也生效)
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.jinja_env.auto_reload = True

if __name__ == "__main__":
    app.run(host='0.0.0.0', port=5000, use_reloader=False)
