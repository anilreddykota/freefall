"""The hold-to-talk session (talk.py), with no microphone, key hook or model."""

from __future__ import annotations

import array
import asyncio
import sys
from types import SimpleNamespace

import pytest

from freefall import cli, talk

LOUD = array.array("h", [8000, -8000] * 800).tobytes()  # 100 ms at 16 kHz


@pytest.mark.parametrize(
    "key, keys", [("ctrl+space", [0x20, 0x11]), ("F9", [0x78]), ("alt+shift+f1", [0x70, 0x12, 0x10])]
)
def test_keys(key, keys):
    assert talk.parse_key(key)[1] == keys


@pytest.mark.parametrize("key", ["space", "ctrl+q", "", "ctrl+ctrl+space", "win+space"])
def test_unusable_keys(key):
    with pytest.raises(ValueError):
        talk.parse_key(key)


async def mic(chunk, heard):
    for n in range(100):
        await asyncio.sleep(0)
        if n == 10:  # a second of sound
            heard.set()
            await asyncio.sleep(0)  # the key goes up here
        yield chunk, 16000


class STT:
    name = "fake"

    def __init__(self, *texts):
        self.texts = list(texts)

    async def transcribe(self, pcm, rate):
        return self.texts.pop(0)


def make(texts, run, chunk=LOUD):
    said = []
    t = talk.Talk(STT(*texts), run, said.append)
    t.heard = asyncio.Event()
    t.mic = lambda: mic(chunk, t.heard)
    return t, said


async def speak(t):
    t.heard.clear()
    t.down()
    await t.heard.wait()
    t.up()


def test_one_request_after_another_with_history():
    async def main():
        ran = []

        async def run(task, t):
            ran.append((task, [q for q, _, _ in t.memory.recent()]))
            return SimpleNamespace(status="done", summary="ok")

        t, _ = make(["open notepad", "close it"], run)
        for _ in range(2):
            await speak(t)
            await t._task
        assert ran == [("open notepad", []), ("close it", ["open notepad"])]

    asyncio.run(main())


def test_an_answer_goes_with_the_question():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            return SimpleNamespace(status="asked", summary="Which file?")

        t, _ = make(["delete the file", "the second one"], run)
        for _ in range(2):
            await speak(t)
            await t._task
        assert "delete the file" in ran[1] and "Which file?" in ran[1] and "the second one" in ran[1]

    asyncio.run(main())


def test_the_key_stops_the_running_request_first():
    async def main():
        log = []

        async def run(task, t):
            try:
                log.append(f"start {task}")
                await asyncio.sleep(30 if task == "long" else 0)
            finally:
                log.append(f"end {task}")

        t, _ = make(["long", "stop", "next"], run)
        await speak(t)
        while not log:
            await asyncio.sleep(0.01)
        await speak(t)
        await t._task
        assert log == ["start long", "end long"]  # "stop" is not a new request
        await speak(t)
        await t._task
        assert log[-2:] == ["start next", "end next"]

    asyncio.run(main())


def test_silence_and_a_tap_send_nothing():
    async def main():
        async def run(task, t):
            raise AssertionError("nothing was said")

        t, said = make([], run, chunk=bytes(3200))
        await speak(t)
        await t._task
        assert "heard nothing" in said[0]
        t, said = make([], run)
        t.down()
        t.up()
        await t._task
        assert "heard nothing" in said[0]

    asyncio.run(main())


def test_a_failed_request_does_not_end_the_session():
    async def main():
        async def run(task, t):
            raise RuntimeError("no network")

        t, said = make(["open notepad"], run)
        await speak(t)
        await t._task
        assert "no network" in said[-1]

    asyncio.run(main())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_saved_variables_fill_gaps_and_nothing_else(monkeypatch):
    import winreg

    saved = [
        ("CLAUDE_API_KEY", "k", winreg.REG_SZ),
        ("FREEFALL_STT", "saved", winreg.REG_SZ),
        ("OTHER", "x", winreg.REG_SZ),
    ]
    monkeypatch.setattr(winreg, "QueryInfoKey", lambda key: (0, len(saved), 0))
    monkeypatch.setattr(winreg, "EnumValue", lambda key, i: saved[i])
    env = {"FREEFALL_STT": "here"}
    monkeypatch.setattr(cli.os, "environ", env)
    cli.adopt_saved_env({"CLAUDE_API_KEY"})
    assert env == {"FREEFALL_STT": "here", "CLAUDE_API_KEY": "k"}


def test_a_run_that_could_not_start_keeps_the_session():
    async def main():
        async def run(task, t):
            return 2

        t, said = make(["open notepad"], run)
        await speak(t)
        await t._task
        assert not any("failed" in line for line in said)

    asyncio.run(main())


def test_talk_takes_the_options_a_run_needs():
    args = cli.build_parser().parse_args(["talk"])
    assert args.capture_backend == "auto" and args.key == talk.KEY and not args.live
    assert talk.request_args(args, "hi").text == "hi"


@pytest.mark.parametrize("yes", [True, False])
def test_a_shortcut_asks_in_a_dialog_before_real_input(monkeypatch, yes):
    ran, told = [], []

    async def session(args, cfg, run):
        ran.append(cfg.dry_run)
        return 0

    monkeypatch.setattr(talk, "problem", lambda: None)
    monkeypatch.setattr(talk, "allow_live", lambda key: yes)
    monkeypatch.setattr(talk, "session", session)
    monkeypatch.setattr(talk, "tell", told.append)
    argv = ["talk", "--live", "--dialogs", "--provider", "fake:demo", "--stt", "fake:hi"]
    code = cli.main(argv)
    assert ran == ([False] if yes else []) and told == [] and (code == 0) is yes


def test_a_shortcut_shows_why_it_could_not_start(monkeypatch):
    told = []
    monkeypatch.setattr(talk, "problem", lambda: None)
    monkeypatch.setattr(talk, "tell", told.append)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert cli.main(["talk", "--dialogs", "--provider", "openai:x", "--stt", "fake:hi"]) == 2
    assert "OPENAI_API_KEY" in told[0]


def test_a_typed_request_replaces_the_running_one_and_stop_ends_it():
    async def main():
        log = []

        async def run(task, t):
            try:
                log.append(f"start {task}")
                await asyncio.sleep(30)
            finally:
                log.append(f"end {task}")

        t, _ = make([], run)

        async def until(n):
            while len(log) < n:
                await asyncio.sleep(0.01)

        t.submit("one")
        await until(1)
        t.submit("two")
        await until(3)
        t.stop()
        await t._task
        t.submit("stop")
        await t._task
        assert log == ["start one", "end one", "start two", "end two"]

    asyncio.run(main())


def test_quick_stops_never_run_a_replaced_request():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)

        t, _ = make([], run)
        t.submit("one")
        t.submit("two")
        t.stop()
        await t._task
        assert ran == []

    asyncio.run(main())


def test_the_next_request_waits_until_every_replaced_one_has_let_go():
    async def main():
        log = []

        async def run(task, t):
            log.append(f"start {task}")
            try:
                await asyncio.sleep(0 if task == "three" else 30)
            finally:
                await asyncio.sleep(0.05)  # releasing held keys
                log.append(f"end {task}")

        t, _ = make([], run)
        t.submit("one")
        while not log:
            await asyncio.sleep(0.01)
        t.submit("two")
        await asyncio.sleep(0.01)
        t.submit("three")
        await t._task
        assert log == ["start one", "end one", "start three", "end three"]

    asyncio.run(main())


def test_a_stopped_request_is_remembered_as_stopped():
    async def main():
        started = asyncio.Event()

        async def run(task, t):
            started.set()
            await asyncio.sleep(30)

        t, _ = make([], run)
        t.submit("send hi to Sam")
        await started.wait()
        t.stop()
        await t._task
        ((asked, result, _),) = t.memory.recent()
        assert asked == "send hi to Sam" and "stopped it" in result

    asyncio.run(main())


def test_memory_commands_never_reach_the_model():
    async def main():
        async def run(task, t):
            raise AssertionError("sent to the model")

        t, said = make([], run)
        t.submit("remember that Sam is my brother")
        await t._task
        assert t.memory.facts == ["Sam is my brother"] and "I will remember" in said[-1]

    asyncio.run(main())


class Target:
    target, in_terminal = 7, False

    def terminal(self):
        return self.in_terminal

    def restore(self):
        return True


def live_with(*answers):
    from freefall.server import local_live as ll

    live, asked = talk.Live(), []
    queue = list(answers)

    async def ask(dialog, text):
        asked.append(text)
        return queue.pop(0)

    live.asker._ask = ask
    live.asker.focus = Target()
    return live, asked, ll


def confirm(live, line, reason="risk 1.00 >= 0.6", backend="local"):
    from freefall.commands import parse_line
    from freefall.safety.gate import Verdict

    return asyncio.run(live.confirm(parse_line(line), Verdict("confirm", reason, 1.0, 0.0, backend)))


def test_one_yes_covers_a_request_that_sends():
    live, asked, ll = live_with(101, 2)
    live.begin("Send hi to Maya")
    assert confirm(live, "click 800 726") and confirm(live, 'type "hi"', ll.FOCUS_UNKNOWN)
    assert confirm(live, "press return", ll.FOCUS_UNKNOWN) and confirm(live, 'type "hi\\n"', talk.NEWLINE_REASON)
    assert len(asked) == 1 and "Send hi to Maya" in asked[0]
    live.begin("Send bye to Sam")  # the next one asks again, and can be refused
    assert not confirm(live, "click 1 1") and len(asked) == 2


def test_do_not_ask_again_covers_later_requests_but_not_serious_ones():
    live, asked, ll = live_with(102, False, False, False)
    live.begin("Send hi to Maya")
    assert confirm(live, "click 800 726")
    live.begin("Reply thanks to Sam")
    assert confirm(live, "click 1 1") and len(asked) == 1
    live.begin("Delete the chat with Sam")
    assert not confirm(live, "click 1 1") and len(asked) == 2
    live.begin("Send hi to Sam")
    assert not confirm(live, 'type "my password is x"') and len(asked) == 3
    live.asker.focus.in_terminal = True
    assert not confirm(live, "click 1 1") and len(asked) == 4


def test_a_checker_that_sees_the_screen_and_other_rules_still_ask():
    live, asked, ll = live_with(102, False, False)
    live.begin("Send hi to Sam")
    assert confirm(live, "click 1 1")
    assert not confirm(live, "click 1 1", backend="openai") and not confirm(live, "press alt+f4", "closes the window")
    assert len(asked) == 3


@pytest.mark.parametrize(
    "text, is_serious",
    [
        ("send hi to Maya", False),
        ("forward it to Sam and reply thanks", False),
        ("send 500 rupees to Sam", True),
        ("send money to Sam", True),
        ("pay the bill", True),
        ("delete the message", True),
        ("post it on my wall", True),
        ("log in to my bank", True),
        ("open notepad", False),
    ],
)
def test_what_counts_as_serious(text, is_serious):
    assert talk.serious(text) is is_serious


def test_only_a_spoken_request_may_be_misheard():
    async def main():
        seen = []

        async def run(task, t):
            seen.append(talk.SPOKEN_HINT in t.hints())
            return SimpleNamespace(status="done", summary="ok", error=None)

        t, _ = make(["send hi"], run)
        await speak(t)
        await t._task
        t.submit("send hi")
        await t._task
        assert seen == [True, False]

    asyncio.run(main())


def test_a_nudge_is_not_a_takeover():
    now = [0.0]
    n = talk.Nudges(now=lambda: now[0])

    def moves(seconds):
        out = []
        for _ in range(round(seconds / 0.01)):
            now[0] += 0.01
            out.append(n.takes_over("mouse_move"))
        return any(out)

    assert not moves(0.2)
    now[0] += 1
    assert not moves(0.2)  # two bumps do not add up
    now[0] += 1
    assert moves(0.4)
    assert n.takes_over("key_down") and n.takes_over("mouse_down") and n.takes_over("scroll")


@pytest.mark.parametrize(
    "here, language, used",
    [
        ({"parakeet:v2", "parakeet:v3"}, [], "parakeet:v2"),
        ({"parakeet:v3"}, [], "parakeet:v3"),
        ({"parakeet:v2", "parakeet:v3"}, ["--stt-language", "fr"], "parakeet:v3"),
        (set(), [], None),
    ],
)
def test_the_speech_model_it_picks_by_itself(monkeypatch, here, language, used):
    from freefall.audio import local_speech

    got = []

    async def session(args, cfg, run):
        got.append(cfg.stt)
        return 0

    for name in ("OPENAI_API_KEY", "FREEFALL_STT", "FREEFALL_STT_LANGUAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(talk, "problem", lambda: None)
    monkeypatch.setattr(talk, "session", session)
    monkeypatch.setattr(local_speech, "problem", lambda spec: None if spec in here else "missing")
    code = cli.main(["talk", "--provider", "fake:demo", *language])
    assert (got, code) == (([used], 0) if used else ([], 2))


def test_the_bar_asks_and_windows_does_when_it_cannot():
    from freefall.server import local_live as ll

    asker = SimpleNamespace(choose=lambda text, always: "plain", dialog=lambda text: "plain")
    answers = [ll.RUN_ALWAYS, None, True, 1, None]
    seen = []

    def ask(title, text, buttons, default, seconds, serious=False):
        seen.append((text, buttons, default))
        return answers.pop(0)

    talk.use_bar(asker, SimpleNamespace(bar=SimpleNamespace(ask=ask)))
    assert asker.choose("a", always="Always\nuntil") == ll.RUN_ALWAYS and asker.choose("a") == "plain"
    assert seen[0][1][1] == ["Always", "until", ll.RUN_ALWAYS] and seen[0][2] == ll.NO
    text = "Freefall wants to run:\n\nclick 1 2\n\nWhy it asks: money\n\nRun it?"
    assert asker.dialog(text) is True and seen[2][0] == "click 1 2\n\nWhy it asks: money" and seen[2][2] is False
    assert asker.dialog(text) is False  # only a real yes counts
    assert asker.dialog(text) == "plain"


class FakeBrain:
    def __init__(self):
        self.said = []
        self.transcript, self.transcript_seen, self.talking, self.log = [], 0, 0, []

    def interrupt(self, why):
        self.log.append(why)

    def steer(self, text, now=True):
        self.transcript.append(text)
        self.log.append((text, now))


def test_words_steer_the_request_that_runs_and_a_tap_stops_it():
    async def main():
        brain, ran, ends = FakeBrain(), [], asyncio.Event()

        async def run(task, t):
            ran.append(task)
            t.brain = t.ran = brain
            try:
                await ends.wait()
            finally:
                t.brain = None
            brain.transcript_seen = 1
            return SimpleNamespace(status="done", summary="ok", error=None)

        t, said = make(["draw a clock", "make it blue"], run)
        await speak(t)
        while not ran:
            await asyncio.sleep(0.01)
        await speak(t)
        assert brain.talking == 1  # it waits while the user speaks
        await asyncio.gather(*t._steering)
        assert brain.log == ["user speaks", ("make it blue", True)] and brain.talking == 0
        assert ran == ["draw a clock"] and not t._task.done()
        t.down()
        t.up()
        await asyncio.gather(*t._steering)
        await t._task
        assert "a tap: stopped" in said and t.brain is None

    asyncio.run(main())


def test_words_too_late_for_the_model_are_the_next_request():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            t.ran = FakeBrain()
            if len(ran) == 1:
                t.ran.transcript = ["read", "and close it"]
                t.ran.transcript_seen = 1
            return SimpleNamespace(status="done", summary="ok", error=None)

        t, _ = make([], run)
        t.submit("open notepad")
        await t._task
        assert ran == ["open notepad", "and close it"]

    asyncio.run(main())


@pytest.mark.parametrize(
    "text, named, words",
    [
        ("Freefall, open Notepad.", True, "open Notepad."),
        ("Hey free fall open Notepad", True, "open Notepad"),
        ("open Notepad, Freefall.", True, "open Notepad"),
        ("Freefall.", True, ""),
        ("open Notepad", False, "open Notepad"),
        ("open the freefall website", False, "open the freefall website"),
    ],
)
def test_its_name(text, named, words):
    assert talk.called(text) == (named, words)


@pytest.mark.parametrize(
    "text, answer",
    [
        ("Yes.", True),
        ("Yeah, go ahead and send it.", True),
        ("OK run it please", True),
        ("No", False),
        ("Don\u2019t send it!", False),
        ("No, cancel", False),
        ("yes and delete the rest", None),
        ("send it to Sam", None),
        ("okay but use blue", None),
        ("", None),
    ],
)
def test_a_spoken_answer_is_only_an_answer(text, answer):
    assert talk.yes_or_no(text) is answer


def hands_free(run=None):
    ran = []

    async def default(task, t):
        ran.append(task)
        return SimpleNamespace(status="done", summary="ok", error=None)

    t, said = make([], run or default)
    t.hands, t.now = True, 1000.0
    t.clock = lambda: t.now
    return t, ran


def test_hands_free_needs_its_name_unless_it_was_just_talking():
    async def main():
        t, ran = hands_free()
        t.route("what is for dinner", sure=False)
        assert t._task is None
        t.route("Freefall, open Notepad", sure=False)
        await t._task
        t.now += talk.WINDOW_S - 1
        t.route("close it", sure=False)
        await t._task
        t.now += talk.WINDOW_S + 1
        t.route("see you on Thursday", sure=False)
        assert ran == ["open Notepad", "close it" + talk.OVERHEARD]
        t.route("stop listening", sure=False)
        assert not t.hands

    asyncio.run(main())


def test_hands_free_hears_the_microphone():
    async def main():
        t, ran = hands_free()
        t.hands, t.stt = False, STT("Freefall, open Notepad")
        quiet = bytes(960)

        async def mic():
            for chunk in [quiet] * 20 + [LOUD] * 10 + [quiet] * 40:
                await asyncio.sleep(0)
                yield chunk, 16000

        t.mic = mic
        t.set_hands(True)
        await t._listening
        await t._task
        assert ran == ["open Notepad"]

    asyncio.run(main())


@pytest.mark.parametrize(
    "text, sure, serious, reply",
    [
        ("yes", True, True, True),
        ("yes", False, False, True),
        ("okay", False, False, None),  # said in the room, to anyone
        ("yes", False, True, None),  # money and the like: a click or the key
        ("Freefall, yes", False, True, True),
        ("no", False, True, False),
        ("make it Sam instead", True, False, False),
    ],
)
def test_who_may_answer_a_question_by_voice(text, sure, serious, reply):
    async def main():
        t, _ = hands_free()
        replies = []
        bar = SimpleNamespace(question={"serious": serious}, reply=replies.append)
        t.live = SimpleNamespace(asker=SimpleNamespace(asking=True), bar=bar, steered=lambda words, sure: None)
        t.brain = FakeBrain()
        t.route(text, sure=sure)
        assert replies == ([] if reply is None else [reply])
        assert bool(t.brain.transcript) == (text == "make it Sam instead")

    asyncio.run(main())


def test_overheard_talk_of_sending_asks_again():
    live = talk.Live()
    live.begin("open the mail")
    live.approved = True
    live.steered("bigger please", sure=False)
    assert not live.overheard
    live.steered("send it to everyone", sure=True)
    assert not live.overheard
    live.steered("send it to everyone", sure=False)
    assert live.overheard and "send it" in live.request


def test_the_time_is_told_once():
    t, _ = make([], None)
    brain = SimpleNamespace(hints=["a"])
    t.on_turn(brain)
    t.on_turn(brain)
    assert brain.hints[0] == "a" and len(brain.hints) == 2


def test_talk_in_the_room_leaves_no_trace():
    async def main():
        async def run(task, t):
            return SimpleNamespace(status="done", summary="done", error=None)

        t, _ = hands_free(run)
        t._active_at = t.now - 20
        t.route("the meeting moved to Thursday", sure=False)
        await t._task
        assert t._active_at == t.now - 20 and not list(t.memory.recent())

    asyncio.run(main())


@pytest.mark.parametrize("saved, first", [("full", "full"), ("mini", "mini"), ("hidden", "full"), (None, "full")])
def test_the_bar_never_starts_hidden(tmp_path, saved, first):
    if saved:
        talk.settings.save(tmp_path, bar=saved)
    assert talk.first_mode(tmp_path) == first


@pytest.mark.parametrize(
    "text, command",
    [
        ("Open freefall settings.", "settings"),
        ("Freefall, open your settings", "settings"),
        ("show me the settings of Freefall", "settings"),
        ("open settings", None),  # Windows has its own
        ("Open menu bar.", "full"),
        ("show the bar", "full"),
        ("hide the freefall bar", "hide"),
        ("mini bar please", "mini"),
        ("Clear the drawings.", "clear"),
        ("close Freefall", "quit"),
        ("hands-free", "hands"),
        ("open the bar chart", None),
        ("close Chrome", None),
        ("draw a bar", None),
    ],
)
def test_words_for_freefall_itself(text, command):
    assert talk.app_command(text) == command


def test_its_own_commands_never_reach_the_model():
    async def main():
        t, ran = hands_free()
        did = []
        t.on_command = did.append
        t.submit("open freefall settings")
        await t._task
        t.brain = FakeBrain()
        t.route("close freefall", sure=True)
        assert did == ["settings", "quit"] and not ran and not t.brain.transcript

    asyncio.run(main())


class Notes(SimpleNamespace):
    """An overlay that keeps what it was told."""

    def __init__(self):
        super().__init__(notes=[], states=[])
        self.note = self.notes.append
        self.state = lambda state, label="": self.states.append(state)
        self.said = self.heard = self.speaking = self.hands = self.rest = lambda *a: None


def test_what_goes_wrong_is_said_on_the_bar():
    async def main():
        PortAudioError = type("PortAudioError", (Exception,), {})

        async def broken():
            raise PortAudioError("-9996")
            yield

        async def run(task, t):
            if task == "no screen":
                t.why = "Freefall cannot see the screen: x"
                return 2
            raise RuntimeError("no network")

        t, _ = make([], run, chunk=bytes(3200))
        t.overlay = Notes()
        await speak(t)
        await t._task
        assert "No sound came from the microphone" in t.overlay.notes[-1]
        t.mic = broken
        t.down()
        t.up()
        await t._task
        assert "cannot use the microphone" in t.overlay.notes[-1]
        for text, note in (("no screen", "Freefall cannot see the screen: x"), ("other", "no network")):
            t.submit(text)
            await t._task
            assert t.overlay.notes[-1] == note and t.overlay.states[-1] == "error"

    asyncio.run(main())


def test_the_end_of_a_very_long_request_says_how_to_go_on():
    async def main():
        async def run(task, t):
            return SimpleNamespace(status="timeout", summary="", error=None)

        t, _ = make([], run)
        t.overlay = Notes()
        t.submit("play the game")
        await t._task
        assert "continue" in t.overlay.notes[-1]

    asyncio.run(main())


def test_thank_you_is_not_a_task():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            return SimpleNamespace(status="done", summary="ok")

        t, _ = make(["Thank you.", "Okay.", "okay open notepad"], run)
        for _ in range(3):
            await speak(t)
            await t._task
        assert ran == ["okay open notepad"]

    asyncio.run(main())


def test_okay_is_still_an_answer_to_a_question():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            return SimpleNamespace(status="asked", summary="Shall I open it?")

        t, _ = make(["open the file", "Okay."], run)
        for _ in range(2):
            await speak(t)
            await t._task
        assert len(ran) == 2 and "The user answered: Okay." in ran[1]

    asyncio.run(main())


def test_continue_goes_on_with_the_last_request():
    async def main():
        ran = []

        async def run(task, t):
            ran.append(task)
            return SimpleNamespace(status="error", summary="")

        t, _ = make(["Play that game.", "Continue.", "okay, keep going please"], run)
        for _ in range(3):
            await speak(t)
            await t._task
        assert all(r.startswith("Play that game.\n") for r in ran[1:]) and ran[2].count("The user said") == 1

    asyncio.run(main())


def test_a_long_answer_is_read_out_only_in_part():
    short = "I can open **apps**."
    assert talk.read_out(short) == "I can open apps."
    said = talk.read_out("I run this PC for you.\n## What I can do\n" + "- Open apps and web pages\n" * 30)
    assert len(said) < 300 and "#" not in said and said.endswith("The rest is on your screen.")
