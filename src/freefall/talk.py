"""`freefall talk`: hold a key, speak, let go (Windows).

One session for as long as you like. The speech model, the voice and the
on-screen companion stay loaded, each request is a normal run, and the next
request knows the ones before it. Pressing the key while Freefall is working or
talking stops it and listens again.

The microphone is open only while the key is down, or while hands-free is on.
Words that come while a request runs steer it; a tap of the key stops it.
"""

from __future__ import annotations

import asyncio
import ctypes
import re
import subprocess
import sys
import threading
import time
from contextlib import aclosing
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from . import settings
from .memory import FILE_NAME, Memory

NEWLINE_REASON = "multiline text presses Return"  # safety/gate.py

KEY = "ctrl+space"
MAX_TURNS, MAX_SECONDS = 60, 900.0  # of one request
TAIL_S = 0.2  # people let go on the last syllable
MAX_S = 60.0
MIN_S = 0.35  # shorter is a tap, not speech
MODIFIERS = {"ctrl": (0x2, 0x11), "alt": (0x1, 0x12), "shift": (0x4, 0x10)}
KEYS = {"space": 0x20, **{f"f{n}": 0x6F + n for n in range(1, 13)}}


def parse_key(text: str) -> tuple[int, list[int]]:
    """("ctrl+space") -> (modifier flags, virtual keys that must stay down)."""
    *mods, key = [part.strip().lower() for part in text.split("+")]
    if key not in KEYS or any(m not in MODIFIERS for m in mods) or len(set(mods)) != len(mods):
        raise ValueError(f"{text!r} is not a usable key: use ctrl, alt or shift with space or f1 to f12")
    if not mods and key == "space":
        raise ValueError("space alone would stop you typing: add ctrl, alt or shift")
    return sum(MODIFIERS[m][0] for m in mods), [KEYS[key], *(MODIFIERS[m][1] for m in mods)]


class HoldKey:
    """Calls `down` and `up` on its own thread. The key goes to Freefall only,
    so the app in front never sees it."""

    def __init__(self, key: str, down, up):
        self.flags, self.keys = parse_key(key)
        self.down, self.up = down, up
        self.error: str | None = None
        self._thread = threading.Thread(target=self._run, name="freefall-key", daemon=True)
        self._ready = threading.Event()
        self._id = 0

    def start(self) -> str | None:
        self._thread.start()
        self._ready.wait(5)
        return self.error

    def _run(self) -> None:
        from ctypes import wintypes as w

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._id = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        no_repeat = 0x4000
        if not user32.RegisterHotKey(None, 1, self.flags | no_repeat, self.keys[0]):
            self.error = (
                "this key is taken. If Freefall is already running in another window, use that one or close it first. "
                "If another program has it, pick another with --key, for example f9"
            )
        self._ready.set()
        if self.error:
            return
        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message != 0x0312:  # WM_HOTKEY
                continue
            self.down()
            while all(user32.GetAsyncKeyState(k) & 0x8000 for k in self.keys):
                time.sleep(0.01)
            self.up()
        user32.UnregisterHotKey(None, 1)

    def stop(self) -> None:
        if self._id and self._thread.is_alive():
            ctypes.WinDLL("user32").PostThreadMessageW(self._id, 0x0012, 0, 0)  # WM_QUIT


async def record(source, released: asyncio.Event, on_open=lambda: None) -> tuple[bytes, int]:
    """The microphone from now until TAIL_S after the key is let go."""
    pcm, rate = bytearray(), 16000
    end = None
    async with aclosing(source) as chunks:
        async for chunk, rate in chunks:
            if not pcm:
                on_open()
            pcm += chunk
            heard = len(pcm) / 2 / rate
            if released.is_set() and end is None:
                end = heard + TAIL_S
            if heard >= (MAX_S if end is None else end):
                break
    return bytes(pcm), rate


# Sending a message is what most requests are for: one yes covers it. Money,
# deleting, publishing, signing in and secrets are asked about line by line.
_MESSAGING = re.compile(r"\b(?:(?:re)?send(?:s|ing)?|sent|repl(?:y|ies|ying)|forward(?:s|ing)?)\b", re.I)
_MONEY = re.compile(
    r"\b(?:money|cash|funds?|rupees?|rs\.?\s*\d|dollars?|euros?|upi|gpay|paytm|phonepe|paypal|bank|crypto|bitcoin|"
    r"loan|refunds?|invest\w*|shares|stocks?|otp|pin|cvv)\b|[$\u20ac\u00a3\u20b9]",
    re.I,
)
REQUEST_ALWAYS = (
    "Run, and don't ask again until I close Freefall\n"
    "Covers clicks, typing and sending messages. Money, deleting, posting, signing in and terminals still ask."
)
SERIOUS = "the request or this line is about money, deleting, posting, signing in or a secret"


def serious(text: str) -> bool:
    from .decide.local import risky

    return bool(_MONEY.search(text)) or risky(_MESSAGING.sub(" ", text))


SPOKEN_HINT = (
    "This request was spoken and written down by a speech model, so words can be wrong, names most of all. Take the "
    "most likely meaning from the memory, the earlier tasks and the screen. But before you send, post, delete or pay "
    "you must know who or what it is for and, for a message, what it says. If that is missing or makes no sense, do "
    'nothing on the screen: ask with one say line, for example say "Who should I message, and what should it say?". '
    "Never type the request itself as the message."
)


HANDS_HINT = (
    "Hands-free is on: the microphone is always open, so words can be talk with someone else in the room, or a video. "
    "Words that ask you for nothing (a remark, news, part of a conversation) are not for you, even when you could "
    'think of something useful to do with them: write done "" and nothing else. Do not ask about them.'
)
OVERHEARD = (
    "\n(The open microphone heard this. Unless it plainly asks you to do, show or answer something, it was said to "
    'someone else: then your whole reply is the one line done "", with no say and no question.)'
)
KEEP_HINT = (
    "The user can talk to you while you work. When they ask you to keep doing something (play a game, keep a clock "
    "right, draw what is being said), go on turn after turn, with wait MS when there is nothing to do yet, and write "
    "done only when they say it is enough."
)
FAST_HINT = (
    "The user wants speed above all: write up to 12 lines in a turn when you are sure of them, and no say lines."
)
WINDOW_S = 30.0  # hands-free: words this soon after Freefall was busy are for it, without its name
_NAME = r"free[\s-]?fall"
_CALLED = re.compile(rf"^\W*(?:(?:hey|hi|ok|okay|hello)\W+)?{_NAME}\b\W*|\W+{_NAME}\W*$", re.I)
_HANG_UP = re.compile(
    r"(?:hang up|stop listening|end (?:the |this )?call|hands[ -]?free off|good ?bye|bye(?: bye)?)", re.I
)
_POLITE = r"(?:please|now|freefall|thanks|thank you)"
_YES = re.compile(
    r"(?:(?:yes|yeah|yep|yup|ok|okay|sure|go ahead|do it|run(?: it)?|send(?: it)?|press send|confirm|approve|allow)"
    rf"(?:\W+(?:and\W+)?|$))+(?:{_POLITE}\W*)*",
    re.I,
)
_NO = re.compile(
    rf"(?:(?:no|nope|don'?t|do not|cancel|stop|never ?mind|not now|wait)(?:\W+|$))+"
    rf"(?:(?:run|send|do)(?:\W+(?:it|that))?\W*)?(?:{_POLITE}\W*)*",
    re.I,
)


def called(text: str) -> tuple[bool, str]:
    """(Freefall was called by name, the words without it)."""
    words = _CALLED.sub("", text).strip()
    return words != text.strip(), words


def deliberate(text: str) -> bool:
    """A yes that is more than an "okay" heard in the room."""
    return re.search(r"\b(?:yes|go ahead|do it|run|send|confirm|approve)\b", text, re.I) is not None


def yes_or_no(text: str) -> bool | None:
    """The answer to a question on screen. Only words that are nothing else."""
    text = text.replace("\u2019", "'").strip(" .,!?")
    return True if _YES.fullmatch(text) else False if _NO.fullmatch(text) else None


class Nudges:
    """Tells a hand on the mouse from a bump of the desk. Keys, clicks and the
    wheel take over at once; moves only once they have gone on for a moment."""

    LASTS_S, GAP_S = 0.3, 0.15

    def __init__(self, now=time.monotonic):
        self.now = now
        self._start = self._last = float("-inf")

    def takes_over(self, kind: str) -> bool:
        if kind != "mouse_move":
            return True
        now = self.now()
        if now - self._last > self.GAP_S:
            self._start = now
        self._last = now
        return now - self._start >= self.LASTS_S


class Live:
    """The user's answers to confirmations, as dialogs, for every request of
    the session. The terminal is usually behind other windows here."""

    def __init__(self):
        from .server.local_live import LocalLive

        self.asker = LocalLive(lambda: None)
        self.bar = None
        self.request = ""
        self.approved = False  # the user said yes to this request
        self.always = False  # and to the ones after it
        self.overheard = False  # words about sending that may not be the user's: ask again

    def attach(self, monitor, killswitch, focus) -> None:
        self.asker.monitor, self.asker.switch, self.asker.focus = monitor, killswitch, focus
        if self.bar is not None and focus is not None:
            focus.avoid = {self.bar.pid}

    def begin(self, request: str, sure: bool = True) -> None:
        """`sure`: the words were surely meant for Freefall (typed, the held key, or its name)."""
        self.request, self.approved = request, False
        self.overheard = not sure and bool(_MESSAGING.search(request))

    def steered(self, words: str, sure: bool) -> None:
        """More words for the request that is running."""
        self.request += f"\n{words}"
        self.overheard = self.overheard or (not sure and bool(_MESSAGING.search(words)))

    async def confirm(self, cmd, verdict) -> bool:
        """One yes covers a request. The offline checker cannot see the screen:
        one "send" in a request makes it ask about every click of it."""
        from .server import local_live as ll

        guessed = verdict.backend == "local" and verdict.reason.startswith("risk ")
        if not guessed and verdict.reason not in (ll.FOCUS_UNKNOWN, NEWLINE_REASON):
            return await self.asker.confirm(cmd.raw, verdict.reason)
        if serious(f"{self.request}\n{cmd.raw}"):
            return await self.asker.confirm(cmd.raw, SERIOUS)
        focus = self.asker.focus
        if focus is None or await asyncio.to_thread(focus.terminal):
            return await self.asker.confirm(cmd.raw, "it goes to a terminal, or Freefall cannot tell where it goes")
        if (self.always or self.approved) and not self.overheard:
            return True
        ask = partial(self.asker.choose, always=REQUEST_ALWAYS)
        answer = await self.asker._ask(ask, f"You asked: {ll.short(self.request)}\n\nFirst step: {ll.short(cmd.raw)}")
        self.always = answer == ll.RUN_ALWAYS
        self.approved = answer in (ll.RUN, ll.RUN_ALWAYS)
        self.overheard = self.overheard and not self.approved
        return self.approved

    def watch(self, on_user_input):
        """The click on a dialog is the answer, not a takeover; nor is a nudge."""
        nudges = Nudges()

        def hook(kind, *args, **kwargs):
            if not self.asker.asking and nudges.takes_over(kind):
                on_user_input(kind, *args, **kwargs)

        return hook


class Talk:
    """What outlives one request."""

    def __init__(self, stt, run, out, *, live=None, overlay=None, engine=None, mic=None, memory=None):
        self.stt, self.run_one, self.out = stt, run, out
        self.live, self.overlay, self.engine = live, overlay, engine
        self.mic = mic
        self.memory = memory or Memory()
        self.last = ""  # the request before this one
        self.spoken = False  # this one was
        self.question: str | None = None  # what Freefall asked at the end of the last request
        self.released = asyncio.Event()
        self.ink = None  # ink.Ink, when the model can draw on the screen
        self.fast = False
        self.brain = None  # of the request that is running (cli._run_async)
        self.ran = None  # the brain of the last request that got to work
        self.speaker = None  # reads its replies aloud
        self.hands = False  # it listens without the key
        self.clock = time.monotonic
        self._key_down = False
        self._sure = True  # this request was surely meant for Freefall
        self._active_at = float("-inf")
        self._idle = False  # the last words were not for it
        self._listening: asyncio.Task | None = None
        self._steering: set[asyncio.Task] = set()
        self._task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()  # it, and replaced ones still letting go

    def show(self, state: str, label: str = "") -> None:
        if self.overlay is not None:
            self.overlay.state(state, label)

    def down(self) -> None:
        """The key went down: listen. A request that runs waits for the words."""
        self._key_down = True
        self.released = asyncio.Event()
        released = self.released
        if self.brain is None:
            self._begin(lambda: self.hear(released))
            return
        task = asyncio.ensure_future(self._steer(self.brain, released))
        self._steering.add(task)
        task.add_done_callback(self._steering.discard)

    async def _steer(self, brain, released) -> None:
        """The key while a request runs: a tap or "stop" stops it, other words
        change it. While it asks something, they are the answer."""
        asking = self.asking()
        if not asking:
            brain.talking += 1
            brain.interrupt("user speaks")
        try:
            text = await self._words(released, quiet=asking)
            if text is None and not asking:
                self.out("a tap: stopped")
                self.stop()
            elif text:
                self.route(text, sure=True, brain=brain)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the request goes on without these words
            self.out(f"could not hear that: {type(exc).__name__}: {exc}")
        finally:
            if not asking:
                brain.talking -= 1

    def asking(self) -> bool:
        return self.live is not None and self.live.asker.asking

    def route(self, text: str, *, sure: bool, brain=None) -> None:
        """Words while a request runs, or hands-free ones. `sure`: they were
        surely meant for Freefall."""
        from .audio.utterance import is_stop

        named, words = called(text)
        sure = sure or named
        brain = brain or self.brain
        busy = brain is not None and brain is self.brain
        self.out(f"you: {text!r}")
        if self.hands and _HANG_UP.fullmatch(words.strip(" .,!")):
            self.set_hands(False)
            return
        if self.asking():
            bar, answer = self.live.bar, yes_or_no(words)
            question = bar.question if bar is not None else None
            trusted = sure or not answer or (not question["serious"] and deliberate(words)) if question else False
            if question and answer is not None and trusted:
                bar.reply(answer)
                return
            if question and not sure:
                self.note("Click to answer, or hold the key and say yes")
                return
            if question:
                bar.reply(False)  # something else was said: not that, then
        if is_stop(words):
            self.stop()
        elif not words:
            self._active_at = self.clock()
            if not busy:
                self.note("Yes?")
        elif busy:
            if self.live is not None:
                self.live.steered(words, sure)
            if self.overlay is not None:
                self.overlay.heard(words)
            brain.steer(words, now=sure)
        elif sure or self.clock() - self._active_at < WINDOW_S:
            self._begin(lambda: self._said(words, sure))
        else:
            self.note('Say "Freefall" first')

    async def _said(self, words: str, sure: bool) -> str:
        self.spoken, self._sure = True, sure
        self.show("thinking")
        return words

    def note(self, text: str) -> None:
        if self.overlay is not None:
            self.overlay.note(text)

    def set_hands(self, on: bool) -> None:
        """Listen without the key, until it is turned off."""
        if on == self.hands:
            return
        self.hands = on
        if self.overlay is not None:
            self.overlay.hands(on)
        if on:
            self._active_at = self.clock()
            self._listening = asyncio.ensure_future(self._listen())
            self.out("hands-free on: the microphone stays open")
            self.note("Listening. Just say it")
        else:
            if self._listening is not None and self._listening is not asyncio.current_task():
                self._listening.cancel()
            self._listening = None
            self.out("hands-free off")
            self.note("Hands-free is off")

    def aloud(self) -> bool:
        """Its own voice must not be taken for the user's."""
        return self.speaker is not None and self.speaker.speaking()

    async def _listen(self) -> None:
        from .audio.utterance import clean_transcript, heard_speech
        from .audio.vad import EnergyVAD

        vad = EnergyVAD()
        try:
            async with aclosing(self.mic()) as chunks:
                async for chunk, rate in chunks:
                    if not self.hands:
                        return
                    if self._key_down or self.aloud():
                        vad = EnergyVAD(rate=rate, noise_db=vad.noise_db)
                        continue
                    vad.rate = rate
                    for event in vad.feed(chunk, emit_speech=False):
                        if event.kind != "end" or not heard_speech(event.pcm, rate):
                            continue
                        if text := clean_transcript(await self.stt.transcribe(event.pcm, rate)):
                            self.route(text, sure=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.out(f"hands-free stopped: {type(exc).__name__}: {exc}")
            self.set_hands(False)
            self.note("The microphone stopped")

    def on_turn(self, brain) -> None:
        """Before each look at the screen: the time is part of what it knows."""
        self.ran = brain
        self.show("thinking")
        now = f"The time is {time.strftime('%A %d %B %Y, %H:%M:%S')}."
        brain.hints[:] = [h for h in brain.hints if not h.startswith("The time is ")] + [now]

    def submit(self, text: str) -> None:
        """A typed request, or more words for the one that is running."""
        if self.brain is not None:
            self.route(text, sure=True)
        else:
            self._begin(lambda: self._typed(text))

    def stop(self) -> None:
        self._begin(None)

    def _begin(self, words) -> None:
        """Stop what is going on now, and start on `words()`: the next request."""
        self._cancel()
        self._task = asyncio.ensure_future(self._request(list(self._tasks), words))
        self._tasks.add(self._task)
        self._task.add_done_callback(self._tasks.discard)

    def _cancel(self) -> None:
        for task in self._tasks:
            if not task.cancelling():  # a second cancel would cut its clean-up short
                task.cancel()

    async def _typed(self, text: str) -> str | None:
        from .audio.utterance import is_stop

        self.spoken, self._sure = False, True
        self.out(f"you typed: {text!r}")
        if is_stop(text):
            self.show("done", "Stopped")
            return None
        self.show("thinking")
        return text

    def up(self) -> None:
        self._key_down = False
        self.released.set()

    async def _request(self, previous, words) -> None:
        try:
            if previous:
                # Each lets go of held keys first. wait(), unlike gather(), does
                # not cut that short when this request is replaced as well.
                await asyncio.wait(previous)
            if words is None:
                self.show("done", "Stopped")
                return
            text = await words()
            if text:
                await self.handle(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.out(f"that request failed: {type(exc).__name__}: {exc}")
            self.show("error")
        finally:
            if not self._idle:
                self._active_at = self.clock()
            self._idle = False

    def hints(self) -> list[str]:
        hints = self.memory.hints() + ([SPOKEN_HINT] if self.spoken else []) + [KEEP_HINT]
        if self.hands:
            hints.append(HANDS_HINT)
        if self.fast:
            hints.append(FAST_HINT)
        return hints + (self.ink.hints() if self.ink is not None else [])

    async def _words(self, released, quiet: bool = False) -> str | None:
        """What is said while the key is down. None: nothing was. `quiet`: a
        question is on screen, and a new state would close it."""
        from .audio.utterance import clean_transcript, heard_speech

        pcm, rate = await record(self.mic(), released, lambda: quiet or self.show("listening"))
        if len(pcm) / 2 / rate < MIN_S + TAIL_S or not heard_speech(pcm, rate):
            return None
        if not quiet:
            self.show("thinking")
        return clean_transcript(await self.stt.transcribe(pcm, rate))

    async def hear(self, released) -> str | None:
        from .audio.utterance import is_stop

        self.spoken = self._sure = True
        text = await self._words(released)
        if text is None:
            self.out("heard nothing: keep the key down while you speak")
            self.show("paused", "Hold while you speak")
            return None
        self.out(f"you: {text!r}")
        if not text:
            self.show("paused", "Did not catch that")
            return None
        if is_stop(text):
            self.show("done", "Stopped")  # the key press already stopped it
            return None
        return text

    async def handle(self, text: str) -> None:
        task = text
        if self.question:
            task = f"{self.last} (Freefall asked: {self.question} The user answered: {text})"
        self.last, self.question = task, None
        if self.overlay is not None:
            self.overlay.said(text)
        if (reply := self.memory.command(text)) is not None:
            self.out(reply)
            self.show("done")
            if self.overlay is not None:
                self.overlay.note(reply)
            await self.speak(reply)
            return
        if self.live is not None:
            self.live.begin(task, self._sure)
        self.ran = None
        try:
            result = await self.run_one(task if self._sure else task + OVERHEARD, self)
        except asyncio.CancelledError:
            self.memory.add(text, "the user stopped it before it finished; parts may be done")
            raise
        if isinstance(result, int):  # it could not start, and has said why
            self.show("error")
            return
        if self.hands and not self._sure and result.status == "done" and result.summary in ("", "done"):
            self._idle = True  # it was talk in the room: as if nothing was said
            self.show("done", "Listening")
            return
        if result.status == "asked":
            self.question = result.summary
        said = result.summary or result.error or ""
        self.memory.add(text, f"{result.status}: {said}" + ("" if self.live else " (dry run: nothing was really done)"))
        if self.overlay is not None:
            self.overlay.note(said)
        # Words that came too late for the model to read them are the next request.
        late = self.ran.transcript[self.ran.transcript_seen :] if self.ran is not None else []
        if late and (result.status != "stopped" or "denied" in said):
            await self.handle(" ".join(late))

    async def speak(self, text: str) -> None:
        if self.engine is None:
            return
        from .audio.speak import Speaker

        self.speaker = speaker = Speaker(lambda: False, self.out, engine=self.engine)
        try:
            speaker.say(text)
            await asyncio.to_thread(speaker.finish)
        finally:
            speaker.close()

    async def close(self) -> None:
        self.set_hands(False)
        for task in self._steering:
            task.cancel()
        self._cancel()
        if self._tasks:
            await asyncio.wait(list(self._tasks))


def allow_live(key: str) -> bool:
    """The user's yes to real input for this session. No answer is no."""
    from .server.local_live import DIALOG_TIMEOUT_S, message_box

    title = "Let Freefall use your mouse and keyboard?"
    text = (
        f"Hold {key}, say what you want, and let go. It asks once for a request that types or sends, and every time for money, deleting, posting or signing in. "
        "You can also answer by voice. Most clicks do not ask: Freefall cannot always tell when a button sends, buys or deletes.\n\n"
        "Pictures of your screen go to the model you chose while it works.\n\n"
        "Esc twice or Stop on its bar stops it. To close Freefall, use the X on the bar or its icon near the clock."
    )
    try:
        from .ui_win import ask_apart

        return ask_apart(title, text, ["Allow", "Not now"], DIALOG_TIMEOUT_S) == 0
    except (ImportError, OSError):  # without its own window, Windows' plain one
        return message_box(f"{title}\n\n{text}")


def use_bar(asker, bar) -> None:
    """Ask in the bar's window. Windows' own dialogs when it cannot."""
    from .server import local_live as ll

    plain_choose, plain_dialog = asker.choose, asker.dialog

    def choose(text: str, always: str = ll.TYPING_ALWAYS) -> int:
        label, _, detail = always.partition("\n")
        buttons = [["Run", "", ll.RUN], [label, detail, ll.RUN_ALWAYS], ["Don't run", "", ll.NO]]
        answer = bar.ask("Run this request?", text, buttons, ll.NO, ll.DIALOG_TIMEOUT_S)
        return plain_choose(text, always) if answer is None else answer

    def dialog(text: str) -> bool:
        shown = text.removeprefix("Freefall wants to run:").removesuffix("Run it?").strip()
        buttons = [["Run it", "", True], ["Don't run", "", False]]
        answer = bar.ask("Run this step?", shown, buttons, False, ll.DIALOG_TIMEOUT_S, serious=True)
        return plain_dialog(text) if answer is None else answer is True

    asker.choose, asker.dialog = choose, dialog


def tell(text: str) -> None:
    ctypes.WinDLL("user32").MessageBoxW(None, text, "Freefall", 0x40 | 0x10000)  # information, in front


def request_args(args, text: str) -> SimpleNamespace:
    """The options of `freefall run` for one request of the session."""
    return SimpleNamespace(
        **{**vars(args), "text": text, "voice": False, "voice_file": None, "no_tap": False, "quiet": True}
    )


async def session(args, cfg, run_async) -> int:
    from . import overlay as companion
    from .bar import Bar, Screen
    from .ink import Ink
    from .audio import make_stt, mic_chunks, speak
    from .brain import Printer
    from .clock import SessionClock

    out = Printer(SessionClock())
    stt = make_stt(cfg.stt, cfg)
    engine = None if args.mute else speak.best_engine()
    args.speak = engine is not None

    async def run_one(text: str, talk: Talk):
        return await run_async(request_args(args, text), cfg, talk)

    live = Live() if args.live else None
    talk = Talk(
        stt,
        run_one,
        out,
        live=live,
        engine=engine,
        mic=mic_chunks,
        memory=Memory(None if args.no_memory else Path(cfg.data_dir) / FILE_NAME),
    )
    # Steered and "keep doing it" requests need more room than a single task.
    if cfg.max_turns == 0:
        cfg.max_turns = MAX_TURNS
    if "max_seconds" not in cfg.named:
        cfg.max_seconds = MAX_SECONDS
    talk.fast = settings.load(cfg.data_dir).get("speed") == "fastest"
    if talk.fast:
        cfg.app_response_timeout_s = min(cfg.app_response_timeout_s, 0.7)
    if talk.memory.problem:
        out(talk.memory.problem)
    loop = asyncio.get_running_loop()
    ready = False  # the key is taken first, and counts once everything is loaded

    def on_key(action) -> None:
        if ready:
            loop.call_soon_threadsafe(action)

    ended = asyncio.Event()

    def on_bar(msg: dict) -> None:
        if "submit" in msg:
            talk.submit(str(msg["submit"]))
        elif "stop" in msg:
            talk.stop()
        elif "hands" in msg:
            talk.set_hands(not talk.hands)
        elif "clear" in msg:
            if talk.ink is not None:
                talk.ink.clear()
        elif "mode" in msg:
            settings.save(cfg.data_dir, bar=msg["mode"])
        elif "settings" in msg:
            subprocess.Popen([*companion.helper_command("freefall.setup_win")], stdin=subprocess.DEVNULL)
        elif "quit" in msg:
            ended.set()

    key = HoldKey(args.key, lambda: on_key(talk.down), lambda: on_key(talk.up))
    try:
        if why := await asyncio.to_thread(key.start):
            print(f"{args.key}: {why}", file=sys.stderr)
            return 2
        out(f"loading the speech model {stt.name}")
        if hasattr(stt, "warm"):
            await stt.warm()
        drop = None if args.no_overlay else companion.Overlay()
        bar = None if args.no_bar else Bar(lambda msg: loop.call_soon_threadsafe(on_bar, msg))
        ink = Ink()
        for name, part in (("companion", drop), ("bar", bar), ("drawing", ink)):
            if part is not None and (why := await asyncio.to_thread(part.start)):
                out(f"on-screen {name} is off: {why}")
                if part is ink:
                    ink = None
        talk.overlay, talk.ink = Screen(drop, bar, ink), ink
        if talk.fast and drop is not None:
            drop.waits = False
        if bar is not None and (mode := settings.load(cfg.data_dir).get("bar")):
            bar.send(mode=mode)
        if bar is not None:
            bar.send(key=args.key.title())
        if live is not None:
            live.bar = bar
            if bar is not None:
                use_bar(live.asker, bar)
        ready = True
        mode = "LIVE: it uses your mouse and keyboard" if args.live else "dry run: it shows, and does nothing"
        out(f"ready ({mode}). Hold {args.key} and speak. Tap it to stop; hold it and speak to change what runs.")
        out("Esc twice stops a request. Ctrl+C here ends the session.")
        talk.show("done", "Ready")
        talk.overlay.note(f"Ready: hold {args.key} and speak")
        await ended.wait()
        return 0
    finally:
        key.stop()
        await talk.close()
        if talk.overlay is not None:
            talk.overlay.close()


def problem() -> str | None:
    return None if sys.platform == "win32" else "freefall talk is for Windows; on a Mac use Freefall.app"
