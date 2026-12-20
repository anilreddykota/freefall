"""Windows' permission prompt hides the screen: the capture waits for it."""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall.capture.capturer import Capturer
from freefall.clock import SessionClock
from freefall.types import DisplayGeometry


def until(check):
    end = time.monotonic() + 5
    while not check() and time.monotonic() < end:
        time.sleep(0.005)
    return check()


def test_it_goes_on_after_the_prompt_and_is_lost_without_one():
    screen = {"up": True, "prompt": False}
    lost = []

    def grab(*_):
        if not screen["up"]:
            raise OSError("no access")
        return Image.new("RGB", (64, 48))

    c = Capturer(
        SimpleNamespace(name="fake", grab=grab), DisplayGeometry(1, 0, 0, 64, 48), SessionClock(), fps=200,
        on_capture_lost=lambda: lost.append(1), blocked=lambda: screen["prompt"],
    ).start()  # fmt: skip
    try:
        assert until(lambda: c.ring.newest() is not None)
        screen.update(prompt=True, up=False)
        assert until(lambda: c.held is not None) and not lost
        screen.update(up=True, prompt=False)
        assert until(lambda: c.held is None) and not lost
        c._blocked_at = float("-inf")  # long ago
        screen["up"] = False
        assert until(lambda: lost)
    finally:
        c.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_the_real_desktop_and_rights():
    import os

    from freefall._win32 import runs_as_admin

    assert runs_as_admin(os.getpid()) is False
