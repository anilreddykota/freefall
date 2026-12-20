"""`run --speak` (audio/speak.py) and the Whisper language hint. Offline: no
voice, model, speaker or microphone is used."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from freefall.audio import local_speech
from freefall.audio.speak import Speaker, language_of


class Engine:
    def __init__(self, fail=False):
        self.texts, self.fail = [], fail

    def synthesize(self, text):
        if self.fail:
            raise RuntimeError("no speaker")
        self.texts.append(text)
        yield 22050, [0]


@pytest.mark.parametrize(
    "text, lang", [("Opened Notepad", "en"), ("నోట్‌ప్యాడ్ తెరిచాను", "te"), ("Notepad తెరిచాను", "te"), ("", "en")]
)
def test_telugu_text_gets_the_telugu_voice(text, lang):
    assert language_of(text) == lang


def test_replies_are_read_in_order_and_finish_waits():
    engine, played = Engine(), []
    s = Speaker(lambda: False, print, engine, lambda *a: played.append(a))
    s.say("one")
    s.say("  ")
    s.say("two")
    s.finish(5)
    assert engine.texts == ["one", "two"] and len(played) == 2 and s.count == 2


def test_a_stop_keeps_it_quiet():
    engine = Engine()
    s = Speaker(lambda: True, print, engine, lambda *a: None)
    s.say("one")
    s.finish(5)
    assert engine.texts == []


def test_a_speech_failure_is_said_once_and_never_raises():
    lines = []
    s = Speaker(lambda: False, lines.append, Engine(fail=True), lambda *a: None)
    s.say("one")
    s.say("two")
    s.finish(5)
    assert lines == ["spoken replies are off: no speaker"]


def test_the_microphone_is_silent_while_a_reply_plays():
    release, playing = threading.Event(), threading.Event()

    def play(*_):
        playing.set()
        release.wait(5)

    async def run():
        s = Speaker(lambda: False, print, Engine(), play)

        async def mic():
            yield b"ab", 16000
            s.say("one")
            assert await asyncio.to_thread(playing.wait, 5)
            yield b"cd", 16000
            release.set()
            while s.speaking():
                await asyncio.sleep(0.02)
            yield b"ef", 16000

        got = [c async for c in s.mute(mic())]
        s.close()
        return got

    assert asyncio.run(run()) == [(b"ab", 16000), (b"\0\0", 16000), (b"ef", 16000)]


class Whisper:
    """The parts of onnx-asr's Whisper that the hint uses."""

    def __init__(self, np, heard):
        self._tokens = {"<|en|>": 1, "<|te|>": 2, "<|ta|>": 3, "<|pt|>": 4}
        self.np, self.heard = np, self._tokens[f"<|{heard}|>"]
        self._detect_lang_input = np.array([[9]])
        self._transcribe_input = np.array([[9, 0, 8, 7]])
        self.used, self.limit, self.encoded = None, None, 0

    def _encode(self, waves, lengths):
        self.encoded += 1
        return "encoded"

    def _decoding(self, encoded, tokens, limit=448):
        if tokens is self._detect_lang_input:
            return self.np.array([[9, self.heard, 0]])
        self.used, self.limit = int(tokens[0, 1]), limit
        return tokens

    def _decode_tokens(self, tokens):
        return SimpleNamespace(text=" ok ")


@pytest.mark.parametrize(
    "hint, heard, used",
    [("te", "ta", 2), ("te", "te", 2), ("te", "en", 1), ("pt-BR", "ta", 4), ("", "ta", None), ("xx", "ta", None)],
)
def test_a_whisper_hint_chooses_between_that_language_and_english(hint, heard, used):
    np = pytest.importorskip("numpy")
    inner, plain = Whisper(np, heard), []
    m = local_speech.Model.__new__(local_speech.Model)
    m.np, m.spec, m.options = np, "whisper:turbo", {}
    m.asr = SimpleNamespace(asr=inner, recognize=lambda wave, sample_rate: plain.append(1) or " ok ")
    assert m.transcribe(bytes(64000), 16000, hint) == "ok"
    assert inner.used == used
    assert (len(plain) == 1) is (used is None)  # no usable hint: Whisper's own detection
    if used:
        assert inner.encoded == 1 and inner.limit < 448


def test_the_windows_voice_steps_in_without_piper(monkeypatch):
    from freefall.audio import speak

    monkeypatch.setattr(speak, "problem", lambda: "no piper")
    monkeypatch.setattr(speak.sys, "platform", "linux")
    assert speak.best_engine() is None
    monkeypatch.setattr(speak, "problem", lambda: None)
    assert isinstance(speak.best_engine(), speak.PiperEngine)
