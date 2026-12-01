"""安装版 / 便携版的入口：一个 exe 两种身份。

* 不带 ``--serve``：正常起桌面控制台（PySide6）；
* 带 ``--serve``：把自己当成 ``python -m handlink``，跑 HTTP 服务。

为什么要分派而不是直接 ``import desktop.app``：服务进程不该加载 Qt（几十 MB 的
DLL、几百毫秒启动）。分派放在最前面，``desktop.app`` 只在 GUI 分支才 import，
所以 ``HandLink.exe --serve`` 的常驻内存和纯 Python 版基本一样。

桌面壳在冻结模式下就是这么拉起服务的（见 ``desktop/runtime.plan_launch``）。
"""
from __future__ import annotations

import sys


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["--serve"]:
        from handlink.cli import main as cli_main

        return int(cli_main(argv[1:]) or 0)

    from desktop.app import main as gui_main

    return int(gui_main(argv) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
