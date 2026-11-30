"""原生三维机械臂视图：QOpenGLWidget + 厂家 STL，不依赖浏览器。

原来是 ``QWebEngineView`` 内嵌 ``/arm3d``（three.js，2300 行）。这里把**看得见的
那部分**重写成原生：

* 模型：``handlink/static/nova/*.STL``，和网页同一批文件、同一套 URDF 坐标；
* 正解：``handlink/kin.py`` 的 ``JOINT_ORIGINS``（服务端 ``/arm/model`` 下发），
  每段连杆按 ``R = Rz·Ry·Rx`` + 绕 Z 转关节角摆位，和真机/网页一致；
* 涂装：``paintLink`` 的白壳 + 蓝罩按顶点位置刷色，逐三角形算；
* 场景：地面、网格、工作台、防护栏，浅色/深色两套配色跟主题走；
* 末端灵巧手：按 ``/arm/state`` 的 ``hand`` 弯曲量摆指节。

交互与网页一致：左键旋转、滚轮缩放、右键平移、双击复位。
这里**不碰硬件**，只画；关节角由页面轮询 ``/arm/state`` 或滑块传进来。
"""
from __future__ import annotations

import math
import struct
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QMatrix4x4, QVector3D, QVector4D
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram,
                              QOpenGLVertexArrayObject)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QLabel
from qfluentwidgets import isDarkTheme

# ---------------------------------------------------------------- 常量
NOVA_DIR = Path(__file__).resolve().parent.parent / "handlink" / "static" / "nova"
LINK_FILES = ("base_link", "Link1", "Link2", "Link3", "Link4", "Link5", "Link6")

FLOOR_Z = -0.72
TABLE = (1.40, 0.90, 0.04)
# 工位没有 /arm/cell（服务没起来）时的兜底桌面，和 cell_dict() 默认值一致

# GL 常量（避免依赖 PyOpenGL）
GL_FLOAT = 0x1406
GL_TRIANGLES = 0x0004
GL_LINES = 0x0001
GL_DEPTH_TEST = 0x0B71
GL_BLEND = 0x0BE2
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100

VERT = """
#version 120
attribute vec3 aPos;
attribute vec3 aNrm;
attribute vec3 aCol;
uniform mat4 uModel;
uniform mat4 uMvp;
uniform mat3 uNrmMat;
varying vec3 vNrm;
varying vec3 vCol;
varying vec3 vWorld;
void main() {
    vec4 w = uModel * vec4(aPos, 1.0);
    vWorld = w.xyz;
    vNrm = uNrmMat * aNrm;
    vCol = aCol;
    gl_Position = uMvp * vec4(aPos, 1.0);
}
"""

FRAG = """
#version 120
varying vec3 vNrm;
varying vec3 vCol;
varying vec3 vWorld;
uniform vec3 uEye;
uniform vec3 uKey;
uniform vec3 uFill;
uniform float uAlpha;
uniform float uAmbient;
void main() {
    vec3 n = normalize(vNrm);
    if (!gl_FrontFacing) n = -n;
    vec3 v = normalize(uEye - vWorld);
    float d = max(dot(n, uKey), 0.0);
    float f = max(dot(n, uFill), 0.0);
    vec3 h = normalize(uKey + v);
    float spec = pow(max(dot(n, h), 0.0), 46.0) * 0.22;
    vec3 c = vCol * (uAmbient + 0.62 * d) + vCol * 0.18 * f + vec3(spec);
    gl_FragColor = vec4(c, uAlpha);
}
"""

# 浅色 / 深色两套场景配色（模型本体颜色由 paint_link 决定，两套通用）
THEME = {
    False: {  # light
        "bg": (0.953, 0.965, 0.980),
        "floor": (0.859, 0.882, 0.918),
        "grid": (0.769, 0.812, 0.878),
        "axis": (0.639, 0.706, 0.812),
        "table": (0.812, 0.839, 0.886),     # 网页同款 0xcfd6e2，别用纯白，反光刺眼
        "leg": (0.706, 0.749, 0.816),
        "panel": (0.420, 0.471, 0.549),     # 防护栏：石板蓝金属板，和白壳臂拉层次
        "crate": (0.184, 0.435, 0.561),     # 料盒：深青塑料
        "human": (0.478, 0.549, 0.663),     # 操作员
        "head": (0.788, 0.651, 0.545),
        "keepout": (0.882, 0.416, 0.396),   # 禁入区线框：砖红，别用荧光粉
        "ambient": 0.34,
    },
    True: {  # dark
        "bg": (0.035, 0.055, 0.098),
        "floor": (0.047, 0.071, 0.122),
        "grid": (0.086, 0.137, 0.227),
        "axis": (0.153, 0.243, 0.376),
        "table": (0.145, 0.180, 0.245),
        "leg": (0.200, 0.240, 0.310),
        "panel": (0.200, 0.255, 0.361),     # 网页同款 0x33415c
        "crate": (0.184, 0.435, 0.561),
        "human": (0.294, 0.373, 0.514),
        "head": (0.788, 0.651, 0.545),
        "keepout": (0.945, 0.478, 0.451),
        "ambient": 0.36,
    },
}

# 连杆涂装（网页 paintLink 的同款配色）
COL_WHITE = (0.914, 0.922, 0.945)
COL_BLUE = (0.239, 0.447, 0.769)
COL_DARK = (0.145, 0.161, 0.188)
COL_STEEL = (0.682, 0.714, 0.761)

VIEWS: Dict[str, Tuple[float, float, float, Tuple[float, float, float]]] = {
    # yaw, pitch, distance, target
    # iso 是默认视角：3/4 侧前上方，臂占住画面、操作员刚好退出取景框
    "iso": (-100.0, 25.0, 2.55, (-0.05, 0.05, 0.45)),
    "top": (-90.0, 76.0, 2.70, (0.00, 0.00, 0.26)),
    "front": (-90.0, 15.0, 2.60, (0.00, 0.05, 0.44)),
    "side": (-10.0, 15.0, 2.70, (0.00, 0.05, 0.44)),
}


def smooth(a: float, b: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - a) / (b - a)))
    return t * t * (3.0 - 2.0 * t)


def lerp(c0: Sequence[float], c1: Sequence[float], t: float) -> Tuple[float, float, float]:
    return (c0[0] + (c1[0] - c0[0]) * t,
            c0[1] + (c1[1] - c0[1]) * t,
            c0[2] + (c1[2] - c0[2]) * t)


def link_color(name: str, x: float, y: float, z: float) -> Tuple[float, float, float]:
    """按连杆局部坐标刷色：白壳 + 蓝罩，位置和真机同款。"""
    base, accent, t = COL_WHITE, COL_WHITE, 0.0
    if name == "base_link":
        base, accent = COL_WHITE, COL_BLUE
        t = smooth(0.090, 0.096, z) * (1.0 - smooth(0.110, 0.116, z))
        if z < 0.008:
            base = accent = COL_DARK
    elif name == "Link1":
        base, accent = COL_WHITE, COL_BLUE
        t = smooth(-0.004, 0.010, z)
    elif name == "Link2":
        base = accent = COL_BLUE
    elif name == "Link3":
        base = accent = COL_WHITE
        t = smooth(-0.34, -0.37, x) * 0.8
        accent = COL_STEEL
    elif name == "Link4":
        base, accent = COL_WHITE, COL_BLUE
        t = smooth(0.012, 0.020, z) * (1.0 - smooth(0.030, 0.036, z))
    elif name == "Link5":
        base, accent = COL_WHITE, COL_BLUE
        t = smooth(0.016, 0.026, z)
    else:
        base, accent = COL_WHITE, COL_STEEL
        t = 1.0 - smooth(-0.012, -0.004, z)
    return lerp(base, accent, t)


# ---------------------------------------------------------------- 网格
class Mesh:
    """一段三角面（或线段）：交错存 位置/法线/颜色，上传到 VBO。"""

    __slots__ = ("data", "count", "mode", "vbo", "vao")

    def __init__(self, data: array, count: int, mode: int = GL_TRIANGLES):
        self.data = data
        self.count = count
        self.mode = mode
        self.vbo: Optional[QOpenGLBuffer] = None
        self.vao: Optional[QOpenGLVertexArrayObject] = None

    def upload(self, gl, prog) -> bool:
        if self.vbo is not None:
            self.vbo.destroy()
            self.vbo = None
        if self.vao is not None:
            self.vao.destroy()
            self.vao = None
        self.vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        if not self.vbo.create():
            return False
        self.vao = QOpenGLVertexArrayObject()
        self.vao.create()
        self.vao.bind()
        self.vbo.bind()
        raw = self.data.tobytes()
        self.vbo.allocate(raw, len(raw))
        prog.bind()
        stride = 9 * 4
        for loc, offset, size in ((0, 0, 3), (1, 12, 3), (2, 24, 3)):
            prog.enableAttributeArray(loc)
            prog.setAttributeBuffer(loc, GL_FLOAT, offset, size, stride)
        self.vao.release()
        self.vbo.release()
        return True

    def draw(self, gl) -> None:
        if self.vao is None:
            return
        self.vao.bind()
        gl.glDrawArrays(self.mode, 0, self.count)
        self.vao.release()


def _tri(out: array, a, b, c, n, col) -> None:
    for v in (a, b, c):
        out.extend((v[0], v[1], v[2], n[0], n[1], n[2], col[0], col[1], col[2]))


def make_box(size, center, color) -> Mesh:
    sx, sy, sz = size
    cx, cy, cz = center
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    x0, x1 = cx - hx, cx + hx
    y0, y1 = cy - hy, cy + hy
    z0, z1 = cz - hz, cz + hz
    out = array("f")
    # 每个面：外法线 + 两个三角形
    faces = (
        ((1, 0, 0), ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1))),
        ((-1, 0, 0), ((x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1))),
        ((0, 1, 0), ((x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1))),
        ((0, -1, 0), ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1))),
        ((0, 0, 1), ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))),
        ((0, 0, -1), ((x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0))),
    )
    for n, quad in faces:
        _tri(out, quad[0], quad[1], quad[2], n, color)
        _tri(out, quad[0], quad[2], quad[3], n, color)
    return Mesh(out, len(out) // 9)


def make_cyl(radius: float, length: float, color, seg: int = 20) -> Mesh:
    """沿 +Z 从 0 长到 length 的圆柱。"""
    out = array("f")
    for i in range(seg):
        a0 = 2 * math.pi * i / seg
        a1 = 2 * math.pi * (i + 1) / seg
        p0 = (radius * math.cos(a0), radius * math.sin(a0), 0.0)
        p1 = (radius * math.cos(a1), radius * math.sin(a1), 0.0)
        p2 = (p1[0], p1[1], length)
        p3 = (p0[0], p0[1], length)
        am = (a0 + a1) / 2.0
        n = (math.cos(am), math.sin(am), 0.0)
        _tri(out, p0, p1, p2, n, color)
        _tri(out, p0, p2, p3, n, color)
        _tri(out, (0, 0, 0), p1, p0, (0, 0, -1), color)
        _tri(out, (0, 0, length), p3, p2, (0, 0, 1), color)
    return Mesh(out, len(out) // 9)


def _tri3(out: array, a, b, c, na, nb, nc, col) -> None:
    """三个顶点各带自己的法线（球、胶囊、开口筒要平滑着色）。"""
    for v, n in ((a, na), (b, nb), (c, nc)):
        out.extend((v[0], v[1], v[2], n[0], n[1], n[2], col[0], col[1], col[2]))


def _basis(w):
    """给一个单位轴 w，返回和它正交的两个单位向量。"""
    ref = (0.0, 0.0, 1.0) if abs(w[2]) < 0.9 else (1.0, 0.0, 0.0)
    u = (w[1] * ref[2] - w[2] * ref[1],
         w[2] * ref[0] - w[0] * ref[2],
         w[0] * ref[1] - w[1] * ref[0])
    ln = math.sqrt(u[0] ** 2 + u[1] ** 2 + u[2] ** 2) or 1.0
    u = (u[0] / ln, u[1] / ln, u[2] / ln)
    v = (w[1] * u[2] - w[2] * u[1],
         w[2] * u[0] - w[0] * u[2],
         w[0] * u[1] - w[1] * u[0])
    return u, v


def make_sphere(center, radius: float, color, seg: int = 18, rings: int = 12) -> Mesh:
    cx, cy, cz = center
    out = array("f")
    for i in range(rings):
        t0 = math.pi * i / rings
        t1 = math.pi * (i + 1) / rings
        for j in range(seg):
            p0 = 2 * math.pi * j / seg
            p1 = 2 * math.pi * (j + 1) / seg
            vs, ns = [], []
            for t, p in ((t0, p0), (t0, p1), (t1, p1), (t1, p0)):
                n = (math.sin(t) * math.cos(p), math.sin(t) * math.sin(p), math.cos(t))
                vs.append((cx + n[0] * radius, cy + n[1] * radius, cz + n[2] * radius))
                ns.append(n)
            _tri3(out, vs[0], vs[1], vs[2], ns[0], ns[1], ns[2], color)
            _tri3(out, vs[0], vs[2], vs[3], ns[0], ns[2], ns[3], color)
    return Mesh(out, len(out) // 9)


def make_capsule(a, b, radius: float, color, seg: int = 16, cap_rings: int = 5) -> Mesh:
    """从 a 到 b 的胶囊。按「球扫掠」的参数画，法线在柱面和半球之间自然过渡。"""
    ax = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    length = math.sqrt(ax[0] ** 2 + ax[1] ** 2 + ax[2] ** 2)
    if length < 1e-6:
        return make_sphere(a, radius, color, seg, cap_rings * 2)
    w = (ax[0] / length, ax[1] / length, ax[2] / length)
    u, v = _basis(w)
    m = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0, (a[2] + b[2]) / 2.0)
    h = length / 2.0

    # 母线：b 端半球 → 直筒 → a 端半球，采样成 (轴向偏移, 半径, 法线轴向分量, 法线径向分量)
    prof = []
    for i in range(cap_rings + 1):
        t = (math.pi / 2.0) * i / cap_rings
        prof.append((h + radius * math.cos(t), radius * math.sin(t),
                     math.cos(t), math.sin(t)))
    for i in range(cap_rings + 1):
        t = math.pi / 2.0 + (math.pi / 2.0) * i / cap_rings
        prof.append((-h + radius * math.cos(t), radius * math.sin(t),
                     math.cos(t), math.sin(t)))

    out = array("f")
    for i in range(len(prof) - 1):
        d0, r0, na0, nr0 = prof[i]
        d1, r1, na1, nr1 = prof[i + 1]
        if r0 < 1e-7 and r1 < 1e-7:
            continue
        for j in range(seg):
            p0 = 2 * math.pi * j / seg
            p1 = 2 * math.pi * (j + 1) / seg
            quad, nrm = [], []
            for d, r, na, nr, p in ((d0, r0, na0, nr0, p0), (d0, r0, na0, nr0, p1),
                                    (d1, r1, na1, nr1, p1), (d1, r1, na1, nr1, p0)):
                rad = (u[0] * math.cos(p) + v[0] * math.sin(p),
                       u[1] * math.cos(p) + v[1] * math.sin(p),
                       u[2] * math.cos(p) + v[2] * math.sin(p))
                quad.append((m[0] + w[0] * d + rad[0] * r,
                             m[1] + w[1] * d + rad[1] * r,
                             m[2] + w[2] * d + rad[2] * r))
                nrm.append((rad[0] * nr + w[0] * na,
                            rad[1] * nr + w[1] * na,
                            rad[2] * nr + w[2] * na))
            if r0 < 1e-7:                   # 顶点处退化成一个三角形
                _tri3(out, quad[1], quad[2], quad[3], nrm[1], nrm[2], nrm[3], color)
            elif r1 < 1e-7:
                _tri3(out, quad[0], quad[1], quad[2], nrm[0], nrm[1], nrm[2], color)
            else:
                _tri3(out, quad[0], quad[1], quad[2], nrm[0], nrm[1], nrm[2], color)
                _tri3(out, quad[0], quad[2], quad[3], nrm[0], nrm[2], nrm[3], color)
    return Mesh(out, len(out) // 9)


def make_tube(radius: float, z0: float, z1: float, center_xy, color,
              seg: int = 40) -> Mesh:
    """竖直开口圆柱（没有顶底盖），用来画禁入区。"""
    cx, cy = center_xy
    out = array("f")
    for j in range(seg):
        p0 = 2 * math.pi * j / seg
        p1 = 2 * math.pi * (j + 1) / seg
        v0 = (cx + radius * math.cos(p0), cy + radius * math.sin(p0))
        v1 = (cx + radius * math.cos(p1), cy + radius * math.sin(p1))
        n0 = (math.cos(p0), math.sin(p0), 0.0)
        n1 = (math.cos(p1), math.sin(p1), 0.0)
        quad = ((v0[0], v0[1], z0), (v1[0], v1[1], z0),
                (v1[0], v1[1], z1), (v0[0], v0[1], z1))
        nrm = (n0, n1, n1, n0)
        _tri3(out, quad[0], quad[1], quad[2], nrm[0], nrm[1], nrm[2], color)
        _tri3(out, quad[0], quad[2], quad[3], nrm[0], nrm[2], nrm[3], color)
    return Mesh(out, len(out) // 9)


def make_cage(radius: float, z0: float, z1: float, center_xy, color,
              seg: int = 48, posts: int = 16, thickness: float = 0.012) -> Mesh:
    """禁入区的「笼子」：上下两道圆环 + 竖立柱。

    早先这里画的是半透明圆柱面，半径 0.5 m、高 1.1 m，一铺开就把右半屏染成
    一片粉雾，机械臂和人全糊在里面。改成细线框之后既看得见边界，又不挡视线。
    """
    cx, cy = center_xy
    out = array("f")
    up = (0.0, 0.0, 1.0)
    for j in range(seg):
        a0 = 2 * math.pi * j / seg
        a1 = 2 * math.pi * (j + 1) / seg
        r0, r1 = radius, radius + thickness
        for z in (z0, z1):
            quad = ((cx + r0 * math.cos(a0), cy + r0 * math.sin(a0), z),
                    (cx + r1 * math.cos(a0), cy + r1 * math.sin(a0), z),
                    (cx + r1 * math.cos(a1), cy + r1 * math.sin(a1), z),
                    (cx + r0 * math.cos(a1), cy + r0 * math.sin(a1), z))
            _tri(out, quad[0], quad[1], quad[2], up, color)
            _tri(out, quad[0], quad[2], quad[3], up, color)
    for k in range(posts):
        a = 2 * math.pi * k / posts
        n = (math.cos(a), math.sin(a), 0.0)
        t = (-math.sin(a), math.cos(a), 0.0)
        half_w = thickness * 0.8
        p0 = (cx + radius * n[0] - t[0] * half_w, cy + radius * n[1] - t[1] * half_w)
        p1 = (cx + radius * n[0] + t[0] * half_w, cy + radius * n[1] + t[1] * half_w)
        quad = ((p0[0], p0[1], z0), (p1[0], p1[1], z0),
                (p1[0], p1[1], z1), (p0[0], p0[1], z1))
        _tri(out, quad[0], quad[1], quad[2], n, color)
        _tri(out, quad[0], quad[2], quad[3], n, color)
    return Mesh(out, len(out) // 9)


def merge_meshes(items) -> Mesh:
    out = array("f")
    for m in items:
        out.extend(m.data)
    return Mesh(out, len(out) // 9)


def shift_mesh(m: Mesh, d) -> Mesh:
    """把一段网格整体平移（法线不动）。"""
    out = array("f")
    src = m.data
    for i in range(0, len(src), 9):
        out.append(src[i] + d[0])
        out.append(src[i + 1] + d[1])
        out.append(src[i + 2] + d[2])
        out.extend(src[i + 3:i + 9])
    return Mesh(out, m.count, m.mode)


def make_plane(size: float, z: float, color) -> Mesh:
    h = size / 2.0
    out = array("f")
    n = (0.0, 0.0, 1.0)
    _tri(out, (-h, -h, z), (h, -h, z), (h, h, z), n, color)
    _tri(out, (-h, -h, z), (h, h, z), (-h, h, z), n, color)
    return Mesh(out, 6)


def make_grid(half: float, step: float, z: float, color, axis_color) -> Mesh:
    """地面网格。绕序必须是逆时针（法线朝上），否则着色器按 gl_FrontFacing
    翻一次法线，漫反射就全没了——画面上会变成一条条近黑的重线。"""
    out = array("f")
    n = (0.0, 0.0, 1.0)
    count = int(half / step)
    w = step * 0.012
    for i in range(-count, count + 1):
        v = i * step
        col = axis_color if i == 0 else color
        _tri(out, (v - w, -half, z), (v + w, half, z), (v - w, half, z), n, col)
        _tri(out, (v - w, -half, z), (v + w, -half, z), (v + w, half, z), n, col)
        _tri(out, (-half, v - w, z), (half, v - w, z), (half, v + w, z), n, col)
        _tri(out, (-half, v - w, z), (half, v + w, z), (-half, v + w, z), n, col)
    return Mesh(out, len(out) // 9)


def parse_stl(path: Path, name: str) -> Mesh:
    """二进制 STL → 带顶点色的三角面。"""
    raw = path.read_bytes()
    if len(raw) < 84:
        raise ValueError(f"{path.name} 不是二进制 STL")
    count = struct.unpack_from("<I", raw, 80)[0]
    out = array("f")
    off = 84
    for _ in range(count):
        nx, ny, nz, ax, ay, az, bx, by, bz, cx, cy, cz = struct.unpack_from("<12f", raw, off)
        off += 50
        col = link_color(name, (ax + bx + cx) / 3.0, (ay + by + cy) / 3.0, (az + bz + cz) / 3.0)
        _tri(out, (ax, ay, az), (bx, by, bz), (cx, cy, cz), (nx, ny, nz), col)
    return Mesh(out, len(out) // 9)


# ---------------------------------------------------------------- 正解
def _rpy(r: float, p: float, y: float) -> List[List[float]]:
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr]]


def _mm(a, b):
    return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3)]
            for i in range(3)]


def _mv(a, v):
    return [a[i][0] * v[0] + a[i][1] * v[1] + a[i][2] * v[2] for i in range(3)]


def frames(origins: Sequence[Dict[str, Any]], joints: Sequence[float]):
    """7 个连杆坐标系（URDF 基座系，米）。和 ``kin.frames`` 同一套算法。"""
    R = [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]
    p = [0.0, 0.0, 0.0]
    out = [([0.0, 0.0, 0.0], R)]
    for i in range(6):
        o = origins[i]
        d = _mv(R, o["xyz"])
        p = [p[0] + d[0], p[1] + d[1], p[2] + d[2]]
        R = _mm(R, _rpy(*(o["rpy"])))
        a = math.radians(joints[i] if i < len(joints) else 0.0)
        c, s = math.cos(a), math.sin(a)
        R = _mm(R, [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
        out.append((list(p), R))
    return out


def _cross(a: QVector3D, b: QVector3D) -> QVector3D:
    """向量叉乘。PySide6 的 QVector3D.crossProduct 是静态方法、实例上调不了，
    干脆自己算，省得踩绑定差异。"""
    return QVector3D(a.y() * b.z() - a.z() * b.y(),
                     a.z() * b.x() - a.x() * b.z(),
                     a.x() * b.y() - a.y() * b.x())


def model_matrix(frame) -> QMatrix4x4:
    p, R = frame
    m = QMatrix4x4()
    m.setRow(0, QVector4D(R[0][0], R[0][1], R[0][2], p[0]))
    m.setRow(1, QVector4D(R[1][0], R[1][1], R[1][2], p[1]))
    m.setRow(2, QVector4D(R[2][0], R[2][1], R[2][2], p[2]))
    m.setRow(3, QVector4D(0.0, 0.0, 0.0, 1.0))
    return m


# ---------------------------------------------------------------- 视图
class ArmScene(QOpenGLWidget):
    """三维视口。只负责画：关节角、手 curl、主题由外部推。"""

    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(400, 320)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        self._origins: Optional[List[Dict[str, Any]]] = None
        self._limits: List[Tuple[float, float]] = [(-360.0, 360.0)] * 6
        self._joints: List[float] = [0.0] * 6
        self._curl: List[float] = [0.0] * 5
        self._online = False
        self._enabled = False

        self._gl = None
        self._program: Optional[QOpenGLShaderProgram] = None
        self._locs: Optional[Dict[bytes, int]] = None
        self._cpu_ready = False
        self._gpu_ready = False
        self._error = ""
        self._warn = ""
        self._dark: Optional[bool] = None
        self._statics: List[Mesh] = []
        self._cell: Optional[Dict[str, Any]] = None
        self._props: List[Mesh] = []
        self._keepout: Optional[Mesh] = None
        self._links: List[Mesh] = []
        self._hand: Dict[str, Mesh] = {}

        self._yaw, self._pitch, self._dist, tgt = VIEWS["iso"]
        self._target = QVector3D(*tgt)
        self._drag: Optional[Tuple[QPoint, str]] = None

        self.hud = QLabel(self)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hud.setText("")
        self.hud.hide()

    # ------------------------------------------------------------ 外部接口
    def set_cell(self, cell: Dict[str, Any]) -> None:
        """工位描述（/arm/cell 的 cell）：桌面、障碍物、人、禁入区。"""
        cell = cell or {}
        if cell == self._cell:
            return
        self._cell = cell
        self._build_statics()
        self._gpu_ready = False
        self.update()

    def set_model(self, model: Dict[str, Any]) -> None:
        origins = (model or {}).get("joint_origins") or []
        if len(origins) != 6:
            return
        self._origins = [{"xyz": [float(v) for v in o["xyz"]],
                          "rpy": [float(v) for v in o["rpy"]]} for o in origins]
        lim = model.get("limits") or []
        if len(lim) == 6:
            self._limits = [(float(a), float(b)) for a, b in lim]
        self._links = []
        self._gpu_ready = False
        self.update()

    def limits(self) -> List[Tuple[float, float]]:
        return list(self._limits)

    def set_joints(self, joints: Sequence[float]) -> None:
        q = [float(v) for v in (joints or [])][:6]
        if len(q) < 6:
            return
        if q == self._joints:
            return
        self._joints = q
        self.update()

    def joints(self) -> List[float]:
        return list(self._joints)

    def set_hand(self, curl: Sequence[float]) -> None:
        c = [max(0.0, min(1.0, float(v))) for v in (curl or [])][:5]
        if len(c) < 5:
            c = c + [0.0] * (5 - len(c))
        if c == self._curl:
            return
        self._curl = c
        self.update()

    def set_status(self, online: bool, enabled: bool) -> None:
        self._online = bool(online)
        self._enabled = bool(enabled)
        self.update()

    def set_view(self, name: str) -> None:
        v = VIEWS.get(name) or VIEWS["iso"]
        self._yaw, self._pitch, self._dist = v[0], v[1], v[2]
        self._target = QVector3D(*v[3])
        self.update()

    def reset_view(self) -> None:
        self.set_view("iso")

    def set_hud(self, text: str) -> None:
        self.hud.setText(text)
        self.hud.setVisible(bool(text))
        self._place_hud()

    def error(self) -> str:
        return self._error

    # ------------------------------------------------------------ GL
    def initializeGL(self) -> None:
        try:
            self._gl = self.context().functions()
            self._gl.glEnable(GL_DEPTH_TEST)
            self._gl.glEnable(GL_BLEND)
            self._gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

            prog = QOpenGLShaderProgram(self)
            if not prog.addShaderFromSourceCode(QOpenGLShader.Vertex, VERT):
                raise RuntimeError("顶点着色器编译失败：" + prog.log())
            if not prog.addShaderFromSourceCode(QOpenGLShader.Fragment, FRAG):
                raise RuntimeError("片元着色器编译失败：" + prog.log())
            prog.bindAttributeLocation("aPos", 0)
            prog.bindAttributeLocation("aNrm", 1)
            prog.bindAttributeLocation("aCol", 2)
            if not prog.link():
                raise RuntimeError("着色器链接失败：" + prog.log())
            self._program = prog
            self._locs = None
        except Exception as exc:               # noqa: BLE001 - 没有 GL 就退回占位
            self._error = str(exc)
            self.failed.emit(self._error)

    def resizeGL(self, w: int, h: int) -> None:
        self._place_hud()

    def _place_hud(self) -> None:
        if not self.hud.isVisible():
            return
        self.hud.adjustSize()
        self.hud.move(14, 12)

    UNIFORMS = (b"uEye", b"uKey", b"uFill", b"uAmbient",
                b"uModel", b"uMvp", b"uNrmMat", b"uAlpha")

    def _uniforms(self) -> Dict[bytes, int]:
        # PySide6 6.12 的 name 版 setUniformValue 重载会误判参数类型，
        # 这里统一缓存 location 走整数重载（见测试记录）。
        if self._locs is None and self._program is not None:
            self._locs = {name: self._program.uniformLocation(name) for name in self.UNIFORMS}
        return self._locs or {}

    def _theme(self) -> Dict[str, Any]:
        return THEME[bool(isDarkTheme())]

    def _build_statics(self) -> None:
        th = self._theme()
        cell = self._cell or {}
        tinfo = cell.get("table") or {}
        tw, td, tt = [float(v) for v in (tinfo.get("size") or TABLE)[:3]]
        tc = [float(v) for v in (tinfo.get("center") or (0.0, 0.0, -tt / 2.0))[:3]]
        floor_z = float(cell.get("floor_z", FLOOR_Z))
        leg_h = tc[2] - tt / 2.0 - floor_z

        statics = [
            make_plane(9.0, floor_z, th["floor"]),
            make_grid(2.4, 0.12, floor_z + 0.002, th["grid"], th["axis"]),
            make_box((tw, td, tt), tuple(tc), th["table"]),
        ]
        # 桌腿：从地面到桌面下沿（臂装在桌面上，桌面就是 z=0）
        for sx in (-1, 1):
            for sy in (-1, 1):
                statics.append(make_box(
                    (0.05, 0.05, leg_h),
                    (tc[0] + sx * (tw / 2 - 0.08), tc[1] + sy * (td / 2 - 0.08),
                     floor_z + leg_h / 2.0),
                    th["leg"]))
        self._statics = statics

        # ---- 工位配件：相机立柱、料盒、防护栏、操作员（数据来自 /arm/cell）
        props: List[Mesh] = []
        for ob in (cell.get("obstacles") or []):
            kind = ob.get("type")
            if kind == "box" and ob.get("size") and ob.get("center"):
                col = th["crate"] if ob.get("name") == "料盒" else th["panel"]
                props.append(make_box([float(v) for v in ob["size"]],
                                      [float(v) for v in ob["center"]], col))
            elif kind == "cylinder" and ob.get("base"):
                props.append(shift_mesh(
                    make_cyl(float(ob.get("radius") or 0.03),
                             float(ob.get("height") or 0.4), th["leg"], 20),
                    [float(v) for v in ob["base"]]))

        human = cell.get("human") or {}
        caps = [c for c in (human.get("capsules") or []) if len(c) >= 3]
        for cap in caps:
            props.append(make_capsule(cap[0], cap[1], float(cap[2]),
                                      th["human"], 14, 4))
        self._keepout = None
        if caps:
            head = caps[2] if len(caps) > 2 else caps[0]
            hx = (float(head[0][0]) + float(head[1][0])) / 2.0
            hy = (float(head[0][1]) + float(head[1][1])) / 2.0
            hz = (float(head[0][2]) + float(head[1][2])) / 2.0
            props.append(make_sphere((hx, hy, hz), 0.105, th["head"], 20, 14))
            # 禁入区：绕人一圈，画在最后半透明叠一层
            radius = float(human.get("keepout_radius") or 0.5)
            # 只在地面画一圈红线。带立柱的"笼子"在近处会被看成一片竖划痕，
            # 站在相机这一侧时尤其明显；地面圈足够表达禁入半径，也不挡视线。
            self._keepout = make_cage(radius, floor_z + 0.004, floor_z + 0.016,
                                      (float(caps[0][0][0]), float(caps[0][0][1])),
                                      th["keepout"], 64, 0, 0.024)

        self._props = [merge_meshes(props)] if props else []
        self._dark = bool(isDarkTheme())

    def _ensure_cpu(self) -> None:
        if self._cpu_ready:
            return
        self._cpu_ready = True
        self._build_statics()

        # 灵巧手零件（Link6 局部坐标，+Z 朝法兰外侧）
        self._hand = {
            "flange": make_cyl(0.036, 0.008, COL_STEEL, 28),
            "wrist": make_cyl(0.031, 0.036, COL_DARK, 24),
            "palm": make_box((0.072, 0.034, 0.048), (0.0, 0.0, 0.0), COL_WHITE),
            "back": make_box((0.058, 0.010, 0.038), (0.0, 0.0, 0.0), COL_DARK),
            "seg": make_box((0.016, 0.012, 1.0), (0.0, 0.0, 0.5), COL_STEEL),
            "joint": make_box((0.017, 0.013, 0.009), (0.0, 0.0, 0.0), COL_DARK),
            "thumb1": make_box((0.016, 0.014, 1.0), (0.0, 0.0, 0.5), COL_WHITE),
            "thumb2": make_box((0.014, 0.012, 1.0), (0.0, 0.0, 0.5), COL_STEEL),
        }

    def _ensure_gpu(self) -> None:
        if self._gpu_ready or self._program is None:
            return
        for m in self._statics:
            m.upload(self._gl, self._program)
        for m in self._props:
            m.upload(self._gl, self._program)
        if self._keepout is not None:
            self._keepout.upload(self._gl, self._program)
        for m in self._hand.values():
            m.upload(self._gl, self._program)
        if self._origins:
            if not self._links:
                self._links = self._load_links()
            for m in self._links:
                m.upload(self._gl, self._program)
        self._gpu_ready = True

    def _load_links(self) -> List[Mesh]:
        out: List[Mesh] = []
        for name in LINK_FILES:
            path = NOVA_DIR / f"{name}.STL"
            try:
                out.append(parse_stl(path, name))
            except Exception as exc:           # noqa: BLE001 - 缺文件就少画一段
                self._warn = f"读不到 {name}.STL：{exc}"
        return out

    # ------------------------------------------------------------ 绘制
    def paintGL(self) -> None:
        if self._error or self._program is None:
            return
        gl = self._gl
        th = self._theme()
        gl.glClearColor(*th["bg"], 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        try:
            self._ensure_cpu()
            if self._dark != bool(isDarkTheme()):
                self._build_statics()          # 换主题：场景配件换色，重传一次
                self._gpu_ready = False
            self._ensure_gpu()
            self._draw(th)
        except Exception as exc:               # noqa: BLE001
            self._error = str(exc)
            self.failed.emit(self._error)

    def _camera(self):
        yaw = math.radians(self._yaw)
        pitch = math.radians(self._pitch)
        d = QVector3D(math.cos(pitch) * math.cos(yaw),
                      math.cos(pitch) * math.sin(yaw),
                      math.sin(pitch))
        eye = self._target + d * self._dist
        view = QMatrix4x4()
        view.lookAt(eye, self._target, QVector3D(0.0, 0.0, 1.0))
        proj = QMatrix4x4()
        w = max(1, self.width())
        h = max(1, self.height())
        proj.perspective(38.0, w / h, 0.02, 30.0)
        return eye, view, proj

    def _draw(self, th: Dict[str, Any]) -> None:
        # 注意：PySide6 6.12 的 QOpenGLShaderProgram.setUniformValue 两个重载都会
        # 触发 GL_INVALID_OPERATION（uniform 根本没写进去，画面全空），所以这里
        # 一律走原始 GL 调用，program 只用来编译/链接/配顶点属性。
        gl = self._gl
        prog = self._program
        prog.bind()
        gl.glUseProgram(prog.programId())
        loc = self._uniforms()
        eye, view, proj = self._camera()
        gl.glUniform3f(loc[b"uEye"], eye.x(), eye.y(), eye.z())
        gl.glUniform3f(loc[b"uKey"], -0.45, -0.62, 0.75)
        gl.glUniform3f(loc[b"uFill"], 0.72, 0.46, 0.22)
        gl.glUniform1f(loc[b"uAmbient"], float(th["ambient"]))

        def draw(mesh: Mesh, model: QMatrix4x4, alpha: float = 1.0) -> None:
            mvp = proj * view * model
            gl.glUniformMatrix4fv(loc[b"uModel"], 1, 0, [float(v) for v in model.data()])
            gl.glUniformMatrix4fv(loc[b"uMvp"], 1, 0, [float(v) for v in mvp.data()])
            gl.glUniformMatrix3fv(loc[b"uNrmMat"], 1, 0,
                                  [float(v) for v in model.normalMatrix().data()])
            gl.glUniform1f(loc[b"uAlpha"], float(alpha))
            mesh.draw(gl)

        ident = QMatrix4x4()
        for m in self._statics:
            draw(m, ident)
        for m in self._props:                 # 相机立柱、料盒、护栏、操作员
            draw(m, ident)

        if self._origins:
            fr_all = frames(self._origins, self._joints)
            for i, mesh in enumerate(self._links):
                draw(mesh, model_matrix(fr_all[i]))
            self._draw_hand(model_matrix(fr_all[6]), draw)

        if self._keepout is not None:         # 禁入区线框最后叠上去，不写深度
            gl.glDepthMask(False)
            draw(self._keepout, QMatrix4x4(), 0.42)
            gl.glDepthMask(True)
        gl.glUseProgram(0)
        prog.release()

    def _draw_hand(self, base: QMatrix4x4, draw) -> None:
        if not self._hand:
            return
        h = self._hand
        m = QMatrix4x4(base)
        draw(h["flange"], m)
        m2 = QMatrix4x4(base)
        m2.translate(0.0, 0.0, 0.008)
        draw(h["wrist"], m2)
        m3 = QMatrix4x4(base)
        m3.translate(0.0, 0.0, 0.084)
        draw(h["palm"], m3)
        m4 = QMatrix4x4(base)
        m4.translate(0.0, -0.019, 0.082)
        draw(h["back"], m4)

        xs = (-0.027, -0.009, 0.009, 0.027)
        for i, x in enumerate(xs):
            c = self._curl[i] if i < len(self._curl) else 0.0
            m = QMatrix4x4(base)
            m.translate(x, 0.0, 0.106)
            draw(h["joint"], m)
            a1 = 14.0 + 58.0 * c
            a2 = 8.0 + 62.0 * c
            a3 = 6.0 + 48.0 * c
            for k, (ang, ln) in enumerate(((a1, 0.030), (a2, 0.024), (a3, 0.019))):
                m.rotate(ang, 1.0, 0.0, 0.0)
                if k:
                    draw(h["joint"], m)
                seg = QMatrix4x4(m)
                seg.scale(1.0, 0.9 if k else 1.0, ln)
                draw(h["seg"], seg)
                m.translate(0.0, 0.0, ln)

        # 拇指：掌侧斜着出去，两节
        ct = self._curl[4] if len(self._curl) > 4 else 0.0
        t = QMatrix4x4(base)
        t.translate(-0.040, 0.004, 0.070)
        t.rotate(-28.0, 0.0, 1.0, 0.0)
        t.rotate(30.0, 1.0, 0.0, 0.0)
        draw(h["joint"], t)
        for k, (ang, ln, key) in enumerate(((18.0 + 52.0 * ct, 0.031, "thumb1"),
                                           (10.0 + 55.0 * ct, 0.026, "thumb2"))):
            t.rotate(ang, 1.0, 0.0, 0.0)
            if k:
                draw(h["joint"], t)
            seg = QMatrix4x4(t)
            seg.scale(1.0, 1.0, ln)
            draw(h[key], seg)
            t.translate(0.0, 0.0, ln)

    # ------------------------------------------------------------ 交互
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = (e.position().toPoint(), "orbit")
        elif e.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._drag = (e.position().toPoint(), "pan")

    def mouseMoveEvent(self, e) -> None:
        if not self._drag:
            return
        start, kind = self._drag
        pos = e.position().toPoint()
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        if kind == "orbit":
            self._yaw -= dx * 0.42
            self._pitch = max(-8.0, min(86.0, self._pitch + dy * 0.35))
        else:
            # PySide6 的 QVector3D 没有 cross()（那是 Qt 6.x C++ 的新名字），
            # 只有 crossProduct()；写成 cross 会每帧抛 AttributeError，右键就"不能平移"。
            yaw = math.radians(self._yaw)
            pitch = math.radians(self._pitch)
            fwd = QVector3D(-math.cos(pitch) * math.cos(yaw),
                            -math.cos(pitch) * math.sin(yaw),
                            -math.sin(pitch)).normalized()
            right = _cross(fwd, QVector3D(0.0, 0.0, 1.0)).normalized()
            up = _cross(right, fwd)
            k = self._dist * 0.0011
            self._target = self._target - right * (dx * k) + up * (dy * k)
        self._drag = (pos, kind)
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        self._drag = None

    def mouseDoubleClickEvent(self, e) -> None:
        self.reset_view()

    def wheelEvent(self, e) -> None:
        steps = e.angleDelta().y() / 120.0
        self._dist = max(0.55, min(6.5, self._dist * (0.90 ** steps)))
        self.update()
