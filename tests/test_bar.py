"""The bar of `freefall talk` (bar.py), with no window and no process."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

import pytest

from freefall.act.windows_apps import Focus
from freefall.bar import Bar, Screen
from freefall.bar_win import MAX_NOTE, note_of
from freefall.commands import parse_line
from freefall.types import DisplayGeometry, Frame


def frame():
    return Frame(b"", 200, 100, 0.0, display=DisplayGeometry(1, 0.0, 0.0, 200.0, 100.0, 1.0))


class FakeBar(Bar):
    """Answers `through` at once, unless it is stuck."""

    def __init__(self, stuck=False):
        super().__init__()
        self._process = SimpleNamespace(stdin=io.StringIO())
        self.log, self.stuck = [], stuck
        self.heard({"pid": 9, "rect": [50, 80, 150, 100]})

    def send(self, **msg):
        self.log.append(msg)
        if "through" in msg and not self.stuck:
            self.heard({"through": msg["through"]})


def act(bar, line, dry_run=False):
    asyncio.run(Screen(None, bar).on_act(dry_run)(parse_line(line), frame()))


def test_freefalls_own_clicks_pass_through_it():
    bar = FakeBar()
    act(bar, "click 100 90")
    assert bar.through
    act(bar, "click 10 10")
    assert not bar.through
    act(bar, "drag 10 10 100 90")
    assert bar.through
    Screen(None, bar).state("done")
    assert not bar.through  # Stop can be clicked again


def test_a_dry_run_leaves_it_alone():
    bar = FakeBar()
    act(bar, "click 100 90", dry_run=True)
    assert bar.log == []


def test_a_bar_that_does_not_answer_is_closed_before_a_click_on_it(monkeypatch):
    monkeypatch.setattr("freefall.bar.ACK_S", 0.01)
    bar = FakeBar(stuck=True)
    act(bar, "click 10 10")
    assert bar._process is not None
    act(bar, "click 100 90")
    assert bar._process is None


def test_events_reach_the_session():
    got = []
    bar = Bar(got.append)
    bar._read(io.StringIO('{"submit": "hi"}\nnot json\n{"pid": 4, "rect": [0, 0, 1, 1]}\n{"stop": true}\n'))
    assert got == [{"submit": "hi"}, {"stop": True}] and bar.pid == 4


def test_freefall_never_types_into_its_own_bar():
    win = SimpleNamespace(front=lambda: 1, pid=lambda h: 9, exists=lambda h: True)
    f = Focus(win)
    assert f.restore()
    f.avoid = {9}
    assert not f.restore()


def test_long_notes_fit():
    assert note_of("a\nb") == "a b" and len(note_of("x" * 500)) == MAX_NOTE
    assert json.dumps(note_of("ok"))


def test_a_hidden_bar_covers_nothing():
    bar = FakeBar()
    bar.heard({"pid": 9, "rect": None})
    act(bar, "click 100 90")
    assert not bar.through


def asked(bar, then):
    """bar.ask with `then(question)` run once it is out."""
    sent = []

    def send(**msg):
        sent.append(msg["question"])
        then(msg["question"])

    bar.send, bar._process = send, object()
    return bar.ask("Run?", "a line", [["Run", "", 1], ["No", "", 2]], 2, seconds=0.1)


def test_an_answer_reaches_its_question_only():
    from freefall.bar import Bar

    bar = Bar()

    def then(q):
        bar.heard({"id": q["id"] + 1, "answer": 1})
        bar.heard({"id": q["id"], "answer": 2})

    assert asked(bar, then) == 2 and asked(bar, lambda q: bar.heard({"id": q["id"], "answer": 1})) == 1


def test_a_bar_that_closes_means_no_and_one_that_is_gone_cannot_ask():
    from freefall.bar import Bar

    bar = Bar()
    assert asked(bar, lambda q: bar._read([])) == 2
    assert bar.ask("Run?", "", [], 2) is None


def test_the_steps_of_a_request():
    from freefall.bar_win import Steps

    s = Steps()
    s.show("working", "Clicking", 0)
    assert s.lines() == []  # no request yet
    s.start("open notepad", 10)
    s.show("thinking", "", 10)
    s.show("working", 'Opening "Notepad"', 11)
    s.show("thinking", "", 12.5)
    s.show("done", "", 13)
    s.show("working", "late", 14)
    assert s.lines() == [('Opening "Notepad"', "1.5 s", True)] and s.state == "done" and s.clock(99) == "0:03"


@pytest.mark.parametrize(
    "x, bottom, left, top",
    [
        (100, 900, 100, 800),
        (1900, 900, 1500, 800),  # past the right edge
        (-300, 50, 0, 0),
        (3000, 2000, 1500, 940),  # on a screen that is gone
    ],
)
def test_the_bar_stays_on_the_screen(x, bottom, left, top):
    from freefall.bar_win import fit

    assert fit(x, bottom, 500, 100, (0, 0, 2000, 1040)) == (left, top)


def test_a_bar_that_goes_away_says_so():
    from freefall.bar import Bar

    bar, gone = Bar(), []
    bar.on_closed = lambda: gone.append(True)
    bar._read([])
    assert gone == [True]
