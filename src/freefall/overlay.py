"""Starts and steers the on-screen companion on Windows (overlay_win.py).

Opt-in: `freefall run --overlay`, or FREEFALL_OVERLAY=1 for runs and for the
MCP server. It only shows; nothing here sends input or decides anything, and
any fault turns the companion off and leaves the run alone.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading

from .act.mapping import Mapping
from .commands import MUTATING

ENV = "FREEFALL_OVERLAY"
FLY_S = 0.4  # overlay_win.FLY_S and a frame or two
DRY_HOLD_S = 0.5  # in a dry run nothing happens there: leave time to look
START_S = 10.0
NAMES = {
    "click": "Clicking",
    "double": "Double-clicking",
    "drag": "Dragging",
    "scroll": "Scrolling",
    "move": "Moving",
    "type": "Typing",
    "hold": "Holding",
    "release": "Releasing",
}


def helper_command(module: str) -> list[str]:
    """How to run one of Freefall's own windows as its own process. The
    packaged app has no `python -m`: Freefall.exe runs it (app_win.py)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--helper", module]
    return [sys.executable, "-P", "-m", module]


def enabled() -> bool:
    return sys.platform == "win32" and os.environ.get(ENV) == "1"


def label_of(cmd) -> str:
    """Never the typed text: it can be private, and the screen is visible."""
    if cmd.verb == "press":
        return "Pressing " + "+".join(cmd.args["keys"])
    return NAMES.get(cmd.verb, "Working")


def point_of(cmd, frame) -> tuple[float, float] | None:
    """The screen point a line acts on, or None."""
    a = cmd.args
    x, y = a.get("x", a.get("x1")), a.get("y", a.get("y1"))
    if x is None or y is None or frame is None:
        return None
    return Mapping.for_frame(frame).to_global(x, y)


class Overlay:
    MODULE = "freefall.overlay_win"

    def __init__(self):
        self._process: subprocess.Popen | None = None
        self.problem: str | None = None
        self.waits = True  # a line waits until the companion got there

    def start(self) -> str | None:
        """Start it. Why it cannot be shown, or None. Waits for its window."""
        if self._process is not None or self.problem is not None:
            return self.problem
        if sys.platform != "win32":
            self.problem = "the companion overlay is for Windows only here"
            return self.problem
        try:
            p = self._process = subprocess.Popen(
                helper_command(self.MODULE),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self.problem = str(exc)
            return self.problem
        said: list[str] = []
        reader = threading.Thread(target=lambda: said.append(p.stdout.readline().strip()), daemon=True)
        reader.start()
        reader.join(START_S)
        if said != ["ready"]:
            self.problem = (said and said[0]) or "its window did not open"
            p.kill()
            self._process = None
        return self.problem

    def listen(self, on_event) -> None:
        """`on_event(message)` on a thread of its own, for each line it says."""

        def read(stream) -> None:
            for line in stream:
                try:
                    on_event(json.loads(line))
                except ValueError:
                    continue

        threading.Thread(target=read, args=(self._process.stdout,), daemon=True).start()

    def send(self, **msg) -> None:
        p = self._process
        if p is None:
            return
        try:
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
        except (OSError, ValueError):  # it closed or crashed: go on without it
            self._process = None

    def state(self, state: str, label: str = "") -> None:
        self.send(state=state, label=label)

    def on_act(self, dry_run: bool):
        """The brain's `on_act` hook: show where a line will act, and wait for
        the companion to get there."""

        async def show(cmd, frame) -> None:
            if self._process is None or cmd.verb not in MUTATING | {"move"}:
                return
            point = point_of(cmd, frame)
            self.send(state="working", label=label_of(cmd), **({"fly": list(point)} if point else {}))
            if cmd.verb == "move" and not dry_run:
                return  # a drawing is many moves: never slow it down
            if self.waits and (point or dry_run):
                await asyncio.sleep((FLY_S if point else 0) + (DRY_HOLD_S if dry_run else 0))

        return show

    def close(self) -> None:
        """End of input: it shows a last done or stopped for a moment, alone."""
        p, self._process = self._process, None
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass
