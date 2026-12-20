"""Shows the model's drawing lines (draw.py) on the Windows screen (ink_win.py)."""

from __future__ import annotations

import time

from . import draw
from .act.mapping import Mapping
from .overlay import Overlay

HINT = (
    "Drawing on the screen: besides the marking-up lines you may write stroke X1 Y1 X2 Y2 X3 Y3 ... (a smooth freehand "
    'line), line X1 Y1 X2 Y2, card X Y "text" and text X Y "words" ("## words" is big, "# words" bigger, "#200 words" 200 pixels high, up to 400). '
    "Options at the end of a line: color=red (or another name, or #RRGGBB), width=N, @name (the same @name again "
    "replaces that drawing) and keep (it stays until you erase it; otherwise it fades after 10 seconds). Use this when "
    "the user asks you to draw, write, label, count or show ideas on the screen and names no app. You cannot see your "
    "drawings in the screenshots."
)


def message(cmd, frame) -> dict | None:
    """What ink_win needs for one draw line, in screen pixels, or None."""
    a, verb = cmd.args, draw.base_verb(cmd.verb)
    if verb == "clear":
        return {"clear": True}
    if verb == "erase" and "id" in a:
        return {"erase": a["id"]}
    if cmd.verb not in draw.DRAW_VERBS or frame is None:
        return None
    to = Mapping.for_frame(frame).to_global
    pts = []
    if "w" in a:
        pts = [(a["x"], a["y"]), (a["x"] + a["w"], a["y"] + a["h"])]
    elif "x1" in a:
        pts = [(a["x1"], a["y1"]), (a["x2"], a["y2"])]
    elif "pts" in a:
        pts = a["pts"]
    elif "moves" in a:
        x, y = a["x"], a["y"]
        pts = [(x, y)]
        for dx, dy in a["moves"]:
            x, y = x + dx, y + dy
            pts.append((x, y))
    elif "x" in a:
        pts = [(a["x"], a["y"])]
    pts = [list(to(x, y)) for x, y in pts]
    if verb == "erase":
        return {"erase": [*pts[0], *pts[1]]}
    out = {"shape": verb, "pts": pts, "text": draw.text_of(cmd)}
    if "r" in a:
        out["r"] = to(a["x"] + a["r"], a["y"])[0] - pts[0][0]
    return out | {k: a[k] for k in ("id", "keep", "color", "width", "n", "straight") if k in a}


RECENT_S = 60.0


class Ink(Overlay):
    MODULE = "freefall.ink_win"

    def __init__(self):
        super().__init__()
        self.drawn: dict[str, tuple[str, float | None]] = {}  # name -> (line, when; None: it stays up)
        self._count = 0

    def draw(self, cmd, frame) -> bool:
        """Show one line. False when nothing can be shown."""
        msg = message(cmd, frame)
        if msg is None or self._process is None:
            return False
        line = cmd.raw[:200]
        if "shape" in msg and "id" not in msg:
            # Named here, so that the next request can change or erase it.
            self._count += 1
            msg["id"] = f"d{self._count}"
            line += f" @{msg['id']}"
        self.send(**msg)
        if msg.get("clear"):
            self.drawn.clear()
        elif "shape" in msg:
            self.drawn[msg["id"]] = (line, None if msg.get("keep") else time.monotonic())
        elif isinstance(msg["erase"], str):
            self.drawn.pop(msg["erase"], None)
        return True

    def clear(self) -> None:
        self.drawn.clear()
        self.send(clear=True)

    def hints(self) -> list[str]:
        now = time.monotonic()
        lately = [(line, at) for line, at in self.drawn.values() if at is None or now - at < RECENT_S][-12:]
        if not lately:
            return [HINT]
        return [
            HINT,
            "Your own drawings on the screen from before: "
            + " | ".join(line if at is None else f"{line} (faded by now)" for line, at in lately)
            + ". When the user says bigger, another colour, move it or remove it, they mean these and not the app: "
            "write the line again with the same @name and keep, or erase @name.",
        ]
