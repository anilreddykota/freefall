"""The on-screen companion for Windows (overlay.py, overlay_win.py).

Offline: no window is opened and no process started.
"""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

import pytest

from freefall import overlay
from freefall.commands import parse_line
from freefall.config import Config
from freefall.overlay_win import FLY_S, IDLE_HIDE_S, LABELS, SIZE, TIP, Companion, premultiplied_bgra, render
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame


def frame():
    return Frame(b"", 200, 100, 0.0, display=DisplayGeometry(1, 1000.0, 0.0, 400.0, 200.0, 1.0))


def running():
    """An Overlay whose process is a text buffer."""
    o = overlay.Overlay()
    o._process = SimpleNamespace(stdin=io.StringIO())
    return o


def sent(o):
    return [json.loads(line) for line in o._process.stdin.getvalue().splitlines()]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(overlay, "FLY_S", 0)
    monkeypatch.setattr(overlay, "DRY_HOLD_S", 0)


@pytest.mark.parametrize("platform, value, on", [("win32", "1", True), ("win32", "", False), ("darwin", "1", False)])
def test_it_is_opt_in_and_windows_only(monkeypatch, platform, value, on):
    monkeypatch.setattr(overlay, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv(overlay.ENV, value)
    assert overlay.enabled() is on


def test_it_flies_to_the_screen_point_of_a_click():
    o = running()
    asyncio.run(o.on_act(dry_run=True)(parse_line("click 100 50"), frame()))
    (msg,) = sent(o)
    assert msg["state"] == "working" and msg["label"] == "Clicking"
    assert msg["fly"] == [1201.0, 101.0]  # the display's origin and scale


def test_typed_text_is_never_shown():
    o = running()
    asyncio.run(o.on_act(dry_run=True)(parse_line('type "my secret"'), frame()))
    (msg,) = sent(o)
    assert "secret" not in json.dumps(msg) and "fly" not in msg


def test_lines_that_do_nothing_on_screen_do_not_move_it():
    o = running()
    asyncio.run(o.on_act(dry_run=False)(parse_line('say "hi"'), frame()))
    assert sent(o) == []


def test_a_closed_companion_never_fails_a_run():
    o = running()
    o._process.stdin.close()
    o.state("thinking")
    o.state("done")
    asyncio.run(o.on_act(dry_run=False)(parse_line("click 1 1"), frame()))
    o.close()


def test_the_session_shows_its_state_and_hooks_the_brain():
    async def run():
        s = Session(Config(provider="openai:test", decider="local"))
        assert s.overlay is None  # off by default
        s.overlay = running()
        try:
            await s.label("Waiting for you")
            await s.label("Listening")
            assert [m["state"] for m in sent(s.overlay)] == ["paused", "idle"]
            assert s.brain().on_act is not None
        finally:
            s.overlay._process = None
            await s.close()

    asyncio.run(run())


def test_the_tip_lands_on_the_target_and_returns_to_the_pointer():
    c = Companion(1.0, 0.0, (0, 0))
    c.command({"state": "working", "fly": [500, 300]}, 0.0)
    assert c.step(0.0, (9, 9)) == (0, 0)
    x, _ = c.step(FLY_S / 2, (9, 9))
    assert 0 < x < 500
    assert c.step(FLY_S, (9, 9)) == (500, 300)
    c.command({"state": "idle"}, 1.0)
    for _ in range(60):
        at = c.step(1.0, (100, 100))
    assert at == (114, 116)


def test_idle_hides_after_a_while_and_bad_commands_are_ignored():
    c = Companion(1.0, 0.0, (0, 0))
    c.command({"state": "nonsense", "fly": ["a", 1]}, 5.0)
    assert c.state == "idle" and c.target is None
    assert c.visible(1.0) and not c.visible(IDLE_HIDE_S + 1)
    c.command({"state": "thinking"}, 100.0)
    assert c.visible(500.0)


@pytest.mark.parametrize("state", ["idle", *LABELS])
def test_every_state_draws_with_its_tip_on_the_spot(state):
    img = render(state, LABELS.get(state, ""), 3, 1.0)
    assert img.size == SIZE and img.getpixel((SIZE[0] - 1, 0))[3] == 0
    assert img.getpixel((TIP[0] + 2, TIP[1] + 2))[3] > 200  # inside the tip
    assert img.getpixel((TIP[0] - 8, TIP[1] - 8))[3] < 60  # nothing solid before it


def test_pixels_are_premultiplied_bgra():
    from PIL import Image

    assert premultiplied_bgra(Image.new("RGBA", (1, 1), (200, 100, 50, 0))) == bytes(4)
    assert premultiplied_bgra(Image.new("RGBA", (1, 1), (200, 100, 50, 255))) == bytes([50, 100, 200, 255])
