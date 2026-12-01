"""构建指纹：用来回答「8766 端口上那个服务，是不是我刚改完的这版代码」。

为什么需要它：桌面壳发现端口已被占用时会直接接管（不重启服务），但如果占用
端口的是**上一次会话遗留的旧进程**，用户就会拿旧代码验证新修复——2026-12-01
真机现场就踩了这条：12:21 起的服务一直活到 13:00，改好的下发/停止逻辑一行都没
生效，看到的还是旧报错。

指纹只取 ``handlink/*.py`` 的大小和修改时间，不读内容、不算全仓哈希：几十个
文件一次 stat 是微秒级的，随便调用都行。它不要求跨机器一致，只要求同一台机器
上的两个进程能对上——所以用 mtime 完全够。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

#: 算指纹时看的文件：本包里的所有 Python 源文件
PATTERN = "*.py"


def fingerprint(root: Path | str | None = None) -> str:
    """返回构建指纹（12 位十六进制）。

    * 源码运行：``handlink/*.py`` 的大小 + 修改时间；
    * 打包后的 exe：**内容**哈希（7 MB，约 30 ms，每个进程只算一次）。用内容
      而不是时间戳，是因为安装/拷贝会改 mtime——同一个安装包装到两台机器上应该
      是同一个 build，否则两边会互相把对方的服务判成"旧版本"踢掉。
    """
    import sys

    if root is None and getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        digest = hashlib.sha1()
        try:
            with open(exe, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
        except OSError:
            return "unknown"
        return digest.hexdigest()[:12]

    base = Path(root) if root is not None else Path(__file__).resolve().parent
    digest = hashlib.sha1()
    try:
        files = sorted(base.glob(PATTERN))
    except OSError:
        return "unknown"
    for path in files:
        try:
            info = path.stat()
        except OSError:
            continue
        digest.update(f"{path.name}:{info.st_size}:{int(info.st_mtime)}".encode())
    return digest.hexdigest()[:12] or "unknown"


#: 导入时算一次。桌面壳和服务进程各自算一份，一致就说明跑的是同一版代码。
BUILD_ID = fingerprint()
