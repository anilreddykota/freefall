"""The on-screen bar of `freefall talk` on Windows: type a request, Stop, close.

Runs as its own process (`bar.py` starts it). Like the companion it is left out
of screen captures and is not shown when Windows cannot do that. JSON lines on
stdin: {"state": "working"}, {"note": "You: open notepad"}, {"through": true}
(clicks pass through it until false), {"mode": "full" | "mini" | "hidden"},
{"key": "Ctrl+Space"}, {"hands": true} (it listens without the key), {"heard": "and bold"},
{"question": {...}} (see ui_win.approval), {"reply": 101} (its answer, spoken). On
stdout, after "ready" (rect is null while hidden):

    {"pid": 1, "rect": [x, y, x2, y2]}   {"through": true}   {"mode": "mini"}
    {"submit": "open notepad"}   {"stop": true}   {"settings": true}   {"quit": true}
    {"id": 1, "answer": 101}   {"hands": true} (toggle it)   {"clear": true} (the drawings)
    {"history": true} (the conversations window)   {"new": true} (conversation)

An icon near the clock brings a hidden bar back.
"""

from __future__ import annotations

import ctypes
import json
import queue
import sys
import threading
import time
from pathlib import Path

BG, FIELD, LINE, HOVER = "#1d1e23", "#15161a", "#2b2d34", "#2c2e36"
FG, DIM, ORANGE = "#f3f4f7", "#a5a9b4", "#f0703f"
COLOURS = {"idle": "#6b6f78", "listening": "#e8663c", "thinking": "#e8663c", "working": "#e8663c"}
COLOURS |= {"paused": "#f0b43c", "error": "#eb5a78", "done": "#5ac882"}
NAMES = {"listening": "Listening", "thinking": "Thinking", "working": "Working", "paused": "Waiting for you"}
NAMES |= {"error": "Stopped", "done": "Done", "idle": "Ready"}
BUSY = {"listening", "thinking", "working", "paused"}
TRAY_CLASS, SHOW_MESSAGE = "FreefallTray", "FreefallShow"
MODES = ("full", "mini", "hidden")
MAX_NOTE = 38
MINI_NOTE = 17
MAX_STEPS = 4
MAX_TEXT = 2000


def note_of(text: str, limit: int = MAX_NOTE) -> str:
    """One line that fits the bar."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def tray(post) -> None:
    """The icon near the clock, on its own thread. Click: show or hide the
    bar. Right click: the menu. `post` gets the same messages as stdin."""
    import win32con
    import win32gui

    NOTIFY = win32con.WM_USER + 20
    items = [("Show bar", {"mode": "full"}), ("Mini bar", {"mode": "mini"}), ("Hide bar", {"mode": "hidden"})]
    items += [("Hands-free on or off", {"ask": "hands"}), ("Clear drawings", {"ask": "clear"})]
    items += [("Conversations", {"ask": "history"}), ("New conversation", {"ask": "new"})]
    items += [("Settings", {"ask": "settings"}), ("Stop", {"ask": "stop"}), ("Close Freefall", {"ask": "quit"})]

    def menu(hwnd) -> None:
        m = win32gui.CreatePopupMenu()
        for i, (text, _) in enumerate(items, 1):
            if i == 4:
                win32gui.AppendMenu(m, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(m, win32con.MF_STRING, i, text)
        win32gui.SetForegroundWindow(hwnd)  # so it closes on a click elsewhere
        flags = win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY | win32con.TPM_RIGHTBUTTON
        picked = win32gui.TrackPopupMenu(m, flags, *win32gui.GetCursorPos(), 0, hwnd, None)
        win32gui.DestroyMenu(m)
        if picked:
            post(items[picked - 1][1])

    def on_notify(hwnd, msg, wparam, lparam):
        if lparam == win32con.WM_LBUTTONUP:
            post({"mode": "toggle"})
        elif lparam == win32con.WM_RBUTTONUP:
            menu(hwnd)
        return 0

    icon = win32gui.LoadImage(
        0, str(Path(__file__).with_name("freefall.ico")), win32con.IMAGE_ICON, 0, 0,
        win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
    )  # fmt: skip

    def add(hwnd, *_):
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (hwnd, 0, flags, NOTIFY, icon, "Freefall"))
        return 0

    wc = win32gui.WNDCLASS()
    wc.lpszClassName = TRAY_CLASS
    # TaskbarCreated: Explorer restarted and lost the icon.
    show = win32gui.RegisterWindowMessage(SHOW_MESSAGE)  # from a second start of the app
    wc.lpfnWndProc = {
        NOTIFY: on_notify,
        win32gui.RegisterWindowMessage("TaskbarCreated"): add,
        show: lambda *_: post({"mode": "show"}) or 0,
    }
    win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindow(wc.lpszClassName, "Freefall", 0, 0, 0, 0, 0, 0, 0, 0, None)
    add(hwnd)
    post({"tray": hwnd})
    win32gui.PumpMessages()


def fit(x: int, bottom: int, width: int, height: int, area) -> tuple[int, int]:
    """(left, top) that keeps the whole bar inside `area` (left, top, right, bottom)."""
    left, top, right, low = area
    return max(left, min(x, right - width)), max(top, min(bottom, low) - height)


class Past:
    """Earlier requests, for Up and Down in the text field."""

    def __init__(self):
        self.items: list[str] = []
        self.at = 0

    def add(self, text: str) -> None:
        self.items = [t for t in self.items if t != text][-49:] + [text]
        self.at = len(self.items)

    def move(self, by: int) -> str:
        self.at = max(0, min(len(self.items), self.at + by))
        return self.items[self.at] if self.at < len(self.items) else ""


class Steps:
    """The request that is running, as the bar lists it. No Windows calls."""

    def __init__(self):
        self.title = self.state = ""
        self.began = self.ended = 0.0
        self.rows: list[list] = []  # [what, began, ended or None]

    def start(self, title: str, now: float) -> None:
        self.title, self.began, self.ended, self.state, self.rows = title, now, 0.0, "working", []

    def clear(self) -> None:
        self.title, self.rows, self.state = "", [], ""

    def heard(self, text: str, now: float) -> None:
        """New words while it runs: a line of their own."""
        if self.title and self.state == "working":
            if self.rows and self.rows[-1][2] is None:
                self.rows[-1][2] = now
            self.rows.append([f'You: "{text}"', now, now])

    def show(self, state: str, label: str, now: float) -> None:
        if not self.title or self.state != "working":
            return
        what = label or NAMES.get(state, "")
        busy = state in ("thinking", "working")
        if not busy and state not in ("done", "error", "paused"):
            return
        if self.rows and self.rows[-1][2] is None:
            if busy and self.rows[-1][0] == what:
                return
            if self.rows[-1][0] == NAMES["thinking"]:
                self.rows.pop()  # a finished think is not worth a line
            else:
                self.rows[-1][2] = now
        if busy:
            self.rows.append([what, now, None])
        else:
            self.state, self.ended = state, now

    def lines(self) -> list[tuple[str, str, bool]]:
        """(what, how long, finished), the last MAX_STEPS."""
        return [
            (what, f"{end - start:.1f} s" if end and end > start else "", end is not None)
            for what, start, end in self.rows[-MAX_STEPS:]
        ]

    def clock(self, now: float) -> str:
        s = int((self.ended or now) - self.began)
        return f"{s // 60}:{s % 60:02d}"


def run() -> int:
    import tkinter as tk
    from ctypes import wintypes as w

    try:
        import customtkinter as ctk
    except ImportError:
        print('it needs the app extra: uv pip install -e ".[app]"', flush=True)
        return 1

    from . import ui_win as ui
    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = w.HWND
    user32.SetForegroundWindow.argtypes = [w.HWND]
    user32.AllowSetForegroundWindow.argtypes = [ctypes.c_int]
    user32.IsWindow.argtypes = [w.HWND]
    user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, w.LONG]
    user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    scale = user32.GetDpiForSystem() / 96
    me = ctypes.WinDLL("kernel32").GetCurrentProcessId()

    def px(n: float) -> int:
        return round(n * scale)

    def say(**msg) -> None:
        if "settings" in msg or "history" in msg:
            user32.AllowSetForegroundWindow(-1)  # the window this opens may come to the front
        print(json.dumps(msg), flush=True)

    ctk.set_appearance_mode("dark")  # the bar is dark on any desktop, as on the Mac
    root = tk.Tk()
    root.withdraw()
    root.title("Freefall bar")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=BG)

    view = {"mode": "full", "shown": "full", "note": "", "hint": "", "at": {}, "drawn": None, "key": "", "hands": False}
    steps, heads_up = Steps(), {"text": ""}
    last = {"window": None}  # where the user was working
    past = Past()
    glyphs, mono = ui.glyph_font(13), ctk.CTkFont("Consolas", 12)
    movable: list = []

    def give_back() -> None:
        """The request acts where the user was, not in this bar."""
        if last["window"] and user32.IsWindow(last["window"]):
            user32.SetForegroundWindow(last["window"])

    def submit(_=None) -> None:
        text = " ".join(entry.get().split())[:MAX_TEXT]
        if text:
            past.add(text)
            entry.delete(0, "end")
            give_back()
            say(submit=text)

    def stop(_=None) -> None:
        give_back()
        say(stop=True)

    def recall(by: int) -> str:
        entry.delete(0, "end")
        entry.insert(0, past.move(by))
        return "break"

    def plain(parent):
        f = ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0)
        movable.append(f)
        return f

    def words(parent, text="", size=13, colour=FG, weight="normal", **kw):
        label = ctk.CTkLabel(parent, text=text, font=ui.font(size, weight), text_color=colour, height=20, **kw)
        movable.append(label)
        return label

    def icon(parent, glyph: str, hint: str, act, right: int = 0) -> None:
        """A small button; its hint takes the status' place while pointed at."""
        b = ctk.CTkButton(parent, text=ui.GLYPHS[glyph], font=glyphs, width=28, height=28, corner_radius=7)
        b.configure(command=act, fg_color="transparent", hover_color=HOVER, text_color=DIM)
        b.pack(side="right", padx=(2, right))
        b.bind("<Enter>", lambda _: write(hint=hint), add="+")
        b.bind("<Leave>", lambda _: write(hint=""), add="+")

    def stop_button(parent):
        b = ctk.CTkButton(parent, text="\u25a0  Stop", font=ui.font(13, "bold"), width=76, height=28, corner_radius=14)
        b.configure(command=stop, fg_color=FIELD, hover_color="#5a2a35", border_width=1, border_color=LINE)
        return b

    def write(hint: str | None = None) -> None:
        if hint is not None:
            view["hint"] = hint
        text = view["hint"] or view["note"]
        # The card says how the request ended: no need to say it twice.
        ended = NAMES.get(steps.state) if steps.title and steps.state != "working" else None
        if heads_up["text"]:
            ended = "Needs a look"
        if view.get("speaking"):
            ended = "Speaking"
        status.configure(text=note_of(view["hint"] or ended or text))
        mini_note.configure(text=note_of(text, MINI_NOTE))

    def mark(parent, **pack) -> None:
        label = ctk.CTkLabel(parent, text="", image=logo, width=22, height=28)
        label.pack(side="left", **pack)
        movable.append(label)

    full, mini = plain(root), plain(root)
    logo = ui.image(ui.drop(px(22)), scale)
    signs = [ui.image(ui.sign(px(20), finished), scale) for finished in (False, True)]

    # Full: name and status, the field, then the request that is running.
    top = plain(full)
    top.pack(fill="x", padx=(14, 10), pady=(10, 0))
    mark(top)
    words(top, "Freefall", 15, weight="bold").pack(side="left", padx=(8, 12))
    dot = words(top, "\u25cf", 11, COLOURS["done"])
    dot.pack(side="left")
    icon(top, "close", "Close Freefall", lambda: say(quit=True))
    icon(top, "hide", "Hide. Back from the icon near the clock", lambda: set_mode("hidden"))
    icon(top, "mini", "Mini bar", lambda: set_mode("mini"))
    icon(top, "gear", "Settings", lambda: say(settings=True))
    icon(top, "history", "Conversations", lambda: say(history=True))
    status = words(top, colour=DIM, anchor="w")
    status.pack(side="left", fill="x", expand=True, padx=(5, 8))

    field = ctk.CTkFrame(full, fg_color=FIELD, corner_radius=12, border_width=1, border_color=LINE)
    field.pack(fill="x", padx=14, pady=(8, 14))

    def mic_button(parent, size: int):
        """Listens without the key, on or off."""
        b = ctk.CTkButton(parent, text=ui.GLYPHS["mic"], font=ui.glyph_font(15), width=size, height=size)
        b.configure(corner_radius=size // 2, command=lambda: say(hands=True), border_width=0)
        b.configure(fg_color="transparent", hover_color=HOVER, text_color=ORANGE)
        b.bind(
            "<Enter>", lambda _: write(hint="Stop listening" if view["hands"] else "Listen without the key"), add="+"
        )
        b.bind("<Leave>", lambda _: write(hint=""), add="+")
        return b

    mic = mic_button(field, 34)
    mic.pack(side="left", padx=(6, 0), pady=5)
    send = ctk.CTkButton(field, text=ui.GLYPHS["send"], font=glyphs, width=32, height=32, corner_radius=9)
    send.configure(command=submit, fg_color=ui.BRAND, hover_color=ui.BRAND_HOVER, text_color="#ffffff")
    send.pack(side="right", padx=6, pady=6)
    chip = ctk.CTkLabel(field, text="", font=mono, text_color=DIM, fg_color="#23252c", corner_radius=7, height=26)
    entry = ctk.CTkEntry(field, placeholder_text="Ask Freefall to do something", font=ui.font(15), height=34)
    entry.configure(fg_color=FIELD, border_width=0, text_color=FG, placeholder_text_color="#8b8f9a")
    entry.pack(side="left", fill="x", expand=True, padx=(2, 6), pady=5)
    entry.bind("<Return>", submit)
    entry.bind("<Up>", lambda _: recall(-1))
    entry.bind("<Down>", lambda _: recall(1))
    entry.bind("<FocusIn>", lambda _: field.configure(border_color=ORANGE), add="+")
    entry.bind("<FocusOut>", lambda _: field.configure(border_color=LINE), add="+")

    card = ctk.CTkFrame(full, fg_color=FIELD, corner_radius=12)
    movable.append(card)
    card_top = plain(card)
    card_top.pack(fill="x", padx=12, pady=(10, 4))
    card_stop = stop_button(card_top)
    card_stop.pack(side="right")
    clock = ctk.CTkLabel(card_top, text="", font=ctk.CTkFont("Consolas", 13), text_color=DIM, height=28)
    clock.pack(side="right", padx=10)
    title = words(card_top, size=14, weight="bold", anchor="w")
    title.pack(side="left", fill="x", expand=True)
    lines = []
    for _ in range(MAX_STEPS):
        line = plain(card)
        sign = ctk.CTkLabel(line, text="", width=20, height=22)
        sign.pack(side="left")
        took = ctk.CTkLabel(line, text="", font=mono, text_color="#8b8f9a", height=20)
        took.pack(side="right")
        what = words(line, anchor="w")
        what.pack(side="left", fill="x", expand=True, padx=(8, 0))
        lines.append((line, sign, what, took))
    outcome = words(card, colour=DIM, anchor="w", justify="left", wraplength=480)

    # Mini: one line.
    mark(mini, padx=(12, 0), pady=8)
    mini_dot = words(mini, "\u25cf", 11, COLOURS["done"])
    mini_dot.pack(side="left", padx=(8, 0))
    icon(mini, "full", "Full bar", lambda: set_mode("full"), right=10)
    mini_mic = mic_button(mini, 28)
    mini_mic.pack(side="right", padx=(2, 0))
    mini_stop = stop_button(mini)
    mini_stop.pack(side="right", padx=(4, 2))
    mini_note = words(mini, anchor="w")
    mini_note.pack(side="left", fill="x", expand=True, padx=(5, 4))

    def draw(now: float) -> None:
        """The card: what is running, or how the last request ended."""
        over = steps.state in ("done", "error", "paused")
        ending = note_of(view["note"], 220) if over and view["note"] != NAMES.get(steps.state) else ""
        rows = steps.lines()
        # Without a request a long note is trouble: the card has room for all of it.
        trouble = view["note"] if not steps.title and len(view["note"]) > MAX_NOTE else ""
        if trouble != heads_up["text"]:
            heads_up["text"] = trouble
            write()
        ending = ending or note_of(heads_up["text"], 300)
        busy = not over or view.get("speaking")
        look = (steps.title, steps.state, rows, ending, busy, steps.clock(now) if steps.title else "")
        if look == view["drawn"]:
            return
        view["drawn"] = look
        if not steps.title and not ending:
            card.pack_forget()
        else:
            title.configure(text=note_of(steps.title, 42) or "Heads up")
            clock.configure(text=look[5])
            for line, *_ in lines:
                line.pack_forget()
            outcome.pack_forget()
            for (line, sign, what, took), (label, seconds, finished) in zip(lines, rows):
                sign.configure(image=signs[finished])
                what.configure(text=note_of(label, 52))
                took.configure(text=seconds)
                line.pack(fill="x", padx=12, pady=1)
            if ending:
                outcome.configure(text=ending)
                outcome.pack(fill="x", padx=14, pady=(4, 2))
            if not busy or not steps.title:
                card_stop.pack_forget()
            else:
                card_stop.pack(side="right", before=clock)
            card.pack(fill="x", padx=14, pady=(0, 14), ipady=5)
        if view["mode"] == "full":
            root.update_idletasks()
            if full.winfo_reqheight() != root.winfo_height():
                lay_out("full")
                tell_rect()

    class MONITOR(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("all", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

    user32.MonitorFromPoint.restype = w.HANDLE
    user32.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]
    user32.GetMonitorInfoW.argtypes = [w.HANDLE, ctypes.POINTER(MONITOR)]

    def work_area(x: int, y: int) -> tuple[int, int, int, int]:
        """The screen nearest to a point, without its taskbar, as it is now."""
        info = MONITOR(ctypes.sizeof(MONITOR))
        user32.GetMonitorInfoW(user32.MonitorFromPoint(w.POINT(x, y), 2), ctypes.byref(info))
        return info.work.left, info.work.top, info.work.right, info.work.bottom

    def place(mode: str, width: int, height: int) -> tuple[int, int]:
        if at := view["at"].get(mode):
            return fit(*at, width, height, work_area(at[0] + width // 2, at[1]))
        area = work_area(0, 0)
        return fit((area[0] + area[2] - width) // 2, area[3] - px(12), width, height, area)

    def lay_out(mode: str) -> None:
        """Full or mini, where that one was last (first: bottom middle). It
        grows upwards: its lower edge stays."""
        shown, other = (mini, full) if mode == "mini" else (full, mini)
        other.pack_forget()
        shown.pack(fill="both", expand=True)
        root.update_idletasks()
        width, height = px(340 if mode == "mini" else 540), shown.winfo_reqheight()
        x, y = place(mode, width, height)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.update_idletasks()

    lay_out("full")
    if not ui.polish(root, private=True):  # left out of captures
        print("Windows cannot hide it from screenshots (needs Windows 10 version 2004 or later)", flush=True)
        return 1
    hwnd = ui.frame_of(root)
    STYLE, TOOLWINDOW, LAYERED, TRANSPARENT = -20, 0x80, 0x80000, 0x20
    root.attributes("-alpha", 0.995)  # layered, so clicks can pass through

    def through(on: bool) -> None:
        style = user32.GetWindowLongW(hwnd, STYLE) | TOOLWINDOW | LAYERED
        user32.SetWindowLongW(hwnd, STYLE, style | TRANSPARENT if on else style & ~TRANSPARENT)
        say(through=on)

    def set_mode(mode: str) -> None:
        if mode == "show" and view["mode"] != "hidden":
            return
        if mode in ("toggle", "show"):
            mode = view["shown"] if view["mode"] == "hidden" else "hidden"
        if mode not in MODES or mode == view["mode"]:
            return
        if mode == "hidden":
            give_back()
            root.withdraw()
        else:
            lay_out(mode)
            view["shown"] = mode
            root.deiconify()
            root.attributes("-topmost", True)
        view["mode"] = mode
        write(hint="")
        say(mode=mode)
        tell_rect()

    def tell_rect() -> None:
        if view["mode"] == "hidden":
            say(pid=me, rect=None)
            return
        r = w.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        say(pid=me, rect=[r.left, r.top, r.right, r.bottom])

    def stay() -> None:
        """Back inside the screen: after a drag, or when a screen went away."""
        view["held"] = False
        x, y = place(view["mode"], root.winfo_width(), root.winfo_height())
        if (x, y) != (root.winfo_x(), root.winfo_y()):
            root.geometry(f"+{x}+{y}")
            root.update_idletasks()

    grab = [0, 0]

    def press(e) -> None:
        view["held"] = True
        grab[:] = [e.x_root - root.winfo_x(), e.y_root - root.winfo_y()]

    def drag(e) -> None:
        x, y = e.x_root - grab[0], e.y_root - grab[1]
        view["at"][view["mode"]] = (x, y + root.winfo_height())
        root.geometry(f"+{x}+{y}")

    for part in movable:
        part.bind("<Button-1>", press)
        part.bind("<B1-Motion>", drag)
        part.bind("<ButtonRelease-1>", lambda _: (stay(), tell_rect()))

    def question(q: dict) -> None:
        def answer(value) -> None:
            view.pop("ask", None)
            give_back()
            say(answer=value, id=q["id"])

        window = tk.Toplevel(root)
        close = ui.approval(window, q["title"], q["text"], q["buttons"], q["default"], q["seconds"], answer)
        view["ask"] = close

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
    threading.Thread(target=tray, args=(inbox.put,), daemon=True).start()

    def mics() -> None:
        """How the microphone looks: open, waiting for the key, or hearing you."""
        hands, hearing = view["hands"], view.get("listening")
        for b in (mic, mini_mic):
            b.configure(fg_color=ui.BRAND if hands else "transparent", hover_color=ui.BRAND_HOVER if hands else HOVER)
            b.configure(text_color="#ffffff" if hands or hearing else ORANGE)
        field.configure(border_color=ORANGE if hands or hearing else LINE)
        chip.configure(text="Hands-free" if hands else view["key"])

    def show(state: str, label: str, now: float) -> None:
        dot.configure(text_color=COLOURS[state])
        mini_dot.configure(text_color=COLOURS[state])
        listening = state == "listening"
        view["listening"] = listening
        mics()
        for b in (card_stop, mini_stop):
            b.configure(text_color="#ff6b81" if state in BUSY else DIM)
        if state in ("done", "paused", "error") and "ask" in view:
            view["ask"]()  # its request is over
        steps.show(state, label, now)
        view["note"] = label or NAMES[state]
        write()

    def tick() -> None:
        now = time.monotonic()
        front = user32.GetForegroundWindow()
        owner = w.DWORD()
        user32.GetWindowThreadProcessId(w.HWND(front), ctypes.byref(owner))
        if front and owner.value != me:  # not this bar, nor the menu of its icon
            last["window"] = front
        while not inbox.empty():
            msg = inbox.get()
            if msg is None:
                if view.get("tray"):
                    import win32gui

                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (view["tray"], 0))
                root.destroy()
                return
            view["tray"] = msg.get("tray", view.get("tray"))
            if "key" in msg:
                view["key"] = msg["key"]
                mics()
                chip.pack(side="right", pady=6, after=send)
            if "mode" in msg:
                set_mode(msg["mode"])
            if msg.get("ask") == "stop":
                stop()
            elif "ask" in msg:
                say(**{msg["ask"]: True})
            if "hands" in msg:
                view["hands"] = bool(msg["hands"])
                mics()
            if "speaking" in msg:
                view["speaking"] = bool(msg["speaking"])
                write()
            if "heard" in msg:
                past.add(str(msg["heard"])[:MAX_TEXT])
                steps.heard(past.items[-1], now)
            if "reply" in msg and "ask" in view:
                view["ask"](msg["reply"])
            if "question" in msg:
                question(msg["question"])
            if "said" in msg:
                past.add(str(msg["said"])[:MAX_TEXT])
                steps.start(past.items[-1], now)
            if msg.get("state") in COLOURS:
                show(msg["state"], msg.get("label", ""), now)
            if "note" in msg:
                view["note"] = str(msg["note"])
                write()
            if "through" in msg:
                through(bool(msg["through"]))
        draw(now)
        if now - view.get("checked", 0) > 1 and view["mode"] != "hidden" and not view.get("held"):
            view["checked"] = now
            before = root.winfo_x(), root.winfo_y()
            stay()
            if before != (root.winfo_x(), root.winfo_y()):
                tell_rect()
        root.after(15, tick)

    root.deiconify()
    root.update()
    print("ready", flush=True)
    tell_rect()
    through(False)
    tick()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(run())
