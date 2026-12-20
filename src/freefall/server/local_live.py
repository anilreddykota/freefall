"""Opt-in real input for an MCP session on Windows with no app connected.

Without this a local session only simulates. With FREEFALL_MCP_LIVE=1 in the
MCP server's environment, `set_mode drive` opens a Windows dialog, and real
input starts only when the person at the computer clicks Yes. The MCP client
(a model) can ask for drive mode but cannot grant it.

With FREEFALL_MCP_ASK=client as well, the questions go to the MCP client's own
window instead (MCP elicitation), and only the answer picked there counts. Use
it with a client you trust to show them to you: it passes your answer on. The
model never sees the question, and nothing it writes is taken as a yes. With a
client that cannot show questions, nothing that needs one runs.

While it is on, `freefall_act` lines go through the same safety gate as the
rest of Freefall. A batch that types, or presses a key that does more than move
around, is shown whole in one dialog before it runs. There the user can also
choose not to be asked about typing again until live input ends. Typing into a
terminal, and lines the gate finds risky for another reason, always ask on
their own (not running is the default, and no answer is no). Most clicks run
without asking: with no app, nothing tells the gate what a click lands on. Esc twice ends live input and goes back to
dry-run; any other real key, click or pointer move stops the current batch.
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Awaitable, Callable

from ..safety.gate import MODIFIER_KEYS, TEXT_VERBS
from ..safety.killswitch import KillSwitch

ENV = "FREEFALL_MCP_LIVE"
ASK_ENV = "FREEFALL_MCP_ASK"
CLIENT_TIMEOUT_S = 300
DIALOG_TIMEOUT_S = 60
IDLE_S = 0.7  # the user's hand is off the mouse and keyboard this long
IDLE_WAIT_S = 10
SETTLE_S = 0.6  # lets a 4 fps capture see what the batch did
SUMMARY_CHARS = 1200

CONSENT = (
    "An MCP client (for example Claude) wants to control your mouse and keyboard through Freefall.\n\n"
    "It can act in any app until you stop it. It shows you what it wants to type before typing. "
    "Clicks usually do NOT ask: Freefall cannot tell here whether a button sends, buys or deletes.\n\n"
    "Press Esc twice to stop everything. Using your mouse or keyboard stops the current batch.\n\n"
    "Allow it?"
)


# Asked about because the gate cannot see what has focus, not because of what
# the line says. Seen in the batch dialog, or waived there by the user.
FOCUS_UNKNOWN = "the focused element is unknown"
UNSEEN = "Freefall cannot see which field or app receives these keys"
# Keys that only move around. Everything else, typed or pressed, asks.
NAVIGATION = frozenset({"up", "down", "left", "right", "home", "end", "pageup", "pagedown", "escape"})


def unseen(cmd) -> bool:
    """Does this line send keys that do more than move around?"""
    if cmd.verb in TEXT_VERBS:
        return True
    if cmd.verb == "press":
        return not set(cmd.args["keys"]) <= NAVIGATION
    return cmd.verb == "hold" and cmd.args.get("key") not in MODIFIER_KEYS | NAVIGATION | {"mouse"}


def short(line: str) -> str:
    """A line as a dialog shows it: long text keeps both ends and its length."""
    if len(line) <= SUMMARY_CHARS:
        return line
    half = SUMMARY_CHARS // 2
    return f"{line[:half]} ... {line[-half:]} ({len(line)} characters in all)"


def enabled() -> bool:
    return sys.platform == "win32" and os.environ.get(ENV) == "1"


def asks_client() -> bool:
    return os.environ.get(ASK_ENV) == "client"


def message_box(text: str) -> bool:
    """A topmost Yes/No box. True only for a click on Yes: No is the default
    button, and a timeout or an error is No. Blocks, so call it in a thread."""
    import ctypes
    from ctypes import wintypes

    MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2 = 0x4, 0x30, 0x100
    MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
    IDYES = 6
    show = ctypes.WinDLL("user32", use_last_error=True).MessageBoxTimeoutW
    show.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT, wintypes.WORD, wintypes.DWORD]
    show.restype = ctypes.c_int
    flags = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST
    return show(None, text, "Freefall", flags, 0, DIALOG_TIMEOUT_S * 1000) == IDYES


RUN, RUN_ALWAYS, NO = 101, 102, 2


TYPING_ALWAYS = "Run, and don't ask about typing again\nUntil Freefall stops. Risky lines still ask."


def choose(text: str, always: str = TYPING_ALWAYS) -> int:
    """Run, run and stop asking about typing, or do not run (the default, and
    the answer after DIALOG_TIMEOUT_S). Blocks, so call it in a thread."""
    import ctypes
    from ctypes import wintypes as w

    class Button(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("id", ctypes.c_int), ("text", w.LPCWSTR)]

    callback = ctypes.WINFUNCTYPE(ctypes.c_long, w.HWND, w.UINT, w.WPARAM, w.LPARAM, ctypes.c_ssize_t)

    class Config(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("size", w.UINT), ("parent", w.HWND), ("instance", w.HINSTANCE), ("flags", ctypes.c_int),
            ("common_buttons", ctypes.c_int), ("title", w.LPCWSTR), ("icon", ctypes.c_void_p),
            ("instruction", w.LPCWSTR), ("content", w.LPCWSTR), ("button_count", w.UINT),
            ("buttons", ctypes.POINTER(Button)), ("default", ctypes.c_int), ("radio_count", w.UINT),
            ("radios", ctypes.c_void_p), ("default_radio", ctypes.c_int), ("verification", w.LPCWSTR),
            ("expanded", w.LPCWSTR), ("expanded_control", w.LPCWSTR), ("collapsed_control", w.LPCWSTR),
            ("footer_icon", ctypes.c_void_p), ("footer", w.LPCWSTR), ("callback", callback),
            ("data", ctypes.c_ssize_t), ("width", w.UINT),
        ]  # fmt: skip

    user32 = ctypes.WinDLL("user32")
    user32.SetWindowPos.argtypes = [w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT]
    user32.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user32.SetForegroundWindow.argtypes = [w.HWND]

    @callback
    def on_event(hwnd, event, wparam, lparam, data):
        if event == 0:  # created
            user32.SetWindowPos(hwnd, w.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2)  # topmost
            user32.SetForegroundWindow(hwnd)
        elif event == 4 and wparam > DIALOG_TIMEOUT_S * 1000:  # timer
            user32.SendMessageW(hwnd, 0x400 + 102, NO, 0)  # click Don't run
        return 0

    buttons = (Button * 3)(
        (RUN, "Run"),
        (RUN_ALWAYS, always),
        (NO, "Don't run"),
    )
    config = Config(size=ctypes.sizeof(Config), flags=0x8 | 0x10 | 0x800, title="Freefall", icon=0xFFFF,
                    instruction="Freefall wants to run", content=text, button_count=3, buttons=buttons,
                    default=NO, callback=on_event, width=280)  # fmt: skip
    pressed = ctypes.c_int(0)
    try:
        show = ctypes.WinDLL("comctl32").TaskDialogIndirect
    except AttributeError:  # an old common controls library: no third choice
        return RUN if message_box(f"Freefall wants to run:\n\n{text}\n\nRun it?") else NO
    show.argtypes = [ctypes.POINTER(Config), ctypes.POINTER(ctypes.c_int), ctypes.c_void_p, ctypes.c_void_p]
    show.restype = ctypes.c_long
    if show(ctypes.byref(config), ctypes.byref(pressed), None, None) != 0:
        return NO
    return pressed.value if pressed.value in (RUN, RUN_ALWAYS) else NO


def foreground() -> int | None:
    import ctypes
    from ctypes import wintypes

    get = ctypes.WinDLL("user32").GetForegroundWindow
    get.argtypes, get.restype = [], wintypes.HWND
    return get()


def _monitor(killswitch, on_user_input, on_kill):
    from ..act.interrupt import UserInputMonitor

    return UserInputMonitor(killswitch, on_user_input=on_user_input, on_kill=on_kill).start()


def _focus():
    from ..act.windows_apps import make_focus

    return make_focus()


def _backend():
    from ..act.backend import live_backend

    return live_backend()


class BatchSwitch(KillSwitch):
    """One batch's kill switch. It also reads as stopped once the user's own
    switch is (Esc twice, lost hooks, lost capture), from any thread. A denied
    line stops its batch without ending live input."""

    def __init__(self, user: KillSwitch):
        super().__init__()
        self.user = user

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set() or self.user.stopped


class LocalLive:
    def __init__(
        self,
        on_end: Callable[[], None],
        *,
        dialog: Callable[[str], bool] = message_box,
        make_monitor=_monitor,
        make_backend=_backend,
        get_foreground: Callable[[], int | None] = foreground,
        choose: Callable[[str], int] = choose,
        make_focus=_focus,
        settle_s: float = SETTLE_S,
        idle_s: float = IDLE_S,
        idle_wait_s: float = IDLE_WAIT_S,
    ):
        self.on_end = on_end  # called on the loop when the user's Esc twice ends it
        self.dialog = dialog
        self.make_monitor = make_monitor
        self.make_backend = make_backend
        self.get_foreground = get_foreground
        self.choose, self.make_focus = choose, make_focus
        self.focus = None  # windows_apps.Focus: the window the agent works in
        self.typing_ok = False  # the user chose not to be asked about typing
        self.batch_ok = False  # the user has seen every line of this batch
        # client(text, labels) -> the label the user picked in the MCP client, or
        # None. Set by mcp/ for each call; None: ask with Windows dialogs.
        self.client: Callable[[str, list[str]], Awaitable[str | None]] | None = None
        self.settle_s, self.idle_s, self.idle_wait_s = settle_s, idle_s, idle_wait_s
        self.switch = KillSwitch()
        self.monitor = None
        self.backend = None
        self.brain = None  # the batch that is running
        self.asking = False

    @property
    def active(self) -> bool:
        return self.monitor is not None and not self.monitor.error and not self.switch.stopped

    async def start(self) -> None:
        """Ask the user, then start the input hooks. Raises ValueError, with
        nothing turned on, when they decline or the hooks cannot start."""
        self.stop()
        if not await self._question(self.dialog, CONSENT):
            raise ValueError("the user did not allow real input; still in dry-run")
        backend = self.make_backend()
        loop = asyncio.get_running_loop()
        self.switch = switch = KillSwitch()

        def on_kill():  # on the hook thread; `switch` is already set
            loop.call_soon_threadsafe(self.on_end)

        def on_user_input(kind, keycode=None, at=None):
            brain = self.brain
            if brain is not None and not self.asking:
                loop.call_soon_threadsafe(brain.interrupt, f"user {kind}", keycode, at)

        monitor = self.make_monitor(switch, on_user_input, on_kill)
        if monitor.error:
            error = monitor.error
            monitor.stop()
            raise ValueError(f"real input refused: Esc twice would not work ({error})")
        self.focus = self.make_focus()
        self.monitor, self.backend = monitor, backend

    def stop(self) -> None:
        monitor, self.monitor = self.monitor, None
        self.backend = self.focus = None
        self.typing_ok = self.batch_ok = False
        if monitor is not None:
            self.switch.trigger("live input ended")
            monitor.stop()

    def lost(self, reason: str) -> None:
        self.switch.trigger(reason)

    async def wait_idle(self) -> bool:
        """True once the user has left the mouse and keyboard alone for idle_s."""
        deadline = asyncio.get_running_loop().time() + self.idle_wait_s
        while self.active:
            if self.monitor.idle_for() >= self.idle_s:
                return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        return False

    async def _question(self, dialog, text: str):
        """The user's answer, from the MCP client's window or a dialog here."""
        if self.client is None:
            return await asyncio.to_thread(dialog, text)
        if dialog is self.choose:
            answers = {"Run": RUN, "Run, and don't ask about typing again": RUN_ALWAYS, "Don't run": NO}
        elif text == CONSENT:
            answers = {"Allow": True, "Don't allow": False}
        else:
            answers = {"Run": True, "Don't run": False}
        try:
            async with asyncio.timeout(CLIENT_TIMEOUT_S):
                picked = await self.client(text, list(answers))
        except TimeoutError:
            picked = None
        return answers.get(picked, NO if dialog is self.choose else False)

    async def _ask(self, dialog, text: str):
        """Show a dialog. Its answer, or None when what was in front before
        cannot be put back: an approved line must not land in another app.
        The user's click on the dialog is the answer, not a takeover."""
        self.asking = True
        try:
            before = self.get_foreground()
            answer = await self._question(dialog, text)
            if not answer or answer == NO:
                return answer
            if not await self.wait_idle():
                return None
            if self.focus is not None and self.focus.target is not None:
                return answer if await asyncio.to_thread(self.focus.restore) else None
            return answer if before is not None and self.get_foreground() == before else None
        finally:
            self.asking = False

    async def review(self, lines: list[str]) -> bool:
        """One dialog for a whole batch that types. False: run none of it."""
        self.batch_ok = False
        if self.typing_ok:
            return True
        answer = await self._ask(self.choose, "\n".join(short(line) for line in lines))
        self.typing_ok = answer == RUN_ALWAYS
        self.batch_ok = answer in (RUN, RUN_ALWAYS)
        return self.batch_ok

    async def confirm(self, line: str, reason: str) -> bool:
        """The gate wants this line confirmed."""
        if reason in (UNSEEN, FOCUS_UNKNOWN):
            if self.batch_ok:
                return True
            known = self.focus is not None and self.focus.target is not None and not self.focus.terminal()
            if self.typing_ok and known:
                return True
            answer = await self._ask(self.choose, f"{short(line)}\n\nWhy it asks: {reason}")
            self.typing_ok = self.typing_ok or answer == RUN_ALWAYS
            return answer in (RUN, RUN_ALWAYS)
        text = f"Freefall wants to run:\n\n{short(line)}\n\nWhy it asks: {reason}\n\nRun it?"
        return await self._ask(self.dialog, text) is True
