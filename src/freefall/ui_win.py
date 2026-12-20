"""The look of Freefall's Windows app, after the Mac one: colours, fonts, the
logo, the sunset banner, buttons and the approval window. customtkinter (MIT)
draws the rounded widgets. A colour pair is (light theme, dark theme)."""

from __future__ import annotations

import ctypes
import json
import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ICON = Path(__file__).with_name("freefall.ico")
PAGE = ("#ffffff", "#1d1e23")
CARD = ("#f3f4f7", "#15161a")
LINE = ("#dfe2e8", "#2b2d34")
TEXT = ("#15171c", "#f3f4f7")
DIM = ("#50555f", "#a5a9b4")
BRAND, BRAND_HOVER = "#d9501f", "#c0420f"
GOOD, BAD = ("#137a50", "#5ac882"), ("#b3261e", "#ff8a80")
BUBBLE = ("#fde8df", "#4a2a1f")  # what the user said
QUIET, QUIET_HOVER = ("#eceef2", "#2c2e36"), ("#e0e3e9", "#373a44")
SKY = [(0.0, (150, 176, 232)), (0.35, (200, 208, 230)), (0.62, (236, 201, 168)), (1.0, (233, 164, 128))]
GLYPHS = {"mic": "\ue720", "gear": "\ue713", "close": "\ue8bb", "hide": "\ue921", "send": "\ue74a"}
GLYPHS |= {"mini": "\ue73f", "full": "\ue740", "check": "\ue73e", "history": "\ue81c"}


SIZE = 1.0  # of all text, as a window sets it from the settings


def font(size: int, weight: str = "normal"):
    import customtkinter as ctk

    return ctk.CTkFont("Segoe UI Semibold" if weight == "bold" else "Segoe UI", round(size * SIZE))


def glyph_font(size: int):
    """The icons Windows itself uses: Fluent on 11, MDL2 on 10 (same codes)."""
    import tkinter.font as tkfont

    import customtkinter as ctk

    new = "Segoe Fluent Icons"
    return ctk.CTkFont(new if new in tkfont.families() else "Segoe MDL2 Assets", size)


def drop(size: int, glow: bool = False) -> Image.Image:
    """The logo, `size` pixels square."""
    from .overlay_win import ORANGE, _drop

    n = size * 8  # supersampled
    body, edge = _drop(1.0), _drop(1.0, 2.5)
    low = min(min(p) for p in edge)
    span = max(max(p) for p in edge) - low
    room = 0.16 if glow else 0.02
    k = n * (1 - 2 * room) / span

    def at(points):
        return [((x - low) * k + n * room, (y - low) * k + n * room) for x, y in points]

    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    if glow:
        halo = Image.new("RGBA", (n, n), (*ORANGE[1], 0))
        ImageDraw.Draw(halo).polygon(at(edge), fill=(*ORANGE[1], 130))
        img.alpha_composite(halo.filter(ImageFilter.GaussianBlur(n * 0.06)))
    ImageDraw.Draw(img).polygon(at(edge), fill=(255, 255, 255, 255))
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).polygon(at(body), fill=255)
    column = Image.new("RGB", (1, n))
    for y in range(n):
        column.putpixel((0, y), tuple(round(a + (b - a) * y / n) for a, b in zip(*ORANGE)))
    img.paste(column.resize((n, n)), (0, 0), mask)
    return img.resize((size, size), Image.LANCZOS)


def sign(size: int, finished: bool) -> Image.Image:
    """The mark before a step: a tick in a disc, or a ring while it runs."""
    n = size * 4
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if finished:
        draw.ellipse([0, 0, n - 1, n - 1], fill=(58, 38, 32, 255))
        tick = [(n * 0.3, n * 0.52), (n * 0.45, n * 0.67), (n * 0.71, n * 0.35)]
        draw.line(tick, fill=(240, 112, 63, 255), width=round(n * 0.09), joint="curve")
    else:
        draw.ellipse([n * 0.12, n * 0.12, n * 0.88, n * 0.88], outline=(240, 180, 60, 255), width=round(n * 0.12))
    return img.resize((size, size), Image.LANCZOS)


def sky(width: int, height: int) -> Image.Image:
    column = Image.new("RGB", (1, height))
    for y in range(height):
        u = y / max(1, height - 1)
        (a, ca), (b, cb) = next((p, q) for p, q in zip(SKY, SKY[1:]) if u <= q[0])
        v = (u - a) / (b - a)
        column.putpixel((0, y), tuple(round(m + (n - m) * v) for m, n in zip(ca, cb)))
    return column.resize((width, height)).convert("RGBA")


def banner(width: int, height: int, names: list[str], chosen: str, scale: float):
    """(picture, {name: (x1, y1, x2, y2)}): the sunset with a pill per model
    and the drop at the chosen one. Sizes are in pixels."""
    s = scale * 2  # supersampled
    img = sky(width * 2, height * 2)
    try:
        f = ImageFont.truetype("seguisb.ttf", round(14 * s))
    except OSError:
        f = ImageFont.load_default(round(14 * s))
    boxes = {}
    for i, name in enumerate(names):
        w, h = f.getlength(name) + 30 * s, 34 * s
        cx, cy = img.width * (i + 0.5) / len(names), img.height * (0.28 + 0.17 * (i % 2))
        box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        pill = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(pill)
        draw.rounded_rectangle(box, radius=h / 2, fill=(255, 255, 255, 255 if name == chosen else 165))
        img.alpha_composite(pill)
        ImageDraw.Draw(img).text((cx, cy), name, font=f, fill=(21, 23, 28, 255), anchor="mm")
        boxes[name] = tuple(round(v / 2) for v in box)
    if chosen in boxes:
        _, _, x2, y2 = boxes[chosen]
        img.alpha_composite(drop(round(60 * s), glow=True), (round(x2 * 2 - 34 * s), round(y2 * 2 - 14 * s)))
    return img.resize((width, height), Image.LANCZOS), boxes


def theme(data_dir=None) -> None:
    """Light or dark as set, else as Windows' apps are."""
    import customtkinter as ctk

    from . import settings

    ctk.set_appearance_mode(settings.pref(data_dir or settings.data_folder(), "theme"))


def slim(frame) -> None:
    """A thin scrollbar on a CTkScrollableFrame, there only when it scrolls.
    (customtkinter has no option for either; its version is pinned.)"""
    bar, canvas = frame._scrollbar, frame._parent_canvas
    bar.configure(width=10, fg_color="transparent", button_color=LINE, button_hover_color=DIM)
    frame._parent_frame.grid_columnconfigure(1, minsize=round(10 * frame.winfo_fpixels("1i") / 96))

    def moved(first, last) -> None:
        bar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            bar.grid_remove()
        else:
            bar.grid()

    canvas.configure(yscrollcommand=moved)


def main_button(parent, text: str, command, **kw):
    import customtkinter as ctk

    look = {"fg_color": BRAND, "hover_color": BRAND_HOVER, "text_color": "#ffffff", "corner_radius": 9, "height": 38}
    return ctk.CTkButton(parent, text=text, command=command, font=font(14, "bold"), **{**look, **kw})


def quiet_button(parent, text: str, command, **kw):
    import customtkinter as ctk

    look = {"fg_color": QUIET, "hover_color": QUIET_HOVER, "text_color": TEXT, "corner_radius": 9, "height": 38}
    return ctk.CTkButton(parent, text=text, command=command, font=font(14), **{**look, **kw})


def image(picture: Image.Image, scale: float):
    """A CTkImage at the picture's own pixels."""
    import customtkinter as ctk

    return ctk.CTkImage(picture, size=(picture.width / scale, picture.height / scale))


def frame_of(window) -> int:
    return int(window.wm_frame(), 16)


def front(window) -> None:
    """Show it over the other windows. Windows may refuse it the keyboard (it
    was opened by voice), but it is not left behind the window in use."""
    window.deiconify()
    window.attributes("-topmost", True)
    window.lift()
    window.focus_force()
    window.after(400, lambda: window.attributes("-topmost", False))


def polish(window, private: bool) -> bool:
    """Round corners; `private`: leave it out of screen captures. False when
    Windows cannot."""
    from ctypes import wintypes as w

    hwnd, round_corners = frame_of(window), ctypes.c_int(2)
    ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(w.HWND(hwnd), 33, ctypes.byref(round_corners), 4)
    if not private:
        return True
    user32 = ctypes.WinDLL("user32")
    user32.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
    return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))


def approval(
    window, title: str, text: str, buttons: list, default, seconds: float | None, answer, private: bool = True
):
    """Fill `window` with a question. `buttons`: [label, explanation, value],
    the first is the main one. `answer` gets one value, once: the default
    after `seconds` (None: it waits), on Esc and when it is closed. No button has the focus,
    so a key meant for another app does not press one. Returns a function that
    closes it with the default."""
    import customtkinter as ctk

    window.withdraw()
    window.title("Freefall")
    window.overrideredirect(True)
    window.attributes("-topmost", True)
    scale = window.winfo_fpixels("1i") / 96
    page = ctk.CTkFrame(window, fg_color=PAGE, corner_radius=0)
    page.pack(fill="both", expand=True)
    inside = ctk.CTkFrame(page, fg_color="transparent")
    inside.pack(padx=24, pady=(20, 14))
    head = ctk.CTkFrame(inside, fg_color="transparent")
    head.pack(fill="x")
    ctk.CTkLabel(head, text="", image=image(drop(round(28 * scale)), scale)).pack(side="left", padx=(0, 10))
    ctk.CTkLabel(head, text=title, font=font(18, "bold"), text_color=TEXT).pack(side="left")
    words = {"justify": "left", "anchor": "w", "text_color": DIM}
    ctk.CTkLabel(inside, text=text, font=font(14), wraplength=400, **words).pack(fill="x", pady=(12, 14))
    left = {"s": seconds and math.ceil(seconds), "open": True}

    def close(value) -> None:
        if left["open"]:
            left["open"] = False
            window.destroy()
            answer(value)

    for i, (label, detail, value) in enumerate(buttons):
        make = main_button if i == 0 else quiet_button
        make(inside, label, lambda v=value: close(v), width=400).pack(fill="x", pady=(0, 2 if detail else 8))
        if detail:
            note = ctk.CTkLabel(inside, text=detail, font=font(12), wraplength=390, **words)
            note.pack(fill="x", padx=4, pady=(0, 10))
    count = ctk.CTkLabel(inside, text="", font=font(12), height=16, **words)
    count.pack(fill="x", padx=4)

    def second() -> None:
        if not left["open"]:
            return
        if left["s"] is None:
            count.configure(text="Esc means no. Drag this window to look behind it.")
            return
        if left["s"] <= 0:
            close(default)
            return
        count.configure(text=f"No answer in {left['s']} s means no. Esc does too.")
        left["s"] -= 1
        window.after(1000, second)

    second()
    grab = [0, 0]
    window.bind("<Button-1>", lambda e: grab.__setitem__(slice(None), [e.x_root, e.y_root]))

    def drag(e) -> None:
        x, y = window.winfo_x() + e.x_root - grab[0], window.winfo_y() + e.y_root - grab[1]
        grab[:] = [e.x_root, e.y_root]
        window.geometry(f"+{x}+{y}")

    window.bind("<B1-Motion>", drag)
    window.bind("<Escape>", lambda _: close(default))
    window.protocol("WM_DELETE_WINDOW", lambda: close(default))
    window.update_idletasks()
    wide, high = window.winfo_reqwidth(), window.winfo_reqheight()
    x, y = (window.winfo_screenwidth() - wide) // 2, (window.winfo_screenheight() - high) // 3
    window.geometry(f"{wide}x{high}+{x}+{y}")
    window.deiconify()
    window.update()
    polish(window, private)
    window.lift()
    window.focus_force()
    return lambda value=default: close(value)


def ask(title: str, text: str, buttons: list, default, seconds: float | None = 60):
    """A question in a window of its own, before the bar exists. Blocks."""
    import tkinter as tk

    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    theme()
    root = tk.Tk()
    got: list = []

    def answer(value) -> None:
        got.append(value)
        root.quit()

    approval(root, title, text, buttons, default, seconds, answer)
    root.mainloop()
    return got[0] if got else default


FIRST_ANSWER = 100  # exit codes of the window's own process: 100 is the first button


def ask_apart(title: str, text: str, labels: list[str], seconds: float | None = 60) -> int | None:
    """`ask` in a process of its own, as tkinter and the session's threads do
    not mix. The button's number, or None for no answer. Blocks."""
    from .overlay import helper_command

    question = json.dumps({"title": title, "text": text, "labels": labels, "seconds": seconds})
    p = subprocess.run(
        helper_command(__name__), input=question, encoding="utf-8", stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    )  # fmt: skip
    if p.returncode < 0 or p.returncode == 1 or p.returncode >= FIRST_ANSWER + len(labels):
        raise OSError("its window did not open")
    return p.returncode - FIRST_ANSWER if p.returncode >= FIRST_ANSWER else None


if __name__ == "__main__":
    q = json.loads(sys.stdin.read())
    choices = [[label, "", FIRST_ANSWER + i] for i, label in enumerate(q["labels"])]
    sys.exit(ask(q["title"], q["text"], choices, 0, q["seconds"]))
