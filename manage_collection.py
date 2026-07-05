"""管理 gansu 采集任务: 检查状态/停止/启动."""
import sys
import json
import time
import requests

sys.path.insert(0, ".")

API_BASE = "http://localhost:5000"
HEADERS = {"Authorization": "Bearer bid_admin_2026_secure_token"}


def get_status(name="gansu"):
    try:
        r = requests.get(f"{API_BASE}/api/admin/collector/tasks/{name}",
                         headers=HEADERS, timeout=10)
        if r.status_code == 200:
            return r.json()
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    except Exception as e:
        return {"error": str(e)}


def stop(name="gansu"):
    try:
        r = requests.post(f"{API_BASE}/api/admin/collector/tasks/{name}/stop",
                          headers=HEADERS, timeout=10)
        if r.status_code == 200:
            return r.json()
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    except Exception as e:
        return {"error": str(e)}


def start(name="gansu", max_pages=2):
    try:
        r = requests.post(f"{API_BASE}/api/admin/collector/tasks/{name}/start",
                          headers=HEADERS,
                          json={"max_pages": max_pages}, timeout=10)
        if r.status_code == 200:
            return r.json()
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    except Exception as e:
        return {"error": str(e)}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    name = sys.argv[2] if len(sys.argv) > 2 else "gansu"

    if action == "status":
        print(json.dumps(get_status(name), ensure_ascii=False, indent=2))
    elif action == "stop":
        print("停止:", json.dumps(stop(name), ensure_ascii=False))
        time.sleep(2)
        print("状态:", json.dumps(get_status(name), ensure_ascii=False, indent=2))
    elif action == "start":
        max_pages = int(sys.argv[3]) if len(sys.argv) > 3 else 2
        print("启动:", json.dumps(start(name, max_pages), ensure_ascii=False))
        time.sleep(2)
        print("状态:", json.dumps(get_status(name), ensure_ascii=False, indent=2))
    elif action == "restart":
        # 停止并等待
        print("停止:", json.dumps(stop(name), ensure_ascii=False))
        for _ in range(10):
            time.sleep(2)
            s = get_status(name)
            st = s.get("status") or s.get("state") or ""
            if st in ("stopped", "idle", "finished"):
                break
        max_pages = int(sys.argv[3]) if len(sys.argv) > 3 else 2
        print("启动:", json.dumps(start(name, max_pages), ensure_ascii=False))
        time.sleep(2)
        print("状态:", json.dumps(get_status(name), ensure_ascii=False, indent=2))
    else:
        print(f"用法: python {sys.argv[0]} [status|stop|start|restart] [name] [max_pages]")
