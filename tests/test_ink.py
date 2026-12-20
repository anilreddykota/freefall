"""Drawing on the Windows screen (ink.py, ink_win.py). No window is opened."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

import pytest

from freefall import ink, ink_win
from freefall.bar import Screen
from freefall.commands import parse_line
from freefall.types import DisplayGeometry, Frame

FRAME = Frame(b"", 200, 100, 0.0, display=DisplayGeometry(1, 1000.0, 0.0, 400.0, 200.0, 1.0))


@pytest.mark.parametrize(
    "line, shape, points",
    [
        ('box 10 10 20 30 "Send"', "box", 2),
        ("circle 50 50 10", "circle", 1),
        ("arrow 10 10 60 60 straight", "arrow", 2),
        ("stroke 10 10 20 20 30 10", "stroke", 3),
        ("pen 10 10 5 5 5 -5", "pen", 3),
        ('step 2 10 10 "Then"', "step", 1),
        ('text 10 10 "# Hi" color=red @a keep', "text", 1),
        ('answer "All of it"', "answer", 0),
    ],
)
def test_lines_become_pictures_on_the_screen(line, shape, points):
    m = ink.message(parse_line(line), FRAME)
    assert m["shape"] == shape and len(m["pts"]) == points
    if points and shape != "pen":
        assert m["pts"][0][0] > 1000  # the display's own place and scale
    json.dumps(m)
    m["pts"] = [[x - 1000, y] for x, y in m["pts"]]
    x, y, img = ink_win.render(m, 1.0, (400, 200))
    assert img.getbbox() and x >= 0 and y >= 0


def test_a_label_at_the_edge_stays_readable():
    m = {"shape": "label", "pts": [[395, 100]], "text": "A long label at the edge"}
    x, _, img = ink_win.render(m, 1.0, (400, 200))
    assert img.width > 150 and x + img.width <= 400


def test_drawings_fade_unless_kept_and_names_replace():
    b = ink_win.Board()
    one, _ = b.add({"shape": "box"}, (0, 0, 10, 10), 0)
    b.add({"shape": "text", "id": "s", "keep": True}, (50, 50, 60, 60), 0)
    assert b.add({"shape": "text", "id": "s", "keep": True}, (50, 50, 60, 60), 1) == ("s", ["s"])
    assert b.alpha(one, 5) == 255 and b.dead(ink_win.SHOW_S + 1) == [one] and list(b.up) == ["s"]
    b.erase([55, 55, 70, 70], 20)
    assert b.dead(21) == ["s"]


def test_the_next_request_knows_what_is_still_up():
    i = ink.Ink()
    i._process = SimpleNamespace(stdin=io.StringIO())
    for line in ('text 10 10 "0" @score keep', 'text 10 10 "hello" keep', 'label 10 10 "x" @old', "erase @score"):
        assert i.draw(parse_line(line), FRAME)
    told = i.hints()[-1]
    assert '"hello" keep @d1 |' in told and "@old (faded" in told and "@score" not in told
    assert '"id": "d1"' in i._process.stdin.getvalue()
    i.draw(parse_line("clear"), FRAME)
    assert i.hints() == [ink.HINT]


def test_the_screen_draws_in_a_dry_run_too():
    drawn = []
    s = Screen(None, None, SimpleNamespace(draw=lambda cmd, frame: drawn.append(cmd.verb) or True))
    asyncio.run(s.on_act(dry_run=True)(parse_line("circle 50 50 10"), FRAME))
    assert drawn == ["circle"]


def test_text_is_as_big_as_asked():
    def height(text):
        return ink_win.render({"shape": "text", "pts": [[0, 0]], "text": text}, 1.0, (4000, 2000))[2].height

    assert height("Hi") < height("## Hi") < height("# Hi") < height("#200 Hi")
    assert height("2048 Hi") == height("1234 Hi") < height("## Hi")  # a number is not a size
    assert height("#") > 0
