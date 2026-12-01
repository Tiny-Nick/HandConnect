"""端到端复现「父进程关掉 stdout 管道」事故，验证服务不再被日志打死。

1. 用 PIPE 起一个 handlink serve（仿真臂），像桌面壳那样；
2. **把管道读端关掉**（等于桌面壳退出），服务进程还在跑；
3. 依次打 /health、/arm/enable、/arm/joints、/arm/stop、/arm/home；
4. 任何一条回复里出现 "Errno 22" 都算失败。

跑法：python tools/check_broken_pipe.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8799


def post(path, body):
    data = json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b"{}"
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw[:200].decode("utf-8", "replace")}


def get(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5) as resp:
            return json.loads(resp.read())
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def main() -> int:
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "handlink", "--root", str(ROOT),
         "serve", "--host", "127.0.0.1", "--port", str(PORT), "--sim-arm"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    failures = []
    try:
        for _ in range(120):
            health = get("/health")
            if health.get("ok"):
                break
            time.sleep(0.25)
        else:
            print("服务没起来")
            return 2
        print("health:", {k: health.get(k) for k in ("ok", "build", "pid", "bus")})

        # === 关键动作：把读端关掉，模拟桌面壳退出 ===
        assert proc.stdout is not None
        proc.stdout.close()
        print("已关闭 stdout 管道（父进程退出）")
        time.sleep(0.3)

        checks = [
            ("/arm/enable", {"on": True, "speed": 10}),
            ("/arm/joints", {"joints": [10, -20, -30, 0, 40, 0], "apply": True}),
            ("/arm/stop", {}),
            ("/arm/home", {"apply": False}),
        ]
        for path, body in checks:
            code, payload = post(path, body)
            text = json.dumps(payload, ensure_ascii=False)
            bad = "Errno 22" in text
            print(f"{path:14s} {code} {'ERRNO22!' if bad else ''} "
                  f"{text[:160]}")
            if bad:
                failures.append(path)

        # 日志文件应该还在写
        logs = sorted((ROOT / "desktop" / "logs").glob("service-*.log"))
        if logs:
            tail = logs[-1].read_text(encoding="utf-8").strip().splitlines()[-1:]
            print("service log 末尾:", tail)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    if failures:
        print("失败：", failures)
        return 1
    print("通过：坏管道下所有臂指令都没被日志打死")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
