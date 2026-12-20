"""The on-screen companion on Windows: its drawing and its window.

Runs as its own process (`overlay.py` starts it), so a fault here never
touches a run. The window is click-through, never takes focus and is left out
of screen captures; when Windows cannot leave it out it is not shown, since
the model would see it. Commands arrive as JSON lines on stdin:

    {"state": "thinking", "label": "Thinking"}   {"fly": [x, y], "label": "Click"}
    {"rest": null}   {"rest": [x, y]}   {"awake": true}

With "rest" it is a cat at the screen edge (cat.py) while nothing goes on; the
point is where it was left, null the middle of the right edge, false: it is
not shown then. It can be
dragged along the edges. On stdout, after "ready": {"rest": [x, y]} when it was
moved, {"clicked": true}.

End of input closes it, after a moment when the last state was done or error.
"""

from __future__ import annotations

import ctypes
import json
import math
import queue
import sys
import threading
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import cat

FLY_S = 0.35
LINGER_S = 1.6  # how long done and error stay after the run ended
IDLE_HIDE_S = 20.0
REST_S = 2.5  # how long done and error stay before it goes to its place
BREATH_S = 4.0
FPS = 60
PHASES = 24  # animation steps per cycle
CYCLE_S = 1.2

# Layout in 96 dpi pixels. The tip of the drop is the point it shows.
SIZE = (250, 130)
TIP = (34, 34)
BODY = 31.0  # tip to the centre of the round part
RADIUS = 15.0
CENTRE = (TIP[0] + BODY * math.cos(math.radians(45)), TIP[1] + BODY * math.sin(math.radians(45)))
SS = 3  # supersampling

ORANGE = ((250, 160, 120), (224, 92, 52))
AMBER = ((250, 205, 100), (230, 160, 40))
PINK = ((245, 125, 150), (228, 70, 105))
BODY_COLOURS = {"paused": AMBER, "error": PINK}
DOTS = {"paused": (240, 180, 60), "error": (235, 90, 120), "done": (90, 200, 130)}
LABELS = {"listening": "Listening", "thinking": "Thinking", "working": "Working", "paused": "Paused"}
LABELS |= {"error": "Stopped", "done": "Done"}
STATES = {"idle", *LABELS}
ANIMATED = {"listening", "thinking"}
MAX_LABEL = 26


def _font(size: int):
    for name in ("seguisb.ttf", "segoeui.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _drop(k: float, grow: float = 0.0):
    """The drop's outline: a circle joined to the tip by its two tangents."""
    r, d = RADIUS + grow, BODY + grow * 1.4
    cx, cy = CENTRE
    tip = (cx - d * math.cos(math.radians(45)), cy - d * math.sin(math.radians(45)))
    back = math.radians(225)
    half = math.acos(r / d)
    arc = [back + half + (2 * math.pi - 2 * half) * i / 60 for i in range(61)]
    return [(p[0] * k, p[1] * k) for p in [tip, *((cx + r * math.cos(a), cy + r * math.sin(a)) for a in arc)]]


def render(state: str, label: str, phase: int, scale: float) -> Image.Image:
    """One frame, RGBA, SIZE times `scale`. `phase` is 0..PHASES-1."""
    if state in cat.EDGES:
        return cat.render(state, label == "awake", phase / PHASES, scale)
    k = scale * SS
    size = (round(SIZE[0] * k), round(SIZE[1] * k))
    cx, cy = CENTRE[0] * k, CENTRE[1] * k
    t = phase / PHASES
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    light, dark = BODY_COLOURS.get(state, ORANGE)

    glow = Image.new("RGBA", size, (*dark, 0))
    ImageDraw.Draw(glow).ellipse([cx - 20 * k, cy - 16 * k, cx + 20 * k, cy + 24 * k], fill=(*dark, 110))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(7 * k)))
    draw = ImageDraw.Draw(img)

    if state == "listening":
        for n in (0.0, 0.5):
            u = (t + n) % 1
            r = (19 + 12 * u) * k
            ring = Image.new("RGBA", size, (*dark, 0))
            ImageDraw.Draw(ring).ellipse(
                [cx - r, cy - r, cx + r, cy + r], outline=(*dark, int(190 * (1 - u))), width=round(2.5 * k)
            )
            img.alpha_composite(ring)

    draw.polygon(_drop(k, 2.6), fill=(255, 255, 255, 255))
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).polygon(_drop(k), fill=255)
    ramp = Image.linear_gradient("L").resize(size)
    fill = Image.composite(
        Image.new("RGB", size, dark),
        Image.new("RGB", size, light),
        ramp.point(lambda v: max(0, min(255, int((v / 255 * SIZE[1] - TIP[1]) / (BODY + RADIUS) * 255)))),
    ).convert("RGBA")
    if state == "thinking":
        shine = Image.new("L", size, 0)
        x = cx + (t * 2 - 1) * 34 * k
        ImageDraw.Draw(shine).polygon(
            [(x - 2 * k, cy + 20 * k), (x + 8 * k, cy + 20 * k), (x + 18 * k, cy - 32 * k), (x + 8 * k, cy - 32 * k)],
            fill=190,
        )
        fill.paste((255, 255, 255, 255), mask=shine.filter(ImageFilter.GaussianBlur(2 * k)))
    img.paste(fill, mask=mask)

    spot = Image.new("RGBA", size, (255, 255, 255, 0))
    hx, hy = cx - 6.5 * k, cy - 6.5 * k
    ImageDraw.Draw(spot).ellipse([hx - 5.5 * k, hy - 3.6 * k, hx + 5.5 * k, hy + 3.6 * k], fill=(255, 255, 255, 95))
    img.alpha_composite(spot.rotate(45, center=(hx, hy)))

    draw = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    if state == "paused":
        for x in (-4.6, 1.4):
            draw.rounded_rectangle([cx + x * k, cy - 5 * k, cx + (x + 3.2) * k, cy + 6 * k], k, fill=white)
    elif state == "error":
        draw.rounded_rectangle([cx - 1.6 * k, cy - 7 * k, cx + 1.6 * k, cy + 2 * k], k, fill=white)
        draw.ellipse([cx - 1.8 * k, cy + 4 * k, cx + 1.8 * k, cy + 7.6 * k], fill=white)
    elif state == "done":
        points = [(-5, 1), (-1, 5), (6, -5)]
        draw.line([(cx + x * k, cy + y * k) for x, y in points], fill=white, width=round(2.6 * k), joint="curve")

    if label:
        if len(label) > MAX_LABEL:
            label = label[: MAX_LABEL - 3].rstrip() + "..."
        font = _font(round(12.5 * k))
        width = draw.textlength(label, font=font)
        x0, y0, h = 8 * k, 88 * k, 26 * k
        pill = Image.new("RGBA", size, (0, 0, 0, 0))
        p = ImageDraw.Draw(pill)
        box = [x0, y0, x0 + width + 36 * k, y0 + h]
        p.rounded_rectangle(box, h / 2, fill=(30, 31, 36, 240), outline=(70, 72, 80, 255), width=max(1, round(k / 2)))
        mid = y0 + h / 2
        dot = DOTS.get(state, ORANGE[1])
        p.ellipse([x0 + 11 * k, mid - 3 * k, x0 + 17 * k, mid + 3 * k], fill=(*dot, 255))
        p.text((x0 + 24 * k, mid), label, font=font, fill=(245, 245, 248, 255), anchor="lm")
        img.alpha_composite(pill)
    return img.resize((round(SIZE[0] * scale), round(SIZE[1] * scale)), Image.Resampling.LANCZOS)


class Frames:
    """Renders on its own thread and keeps the results: a frame takes about
    0.1 s the first time, and the companion must keep moving meanwhile."""

    def __init__(self, scale: float):
        self.scale = scale
        self.done: dict[tuple, bytes] = {}
        self.wanted: queue.Queue = queue.Queue()
        self.asked: set[tuple] = set()
        threading.Thread(target=self._run, daemon=True).start()

    def get(self, frame: tuple) -> bytes | None:
        """Its pixels, or None while it is being drawn."""
        if frame not in self.asked:
            self.asked.add(frame)
            self.wanted.put(frame)
        return self.done.get(frame)

    def _run(self) -> None:
        while True:
            frame = self.wanted.get()
            self.done[frame] = premultiplied_bgra(render(*frame, self.scale))


def premultiplied_bgra(img: Image.Image) -> bytes:
    r, g, b, a = img.split()
    r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


class Companion:
    """Where the companion is and how it looks. No Windows calls."""

    def __init__(self, scale: float, now: float, pointer: tuple[int, int]):
        self.scale = scale
        self.state, self.label = "idle", ""
        self.since = now
        self.at = (float(pointer[0]), float(pointer[1]))
        self.start = self.at
        self.target: tuple[float, float] | None = None
        self.fly_t = now
        self.rests = False  # it has a place at an edge, and goes there
        self.place: tuple | None = None  # where that is, None for the default
        self.perch = ("right", (0, 0))  # the edge and the spot on it
        self.awake = False
        self.sits = False  # it got there: it is the cat now
        self.shy = False  # it has no cat: it is gone while nothing goes on

    def command(self, msg: dict, now: float, pointer=None) -> None:
        state = msg.get("state")
        if state in STATES:
            self.state, self.since = state, now
            self.label = str(msg.get("label") or LABELS.get(state, ""))
            if state in ("idle", "listening"):
                self.target = None  # back to the user's pointer
        if "rest" in msg:
            at = msg["rest"]
            fine = isinstance(at, list) and len(at) == 2 and all(type(v) in (int, float) for v in at)
            self.rests, self.place = True, tuple(at) if fine else None
            self.shy = at is False
        if "awake" in msg:
            self.awake = bool(msg["awake"])
        fly = msg.get("fly")
        if isinstance(fly, list) and len(fly) == 2 and all(type(v) in (int, float) for v in fly):
            self.start, self.fly_t = self.at, now
            self.target = (float(fly[0]), float(fly[1]))

    def settle(self, area) -> None:
        """Its place on the screen as it is now (a screen may have gone)."""
        left, top, right, bottom = area
        self.perch = cat.snap(self.place or (right, (top + bottom) / 2), area)

    def resting(self, now: float) -> bool:
        if not self.rests:
            return False
        return self.state == "idle" or (self.state in ("done", "error") and now - self.since > REST_S)

    def step(self, now: float, pointer: tuple[int, int]) -> tuple[int, int]:
        """The screen point of the tip now."""
        if self.resting(now):
            spot = self.perch[1]
            if not self.sits:
                self.at = tuple(a + (b - a) * 0.2 for a, b in zip(self.at, spot))
                self.sits = math.dist(self.at, spot) < 12 * self.scale
            if self.sits:
                self.at = (float(spot[0]), float(spot[1]))
            return round(self.at[0]), round(self.at[1])
        self.sits = False
        if self.target is not None:
            u = min(1.0, max(0.0, (now - self.fly_t) / FLY_S))
            e = u * u * (3 - 2 * u)
            self.at = tuple(a + (b - a) * e for a, b in zip(self.start, self.target))
        else:
            # Beside the pointer, never on top of what it points at.
            goal = (pointer[0] + 14 * self.scale, pointer[1] + 16 * self.scale)
            self.at = tuple(a + (b - a) * 0.25 for a, b in zip(self.at, goal))
        return round(self.at[0]), round(self.at[1])

    def visible(self, now: float) -> bool:
        if self.shy and self.resting(now):
            return False
        return self.rests or self.state != "idle" or now - self.since < IDLE_HIDE_S

    def frame(self, now: float) -> tuple[str, str, int]:
        if self.sits:
            breath = 0 if self.awake else int(now / BREATH_S * PHASES) % PHASES
            return self.perch[0], "awake" if self.awake else "", breath
        phase = int(now / CYCLE_S * PHASES) % PHASES if self.state in ANIMATED else 0
        return self.state, self.label, phase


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

    class MONITOR(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("all", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

    def api(dll, name, result, *args):
        f = getattr(dll, name)
        f.restype, f.argtypes = result, args
        return f

    P = ctypes.POINTER
    create = api(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4,
                 w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)  # fmt: skip
    affinity = api(user32, "SetWindowDisplayAffinity", w.BOOL, w.HWND, w.DWORD)
    show = api(user32, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
    place = api(user32, "SetWindowPos", w.BOOL, w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT)
    get_dc = api(user32, "GetDC", w.HDC, w.HWND)
    cursor = api(user32, "GetCursorPos", w.BOOL, P(w.POINT))
    peek = api(user32, "PeekMessageW", w.BOOL, P(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
    dispatch = api(user32, "DispatchMessageW", ctypes.c_ssize_t, P(w.MSG))
    update = api(user32, "UpdateLayeredWindow", w.BOOL, w.HWND, w.HDC, P(w.POINT), P(w.SIZE), w.HDC, P(w.POINT),
                 w.DWORD, P(BLEND), w.DWORD)  # fmt: skip
    get_long = api(user32, "GetWindowLongW", w.LONG, w.HWND, ctypes.c_int)
    set_long = api(user32, "SetWindowLongW", w.LONG, w.HWND, ctypes.c_int, w.LONG)
    capture = api(user32, "SetCapture", w.HWND, w.HWND)
    release = api(user32, "ReleaseCapture", w.BOOL)
    key_state = api(user32, "GetKeyState", ctypes.c_short, ctypes.c_int)
    near = api(user32, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
    memory_dc = api(gdi32, "CreateCompatibleDC", w.HDC, w.HDC)
    section = api(gdi32, "CreateDIBSection", w.HBITMAP, w.HDC, P(HEADER), w.UINT, P(ctypes.c_void_p), w.HANDLE, w.DWORD)
    select = api(gdi32, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)

    scale = user32.GetDpiForSystem() / 96
    width, height = round(SIZE[0] * scale), round(SIZE[1] * scale)
    LAYERED, TRANSPARENT, TOPMOST, TOOLWINDOW, NOACTIVATE = 0x80000, 0x20, 0x8, 0x80, 0x8000000
    hwnd = create(LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE, "Static", "Freefall companion",
                  0x80000000 | 0x100, 0, 0, width, height, None, None, None, None)  # fmt: skip
    if not hwnd:
        print(f"no window (Windows error {ctypes.get_last_error()})", flush=True)
        return 1
    EXCLUDE_FROM_CAPTURE = 0x11
    if not affinity(hwnd, EXCLUDE_FROM_CAPTURE):
        print("Windows cannot hide it from screenshots (needs Windows 10 version 2004 or later)", flush=True)
        return 1

    dc = memory_dc(get_dc(None))
    bits = ctypes.c_void_p()
    header = HEADER(ctypes.sizeof(HEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    select(dc, section(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0))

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

    def pointer() -> tuple[int, int]:
        p = w.POINT()
        return (p.x, p.y) if cursor(ctypes.byref(p)) else (0, 0)

    info = api(user32, "GetMonitorInfoW", w.BOOL, w.HANDLE, P(MONITOR))

    def area(point) -> tuple[int, int, int, int]:
        """The screen nearest to a point, without its taskbar."""
        m = MONITOR(ctypes.sizeof(MONITOR))
        info(near(w.POINT(round(point[0]), round(point[1])), 2), ctypes.byref(m))
        return m.work.left, m.work.top, m.work.right, m.work.bottom

    def full_screen() -> bool:
        """A film, a game or a presentation fills the screen."""
        state = ctypes.c_int()
        ctypes.WinDLL("shell32").SHQueryUserNotificationState(ctypes.byref(state))
        return state.value in (2, 3, 4)

    def touchable(on: bool) -> None:
        style = get_long(hwnd, -20)
        set_long(hwnd, -20, style & ~TRANSPARENT if on else style | TRANSPARENT)

    c = Companion(scale, time.monotonic(), pointer())
    print("ready", flush=True)
    tip = (round(TIP[0] * scale), round(TIP[1] * scale))
    drawn = placed = closing = None
    shown = solid = away = False
    looked = float("-inf")  # when the screen was last checked
    held = None  # where the button went down on the cat
    moved = False
    frames = Frames(scale)
    msg = w.MSG()
    while True:
        now = time.monotonic()
        while peek(ctypes.byref(msg), None, 0, 0, 1):
            if msg.message == 0x201 and c.sits:  # WM_LBUTTONDOWN
                held, moved = pointer(), False
                capture(hwnd)
            dispatch(ctypes.byref(msg))
        while not inbox.empty():
            m = inbox.get()
            if m is None:
                closing = now + (LINGER_S if c.state in ("done", "error") else 0)
            else:
                c.command(m, now)
        if closing is not None and now >= closing:
            return 0
        if held is not None:
            here = pointer()
            moved = moved or math.dist(here, held) > 6 * scale
            if moved and c.sits:
                c.place = here
                c.settle(area(here))
            if key_state(1) >= 0 or not c.sits:  # let go, or there is work
                release()
                held = None
                if moved:
                    c.place = c.perch[1]
                    print(json.dumps({"rest": list(c.place)}), flush=True)
                else:
                    print(json.dumps({"clicked": True}), flush=True)
        elif c.rests and now - looked > 1:
            looked = now
            c.settle(area(c.place or (0, 0)))
            away = full_screen()
        x, y = c.step(now, pointer())
        if c.sits != solid:
            solid = c.sits
            touchable(solid)
        frame, visible = c.frame(now), c.visible(now) and not (c.sits and away)
        if visible:
            at = w.POINT(x - tip[0], y - tip[1])
            if c.sits:
                at = w.POINT(*cat.origin(*c.perch, width, height))
            if frame != drawn and (pixels := frames.get(frame)) is not None:
                ctypes.memmove(bits, pixels, width * height * 4)
                size, zero, blend = w.SIZE(width, height), w.POINT(0, 0), BLEND(0, 0, 255, 1)
                update(hwnd, None, ctypes.byref(at), ctypes.byref(size), dc, ctypes.byref(zero), 0,
                       ctypes.byref(blend), 2)  # fmt: skip
                drawn, placed = frame, (x, y)
            elif (x, y) != placed and drawn is not None and (drawn[0] in cat.EDGES) == c.sits:
                place(hwnd, w.HWND(-1), at.x, at.y, 0, 0, 0x1 | 0x10)  # topmost, same size, no focus
                placed = (x, y)
        if visible != shown and (drawn is not None or not visible):
            show(hwnd, 8 if visible else 0)  # shown without taking focus
            shown = visible
        calm = c.sits and held is None
        time.sleep(0.1 if not visible else 1 / 20 if calm else 1 / FPS)


if __name__ == "__main__":
    sys.exit(run())
