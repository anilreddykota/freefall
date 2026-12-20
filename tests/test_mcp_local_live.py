"""Opt-in real input for an MCP session with no app (server/local_live.py).

Offline: a recording backend, a scripted dialog and a fake monitor. Nothing
here opens a dialog, installs a hook, captures the screen or sends input.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall.brain import loop as brain_loop
from freefall.config import Config
from freefall.server import local_live
from freefall.server.session import Session
from freefall.types import Frame


def frame(clock, color="white"):
    buf = BytesIO()
    Image.new("RGB", (200, 100), color).save(buf, "JPEG")
    return Frame(seq=0, t=clock.now(), jpeg=buf.getvalue(), width=200, height=100, meta={"display": 1})


class Recorder:
    name = "recorder"

    def __init__(self):
        self.events = []

    def post(self, e):
        self.events.append(e)


class Monitor:
    def __init__(self, switch, on_user_input, on_kill):
        self.switch, self.on_user_input, self.on_kill = switch, on_user_input, on_kill
        self.error = None
        self.stopped = False
        self.idle = float("inf")

    def idle_for(self):
        return self.idle

    def stop(self):
        self.stopped = True

    def esc_twice(self):
        self.switch.trigger("Esc pressed twice")
        self.on_kill()


class Rig:
    def __init__(self, session, answers):
        self.s = session
        self.answers = list(answers)
        self.asked = []
        self.backend = Recorder()
        self.monitors = []
        self.front = 1
        self.on_dialog = lambda: None
        live = session.local_live
        live.dialog = self.dialog
        live.choose = self.choose
        self.focus = None
        live.make_focus = lambda: self.focus
        live.make_backend = lambda: self.backend
        live.make_monitor = self.make_monitor
        live.get_foreground = lambda: self.front
        live.settle_s = 0
        live.idle_wait_s = 0.1

    def dialog(self, text):
        self.asked.append(text)
        self.on_dialog()
        return self.answers.pop(0)

    def choose(self, text):
        answer = self.dialog(text)
        return {True: local_live.RUN, False: local_live.NO}.get(answer, answer)

    def make_monitor(self, *args):
        self.monitors.append(Monitor(*args))
        return self.monitors[-1]

    @property
    def events(self):
        return [e.kind for e in self.backend.events]


def run(body, monkeypatch, answers=(True,), enabled=True):
    monkeypatch.setattr(local_live, "enabled", lambda: enabled)
    monkeypatch.setattr(brain_loop, "acting", nullcontext)  # never the user's real lock

    async def main():
        s = Session(Config(provider="openai:test", decider="local"))
        s.capture = SimpleNamespace(stop=lambda: None)  # never the real screen
        s.ring.push(frame(s.clock))
        rig = Rig(s, answers) if enabled else None
        try:
            await body(s, rig)
        finally:
            await s.close()

    asyncio.run(main())


def test_off_unless_the_server_was_started_with_the_variable(monkeypatch):
    async def body(s, rig):
        assert s.local_live is None
        with pytest.raises(ValueError, match="mode unavailable"):
            await s.call("set_mode", mode="drive")

    run(body, monkeypatch, enabled=False)


@pytest.mark.parametrize("platform, value, on", [("win32", "1", True), ("win32", "0", False), ("darwin", "1", False)])
def test_the_variable_counts_only_on_windows(monkeypatch, platform, value, on):
    monkeypatch.setattr(local_live, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv(local_live.ENV, value)
    assert local_live.enabled() is on


def test_dry_run_stays_the_default_and_posts_nothing(monkeypatch):
    async def body(s, rig):
        assert s.mode == "dry-run"
        await s.call("observe")
        assert await s.call("act", lines=["click 50 50"]) == ["click 50 50 (ok, simulated)"]
        assert rig.events == [] and rig.asked == []

    run(body, monkeypatch)


def test_a_no_keeps_dry_run(monkeypatch):
    async def body(s, rig):
        with pytest.raises(ValueError, match="did not allow"):
            await s.call("set_mode", mode="drive")
        assert s.mode == "dry-run" and not s.consent and rig.monitors == []

    run(body, monkeypatch, answers=[False])


def test_no_hooks_means_no_real_input(monkeypatch):
    async def body(s, rig):
        def broken(*args):
            m = Monitor(*args)
            m.error = "could not install keyboard hook"
            return m

        s.local_live.make_monitor = broken
        with pytest.raises(ValueError, match="Esc twice would not work"):
            await s.call("set_mode", mode="drive")
        assert s.mode == "dry-run" and not s.local_live.active

    run(body, monkeypatch)


def test_after_a_yes_a_click_is_posted(monkeypatch):
    async def body(s, rig):
        assert await s.call("set_mode", mode="drive") == {"mode": "drive"}
        await s.call("observe")
        assert await s.call("act", lines=["click 50 50"]) == ["click 50 50 (ok)"]
        assert rig.events == ["mouse_move", "mouse_down", "mouse_up"]
        assert len(rig.asked) == 1  # the consent only

    run(body, monkeypatch)


def test_act_needs_an_observed_frame(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        with pytest.raises(ValueError, match="freefall_observe first"):
            await s.call("act", lines=["click 50 50"])
        assert rig.events == []

    run(body, monkeypatch)


def test_a_screen_that_changed_since_observe_refuses_the_click(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        s.observed.t -= 5
        s.ring.push(frame(s.clock, "black"))

        async def no_wait(*_):  # the dispatcher's wait for a newer frame
            return s.ring.newest()

        monkeypatch.setattr(s.ring, "wait_for", no_wait)
        assert await s.call("act", lines=["click 50 50"]) == ["click 50 50 (error: stale_target)"]
        assert rig.events == []

    run(body, monkeypatch)


@pytest.mark.parametrize("yes", [True, False])
def test_typing_asks_with_the_text(monkeypatch, yes):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        if yes:
            await s.call("act", lines=['type "hello"'])
        else:
            with pytest.raises(ValueError, match="did not allow this batch"):
                await s.call("act", lines=["click 50 50", 'type "hello"'])
            assert rig.events == []  # not even the click before it
        assert 'type "hello"' in rig.asked[1]
        assert ("unicode" in rig.events) is yes
        assert s.mode == "drive"  # a declined batch ends the batch, not live input

    run(body, monkeypatch, answers=[True, yes])


def test_approved_text_never_goes_to_another_window(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        rig.on_dialog = lambda: setattr(rig, "front", 2)
        with pytest.raises(ValueError, match="nothing ran"):
            await s.call("act", lines=['type "hello"'])
        assert rig.events == []

    run(body, monkeypatch, answers=[True, True])


def test_esc_twice_ends_the_batch_and_goes_back_to_dry_run(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        rig.on_dialog = lambda: rig.monitors[0].esc_twice()
        with pytest.raises(ValueError, match="nothing ran"):
            await s.call("act", lines=['type "hello"', "click 50 50"])
        assert rig.events == []
        assert s.mode == "dry-run" and not s.consent and rig.monitors[0].stopped

    run(body, monkeypatch, answers=[True, True])


def test_user_input_stops_the_batch(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        post = rig.backend.post

        def take_over(e):
            post(e)
            if e.kind == "mouse_up":
                rig.monitors[0].on_user_input("mouse_move", None, None)

        rig.backend.post = take_over
        await s.call("act", lines=["click 50 50", "wait 10", "click 60 60"])
        assert rig.events.count("mouse_down") == 1

    run(body, monkeypatch)


def test_a_busy_user_means_nothing_runs(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        rig.monitors[0].idle = 0.0
        with pytest.raises(ValueError, match="using the mouse or keyboard"):
            await s.call("act", lines=["click 50 50"])
        assert rig.events == []

    run(body, monkeypatch)


def test_nothing_stays_held_after_a_batch(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        await s.call("act", lines=["hold shift"])
        assert rig.events == ["key_down", "key_up"]

    run(body, monkeypatch, answers=[True, True])


def test_lost_capture_ends_real_input(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        s._capture_lost()
        with pytest.raises(ValueError, match="real input ended"):
            await s.call("act", lines=["click 50 50"])
        assert s.mode == "dry-run" and rig.events == []

    run(body, monkeypatch)


def test_run_task_is_refused_in_drive(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        with pytest.raises(ValueError, match="freefall_act lines only"):
            await s.call("run_task", text="scroll down")
        assert rig.events == []

    run(body, monkeypatch)


@pytest.mark.parametrize(
    "line, asks",
    [("press a", True), ("press ctrl+v", True), ("press enter", True), ("hold x", True), ("press down", False)],
)
def test_keys_that_do_more_than_navigate_ask(monkeypatch, line, asks):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        if asks:
            with pytest.raises(ValueError, match="did not allow"):
                await s.call("act", lines=[line])
        else:
            await s.call("act", lines=[line])
        assert (len(rig.asked) == 2) is asks
        assert bool(rig.events) is not asks  # asked lines were declined

    run(body, monkeypatch, answers=[True, False])


def test_a_batch_asks_once_however_many_lines_type(monkeypatch):
    async def body(s, rig):
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        done = await s.call("act", lines=['type "one"', "press a", 'type "two"'])
        assert all("(ok)" in line or "denied" not in line for line in done)
        assert len(rig.asked) == 2 and 'type "one"' in rig.asked[1] and 'type "two"' in rig.asked[1]

    run(body, monkeypatch, answers=[True, True])


class FakeFocus:
    def __init__(self, terminal=False):
        self.target, self.is_terminal, self.back = 7, terminal, True

    def restore(self):
        return self.back

    def terminal(self):
        return self.is_terminal

    def clicked(self, x, y):
        pass

    def pressed(self, keys):
        pass


@pytest.mark.parametrize("terminal", [False, True])
def test_do_not_ask_again_covers_typing_but_never_a_terminal(monkeypatch, terminal):
    async def body(s, rig):
        rig.focus = FakeFocus(terminal)
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        await s.call("act", lines=['type "one"'])
        assert len(rig.asked) == 2
        await s.call("observe")
        await s.call("act", lines=['type "two"'])
        assert len(rig.asked) == (3 if terminal else 2)

    run(body, monkeypatch, answers=[True, local_live.RUN_ALWAYS, True])


def test_do_not_ask_again_still_asks_about_risky_text_and_ends_with_live(monkeypatch):
    async def body(s, rig):
        rig.focus = FakeFocus()
        live = s.local_live
        await s.call("set_mode", mode="drive")
        live.typing_ok = True
        assert await live.confirm("click 1 1", "it may send a message") is False
        assert len(rig.asked) == 2
        live.stop()
        assert live.typing_ok is False

    run(body, monkeypatch, answers=[True, False])


def test_text_is_not_typed_when_the_app_cannot_come_back(monkeypatch):
    async def body(s, rig):
        rig.focus = FakeFocus()
        rig.focus.back = False
        await s.call("set_mode", mode="drive")
        await s.call("observe")
        with pytest.raises(ValueError, match="nothing ran"):
            await s.call("act", lines=['type "hello"'])
        assert rig.events == []

    run(body, monkeypatch, answers=[True, True])
