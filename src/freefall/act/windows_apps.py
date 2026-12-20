"""Windows: open or switch to an app by name, and keep it in front.

`open "Name"` brings a window of that app forward, or starts the app from the
Start menu's own list. Names are only ever matched against open windows and
that list: a path or a command is never run. `Focus` remembers the window the
agent works in, so keys never land in whatever came to the front since.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes as w
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path

from .._win32 import runs_as_admin, secure_desktop
from ..open_links import instant_link, link_error

ADMIN = (
    "it runs as administrator, so Windows ignores every click and key Freefall sends there. Do not try: use say to "
    "tell the user which button to press themselves, then done"
)
START_S = 12.0  # a cold app start
FRONT_S = 1.0
FOLDERS = {"desktop", "documents", "downloads", "pictures", "music", "videos"}
# The taskbar, desktop, Start and search: clicking one brings another window.
SHELL_CLASSES = {
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "XamlExplorerHostIslandWindow",
    "Windows.UI.Core.CoreWindow",
    "Progman",
    "WorkerW",
}
TERMINALS = {
    "windowsterminal", "cmd", "powershell", "pwsh", "conhost", "openconsole", "wsl", "bash", "mintty",
    "alacritty", "wezterm-gui", "putty",
}  # fmt: skip


def _api():
    u = ctypes.WinDLL("user32", use_last_error=True)
    for name, result, *args in (
        ("GetForegroundWindow", w.HWND),
        ("SetForegroundWindow", w.BOOL, w.HWND),
        ("BringWindowToTop", w.BOOL, w.HWND),
        ("ShowWindow", w.BOOL, w.HWND, ctypes.c_int),
        ("IsWindow", w.BOOL, w.HWND),
        ("IsWindowVisible", w.BOOL, w.HWND),
        ("IsIconic", w.BOOL, w.HWND),
        ("WindowFromPoint", w.HWND, w.POINT),
        ("GetAncestor", w.HWND, w.HWND, w.UINT),
        ("GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int),
        ("GetWindowTextW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int),
        ("GetWindowLongW", w.LONG, w.HWND, ctypes.c_int),
        ("GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD)),
        ("AttachThreadInput", w.BOOL, w.DWORD, w.DWORD, w.BOOL),
    ):
        f = getattr(u, name)
        f.restype, f.argtypes = result, args
    return u


class Windows:
    """The Win32 calls, apart from the decisions so tests can replace them."""

    def __init__(self):
        self.u = _api()
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.OpenProcess.restype, self.k.OpenProcess.argtypes = w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]

    def front(self) -> int | None:
        return self.u.GetForegroundWindow()

    def exists(self, hwnd: int) -> bool:
        return bool(self.u.IsWindow(hwnd))

    def pid(self, hwnd: int | None) -> int:
        pid = w.DWORD()
        if hwnd:
            self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def exe(self, hwnd: int | None) -> str:
        """The program's file name without .exe, lower case; "" if unknown."""
        handle = self.k.OpenProcess(0x1000, False, self.pid(hwnd))  # query limited information
        if not handle:
            return ""
        try:
            buf, size = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
            ok = self.k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return Path(buf.value).stem.lower() if ok else ""
        finally:
            self.k.CloseHandle(handle)

    def title(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def admin(self, hwnd: int | None) -> bool:
        return bool(hwnd) and runs_as_admin(self.pid(hwnd))

    def prompt(self) -> bool:
        return secure_desktop()

    def window_class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self.u.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def at(self, x: float, y: float) -> int | None:
        hwnd = self.u.WindowFromPoint(w.POINT(int(x), int(y)))
        return self.u.GetAncestor(hwnd, 2) if hwnd else None  # its root window

    def all(self) -> list[int]:
        """App windows as the taskbar lists them, front to back."""
        found: list[int] = []
        dwm = ctypes.WinDLL("dwmapi")

        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def each(hwnd, _):
            cloaked = w.DWORD()
            dwm.DwmGetWindowAttribute(w.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
            tool = self.u.GetWindowLongW(hwnd, -20) & 0x80
            if self.u.IsWindowVisible(hwnd) and not cloaked.value and not tool and self.title(hwnd):
                if self.window_class(hwnd) not in SHELL_CLASSES:
                    found.append(hwnd)
            return True

        self.u.EnumWindows(each, 0)
        return found

    def bring(self, hwnd: int) -> bool:
        """Put it in front. Windows refuses a background process, so this
        joins the input queue of the window in front for the call."""
        if self.u.IsIconic(hwnd):
            self.u.ShowWindow(hwnd, 9)  # restore
        me = self.k.GetCurrentThreadId()
        other = self.u.GetWindowThreadProcessId(self.u.GetForegroundWindow(), None)
        joined = other and other != me and self.u.AttachThreadInput(me, other, True)
        try:
            self.u.BringWindowToTop(hwnd)
            self.u.SetForegroundWindow(hwnd)
        finally:
            if joined:
                self.u.AttachThreadInput(me, other, False)
        end = time.monotonic() + FRONT_S
        while time.monotonic() < end:
            if self.pid(self.front()) == self.pid(hwnd):
                return True
            time.sleep(0.02)
        return False

    def apps(self) -> dict[str, str]:
        """Start menu apps: name to AppID. Entries that are web links are left out."""
        out = subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; ConvertTo-Json -Compress @(Get-StartApps)",
            ],
            capture_output=True, encoding="utf-8", timeout=20, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout  # fmt: skip
        return {a["Name"]: a["AppID"] for a in json.loads(out or "[]") if "://" not in a["AppID"]}

    def start(self, target: str) -> None:
        os.startfile(target)  # noqa: S606 (an AppsFolder entry, a known folder or a checked link)


def _folded(text: str) -> str:
    return " ".join(text.casefold().split())


def _joined(text: str) -> str:
    """Letters and digits only: "anti-gravity" is "Antigravity"."""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _sound(text: str) -> str:
    """Roughly how it is said: "XAMPP" and "Zamp" are the same."""
    text = re.sub(r"\bx", "s", text.casefold()).replace("ph", "f").replace("ck", "k").replace("z", "s")
    return re.sub(r"(.)\1+", r"\1", _joined(text.replace("c", "k")))


def sounds_like(name: str, options, most: int = 3, least: float = 0.7) -> list[str]:
    """The names with a word that sounds like `name`, the nearest first."""
    said = _sound(name)

    def near(text: str) -> float:
        parts = [_sound(text), *map(_sound, text.split())]
        return max(SequenceMatcher(None, said, p).ratio() for p in parts)

    scores = (
        [(near(text), text) for text in options if not text.casefold().startswith("uninstall")]
        if len(said) >= 3
        else []
    )
    return [text for score, text in sorted(scores, key=lambda s: -s[0]) if score >= least][:most]


def _begins(text: str, key: str) -> bool:
    words = text.split()
    return any(_joined("".join(words[i:])).startswith(key) for i in range(len(words)))


def best(name: str, options: list[tuple[str, object]], loose: bool = False):
    """The option `name` means, or None: the same text, else the shortest that
    has its words. `loose`, for names as people say them: also one with it at
    the start of a word ("anti gravity" for "Antigravity IDE"), or is nearly the same."""
    want = _folded(name).removesuffix(".exe")
    key, words = _joined(want), set(want.split())
    if not key:
        return None
    for text, value in options:
        if _folded(text) == want or _joined(text) == key:
            return value
    near = [(len(text), i) for i, (text, _) in enumerate(options) if words <= set(_folded(text).split())]
    if not near and loose and len(key) >= 4:
        near = [(len(text), i) for i, (text, _) in enumerate(options) if _begins(text, key)]
    if not near and loose and len(key) >= 4:
        ratios = [(SequenceMatcher(None, key, _joined(text)).ratio(), i) for i, (text, _) in enumerate(options)]
        near = [(-r, i) for r, i in ratios if r >= 0.85]
    return options[min(near)[1]][1] if near else None


def window_names(win, hwnd: int) -> list[str]:
    """What people call a window: its program, and the app at the end of its
    title ("Inbox - Google Chrome"). Not the page title: a page can name itself
    after any app."""
    title = win.title(hwnd)
    tail = title.replace("\u2013", "-").replace("\u2014", "-").rsplit(" - ", 1)[-1]
    return [win.exe(hwnd), tail.strip("\u200e\u200b ")]


class Focus:
    """The window the agent is working in."""

    def __init__(self, win=None):
        self.win = win or Windows()
        self.target: int | None = None
        self.avoid: set[int] = set()  # processes never typed into: Freefall's own bar

    def open(self, name: str) -> str:
        """Open or switch to `name`. What happened, or OSError with the reason."""
        name = name.strip()
        link = instant_link(name)
        if link:
            if error := link_error(link):
                raise OSError(error)
            self.win.start(link)
            self.target = None
            return "url"
        if name.casefold() in FOLDERS:
            self.win.start(str(Path.home() / name.capitalize()))
            self.target = None
            return "folder"
        if hwnd := self._find(name):
            return self._take(hwnd, name)
        installed = self.win.apps()
        apps = [(text, text) for text in installed]
        # An exact name wins over a near one, open or not.
        app = best(name, apps)
        if app is None and (hwnd := self._find(name, loose=True)):
            return self._take(hwnd, name)
        app = app or best(name, apps, loose=True)
        if app is None:
            names = {_folded(text): text for text in installed}
            close = [names[n] for n in get_close_matches(_folded(name), names, 3, 0.5)]
            close = list(dict.fromkeys(sounds_like(name, installed) + close))[:5]
            hint = f"; the closest names are {', '.join(close)}" if close else ""
            raise OSError(
                f"open_not_found: no open window or installed app is called {name!r}{hint}; if it is also a website, open its https address instead"
            )
        known = set(self.win.all())
        self.win.start(f"shell:AppsFolder\\{installed[app]}")
        end = time.monotonic() + START_S
        asked = end + 170  # Windows may ask the user first whether it may start
        while time.monotonic() < end:
            if self.win.prompt() and end < asked:
                end = time.monotonic() + START_S
                time.sleep(0.15)
                continue
            # A new window, not one whose title happens to have the name.
            new = [h for h in self.win.all() if h not in known]
            if hwnd := self._find(app, new, loose=True) or (
                new[0] if new and time.monotonic() > end - START_S / 2 else None
            ):
                return self._take(hwnd, name)
            time.sleep(0.15)
        self.target = None
        raise OSError(f"{name!r} was started but no window has appeared yet: wait, then look again")

    def _find(self, name: str, windows=None, loose: bool = False) -> int | None:
        windows = self.win.all() if windows is None else windows
        return best(name, [(text, h) for h in windows for text in window_names(self.win, h) if text], loose)

    def _take(self, hwnd: int, name: str) -> str:
        if not self.win.bring(hwnd):
            self.target = None
            raise OSError(f"Windows did not let {name!r} come to the front")
        self.target = hwnd
        if self.win.admin(hwnd):
            raise OSError(f"{name!r} is open and in front, but {ADMIN}")
        return "app"

    def clicked(self, x: float, y: float) -> None:
        hwnd = self.win.at(x, y)
        self.target = hwnd if hwnd and self.win.window_class(hwnd) not in SHELL_CLASSES else None

    def pressed(self, keys) -> None:
        """Start and the app switcher move focus on purpose."""
        if "cmd" in keys or {"option", "tab"} <= set(keys):
            self.target = None

    def restore(self) -> bool:
        """Put the working window back in front. True when it is, or there is none."""
        if self.target is not None and not self.win.exists(self.target):
            self.target = None
        if self.target is None and self.win.pid(self.win.front()) in self.avoid:
            return False
        if self.target is None or self.win.pid(self.win.front()) == self.win.pid(self.target):
            return True  # its own dialogs and menus count as the app
        return self.win.bring(self.target)

    def terminal(self) -> bool:
        return self.win.exe(self.win.front()) in TERMINALS


def make_focus() -> Focus | None:
    return Focus() if sys.platform == "win32" else None
