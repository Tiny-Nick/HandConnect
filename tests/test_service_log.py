"""日志通道的回归测试 —— 2026-12-01 真机事故：日志把指令打死了。

现场经过：桌面壳退出后服务进程还在跑，它继承的 stdout 是一根没人读的管道；
此后每条 ``print(..., flush=True)`` 都抛 ``OSError: [Errno 22] Invalid argument``。
``_arm_log`` 正好在 arm_move / arm_home 的最前面，于是「下发、停止、归位」全部
变成 HTTP 500 + Errno 22——看着像网络故障，其实是日志。这个文件守住两条：

1. ``log_line`` / ``_arm_log`` 在任何坏掉的输出流下都不许抛异常；
2. 失败回复里只有 ``reason`` 时，前端也要能把这句话说出来（别再是 HTTP 422）。
"""
from __future__ import annotations

import sys
import unittest
from unittest import mock

from handlink import build, bus, service
from desktop.client import describe_failure


class _BrokenStream:
    """模拟「父进程关掉的管道」：写和 flush 都报 WinError 22 那种 OSError。

    故意不继承 ``io.TextIOBase``：基类的 ``__del__`` 会再 flush 一次，
    在测试收尾时刷出一堆 "Exception ignored in" 噪音，掩盖真正的失败。
    """

    encoding = "utf-8"

    def write(self, text):                      # noqa: D102
        raise OSError(22, "Invalid argument")

    def flush(self):                            # noqa: D102
        raise OSError(22, "Invalid argument")


class TestLogChannel(unittest.TestCase):
    def test_log_line_survives_broken_stdout(self):
        with mock.patch.object(sys, "stdout", _BrokenStream()):
            service.log_line("[test] 这条日志写不出去，但不许抛异常")

    def test_arm_log_survives_broken_stdout(self):
        app = service.App(bus.SimBus())
        with mock.patch.object(sys, "stdout", _BrokenStream()):
            app._arm_log("下发请求 0 → 1")

    def test_log_line_writes_file(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "logs" / "service.log"
            service.set_log_file(path)
            try:
                with mock.patch.object(sys, "stdout", _BrokenStream()):
                    service.log_line("[test] 文件收得到")
                self.assertIn("文件收得到", path.read_text(encoding="utf-8"))
            finally:
                service.set_log_file(None)      # 别影响别的用例

    def test_safe_stream_swallows_oserror(self):
        wrapped = service._SafeStream(_BrokenStream())
        self.assertEqual(wrapped.write("x"), 1)
        wrapped.flush()                         # 不抛就算过

    def test_build_id_is_stable(self):
        self.assertEqual(build.BUILD_ID, build.fingerprint())
        self.assertNotEqual(build.BUILD_ID, "")


class TestDescribeFailure(unittest.TestCase):
    def test_reason_is_used(self):
        payload = {"ok": False, "reason": "J1 贴着限位，先往中间转开"}
        self.assertIn("限位", describe_failure(payload, 422))

    def test_error_beats_reason(self):
        payload = {"ok": False, "error": "连不上 29999", "reason": "x"}
        self.assertEqual(describe_failure(payload, 503), "连不上 29999")

    def test_pydantic_style_detail(self):
        payload = {"detail": [{"loc": ["body", "joints"], "msg": "需要 6 个数"}]}
        text = describe_failure(payload, 422)
        self.assertIn("需要 6 个数", text)
        self.assertIn("joints", text)

    def test_unknown_falls_back_to_status(self):
        self.assertIn("HTTP 500", describe_failure({}, 500))


if __name__ == "__main__":
    unittest.main()
