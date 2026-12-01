"""在仿真臂上验证「运动中按停止」：stop 必须秒回 ok，move 必须回「已被停止」。

跑法：python tools/check_stop_moving.py

2026-12-01 现场：停止按钮点了没反应（等 15 s 超时）。根因是运动线程
``wait=True`` 一直占着 29999。现在每段发完就 close()，控制口常空，这个脚本
用 ``--sim-arm`` 把「运动中点停止」跑一遍，不需要真机。
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8798


def post(path, body=None, timeout=90):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def get(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=4) as resp:
        return json.loads(resp.read())


def main() -> int:
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "handlink", "--root", str(ROOT),
         "serve", "--host", "127.0.0.1", "--port", str(PORT), "--sim-arm"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(120):
            try:
                get("/health")
                break
            except Exception:
                time.sleep(0.25)
        post("/arm/enable", {"on": True, "speed": 10})

        result = {}

        def run_move():
            result["move"] = post("/arm/joints",
                                  {"joints": [120, -15, -25, 0, 50, 0],
                                   "apply": True}, timeout=120)

        t = threading.Thread(target=run_move, daemon=True)
        t.start()
        time.sleep(1.2)                      # 让它真的走起来
        t0 = time.time()
        code, payload = post("/arm/stop", {}, timeout=20)
        dt = time.time() - t0
        t.join(timeout=120)

        print(f"stop: {code} {json.dumps(payload, ensure_ascii=False)[:120]} "
              f"用时 {dt:.2f}s")
        mcode, mpayload = result.get("move", (0, {}))
        print("move:", mcode, mpayload.get("ok"), mpayload.get("reason") or
              mpayload.get("error"), "stages_done=", mpayload.get("stages_done"))
        time.sleep(0.5)
        state = get("/arm/state")
        print("state joints:", state.get("joints"), "running:", state.get("running"))
        ok = (payload.get("ok") and mpayload.get("ok") is False
              and "停止" in str(mpayload.get("reason") or ""))
        print("结论:", "通过" if ok else "需要复查")
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
