"""启动器（HandLink.exe 里跑的那段）的回归测试。

exe 本身没法在单元测试里双击，但它最容易出错的三个决定都能单独测：
找仓库根、挑解释器、拼命令行。打包那一步由 `tools/launcher/build.ps1` 负责。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "launcher"))

import handlink_launcher as launcher  # noqa: E402


def make_tree(base: Path, *, venv: bool = True, desktop: bool = True) -> Path:
    """造一个最小项目树：desktop/app.py + handlink/ + （可选）.venv。"""
    if desktop:
        (base / "desktop").mkdir(parents=True, exist_ok=True)
        (base / "desktop" / "app.py").write_text("# stub\n", encoding="utf-8")
    (base / "handlink").mkdir(parents=True, exist_ok=True)
    if venv:
        scripts = base / ".venv" / "Scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        for name in ("python.exe", "pythonw.exe"):
            (scripts / name).write_text("", encoding="utf-8")
    return base


class TestAppRoot(unittest.TestCase):
    def test_finds_root_from_subdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make_tree(Path(tmp) / "HandLink")
            deep = base / "tools" / "launcher"
            deep.mkdir(parents=True)
            self.assertEqual(launcher.app_root(deep), base)

    def test_returns_none_outside_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(launcher.app_root(Path(tmp)))

    def test_needs_both_markers(self):
        """只有 desktop/ 没有 handlink/ 不算项目根（免得认错目录）。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "desktop").mkdir()
            (base / "desktop" / "app.py").write_text("", encoding="utf-8")
            self.assertIsNone(launcher.app_root(base))


class TestFindPython(unittest.TestCase):
    def test_prefers_pythonw(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make_tree(Path(tmp))
            self.assertEqual(launcher.find_python(base).name, "pythonw.exe")

    def test_falls_back_to_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make_tree(Path(tmp))
            (base / ".venv" / "Scripts" / "pythonw.exe").unlink()
            self.assertEqual(launcher.find_python(base).name, "python.exe")

    def test_none_without_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make_tree(Path(tmp), venv=False)
            self.assertIsNone(launcher.find_python(base))


class TestCommandLine(unittest.TestCase):
    def test_args_pass_through(self):
        """HandLink.exe --page arm 必须等价于 python -m desktop --page arm。"""
        captured = {}

        class FakeProc:
            def wait(self, timeout=None):
                raise launcher.subprocess.TimeoutExpired("x", timeout)

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["cwd"] = kwargs.get("cwd")
            captured["flags"] = kwargs.get("creationflags")
            return FakeProc()

        with tempfile.TemporaryDirectory() as tmp:
            base = make_tree(Path(tmp))
            real = launcher.subprocess.Popen
            launcher.subprocess.Popen = fake_popen
            try:
                code = launcher.launch(base, ["--page", "arm"])
            finally:
                launcher.subprocess.Popen = real

        self.assertEqual(code, 0)
        self.assertEqual(Path(captured["cwd"]), base)
        cmd = captured["cmd"]
        self.assertTrue(cmd[0].endswith("pythonw.exe"), cmd)
        self.assertEqual(cmd[1:4], ["-m", "desktop", "--page"], cmd)
        self.assertEqual(cmd[4], "arm")
        # CREATE_NO_WINDOW 必须在，否则会闪一下黑框
        self.assertTrue(captured["flags"] & 0x08000000)


if __name__ == "__main__":
    unittest.main()
