"""Conversations and shortcuts of `freefall talk` (chats.py, memory.py)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from freefall.bar_win import Past
from freefall.chats import FOLDER, KEEP_DAYS, LEFT_OUT, Chats
from freefall.chats_win import DAY, day_of, matching, stamp
from freefall.memory import RECENT_S, Memory
from freefall.talk import Talk, app_command


@pytest.fixture
def clock():
    return [1_800_000_000.0]


@pytest.fixture
def mind(tmp_path, clock):
    return Memory(tmp_path / "talk-memory.json", now=lambda: clock[0])


def test_new_starts_clean_and_resume_brings_it_back(mind, clock):
    mind.add("open the invoice", "done: opened", "It is open.")
    first = mind.chat
    clock[0] += 60
    assert "New conversation" in mind.command("start a new conversation")
    assert mind.recent() == [] and mind.chat is None
    mind.add("play music", "done: playing")
    clock[0] += 5 * RECENT_S  # long after the day the model is told of
    assert "open the invoice" in mind.command("Resume the conversation about the invoice.")
    assert mind.chat == first and mind.recent()[-1][0] == "open the invoice"
    mind.add("close it", "done: closed")
    assert [t["you"] for t in mind.chats.load(first)["turns"]] == ["open the invoice", "close it"]
    assert [c["title"] for c in mind.chats.list()] == ["open the invoice", "play music"]


def test_it_survives_a_restart(tmp_path, mind, clock):
    mind.add("a", "done: b")
    again = Memory(mind.path, now=lambda: clock[0])
    again.add("c", "done: d")
    assert again.chat == mind.chat and len(again.chats.list()) == 1
    again.new()
    assert Memory(mind.path, now=lambda: clock[0]).chat is None


def test_a_day_without_a_request_starts_a_new_one(mind, clock):
    mind.add("a", "done: b")
    clock[0] += RECENT_S + 1
    mind.add("c", "done: d")
    assert len(mind.chats.list()) == 2


def test_requests_from_before_become_a_conversation(tmp_path, clock):
    path = tmp_path / "talk-memory.json"
    path.write_text(f'{{"facts": [], "recent": [[{clock[0] - 5}, "open notepad", "done: opened"]]}}', encoding="utf-8")
    for _ in range(2):  # once only
        mind = Memory(path, now=lambda: clock[0])
        mind.tidy()
    (chat,) = mind.chats.list()
    assert chat["turns"][0]["you"] == "open notepad" and chat["turns"][0]["freefall"] == "opened"


def test_old_ones_go(mind, clock):
    mind.add("a", "done: b")
    clock[0] += KEEP_DAYS * 24 * 3600 + 1
    mind.tidy()
    assert mind.chats.list() == []


def test_passwords_are_not_written(mind):
    mind.add("type my password hunter2", "done: typed hunter2")
    assert mind.chats.load(mind.chat)["turns"][0]["you"] == LEFT_OUT
    assert mind.recent()  # this session still knows
    assert "hunter2" not in mind.path.read_text(encoding="utf-8")
    assert "do not keep" in mind.command("/save login")


def test_a_password_only_in_the_request_hides_the_answer_too(mind):
    mind.add("my password is hunter2, sign in", "done: typed hunter2")
    assert "hunter2" not in "".join(p.read_text(encoding="utf-8") for p in mind.chats.folder.iterdir())


def test_rename_delete_and_damage(mind):
    assert "empty" in mind.command("/rename work")
    mind.add("a", "done: b")
    assert "Work" in mind.command("rename this conversation to Work")
    assert mind.chats.load(mind.chat)["title"] == "Work"
    (mind.chats.folder / "20260101-000000-abcd.json").write_text("{oops", encoding="utf-8")
    assert len(mind.chats.list()) == 1
    assert mind.chats.load("../talk-memory") is None
    mind.delete(mind.chat)
    assert mind.chats.list() == [] and mind.chat is None and mind.recent() == []


def test_shortcuts(mind):
    assert "no request" in mind.command("/save morning")
    mind.add("open my mail and the calendar", "done: open")
    assert "run morning" in mind.command("Save that as a shortcut called Morning.")
    for said in ("run morning", "Run my morning routine.", "/morning"):
        assert mind.expand(said) == "open my mail and the calendar", said
    assert mind.expand("/morning in Edge") == "open my mail and the calendar in Edge"
    assert mind.expand("run the tests") is None
    assert "one of mine" in mind.command("/save new")
    assert Memory(mind.path).commands == mind.commands
    assert "There is no /foo" in mind.command("/foo") and "/morning" in mind.command("/help")


@pytest.mark.parametrize(
    "text", ["save that as report.pdf", "start a new chat", "open a new tab", "continue", "rename the file to x"]
)
def test_work_on_the_screen_is_not_a_chat_command(mind, text):
    assert mind.command(text) is None and not mind.for_chats(text) and app_command(text) is None


@pytest.mark.parametrize(
    "text, command",
    [("/history", "history"), ("/resume", "history"), ("show my conversations", "history"), ("/stop", "stop")],
)
def test_words_that_open_the_window(text, command):
    assert app_command(text) == command


def talk_with(mind, run):
    t = Talk(None, run, lambda msg: None, memory=mind)
    t.live = None
    return t


def test_talk_keeps_what_was_said_and_runs_shortcuts(mind):
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            t.ran = SimpleNamespace(said=["The long answer."], transcript=[], transcript_seen=0)
            return SimpleNamespace(status="done", summary="Answered.", error=None)

        t = talk_with(mind, run)
        t.submit("what is Telugu")
        await t._task
        turn = mind.chats.load(mind.chat)["turns"][0]
        assert turn["freefall"].startswith("The long answer.")
        for text in ("/save ask", "/new", "run ask"):
            t.submit(text)
            await t._task
        assert ran == ["what is Telugu", "what is Telugu"]
        assert len(mind.chats.list()) == 2

    asyncio.run(main())


def test_a_new_conversation_stops_the_running_request_first(mind):
    async def main():
        async def run(task, t):
            t.brain = SimpleNamespace()
            try:
                await asyncio.sleep(30)
            finally:
                t.brain = None

        t = talk_with(mind, run)
        t.submit("long work")
        await asyncio.sleep(0.02)
        t.submit("/new")
        await asyncio.wait_for(t._task, 5)
        (chat,) = mind.chats.list()
        assert chat["turns"][0]["status"] == "stopped" and mind.chat is None

    asyncio.run(main())


def test_the_list_in_the_window(tmp_path, mind, clock):
    mind.add("open the invoice", "done: opened")
    before = stamp(tmp_path)
    mind.new()
    mind.add("play music", "done: playing")
    assert stamp(tmp_path) != before
    chats = Chats(tmp_path / FOLDER).list()
    assert [c["title"] for c in matching(chats, "INVOICE opened")] == ["open the invoice"]


def test_days_in_the_list(clock):
    ages = {0: "Today", DAY: "Yesterday", 3 * DAY: "Last 7 days", 20 * DAY: "Older"}
    for age, heading in ages.items():
        assert day_of(clock[0] - age, clock[0]) == heading


@pytest.mark.parametrize("days, left", [(7, 0), (90, 1), (None, 1)])
def test_how_long_they_are_kept_can_be_set(mind, clock, days, left):
    mind.add("a", "done: b")
    clock[0] += 40 * DAY
    mind.chats.keep_days = days
    mind.tidy()
    assert len(mind.chats.list()) == left


def test_up_and_down_go_through_earlier_requests():
    past = Past()
    assert past.move(-1) == ""
    for text in ("a", "b", "a"):
        past.add(text)
    assert [past.move(by) for by in (-1, -1, -1, 1, 1)] == ["a", "b", "b", "a", ""]
