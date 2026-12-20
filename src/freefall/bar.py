"""Starts and listens to the on-screen bar of `freefall talk` (bar_win.py)."""

from __future__ import annotations

import asyncio
import json
import queue
import threading

from .commands import MUTATING
from .draw import ALL_DRAW_VERBS
from .overlay import Overlay, point_of

ACK_S = 0.5
CLOSED = object()


class Bar(Overlay):
    MODULE = "freefall.bar_win"

    def __init__(self, on_event=lambda msg: None):
        super().__init__()
        self.on_event = on_event  # called on the reader thread: submit, stop, quit
        self.on_closed = None  # called on the reader thread when its window is gone
        self.pid = 0  # its window's process
        self.rect: list[int] | None = None
        self.through = False
        self._changed = threading.Event()
        self._answers: dict[int, queue.Queue] = {}
        self._questions = 0
        self.question: dict | None = None  # the one that is open

    def start(self) -> str | None:
        why = super().start()
        if why is None:
            threading.Thread(target=self._read, args=(self._process.stdout,), daemon=True).start()
        return why

    def _read(self, stream) -> None:
        for line in stream:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            self.heard(msg)
        self._process = None
        for waiting in list(self._answers.values()):  # it closed: no answer will come
            waiting.put(CLOSED)
        if self.on_closed is not None:
            self.on_closed()

    def reply(self, yes: bool) -> None:
        """Press the first button, or the default, of the question that is open."""
        if q := self.question:
            self.send(reply=q["yes"] if yes else q["no"])

    def ask(self, title: str, text: str, buttons: list, default, seconds: float = 60, serious: bool = False):
        """Ask in the bar's own window; blocks. `serious`: only a click or the
        held key may answer. The value of the button, the
        default when nobody answers or it closes, None when it cannot ask."""
        if self._process is None:
            return None
        self._questions += 1
        number = self._questions
        answer = self._answers[number] = queue.Queue()
        ask = dict(id=number, title=title, text=text, buttons=buttons, default=default, seconds=seconds)
        self.question = {"yes": buttons[0][2], "no": default, "serious": serious}
        try:
            self.send(question=ask)
            if self._process is None and answer.empty():
                return None
            got = answer.get(timeout=seconds + 10)
            return default if got is CLOSED else got
        except queue.Empty:
            return default
        finally:
            self.question = None
            self._answers.pop(number, None)

    def heard(self, msg: dict) -> None:
        if "rect" in msg:
            self.pid, self.rect = msg["pid"], msg["rect"]
        elif "answer" in msg:
            if waiting := self._answers.get(msg.get("id")):
                waiting.put(msg["answer"])
        elif "through" in msg:
            self.through = msg["through"]
            self._changed.set()
        else:
            self.on_event(msg)

    def covers(self, cmd, frame) -> bool:
        """The line acts with the pointer where the bar is. The model cannot
        see the bar, so it may well click there."""
        if self.rect is None or cmd.verb not in MUTATING | {"move"}:
            return False
        x1, y1, x2, y2 = self.rect
        ends = [cmd]
        if "x2" in cmd.args:
            end = type(cmd)(cmd.verb, {"x": cmd.args["x2"], "y": cmd.args["y2"]}, cmd.raw, cmd.index)
            ends.append(end)
        points = [p for c in ends if (p := point_of(c, frame))]
        return any(x1 <= x <= x2 and y1 <= y <= y2 for x, y in points)

    def let_through(self, on: bool) -> bool:
        """Blocks until the bar has changed. False when it did not."""
        if self._process is None or on == self.through:
            return True
        self._changed.clear()
        self.send(through=on)
        return self._changed.wait(ACK_S) and self.through == on


class Screen:
    """The companion and the bar, as the one `overlay` a run talks to."""

    def __init__(self, companion: Overlay | None, bar: Bar | None, ink=None):
        self.companion, self.bar, self.ink = companion, bar, ink

    def state(self, state: str, label: str = "") -> None:
        if self.companion is not None:
            self.companion.state(state, label)
        if self.bar is not None:
            self.bar.state(state, label)
            if self.bar.through:
                self.bar.send(through=False)  # Stop works again

    def note(self, text: str) -> None:
        if self.bar is not None and text:
            self.bar.send(note=text)

    def said(self, text: str) -> None:
        """What was understood: shown, and Up brings it back to correct it."""
        if self.bar is not None:
            self.bar.send(note=f"You: {text}", said=text)

    def heard(self, text: str) -> None:
        """New words for the request that is running."""
        if self.bar is not None:
            self.bar.send(heard=text)

    def speaking(self, on: bool) -> None:
        """It reads a reply aloud: Stop stays there for it."""
        if self.bar is not None:
            self.bar.send(speaking=on)

    def rest(self) -> None:
        """Nothing goes on: the companion goes to its place."""
        if self.companion is not None:
            self.companion.state("idle")

    def hands(self, on: bool) -> None:
        if self.companion is not None:
            self.companion.send(awake=on)
        if self.bar is not None:
            self.bar.send(hands=on)

    def on_act(self, dry_run: bool):
        fly = self.companion.on_act(dry_run) if self.companion is not None else None

        async def show(cmd, frame) -> None:
            if cmd.verb in ALL_DRAW_VERBS:
                if self.ink is not None and self.ink.draw(cmd, frame):
                    self.state("working", "Drawing")
                return
            if self.bar is not None and not dry_run:
                covered = self.bar.covers(cmd, frame)
                if not await asyncio.to_thread(self.bar.let_through, covered) and covered:
                    self.bar.close()  # better no bar than a click on it
            if fly is not None:
                await fly(cmd, frame)

        return show

    def close(self) -> None:
        for part in (self.companion, self.bar, self.ink):
            if part is not None:
                part.close()
