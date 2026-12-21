"""Ground-plane mapping for the standalone preview. No vehicle commands."""
import math
import tkinter as tk
from tkinter import ttk, simpledialog

import cv2
import numpy as np


def image_point(x, y, viewport):
    left, top, width, height = viewport
    u, v = (x - left) / width, (y - top) / height
    if 0 <= u <= 1 and 0 <= v <= 1:
        return u, v


def homography(points):
    src = np.asarray(points, dtype=np.float32)
    if (src.shape != (4, 2) or not np.isfinite(src).all()
            or not cv2.isContourConvex(src) or cv2.contourArea(src, oriented=True) > -0.0001):
        raise ValueError("请按左近、右近、右远、左远依次选择四个角")
    dst = np.float32([[0, 0], [1, 0], [1, 1], [0, 1]])
    return cv2.getPerspectiveTransform(src, dst)


def project(matrix, point):
    x, y, w = matrix @ (*point, 1)
    if abs(w) < 1e-10:
        return None
    x, y = x / w, y / w
    if -1e-6 <= x <= 1.000001 and -1e-6 <= y <= 1.000001:
        return max(0., min(x, 1.)), max(0., min(y, 1.))


class GroundPanel:
    corners = ("左近角", "右近角", "右远角", "左远角")

    def __init__(self, root, canvas):
        self.canvas = canvas
        self.viewport = self.matrix = self.query = self.size = None
        self.points = []
        self.selecting = False
        self.balls = ()
        side = ttk.Frame(root, padding=8)
        side.pack(side="right", fill="y", before=canvas)
        ttk.Label(side, text="地面俯视图   ↑ Y 远   → X 右").pack()
        self.map = tk.Canvas(side, width=218, height=218, bg="#0b1729", highlightthickness=0)
        self.map.pack()
        self.unit = ttk.Label(side, text="相对坐标 0–1 · 示意比例")
        self.unit.pack()
        self.status = ttk.Label(side, text="请先标定地面矩形", wraplength=212)
        self.status.pack(pady=4)
        row = ttk.Frame(side)
        row.pack()
        for title, action, width in (("四点标定", self.begin, 9), ("撤销", self.undo, 5),
                                     ("尺寸", self.dimensions, 5)):
            ttk.Button(row, text=title, command=action, width=width).pack(side="left")
        self.info = tk.BooleanVar(value=False)
        ttk.Checkbutton(side, text="显示视频统计", variable=self.info).pack()
        canvas.bind("<Button-1>", self.click)
        canvas.bind("<Button-3>", self.undo)
        self.draw()

    def begin(self):
        self.info.set(False)
        self.points.clear()
        self.matrix = self.query = None
        self.selecting = True
        self.prompt()

    def prompt(self):
        self.status.configure(text=f"第 {len(self.points)+1}/4 点 · 点击{self.corners[len(self.points)]}")
        self.draw()

    def undo(self, event=None):
        if self.points:
            self.points.pop()
            self.matrix = self.query = None
            self.selecting = True
            self.prompt()

    def dimensions(self):
        old = "" if self.size is None else " ".join(map(str, self.size))
        value = simpledialog.askstring("地面尺寸", "输入宽度和深度（米），用空格分隔\n例如 4 6，留空恢复相对坐标",
                                       parent=self.canvas, initialvalue=old)
        if value is None:
            return
        try:
            size = tuple(map(float, value.split()))
            if size and (len(size) != 2 or not all(math.isfinite(n) and n > 0 for n in size)):
                raise ValueError
        except ValueError:
            self.status.configure(text="尺寸无效，请输入两个正数")
            return
        self.size = size or None
        self.unit.configure(text=f"宽 {size[0]:g} × 深 {size[1]:g} 米" if size else "相对坐标 0–1 · 示意比例")
        if self.selecting:
            self.prompt()
        elif self.query is not None:
            self.lookup()
        else:
            self.status.configure(text="点击区域内查询坐标" if self.matrix is not None else "请先标定地面矩形")
        self.draw()

    def click(self, event):
        if not self.viewport:
            return
        point = image_point(event.x, event.y, self.viewport)
        if point is None:
            return
        if self.selecting:
            self.points.append(point)
            if len(self.points) < 4:
                self.prompt()
                return
            try:
                self.matrix = homography(self.points)
            except ValueError as error:
                self.points.pop()
                self.status.configure(text=str(error) + "，右键撤销")
                return
            self.selecting = False
            self.status.configure(text="标定完成 · 点击区域内查询坐标")
        elif self.matrix is not None:
            self.query = point
            self.lookup()
        self.draw()

    def lookup(self):
        xy = project(self.matrix, self.query)
        if xy is None:
            self.query = None
        self.status.configure(text="查询 " + self.format_xy(xy) if xy else "该点在区域外")

    def format_xy(self, xy):
        w, h = self.size or (1, 1)
        return f"({xy[0]*w:.3f}, {xy[1]*h:.3f})" + (" m" if self.size else "")

    def update(self, viewport, balls):
        self.viewport, self.balls = viewport, balls
        self.draw()

    def draw(self):
        c, m = self.canvas, self.map
        c.delete("ground")
        m.delete("all")
        if self.matrix is not None:
            w, h = self.size or (1, 1)
            scale = 184 / max(w, h)
            dx, dy = w * scale, h * scale
            x0, y0 = 109 - dx/2, 109 + dy/2
            m.create_rectangle(x0, y0-dy, x0+dx, y0, fill="#123b38", outline="#75d6c8")
            for t in (.25, .5, .75):
                m.create_line(x0+t*dx, y0, x0+t*dx, y0-dy, fill="#29635b")
                m.create_line(x0, y0-t*dy, x0+dx, y0-t*dy, fill="#29635b")
            m.create_text(x0, y0+8, text="0,0", fill="white")
        if not self.viewport:
            return
        left, top, width, height = self.viewport

        def pixel(p):
            return left+p[0]*width, top+p[1]*height

        if len(self.points) >= 2:
            path = self.points + (self.points[:1] if self.matrix is not None else [])
            c.create_line(*[pixel(p) for p in path], fill="#46d9ef", width=2, tags="ground")
        for i, p in enumerate(self.points, 1):
            x, y = pixel(p)
            c.create_oval(x-9, y-9, x+9, y+9, fill="#46d9ef", tags="ground")
            c.create_text(x, y, text=str(i), tags="ground")
        if self.matrix is None:
            return
        targets = [(i, (b.x+b.width/2, b.y+b.height)) for i, b in enumerate(self.balls, 1)]
        if self.query is not None:
            targets.append((0, self.query))
        for i, point in targets:
            xy = project(self.matrix, point)
            if xy is None:
                continue
            color = "#e3ff57" if i else "#ffac54"
            x, y = pixel(point)
            c.create_oval(x-4, y-4, x+4, y+4, fill=color, tags="ground")
            if i:
                label = f"#{i} " + self.format_xy(xy)
                tx = min(max(95, x), max(95, c.winfo_width()-95))
                ty = y+15 if y+28 < c.winfo_height() else y-16
                for d, ink in ((1, "black"), (0, color)):
                    c.create_text(tx+d, ty+d, text=label, fill=ink, font=("Segoe UI", 11, "bold"), tags="ground")
            u, v = x0 + xy[0]*dx, y0 - xy[1]*dy
            m.create_oval(u-5, v-5, u+5, v+5, fill=color)
            if i:
                m.create_text(u, v-10, text=str(i), fill=color)
