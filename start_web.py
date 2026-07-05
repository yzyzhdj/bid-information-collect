import os
# Playwright 浏览器路径 (避免沙箱限制默认 C:\Users\...\AppData\Local\ms-playwright)
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "E:\\bid-information-collect\\.playwright-browsers")
from bid_collector.web.app import app

# 启用模板自动重载 (生产模式下也生效)
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.jinja_env.auto_reload = True
import os
os.environ['WERKZEUG_DEBUG_PIN'] = 'off'

if __name__ == "__main__":
    app.run(host='0.0.0.0', port=5000, use_reloader=False)
