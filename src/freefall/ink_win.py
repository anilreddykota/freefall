"""Freefall's drawings on the Windows screen: boxes, arrows, badges, labels,
ink and the answer card. Runs as its own process (`ink.py` starts it).

Every drawing is a window of its own: click-through, never in focus and left
out of screen captures. One JSON line per drawing on stdin, in screen pixels:

    {"shape": "box", "pts": [[x, y], [x2, y2]], "text": "Send", "color": "red",
     "width": 4, "id": "a", "keep": true}
    {"erase": "a"}   {"erase": [x, y, x2, y2]}   {"clear": true}

A drawing fades after a while unless it is kept. End of input closes it.
"""

from __future__ import annotations

import ctypes
import json
import math
import queue
import re
import sys
import threading
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

SHOW_S, READ_S = 10.0, 30.0  # shapes; cards and answers
FADE_S = 0.35
MAX_SHAPES = 60
ACCENT = "#f0703f"
COLORS = {"red": "#ef4444", "orange": ACCENT, "yellow": "#facc15", "green": "#22c55e", "mint": "#34d399"}
COLORS |= {"teal": "#14b8a6", "cyan": "#22d3ee", "blue": "#3b82f6", "indigo": "#6366f1", "purple": "#a855f7"}
COLORS |= {"pink": "#ec4899", "brown": "#a16207", "gray": "#9ca3af", "white": "#ffffff", "black": "#111111"}
CARDS = ("card", "answer")
DARK, LIGHT = (24, 25, 30, 242), (243, 244, 247, 255)


def colour(name: str | None) -> tuple[int, int, int, int]:
    h = COLORS.get(name or "orange", name or ACCENT).lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4)) + (int(h[6:8], 16) if len(h) == 8 else 255,)


def font(size: float, bold: bool = True):
    for name in ("seguisb.ttf" if bold else "segoeui.ttf", "segoeui.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, max(8, round(size)))
        except OSError:
            continue
    return ImageFont.load_default(max(8, round(size)))


def smooth(pts: list, steps: int = 8) -> list[tuple[float, float]]:
    """A Catmull-Rom curve through the points."""
    if len(pts) < 3:
        return [tuple(p) for p in pts]
    out = []
    p = [pts[0], *pts, pts[-1]]
    for a, b, c, d in zip(p, p[1:], p[2:], p[3:]):
        for i in range(steps):
            t = i / steps
            out.append(
                tuple(
                    0.5 * (2 * v + (w - u) * t + (2 * u - 5 * v + 4 * w - x) * t * t + (3 * v - u - 3 * w + x) * t**3)
                    for u, v, w, x in zip(a, b, c, d)
                )
            )
    return [*out, tuple(pts[-1])]


def arrow_path(a, b, straight: bool) -> list[tuple[float, float]]:
    """From a to b, with a slight curve."""
    (x1, y1), (x2, y2) = a, b
    bend = 0 if straight else 0.16
    cx, cy = (x1 + x2) / 2 - (y2 - y1) * bend, (y1 + y2) / 2 + (x2 - x1) * bend
    ts = [i / 24 for i in range(25)]
    return [((1 - t) ** 2 * x1 + 2 * (1 - t) * t * cx + t * t * x2,
             (1 - t) ** 2 * y1 + 2 * (1 - t) * t * cy + t * t * y2) for t in ts]  # fmt: skip


def lines_of(text: str, f, width: float, draw) -> list[str]:
    out = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            longer = f"{line} {word}" if line else word
            if line and draw.textlength(longer, font=f) > width:
                out.append(line)
                line = word
            else:
                line = longer
        out.append(line)
    return out


def card_image(text: str, accent, k: float, width: float) -> Image.Image:
    """Markdown as far as an answer needs it: headings, lists, bold and code marks."""
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    rows, y, widest = [], 14 * k, 0.0
    for para in text.split("\n"):
        para = para.rstrip()
        head = len(para) - len(para.lstrip("#"))
        if 0 < head <= 4:
            f, para = font((19 if head < 3 else 16) * k), para.lstrip("# ")
        else:
            f = font(15 * k, bold=para.startswith("**"))
        bullet = para.lstrip()[:2] in ("- ", "* ")
        body = para.lstrip()[2:] if bullet else para
        body = body.replace("**", "").replace("`", "")
        indent = 16 * k if bullet else 0
        if not body:
            y += 8 * k
            continue
        for i, line in enumerate(lines_of(body, f, width - 32 * k - indent, probe)):
            rows.append((16 * k + indent, y, line, f, bullet and i == 0))
            widest = max(widest, indent + probe.textlength(line, font=f))
            y += f.size * 1.4
        y += 2 * k
    img = Image.new("RGBA", (round(widest + 34 * k), round(y + 12 * k)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, img.width - 1, img.height - 1], 12 * k, fill=DARK, outline=accent, width=round(1.5 * k))
    for x, top, line, f, bullet in rows:
        if bullet:
            d.ellipse([x - 12 * k, top + f.size * 0.6, x - 7 * k, top + f.size * 0.6 + 5 * k], fill=accent)
        d.text((x, top), line, font=f, fill=LIGHT)
    return img


def tag(d, x: float, y: float, text: str, accent, k: float, box) -> None:
    """A small label with its left middle at x, y, kept inside `box` (w, h)."""
    f = font(14 * k)
    w, h = d.textlength(text, font=f) + 20 * k, 27 * k
    x, y = min(max(0, x), max(0, box[0] - w - 1)), min(max(0, y - h / 2), max(0, box[1] - h - 1))
    d.rounded_rectangle([x, y, x + w, y + h], h / 2, fill=DARK, outline=accent, width=max(1, round(1.5 * k)))
    d.text((x + w / 2, y + h / 2), text, font=f, fill=LIGHT, anchor="mm")


def render(m: dict, scale: float, screen: tuple[int, int]) -> tuple[int, int, Image.Image]:
    """(left, top, picture) of one drawing, all in screen pixels."""
    shape, pts, text = m["shape"], [tuple(p) for p in m.get("pts", [])], m.get("text") or ""
    accent = colour(m.get("color"))
    if shape in CARDS:
        img = card_image(text, accent, scale, min(440 * scale, screen[0] * 0.5))
        x, y = pts[0] if pts else (screen[0] - img.width - 24 * scale, 24 * scale)
        x, y = min(x, screen[0] - img.width - 4), min(y, screen[1] - img.height - 4)
        return max(0, round(x)), max(0, round(y)), img
    if shape == "text":
        # "# " and "## " make it bigger, as in the answer card; "#200 " says how big.
        head, number, words = re.fullmatch(r"(#*)(\d{2,3}(?= ))? ?(.*)", text).groups()
        if number and head:
            size = min(400, max(12, int(number)))
        else:
            size, words = {1: 64, 2: 42}.get(len(head), 26), words if head else text
        f, text = font(size * scale), words or text
        edge = max(1, round(2.5 * scale))
        l, t, r, b = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=f, stroke_width=edge)
        img = Image.new("RGBA", (round(r - l) + 2, round(b - t) + 2), (0, 0, 0, 0))
        halo = (255, 255, 255, 235) if sum(accent[:3]) < 420 else (20, 20, 24, 235)
        ImageDraw.Draw(img).text((1 - l, 1 - t), text, font=f, fill=accent, stroke_width=edge, stroke_fill=halo)
        x, y = pts[0]
        return round(min(x, screen[0] - img.width)), round(min(y, screen[1] - img.height)), img

    width = (m.get("width") or (14 if shape == "marker" else 3.5)) * scale
    if shape == "circle":
        (cx, cy), r = pts[0], m["r"]
        pts = [(cx - r, cy - r), (cx + r, cy + r)]
    path = []
    if shape == "arrow":
        path = arrow_path(pts[0], pts[1], bool(m.get("straight")))
    elif shape in ("line", "stroke", "pen", "marker"):
        path = smooth(pts) if shape != "line" else pts
    place = path or pts
    pad = width * 3 + 14 * scale
    reach = 34 * scale if text or shape in ("step", "label") else 0
    long = (ImageDraw.Draw(Image.new("L", (1, 1))).textlength(text, font=font(14 * scale)) + 60 * scale) if reach else 0
    left = max(0, math.floor(min(p[0] for p in place) - pad))
    top = max(0, math.floor(min(p[1] for p in place) - pad - reach))
    right = min(screen[0], math.ceil(max(max(p[0] for p in place) + pad, min(p[0] for p in place) + long)))
    if long and right - left < long:
        left = max(0, math.floor(right - long))
    bottom = min(screen[1], math.ceil(max(p[1] for p in place) + pad))
    w, h = max(1, right - left), max(1, bottom - top)
    s = 2 if w * h < 1_500_000 else 1  # supersampled unless it is most of the screen
    img = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def at(p):
        return (p[0] - left) * s, (p[1] - top) * s

    def pen(extra: float, fill) -> None:
        """The shape's line, `extra` pixels wider than itself."""
        thick = max(1, round((width + extra) * s))
        if path:
            q = [at(p) for p in path]
            d.line(q, fill=fill, width=thick, joint="curve")
            for x, y in (q[0], q[-1]):
                d.ellipse([x - thick / 2, y - thick / 2, x + thick / 2, y + thick / 2], fill=fill)
            if shape == "arrow":
                (x, y), (bx, by) = q[-1], q[-4]
                a, size = math.atan2(y - by, x - bx), (width * 3.4 + 4 * scale) * s + thick * 0.4
                d.line([(x - size * math.cos(a + o), y - size * math.sin(a + o)) for o in (0.5,)] + [(x, y)]
                       + [(x - size * math.cos(a - 0.5), y - size * math.sin(a - 0.5))], fill=fill, width=thick, joint="curve")  # fmt: skip
        elif shape in ("box", "highlight"):
            e = thick / 2
            (x1, y1), (x2, y2) = at(pts[0]), at(pts[1])
            d.rounded_rectangle([x1 - e, y1 - e, x2 + e, y2 + e], 7 * scale * s, outline=fill, width=thick)
        elif shape in ("circle", "ellipse"):
            e = thick / 2
            (x1, y1), (x2, y2) = at(pts[0]), at(pts[1])
            d.ellipse([x1 - e, y1 - e, x2 + e, y2 + e], outline=fill, width=thick)

    if shape == "marker":
        pen(0, (*accent[:3], min(accent[3], 110)))
    elif shape not in ("step", "label"):
        pen(2.5 * scale, (255, 255, 255, 215) if sum(accent[:3]) < 640 else (20, 20, 24, 215))
        pen(0, accent)
    size = (img.width, img.height)
    k = scale * s
    if shape == "step":
        x, y = at(pts[0])
        r = 15 * k
        d.ellipse([x - r, y - r, x + r, y + r], fill=accent, outline=(255, 255, 255, 255), width=round(2.5 * k))
        dark = sum(accent[:3]) > 560
        d.text((x, y), str(m.get("n", 1)), font=font(15 * k), fill=(20, 20, 24) if dark else "white", anchor="mm")
        if text:
            tag(d, x + r + 6 * k, y, text, accent, k, size)
    elif shape == "label":
        tag(d, *at(pts[0]), text, accent, k, size)
    elif text:
        x, y = at((min(p[0] for p in pts), min(p[1] for p in pts))) if shape != "arrow" else at(pts[0])
        tag(d, x, y - (reach / 2 + width) * s, text, accent, k, size)
    shade = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shade.putalpha(img.getchannel("A").filter(ImageFilter.GaussianBlur(3 * k)).point(lambda v: v * 2 // 5))
    shade.alpha_composite(img)
    return left, top, shade.resize((w, h), Image.Resampling.LANCZOS) if s > 1 else shade


class Board:
    """Which drawings are up and how visible each is. No Windows calls."""

    def __init__(self):
        self.up: dict[str, dict] = {}  # name -> {"born", "dies" or None, "rect"}
        self._count = 0

    def add(self, m: dict, rect, now: float) -> tuple[str, list[str]]:
        """(its name, the names it replaces)."""
        self._count += 1
        name = m.get("id") or f" {self._count}"  # a space: no id of the model's has one
        gone = [name] if name in self.up else []
        for n in gone:
            del self.up[n]
        while len(self.up) >= MAX_SHAPES:
            oldest = min(self.up, key=lambda n: self.up[n]["born"])
            del self.up[oldest]
            gone.append(oldest)
        stay = READ_S if m["shape"] in CARDS else SHOW_S
        self.up[name] = {"born": now, "dies": None if m.get("keep") else now + stay, "rect": rect}
        return name, gone

    def erase(self, what, now: float) -> None:
        for name, s in self.up.items():
            if isinstance(what, str):
                hit = name == what
            else:
                (a, b, c, d), (x1, y1, x2, y2) = s["rect"], what
                hit = a < x2 and c > x1 and b < y2 and d > y1
            if hit:
                s["dies"] = min(s["dies"] or math.inf, now + FADE_S)

    def clear(self, now: float) -> None:
        for s in self.up.values():
            s["dies"] = min(s["dies"] or math.inf, now + FADE_S)

    def alpha(self, name: str, now: float) -> int:
        s = self.up[name]
        shown = min(1.0, (now - s["born"]) / 0.15 + 0.2)
        if s["dies"] is not None:
            shown = min(shown, max(0.0, (s["dies"] - now) / FADE_S))
        return round(255 * shown)

    def dead(self, now: float) -> list[str]:
        names = [n for n, s in self.up.items() if s["dies"] is not None and now >= s["dies"]]
        for n in names:
            del self.up[n]
        return names


def run() -> int:
    from ctypes import wintypes as w

    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class BLEND(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ubyte) for n in ("op", "flags", "alpha", "format")]

    class HEADER(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD)]
        _fields_ += [("compression", w.DWORD), ("image", w.DWORD), ("x", w.LONG), ("y", w.LONG)]
        _fields_ += [("used", w.DWORD), ("important", w.DWORD)]

    def api(dll, name, result, *args):
        f = getattr(dll, name)
        f.restype, f.argtypes = result, args
        return f

    P = ctypes.POINTER
    create = api(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4,
                 w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)  # fmt: skip
    destroy = api(user32, "DestroyWindow", w.BOOL, w.HWND)
    affinity = api(user32, "SetWindowDisplayAffinity", w.BOOL, w.HWND, w.DWORD)
    show = api(user32, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
    get_dc = api(user32, "GetDC", w.HDC, w.HWND)
    peek = api(user32, "PeekMessageW", w.BOOL, P(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
    dispatch = api(user32, "DispatchMessageW", ctypes.c_ssize_t, P(w.MSG))
    update = api(user32, "UpdateLayeredWindow", w.BOOL, w.HWND, w.HDC, P(w.POINT), P(w.SIZE), w.HDC, P(w.POINT),
                 w.DWORD, P(BLEND), w.DWORD)  # fmt: skip
    memory_dc = api(gdi32, "CreateCompatibleDC", w.HDC, w.HDC)
    delete_dc = api(gdi32, "DeleteDC", w.BOOL, w.HDC)
    section = api(gdi32, "CreateDIBSection", w.HBITMAP, w.HDC, P(HEADER), w.UINT, P(ctypes.c_void_p), w.HANDLE, w.DWORD)
    select = api(gdi32, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
    delete = api(gdi32, "DeleteObject", w.BOOL, w.HGDIOBJ)

    scale = user32.GetDpiForSystem() / 96
    screen = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    LAYERED, TRANSPARENT, TOPMOST, TOOLWINDOW, NOACTIVATE = 0x80000, 0x20, 0x8, 0x80, 0x8000000

    def window(x: int, y: int, width: int, height: int):
        """A new hidden window, or None when Windows cannot keep it out of captures."""
        hwnd = create(LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE, "Static", "Freefall drawing",
                      0x80000000, x, y, width, height, None, None, None, None)  # fmt: skip
        if hwnd and not affinity(hwnd, 0x11):
            destroy(hwnd)
            return None
        return hwnd

    test = window(0, 0, 1, 1)
    if not test:
        print("Windows cannot hide it from screenshots (needs Windows 10 version 2004 or later)", flush=True)
        return 1
    destroy(test)
    desktop = get_dc(None)
    board = Board()
    windows: dict[str, list] = {}  # name -> [hwnd, dc, bitmap, the bitmap it replaced, size, alpha]

    def paint(name: str, alpha: int) -> None:
        item = windows[name]
        if item[5] != alpha:
            size, zero, blend = w.SIZE(*item[4]), w.POINT(0, 0), BLEND(0, 0, alpha, 1)
            update(item[0], None, None, ctypes.byref(size), item[1], ctypes.byref(zero), 0, ctypes.byref(blend), 2)
            item[5] = alpha

    def remove(name: str) -> None:
        hwnd, dc, bitmap, before, *_ = windows.pop(name)
        destroy(hwnd)
        select(dc, before)
        delete(bitmap)
        delete_dc(dc)

    def draw(m: dict, now: float) -> None:
        x, y, img = render(m, scale, screen)
        r, g, b, a = img.split()
        r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
        pixels = Image.merge("RGBA", (b, g, r, a)).tobytes()
        hwnd = window(x, y, img.width, img.height)
        if not hwnd:
            return
        dc, bits = memory_dc(desktop), ctypes.c_void_p()
        header = HEADER(ctypes.sizeof(HEADER), img.width, -img.height, 1, 32, 0, 0, 0, 0, 0, 0)
        bitmap = section(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        before = select(dc, bitmap)
        ctypes.memmove(bits, pixels, len(pixels))
        name, gone = board.add(m, (x, y, x + img.width, y + img.height), now)
        for old in gone:
            remove(old)
        windows[name] = [hwnd, dc, bitmap, before, (img.width, img.height), None]
        paint(name, board.alpha(name, now))
        show(hwnd, 8)  # without taking focus

    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                inbox.put(msg)
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()
    print("ready", flush=True)
    event = w.MSG()
    while True:
        while peek(ctypes.byref(event), None, 0, 0, 1):
            dispatch(ctypes.byref(event))
        while not inbox.empty():
            m = inbox.get()
            now = time.monotonic()
            if m is None:
                return 0
            if m.get("clear"):
                board.clear(now)
            elif "erase" in m:
                board.erase(m["erase"], now)
            elif "shape" in m:
                try:
                    draw(m, now)
                except (ValueError, KeyError, IndexError, TypeError, OSError, MemoryError):
                    pass  # one drawing less is no reason to lose the others
        now = time.monotonic()
        for name in board.dead(now):
            remove(name)
        for name in windows:
            paint(name, board.alpha(name, now))
        time.sleep(1 / 40 if windows else 0.05)


if __name__ == "__main__":
    sys.exit(run())
