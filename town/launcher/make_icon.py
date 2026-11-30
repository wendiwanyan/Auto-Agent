#!/usr/bin/env python3
"""画 AI小镇 的图标，打包成桌面图标和网页图标。

画的是暮色里一座浮空的等轴测小岛，和小镇里的样子一致：方形地台、土层侧面、亮黄虚线的传送带。
岛中间是发青光的分拣中心，传送带把货送到钟楼、工厂和住家；背后远远飘着项目岛和电厂岛。

改了设计才需要跑（在 Auto-Agent 根目录）：
  python3 town/launcher/make_icon.py
写出 town/launcher/ 下的 icon.svg（大图）、icon-small.svg（16、32 像素用的简化版）、icon-1024.png（预览）
和 AppIcon.icns（桌面图标），并把网页图标换进 town/static/index.html 和 guide.html。
要用 rsvg-convert（brew install librsvg）和系统自带的 iconutil。
"""

import base64
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGES = [HERE.parent / "static" / "index.html", HERE.parent / "static" / "guide.html"]

C30 = math.cos(math.radians(30))
VIEW = (1.0, 1.0, 1.0)  # 等轴测里沿 (1,1,1) 的点投到同一处，所以这就是朝向观众的方向


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


LIGHT = _unit((0.25, 0.45, 0.65))  # 光从左前上方来：顶面亮度 1.0、左侧面（+y）0.8、右侧面（+x）0.6


def _rgb(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in rgb)


def shade(c, k):
    return _hex(tuple(v * k for v in _rgb(c)))


def mix(a, b, t):
    return _hex(tuple(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))))


class Iso:
    """等轴测投影：格点 (x, y, z) → 画布坐标。x 往右下，y 往左下，z 往上。haze 把颜色往天色里混，远处的岛用。"""

    def __init__(self, cx, cy, s, haze=0.0, haze_color="#6b74b8"):
        self.cx, self.cy, self.s = cx, cy, s
        self.haze, self.haze_color = haze, haze_color

    def p(self, x, y, z=0.0):
        return self.cx + (x - y) * self.s * C30, self.cy + (x + y) * self.s * 0.5 - z * self.s

    def pts(self, ps):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in (self.p(*q) for q in ps))

    def col(self, c):
        return mix(c, self.haze_color, self.haze) if self.haze else c

    def ell(self, x, y, z, r):
        """水平圆投影成的椭圆：中心和两个半轴（轴和画布对齐）。"""
        sx, sy = self.p(x, y, z)
        return sx, sy, r * self.s * C30 * math.sqrt(2), r * self.s * 0.5 * math.sqrt(2)


class Canvas:
    def __init__(self):
        self.defs, self.body, self._n = [], [], 0

    def add(self, *items):
        for item in items:
            if isinstance(item, (list, tuple)):
                self.add(*item)
            else:
                self.body.append(item)

    def gradient(self, stops, x1=0, y1=0, x2=0, y2=1, radial=None, user=False):
        self._n += 1
        gid = f"g{self._n}"
        body = "".join(f'<stop offset="{s[0]}" stop-color="{s[1]}"'
                       + (f' stop-opacity="{s[2]}"' if len(s) > 2 else "") + "/>" for s in stops)
        units = ' gradientUnits="userSpaceOnUse"' if user else ""
        if radial:
            cx, cy, r = radial
            self.defs.append(f'<radialGradient id="{gid}" cx="{cx}" cy="{cy}" r="{r}"{units}>{body}</radialGradient>')
        else:
            self.defs.append(f'<linearGradient id="{gid}" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}"{units}>{body}'
                             "</linearGradient>")
        return f"url(#{gid})"

    def svg(self):
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">\n'
                "<defs>\n" + "\n".join(self.defs) + "\n</defs>\n" + "\n".join(self.body) + "\n</svg>\n")


FILTERS = [
    '<filter id="glow" filterUnits="userSpaceOnUse" x="0" y="0" width="1024" height="1024">'
    '<feGaussianBlur stdDeviation="7" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="b"/>'
    '<feMergeNode in="SourceGraphic"/></feMerge></filter>',
    '<filter id="glow-s" filterUnits="userSpaceOnUse" x="0" y="0" width="1024" height="1024">'
    '<feGaussianBlur stdDeviation="3" result="b"/><feMerge><feMergeNode in="b"/>'
    '<feMergeNode in="SourceGraphic"/></feMerge></filter>',
    '<filter id="soft" filterUnits="userSpaceOnUse" x="0" y="0" width="1024" height="1024">'
    '<feGaussianBlur stdDeviation="14"/></filter>',
]


def squircle(cx=512.0, cy=512.0, a=412.0, n=5.0, steps=720):
    """macOS 图标的圆角方块（指数 5 的超椭圆，和 1024 画布、824 主体的官方模板基本重合）。"""
    pts = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        pts.append(f"{cx + a * math.copysign(abs(c) ** (2 / n), c):.2f},"
                   f"{cy + a * math.copysign(abs(s) ** (2 / n), s):.2f}")
    return "M" + " L".join(pts) + " Z"


# ---------- 积木 ----------

def _newell(pts):
    nx = ny = nz = 0.0
    for i, (x1, y1, z1) in enumerate(pts):
        x2, y2, z2 = pts[(i + 1) % len(pts)]
        nx += (y1 - y2) * (z1 + z2)
        ny += (z1 - z2) * (x1 + x2)
        nz += (x1 - x2) * (y1 + y2)
    return nx, ny, nz


def lit(c, normal):
    n = _unit(normal)
    if _dot(n, VIEW) < 0:  # 取朝观众的那一面
        n = tuple(-v for v in n)
    return shade(c, min(1.15, 0.35 + 0.829 * max(0.0, _dot(n, LIGHT))))


def poly(iso, pts, fill, extra=""):
    # 描一圈同色细边，免得相邻的面之间露出抗锯齿的缝
    return (f'<polygon points="{iso.pts(pts)}" fill="{fill}" stroke="{fill}" stroke-width="0.8" '
            f'stroke-linejoin="round"{extra}/>')


def face(iso, pts, c, extra=""):
    return poly(iso, pts, lit(iso.col(c), _newell(pts)), extra)


def box(iso, x0, y0, z0, w, d, h, top, side=None):
    side = side or top
    x1, y1, z1 = x0 + w, y0 + d, z0 + h
    return [face(iso, [(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)], side),
            face(iso, [(x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1)], side),
            face(iso, [(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], top)]


def pane(iso, axis, c, u0, u1, z0, z1, fill, extra=""):
    """竖直面上的一块矩形（窗户）。axis="x"：贴在 x=c 的右侧面上，u 是 y；axis="y"：贴在 y=c 的左侧面上，u 是 x。"""
    if axis == "x":
        q = [(c, u0, z0), (c, u1, z0), (c, u1, z1), (c, u0, z1)]
    else:
        q = [(u0, c, z0), (u1, c, z0), (u1, c, z1), (u0, c, z1)]
    return f'<polygon points="{iso.pts(q)}" fill="{iso.col(fill)}"{extra}/>'


def on_face(iso, axis, c, u, z):
    return (c, u, z) if axis == "x" else (u, c, z)


def ring(iso, x, y, z, r, color, width, half=None, glow="glow-s", extra=""):
    """水平的光环。half="back" 只画后半圈（在物体后面），"front" 只画前半圈。"""
    sx, sy, rx, ry = iso.ell(x, y, z, r)
    back = f"M{sx - rx:.1f},{sy:.1f} A{rx:.1f},{ry:.1f} 0 0 1 {sx + rx:.1f},{sy:.1f}"
    front = f"M{sx - rx:.1f},{sy:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {sx + rx:.1f},{sy:.1f}"
    d = {"back": back, "front": front}.get(half, back + " " + front[front.index("A"):])
    if half is None:
        d = (f"M{sx - rx:.1f},{sy:.1f} A{rx:.1f},{ry:.1f} 0 1 1 {sx + rx:.1f},{sy:.1f} "
             f"A{rx:.1f},{ry:.1f} 0 1 1 {sx - rx:.1f},{sy:.1f} Z")
    flt = f' filter="url(#{glow})"' if glow else ""
    return (f'<path d="{d}" fill="none" stroke="{iso.col(color)}" stroke-width="{width}" '
            f'stroke-linecap="round"{flt}{extra}/>')


def cylinder(cv, iso, x, y, z0, h, r, light, dark, top):
    sx, sb, rx, ry = iso.ell(x, y, z0, r)
    st = sb - h * iso.s
    light, dark, top = iso.col(light), iso.col(dark), iso.col(top)
    grad = cv.gradient([(0, light), (0.45, mix(light, dark, 0.35)), (1, dark)], 0, 0, 1, 0)
    side = (f'<path d="M{sx - rx:.1f},{st:.1f} L{sx - rx:.1f},{sb:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {sx + rx:.1f},{sb:.1f} '
            f'L{sx + rx:.1f},{st:.1f} A{rx:.1f},{ry:.1f} 0 0 1 {sx - rx:.1f},{st:.1f} Z" fill="{grad}"/>')
    cap = f'<ellipse cx="{sx:.1f}" cy="{st:.1f}" rx="{rx:.1f}" ry="{ry:.1f}" fill="{top}"/>'
    return [side, cap]


def cone(iso, x, y, z0, r, h, c):
    """低多边形的锥（树冠）：左半边迎光，右半边背光。"""
    sx, sy, rx, ry = iso.ell(x, y, z0, r)
    ax, ay = iso.p(x, y, z0 + h)
    c = iso.col(c)
    return [f'<path d="M{ax:.1f},{ay:.1f} L{sx - rx:.1f},{sy:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {sx:.1f},{sy + ry:.1f} Z" '
            f'fill="{shade(c, 1.06)}"/>',
            f'<path d="M{ax:.1f},{ay:.1f} L{sx:.1f},{sy + ry:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {sx + rx:.1f},{sy:.1f} Z" '
            f'fill="{shade(c, 0.7)}"/>']


def tree(iso, x, y, k=1.0, c="#4e9b58"):
    out = box(iso, x - 0.05 * k, y - 0.05 * k, 0, 0.1 * k, 0.1 * k, 0.24 * k, "#7a5236")
    out += cone(iso, x, y, 0.18 * k, 0.34 * k, 0.58 * k, c)
    out += cone(iso, x, y, 0.5 * k, 0.25 * k, 0.48 * k, shade(c, 1.08))
    return out


def belt(iso, path, w=0.34, z=0.05, base="#2a2f41", dash="#ffc65a"):
    """沿格线走的传送带（每段平行于 x 或 y 轴），和小镇里一样：深色带面，中间一条发光的黄色虚线。"""
    hw = w / 2
    segs = []
    for (xa, ya), (xb, yb) in zip(path, path[1:]):
        x0, x1 = sorted((xa, xb))
        y0, y1 = sorted((ya, yb))
        segs.append((x0 - hw, x1 + hw, y0 - hw, y1 + hw))  # 两端各伸出半个带宽，拐角正好补齐
    base = iso.col(base)
    out = []
    for x0, x1, y0, y1 in segs:
        out.append(poly(iso, [(x0, y1, 0), (x1, y1, 0), (x1, y1, z), (x0, y1, z)], shade(base, 0.85)))
        out.append(poly(iso, [(x1, y0, 0), (x1, y1, 0), (x1, y1, z), (x1, y0, z)], shade(base, 0.7)))
    for x0, x1, y0, y1 in segs:
        out.append(poly(iso, [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)], base))
    d = "M" + " L".join(f"{sx:.1f},{sy:.1f}" for sx, sy in (iso.p(x, y, z) for x, y in path))
    s = iso.s
    out.append(f'<path d="{d}" fill="none" stroke="{iso.col(dash)}" stroke-width="{0.075 * s:.1f}" '
               f'stroke-dasharray="{0.16 * s:.1f} {0.13 * s:.1f}" stroke-linecap="round" stroke-linejoin="round" '
               'filter="url(#glow-s)"/>')
    return out


def crate(iso, x, y, color, z=0.05, k=0.22):
    out = box(iso, x - k / 2, y - k / 2, z, k, k, k * 0.9, color)
    return out


def slab(iso, a, t, grass="#8ccb6e", earth="#a9744b"):
    """方形地台：草皮顶面，带一道草沿和土层线的侧面。"""
    out = []
    lip = 0.13
    for side in ("x", "y"):
        if side == "x":
            q = lambda z0, z1: [(a, -a, z0), (a, a, z0), (a, a, z1), (a, -a, z1)]
        else:
            q = lambda z0, z1: [(-a, a, z0), (a, a, z0), (a, a, z1), (-a, a, z1)]
        out.append(face(iso, q(-t, -lip), earth))
        out.append(face(iso, q(-lip, 0), shade(grass, 0.86)))
        z = -t * 0.58  # 一道深色土层线
        p0, p1 = (q(z, z)[0], q(z, z)[1])
        (x0, y0), (x1, y1) = iso.p(*p0), iso.p(*p1)
        out.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" '
                   f'stroke="{shade(iso.col(earth), 0.72 if side == "y" else 0.55)}" stroke-width="{0.05 * iso.s:.1f}"/>')
    out.append(face(iso, [(-a, -a, 0), (a, -a, 0), (a, a, 0), (-a, a, 0)], grass))
    return out


def rock_tip(a, z_top, depth):
    return 0.22 * a, 0.22 * a, z_top - depth


def rock(iso, a, z_top, depth, rng, c="#9a776d", detail=16):
    """地台下面倒挂的低多边形岩石。只画朝向观众的面，按远近排序。"""
    def square_r(t):
        return a / max(abs(math.cos(t)), abs(math.sin(t)))

    angles = [2 * math.pi * i / detail for i in range(detail)]
    ox, oy = 0.18 * a, 0.18 * a  # 尖朝前偏一点，正面能看到更多面
    rings = [[(square_r(t) * math.cos(t), square_r(t) * math.sin(t), z_top) for t in angles]]
    for frac, scale in ((0.36, 0.74), (0.7, 0.42)):
        z = z_top - depth * frac
        ring_pts = []
        for t in angles:
            r = square_r(t) * scale * (0.9 + 0.2 * rng.random()) if scale > 0.6 else a * scale * (0.85 + 0.3 * rng.random())
            ring_pts.append((ox * frac + r * math.cos(t), oy * frac + r * math.sin(t), z + 0.15 * (rng.random() - 0.5)))
        rings.append(ring_pts)
    tip = rock_tip(a, z_top, depth)
    tris = []
    for r0, r1 in zip(rings, rings[1:]):
        for i in range(detail):
            j = (i + 1) % detail
            tris.append([r0[i], r0[j], r1[j]])
            tris.append([r0[i], r1[j], r1[i]])
    for i in range(detail):
        tris.append([rings[-1][i], rings[-1][(i + 1) % detail], tip])
    out = []
    for tri in tris:
        n = _newell(tri)
        cxm = sum(p[0] for p in tri) / 3
        cym = sum(p[1] for p in tri) / 3
        if n[0] * (cxm - ox * 0.5) + n[1] * (cym - oy * 0.5) < 0:
            n = tuple(-v for v in n)
        if _dot(n, VIEW) <= 0:
            continue
        depth_key = sum(_dot(p, VIEW) for p in tri) / 3
        base = shade(iso.col(c), 0.92 + 0.16 * rng.random())
        k = min(1.1, 0.5 + 0.7 * max(0.0, _dot(_unit(n), LIGHT)))
        out.append((depth_key, poly(iso, tri, shade(base, k))))
    out.sort(key=lambda item: item[0])
    return [svg for _, svg in out]


# ---------- 建筑 ----------

def hub(cv, iso):
    """分拣中心：两层白色圆台，底层顶上一圈青色光环，中间一颗发光的核，顶上天线闪着信号。"""
    out = cylinder(cv, iso, 0, 0, 0, 0.26, 1.0, "#f3f6fa", "#9eadc2", "#f6f9fc")
    out.append(ring(iso, 0, 0, 0.262, 0.88, "#62f2ff", 0.11 * iso.s, glow="glow"))
    out += cylinder(cv, iso, 0, 0, 0.26, 0.44, 0.62, "#ffffff", "#b3c1d3", "#eef3f8")
    sx, sy, rx, ry = iso.ell(0, 0, 0.47, 0.62)
    out.append(f'<path d="M{sx - rx * 0.97:.1f},{sy + ry * 0.2:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {sx + rx * 0.97:.1f},'
               f'{sy + ry * 0.2:.1f}" fill="none" stroke="#86f5ff" stroke-width="{0.09 * iso.s:.1f}" '
               f'stroke-dasharray="{0.17 * iso.s:.1f} {0.11 * iso.s:.1f}" filter="url(#glow-s)"/>')
    cx, cy = iso.p(0, 0, 0.98)
    r = 0.3 * iso.s
    halo = cv.gradient([(0, "#9ff8ff", 0.75), (0.45, "#3fd8f0", 0.32), (1, "#3fd8f0", 0)],
                       radial=(f"{cx:.1f}", f"{cy:.1f}", f"{r * 3.2:.1f}"), user=True)
    out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 3.2:.1f}" fill="{halo}"/>')
    core = cv.gradient([(0, "#ffffff"), (0.35, "#c9fbff"), (0.8, "#4fdcf2"), (1, "#1aa9cc")],
                       radial=(f"{cx - r * 0.3:.1f}", f"{cy - r * 0.35:.1f}", f"{r * 1.25:.1f}"), user=True)
    out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{core}"/>')
    tx, ty = iso.p(0, 0, 1.62)
    out.append(f'<line x1="{cx:.1f}" y1="{cy - r:.1f}" x2="{tx:.1f}" y2="{ty:.1f}" stroke="#dfe7f2" '
               f'stroke-width="{0.055 * iso.s:.1f}" stroke-linecap="round"/>')
    out.append(f'<circle cx="{tx:.1f}" cy="{ty:.1f}" r="{0.1 * iso.s:.1f}" fill="#ffffff" filter="url(#glow)"/>')
    return out


def clock_tower(iso, x0, y0):
    """钟楼：砖红塔身、青色尖顶、两面钟，塔脚套着黄、青两圈光环（小镇里定时任务的钟楼）。"""
    w, h = 0.8, 2.2
    x1, y1 = x0 + w, y0 + w
    xm, ym = x0 + w / 2, y0 + w / 2
    s = iso.s
    out = [ring(iso, xm, ym, 0.3, 0.74, "#ffc65a", 0.07 * s, "back"),
           ring(iso, xm, ym, 0.62, 0.84, "#62f2ff", 0.06 * s, "back")]
    out += box(iso, x0, y0, 0, w, w, h, "#d77b57", "#c86a4a")
    ov = 0.1
    out += box(iso, x0 - ov, y0 - ov, h - 0.1, w + 2 * ov, w + 2 * ov, 0.12, "#f1e2c4")
    apex = (xm, ym, h + 0.95)
    e = [(x0 - ov, y0 - ov, h + 0.02), (x1 + ov, y0 - ov, h + 0.02), (x1 + ov, y1 + ov, h + 0.02),
         (x0 - ov, y1 + ov, h + 0.02)]
    out.append(face(iso, [e[3], e[2], apex], "#2f7f86"))
    out.append(face(iso, [e[1], e[2], apex], "#2f7f86"))
    zc = h - 0.5
    for axis, c in (("y", y1), ("x", x1)):
        disc = [on_face(iso, axis, c, (xm if axis == "y" else ym) + 0.27 * math.cos(t), zc + 0.27 * math.sin(t))
                for t in (2 * math.pi * i / 32 for i in range(32))]
        out.append(f'<polygon points="{iso.pts(disc)}" fill="#fff5de" stroke="#6b3f2a" stroke-width="{0.04 * s:.1f}"/>')
        u = xm if axis == "y" else ym
        hx, hy = iso.p(*on_face(iso, axis, c, u, zc))
        ax_, ay_ = iso.p(*on_face(iso, axis, c, u, zc + 0.19))
        bx_, by_ = iso.p(*on_face(iso, axis, c, u + 0.13, zc - 0.05))
        out.append(f'<polyline points="{ax_:.1f},{ay_:.1f} {hx:.1f},{hy:.1f} {bx_:.1f},{by_:.1f}" fill="none" '
                   f'stroke="#3b2a22" stroke-width="{0.045 * s:.1f}" stroke-linecap="round" stroke-linejoin="round"/>')
    for axis, c, u0 in (("y", y1, x0), ("x", x1, y0)):
        for k in range(2):
            out.append(pane(iso, axis, c, u0 + 0.2 + k * 0.26, u0 + 0.36 + k * 0.26, 0.55, 0.85, "#ffd27a",
                            ' filter="url(#glow-s)"'))
    out += [ring(iso, xm, ym, 0.3, 0.74, "#ffc65a", 0.07 * s, "front"),
            ring(iso, xm, ym, 0.62, 0.84, "#62f2ff", 0.06 * s, "front")]
    return out


def factory(cv, iso, x0, y0, w, d, h, teeth=3):
    """锯齿屋顶的工厂（小镇网页图标里的那个剪影），朝右的天窗亮着暖光，后面一根冒烟的烟囱。"""
    s = iso.s
    out = cylinder(cv, iso, x0 + 0.3, y0 + 0.25, 0, h + 0.95, 0.13, "#c9bfb2", "#8d8379", "#5b524b")
    cx, cy = iso.p(x0 + 0.3, y0 + 0.25, h + 1.1)
    for dx, dy, r, op in ((0, 0, 0.17, 0.85), (0.16, -0.2, 0.22, 0.7), (0.38, -0.42, 0.27, 0.5)):
        out.append(f'<circle cx="{cx + dx * s:.1f}" cy="{cy + dy * s:.1f}" r="{r * s:.1f}" fill="{iso.col("#e9e6f2")}" '
                   f'opacity="{op}"/>')
    out += box(iso, x0, y0, 0, w, d, h, "#efe4d0", "#e6d8c0")
    t, th = w / teeth, 0.4
    for i in range(teeth):
        a = x0 + i * t
        out.append(face(iso, [(a, y0, h), (a + t, y0, h + th), (a + t, y0 + d, h + th), (a, y0 + d, h)], "#6c7d98"))
        glass = [(a + t, y0, h), (a + t, y0 + d, h), (a + t, y0 + d, h + th), (a + t, y0, h + th)]
        out.append(f'<polygon points="{iso.pts(glass)}" fill="{iso.col("#ffcf6a")}" filter="url(#glow-s)"/>')
        out.append(face(iso, [(a, y0 + d, h), (a + t, y0 + d, h), (a + t, y0 + d, h + th)], "#e6d8c0"))
    for k in range(4):
        u = x0 + 0.14 + k * (w - 0.2) / 4
        out.append(pane(iso, "y", y0 + d, u, u + 0.2, 0.22, 0.5, "#ffd27a", ' filter="url(#glow-s)"'))
    out.append(pane(iso, "x", x0 + w, y0 + 0.25, y0 + d - 0.25, 0, 0.42, "#3b3f52"))
    return out


def house(iso, x0, y0, w, d, h, wall, roof, ridge="x"):
    s = iso.s
    out = box(iso, x0, y0, 0, w, d, h, wall)
    x1, y1, rh = x0 + w, y0 + d, 0.42 * min(w, d) + 0.1
    if ridge == "x":
        ym = y0 + d / 2
        out.append(face(iso, [(x0, y0, h), (x1, y0, h), (x1, ym, h + rh), (x0, ym, h + rh)], roof))
        out.append(face(iso, [(x1, y0, h), (x1, y1, h), (x1, ym, h + rh)], wall))
        out.append(face(iso, [(x0, y1, h), (x1, y1, h), (x1, ym, h + rh), (x0, ym, h + rh)], roof))
        out.append(pane(iso, "y", y1, x0 + 0.14, x0 + 0.3, 0.16, 0.36, "#ffd27a", ' filter="url(#glow-s)"'))
        out.append(pane(iso, "y", y1, x1 - 0.3, x1 - 0.14, 0.16, 0.36, "#ffd27a", ' filter="url(#glow-s)"'))
        out.append(pane(iso, "x", x1, y0 + d / 2 - 0.08, y0 + d / 2 + 0.08, 0.14, 0.34, "#ffd27a",
                        ' filter="url(#glow-s)"'))
    else:
        xm = x0 + w / 2
        out.append(face(iso, [(x0, y0, h), (x0, y1, h), (xm, y1, h + rh), (xm, y0, h + rh)], roof))
        out.append(face(iso, [(x1, y0, h), (x1, y1, h), (xm, y1, h + rh), (xm, y0, h + rh)], roof))
        out.append(face(iso, [(x0, y1, h), (x1, y1, h), (xm, y1, h + rh)], wall))
        out.append(pane(iso, "y", y1, xm - 0.08, xm + 0.08, 0.14, 0.34, "#ffd27a", ' filter="url(#glow-s)"'))
        out.append(pane(iso, "x", x1, y0 + 0.14, y0 + 0.3, 0.16, 0.36, "#ffd27a", ' filter="url(#glow-s)"'))
        out.append(pane(iso, "x", x1, y1 - 0.3, y1 - 0.14, 0.16, 0.36, "#ffd27a", ' filter="url(#glow-s)"'))
    return out


def warehouse(iso, x0, y0, w, d, h):
    out = box(iso, x0, y0, 0, w, d, h, "#8d96a8", "#d9c7a5")
    out += box(iso, x0 + 0.06, y0 + 0.06, h, w - 0.12, d - 0.12, 0.06, "#6f788c")
    out.append(pane(iso, "y", y0 + d, x0 + w * 0.28, x0 + w * 0.72, 0, h * 0.62, "#ffcf6a", ' filter="url(#glow-s)"'))
    out.append(pane(iso, "x", x0 + w, y0 + 0.18, y0 + 0.34, h * 0.45, h * 0.75, "#ffd27a", ' filter="url(#glow-s)"'))
    return out


def cooling_tower(cv, iso, x, y, r=0.55, h=1.3):
    """电厂的冷却塔（双曲面），塔口冒着蒸汽。"""
    sx, sb, rx, ry = iso.ell(x, y, 0, r)
    _, st, rxt, ryt = iso.ell(x, y, h, r * 0.72)
    _, sw, rxw, _ = iso.ell(x, y, h * 0.68, r * 0.62)
    light, dark = iso.col("#eef1f5"), iso.col("#9aa6b8")
    grad = cv.gradient([(0, light), (0.5, mix(light, dark, 0.4)), (1, dark)], 0, 0, 1, 0)
    d = (f"M{sx - rxt:.1f},{st:.1f} Q{sx - rxw * 0.92:.1f},{sw:.1f} {sx - rx:.1f},{sb:.1f} "
         f"A{rx:.1f},{ry:.1f} 0 0 0 {sx + rx:.1f},{sb:.1f} Q{sx + rxw * 0.92:.1f},{sw:.1f} {sx + rxt:.1f},{st:.1f} "
         f"A{rxt:.1f},{ryt:.1f} 0 0 1 {sx - rxt:.1f},{st:.1f} Z")
    out = [f'<path d="{d}" fill="{grad}"/>',
           f'<ellipse cx="{sx:.1f}" cy="{st:.1f}" rx="{rxt:.1f}" ry="{ryt:.1f}" fill="{iso.col("#59606e")}" '
           f'stroke="{light}" stroke-width="{0.04 * iso.s:.1f}"/>']
    _, bandy, _, _ = iso.ell(x, y, h * 0.2, r)
    out.append(f'<path d="M{sx - rx * 0.93:.1f},{bandy:.1f} A{rx * 0.93:.1f},{ry * 0.93:.1f} 0 0 0 {sx + rx * 0.93:.1f},'
               f'{bandy:.1f}" fill="none" stroke="{iso.col("#e25b4b")}" stroke-width="{0.12 * iso.s:.1f}"/>')
    for dx, dy, rr, op in ((0, -0.35, 0.42, 0.95), (-0.32, -0.75, 0.36, 0.85), (0.3, -0.85, 0.45, 0.8),
                           (0, -1.25, 0.38, 0.6)):
        out.append(f'<circle cx="{sx + dx * iso.s:.1f}" cy="{st + dy * iso.s:.1f}" r="{rr * iso.s:.1f}" '
                   f'fill="{iso.col("#f4f2fa")}" opacity="{op}"/>')
    return out


def crystals(iso, x, y, z):
    """岛底挂着的几根青色晶体（算力）。"""
    out = []
    for dx, dy, dz, ln, wd in ((-0.22, 0.22, 0.78, 0.78, 0.15), (0.22, -0.22, 0.82, 0.72, 0.14), (0, 0, 0.6, 1.08, 0.2)):
        top = iso.p(x + dx, y + dy, z + dz)
        bot = (top[0], top[1] + ln * iso.s)
        mid = top[1] + ln * iso.s * 0.35
        hw = wd * iso.s
        out.append(f'<polygon points="{top[0]:.1f},{top[1]:.1f} {top[0] - hw:.1f},{mid:.1f} {bot[0]:.1f},{bot[1]:.1f}" '
                   'fill="#8ff4ff" filter="url(#glow-s)"/>')
        out.append(f'<polygon points="{top[0]:.1f},{top[1]:.1f} {top[0] + hw:.1f},{mid:.1f} {bot[0]:.1f},{bot[1]:.1f}" '
                   'fill="#2fbfdc" filter="url(#glow-s)"/>')
    return out


def cloud(cx, cy, k, op=1.0):
    puffs = [(-1.1, 0.15, 0.62), (-0.45, -0.25, 0.8), (0.35, -0.32, 0.9), (1.05, 0.05, 0.66), (0.1, 0.25, 0.75)]
    shadow = "".join(f'<circle cx="{cx + dx * k:.1f}" cy="{cy + dy * k + 0.16 * k:.1f}" r="{r * k:.1f}"/>'
                     for dx, dy, r in puffs)
    light = "".join(f'<circle cx="{cx + dx * k:.1f}" cy="{cy + dy * k:.1f}" r="{r * k:.1f}"/>' for dx, dy, r in puffs)
    return (f'<g opacity="{op}"><g fill="#b9b3dc">{shadow}</g><g fill="#f7f4ff">{light}</g></g>')


# ---------- 整幅图 ----------

SKY = [(0, "#17204a"), (0.42, "#2b3b7c"), (0.75, "#5b5ea9"), (1, "#d78f8c")]


def frame(cv, clip_id="squircle"):
    path = squircle()
    cv.defs.append(f'<clipPath id="{clip_id}"><path d="{path}"/></clipPath>')
    cv.defs.extend(FILTERS)
    sky = cv.gradient(SKY, 0, 100, 0, 924, user=True)
    return path, sky


def gloss(cv, path):
    shine = cv.gradient([(0, "#ffffff", 0.16), (0.35, "#ffffff", 0.03), (1, "#ffffff", 0)], 0, 100, 0, 924, user=True)
    return [f'<path d="{path}" fill="{shine}"/>',
            f'<path d="{path}" fill="none" stroke="#ffffff" stroke-opacity="0.14" stroke-width="5"/>']


def big_icon():
    cv = Canvas()
    path, sky = frame(cv)
    rng = random.Random(7)
    cv.add(f'<g clip-path="url(#squircle)">', f'<path d="{path}" fill="{sky}"/>')

    # 星星和月亮
    for _ in range(70):
        x, y = rng.uniform(110, 914), rng.uniform(110, 560)
        op = max(0.0, 0.95 - (y - 110) / 520) * rng.uniform(0.45, 1.0)
        cv.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{rng.uniform(1.2, 3.0):.1f}" fill="#fff8e6" opacity="{op:.2f}"/>')
    for x, y, k in ((252, 238, 13), (690, 168, 10), (860, 420, 9), (160, 500, 8)):
        cv.add(f'<path d="M{x},{y - k} Q{x},{y} {x + k},{y} Q{x},{y} {x},{y + k} Q{x},{y} {x - k},{y} Q{x},{y} {x},{y - k} Z" '
               'fill="#fff8e6" opacity="0.9" filter="url(#glow-s)"/>')
    cv.defs.append('<mask id="moon"><circle cx="774" cy="196" r="44" fill="#fff"/>'
                   '<circle cx="796" cy="180" r="40" fill="#000"/></mask>')
    cv.add('<circle cx="774" cy="196" r="70" fill="#ffe7b0" opacity="0.10" filter="url(#soft)"/>',
           '<circle cx="774" cy="196" r="44" fill="#ffefc4" mask="url(#moon)" filter="url(#glow-s)"/>')

    # 远处的两座岛：左边项目岛，右边电厂岛
    left = Iso(232, 352, 25, haze=0.35)
    cv.add(rock(left, 1.9, -0.45, 2.6, random.Random(3), detail=12), slab(left, 1.9, 0.45))
    cv.add(tree(left, -1.2, -1.0, 1.3), house(left, -0.4, -0.7, 1.2, 0.9, 0.7, "#f3e6cf", "#d9653f"),
           tree(left, 1.1, 0.9, 1.2), tree(left, -1.1, 1.0, 1.1))
    right = Iso(808, 330, 24, haze=0.38)
    cv.add(rock(right, 1.8, -0.45, 2.5, random.Random(5), detail=12), slab(right, 1.8, 0.45))
    cv.add(cooling_tower(cv, right, -0.3, -0.3, 0.7, 1.6), tree(right, 1.1, 1.0, 1.1))

    # 主岛
    iso = Iso(512, 520, 61)
    a = 2.9
    cv.add(rock(iso, a, -0.6, 3.5, random.Random(11)))
    cv.add(crystals(iso, *rock_tip(a, -0.6, 3.5)))
    cv.add(slab(iso, a, 0.6))
    for (x0, y0, x1, y1, c) in ((0.9, 0.6, 2.7, 2.7, "#82c266"), (-2.7, -2.7, -1.0, -1.2, "#93d172"),
                                (-0.6, 1.5, 0.7, 2.7, "#7fbd63")):
        cv.add(poly(iso, [(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)], c))

    belts = [[(0.9, 0.0), (1.75, 0.0), (1.75, -1.4)],                # 东：到工厂
             [(0.0, -0.9), (0.0, -2.0), (-1.45, -2.0)],              # 北：到后面的住家
             [(-0.9, 0.0), (-1.9, 0.0)],                             # 西：到钟楼
             [(-2.3, 0.3), (-2.3, 1.3)],                             # 钟楼到左边的住家
             [(0.0, 0.9), (0.0, 2.1), (1.55, 2.1), (1.55, 1.05)]]    # 南：绕到前面的仓库
    for b in belts:
        cv.add(belt(iso, b))

    objects = [
        (-2.4, clock_tower(iso, -2.7, -0.5)),
        (-1.0, factory(cv, iso, 0.95, -2.6, 1.65, 1.2, 0.85)),
        (-3.0, house(iso, -2.35, -2.5, 0.9, 0.75, 0.55, "#f4e7d0", "#4f86c6")),
        (0.0, hub(cv, iso)),
        (-0.2, house(iso, -2.65, 1.3, 0.9, 0.8, 0.55, "#f4e7d0", "#d9653f", ridge="y")),
        (1.6, house(iso, -1.3, 1.75, 0.8, 0.7, 0.5, "#f4e7d0", "#e0884a")),
        (2.2, warehouse(iso, 1.3, 0.3, 0.85, 0.75, 0.5)),
        (1.75, crate(iso, 1.75, -0.65, "#ffd98a")),
        (1.5, crate(iso, 0.0, 1.5, "#8ff1ff")),
        (-2.0, crate(iso, -0.75, -2.0, "#ff9e7a")),
        (-1.5, crate(iso, -1.45, 0.0, "#ffd98a")),
        (3.6, crate(iso, 1.0, 2.1, "#ff9e7a")),
        (-5.0, tree(iso, -2.5, -2.45, 1.0)),
        (-3.4, tree(iso, -0.85, -2.5, 0.95)),
        (-0.1, tree(iso, 2.5, -2.5, 1.05)),
        (2.6, tree(iso, 2.55, 0.05, 0.95)),
        (4.0, tree(iso, 2.6, 1.4, 0.9)),
        (5.0, tree(iso, 2.5, 2.5, 1.15)),
        (3.45, tree(iso, 0.9, 2.55, 1.0)),
        (0.05, tree(iso, -2.5, 2.55, 1.05)),
        (-0.8, tree(iso, -1.2, 0.85, 0.85)),
    ]
    for _, parts in sorted(objects, key=lambda item: item[0]):
        cv.add(parts)

    # 底下的云
    cv.add(cloud(170, 868, 64, 0.95), cloud(850, 884, 70, 0.95), cloud(520, 952, 80, 0.9))
    cv.add("</g>")
    cv.add(gloss(cv, path))
    return cv.svg()


def small_icon():
    """16、32 像素用：只留地台、分拣中心的青光和四条传送带。"""
    cv = Canvas()
    path, sky = frame(cv)
    cv.add(f'<g clip-path="url(#squircle)">', f'<path d="{path}" fill="{sky}"/>')
    cv.defs.append('<mask id="moon-s"><circle cx="760" cy="230" r="58" fill="#fff"/>'
                   '<circle cx="792" cy="206" r="54" fill="#000"/></mask>')
    cv.add('<circle cx="760" cy="230" r="58" fill="#ffefc4" mask="url(#moon-s)"/>')
    iso = Iso(512, 560, 92)
    a = 2.6
    cv.add(rock(iso, a, -0.7, 2.9, random.Random(2), detail=8))
    cv.add(slab(iso, a, 0.7))
    s = iso.s
    for b in ([(0.8, 0), (2.2, 0)], [(0, -0.8), (0, -2.2)], [(-0.8, 0), (-2.2, 0)], [(0, 0.8), (0, 2.2)]):
        (x0, y0), (x1, y1) = iso.p(*b[0]), iso.p(*b[1])
        cv.add(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="#2a2f41" '
               f'stroke-width="{0.55 * s:.1f}" stroke-linecap="square"/>',
               f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="#ffc65a" '
               f'stroke-width="{0.2 * s:.1f}" stroke-linecap="round"/>')
    cv.add(box(iso, -2.45, -0.45, 0, 0.9, 0.9, 2.1, "#d77b57", "#c86a4a"))
    cv.add(face(iso, [(-2.5, 0.5, 2.1), (-1.5, 0.5, 2.1), (-2.0, 0.0, 2.9)], "#2f7f86"),
           face(iso, [(-1.5, -0.5, 2.1), (-1.5, 0.5, 2.1), (-2.0, 0.0, 2.9)], "#2f7f86"))
    cv.add(cylinder(cv, iso, 0, 0, 0, 0.45, 0.95, "#f3f6fa", "#9eadc2", "#f6f9fc"))
    cv.add(ring(iso, 0, 0, 0.45, 0.8, "#62f2ff", 0.2 * s, glow=None))
    cx, cy = iso.p(0, 0, 0.95)
    cv.add(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{0.62 * s:.1f}" fill="#62f2ff" opacity="0.35"/>',
           f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{0.36 * s:.1f}" fill="#d9fdff"/>')
    cv.add("</g>")
    return cv.svg()


# ---------- 渲染和打包 ----------

def render(svg, size, out):
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), "-o", str(out), str(svg)], check=True)


ICONSET = [("icon_16x16", 16, "small"), ("icon_16x16@2x", 32, "small"), ("icon_32x32", 32, "small"),
           ("icon_32x32@2x", 64, "big"), ("icon_128x128", 128, "big"), ("icon_128x128@2x", 256, "big"),
           ("icon_256x256", 256, "big"), ("icon_256x256@2x", 512, "big"), ("icon_512x512", 512, "big"),
           ("icon_512x512@2x", 1024, "big")]
FAVICON = re.compile(r'<link rel="icon"[^>]*>')


def main():
    if not shutil.which("rsvg-convert"):
        sys.exit("找不到 rsvg-convert：先 brew install librsvg")
    svgs = {"big": HERE / "icon.svg", "small": HERE / "icon-small.svg"}
    svgs["big"].write_text(big_icon(), encoding="utf-8")
    svgs["small"].write_text(small_icon(), encoding="utf-8")
    render(svgs["big"], 1024, HERE / "icon-1024.png")
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for name, size, which in ICONSET:
            render(svgs[which], size, iconset / f"{name}.png")
        subprocess.run(["iconutil", "-c", "icns", "-o", str(HERE / "AppIcon.icns"), str(iconset)], check=True)
        favicon = Path(tmp) / "favicon.png"
        render(svgs["small"], 64, favicon)
        tag = f'<link rel="icon" type="image/png" href="data:image/png;base64,{base64.b64encode(favicon.read_bytes()).decode()}">'
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        new = FAVICON.sub(lambda _: tag, text, count=1)
        if new != text:
            page.write_text(new, encoding="utf-8")
    print(f"已写出 {svgs['big'].name}、{svgs['small'].name}、icon-1024.png、AppIcon.icns，网页图标已更新")


if __name__ == "__main__":
    main()
