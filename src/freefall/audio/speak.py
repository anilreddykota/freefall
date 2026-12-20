"""Spoken replies for `freefall run --speak`: Piper voices on this computer.

Telugu text is read by a Telugu voice and everything else by an English one.
No key and, once the voices are downloaded, no network. Piper is optional
(`pip install piper-tts`, GPL-3.0) and is imported only when replies are
spoken. Voices: `python -m freefall.audio.speak install`.
"""

from __future__ import annotations

import hashlib
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .local_speech import models_root

REVISION = "c6f97394e50f7b497d4c739188a49a0f1b532767"
BASE = f"https://huggingface.co/rhasspy/piper-voices/resolve/{REVISION}"
ECHO_TAIL_S = 0.4  # the room still carries the voice this long after playback


class SpeakError(RuntimeError):
    pass


@dataclass(frozen=True)
class Voice:
    folder: str
    name: str
    sha256: str  # of the .onnx file


VOICES = {
    # Trained on IndicVoices-R (AI4Bharat), CC-BY-4.0.
    "te": Voice(
        "te/te_IN/padmavathi/medium",
        "te_IN-padmavathi-medium",
        "414aa5960d91ceb6e45bbdf8c27fdc71af09f205130d7be4e99470f3c2cfa57d",
    ),
    # Trained on LJ Speech, public domain.
    "en": Voice(
        "en/en_US/ljspeech/medium",
        "en_US-ljspeech-medium",
        "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22",
    ),
}


def voices_root() -> Path:
    return models_root().parent / "voices"


def voice_path(lang: str) -> Path:
    return voices_root() / f"{VOICES[lang].name}.onnx"


def language_of(text: str) -> str:
    """ "te" when the text has any Telugu letter, else "en"."""
    return "te" if any("\u0c00" <= ch <= "\u0c7f" for ch in text) else "en"


def problem() -> str | None:
    """Why replies cannot be spoken, in plain words, or None."""
    from importlib.util import find_spec

    missing = [m for m, pkg in (("piper_tts", "piper-tts"), ("sounddevice", "sounddevice")) if find_spec(m) is None]
    if missing:
        return "spoken replies need the piper-tts and sounddevice packages (pip install piper-tts sounddevice)"
    if not all(voice_path(v).is_file() and Path(f"{voice_path(v)}.json").is_file() for v in VOICES):
        return "the voices are not downloaded: run python -m freefall.audio.speak install"
    return None


def install(say: Callable[[str], None] = print) -> None:
    """Download the voices. A model gets its final name only after its
    SHA-256 matches, so an interrupted or altered download is never used."""
    import httpx

    voices_root().mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60) as http:
        for voice in VOICES.values():
            target = voices_root() / f"{voice.name}.onnx"
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == voice.sha256:
                say(f"{voice.name}: already here")
                continue
            url = f"{BASE}/{voice.folder}/{voice.name}.onnx"
            config = http.get(url + ".json").raise_for_status().content
            part = target.with_suffix(".part")
            digest = hashlib.sha256()
            with http.stream("GET", url) as r, part.open("wb") as f:
                r.raise_for_status()
                for chunk in r.iter_bytes(1 << 20):
                    digest.update(chunk)
                    f.write(chunk)
            if digest.hexdigest() != voice.sha256:
                raise SpeakError(f"{voice.name}: the download does not match its checksum, so it is not used")
            Path(f"{target}.json").write_bytes(config)
            part.replace(target)
            say(f"{voice.name}: downloaded and verified")


# How fast a reply is read: Piper's length of a sound, and the Windows voice's rate (-10 to 10).
PACES = {"slow": (1.25, -2), "normal": (1.0, 0), "fast": (0.75, 3)}


class PiperEngine:
    pace = "normal"

    def __init__(self):
        self.voices = {}

    def synthesize(self, text: str):
        """(sample rate, int16 mono samples) per sentence."""
        from piper_tts import PiperVoice, SynthesisConfig

        lang = language_of(text)
        if lang not in self.voices:
            self.voices[lang] = PiperVoice.load(voice_path(lang))
        config = SynthesisConfig(length_scale=PACES[self.pace][0])
        for chunk in self.voices[lang].synthesize(text, config):
            yield chunk.sample_rate, chunk.audio_int16_array


class WindowsEngine:
    """The voice Windows comes with: for the packaged app, which leaves out
    Piper (GPL) and its downloads."""

    pace = "normal"

    def synthesize(self, text: str):
        import numpy as np
        import pythoncom
        from win32com.client import dynamic

        pythoncom.CoInitialize()  # once per thread; more calls do nothing
        voice, stream = dynamic.Dispatch("SAPI.SpVoice"), dynamic.Dispatch("SAPI.SpMemoryStream")
        stream.Format.Type = 22  # 22 kHz, 16 bit, mono
        voice.AudioOutputStream = stream
        voice.Rate = PACES[self.pace][1]
        voice.Speak(text, 16)  # plain text, not XML
        yield 22050, np.frombuffer(bytes(stream.GetData()), np.int16)


def best_engine():
    """Piper when it is set up, else the Windows voice, else None."""
    from importlib.util import find_spec

    if problem() is None:
        return PiperEngine()
    if sys.platform == "win32" and all(find_spec(m) for m in ("win32com", "sounddevice", "numpy")):
        return WindowsEngine()
    return None


def play(rate: int, samples, stopped: Callable[[], bool]) -> None:
    """Play in short blocks, so a stop is heard within about 50 ms."""
    import sounddevice as sd

    block = rate // 20
    with sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as out:
        for i in range(0, len(samples), block):
            if stopped():
                out.abort()
                return
            out.write(samples[i : i + block].reshape(-1, 1))


class Speaker:
    """Reads replies aloud, one after the other, on its own thread. A speech
    failure is reported once and never stops the run."""

    def __init__(self, stopped: Callable[[], bool], out: Callable[[str], None], engine=None, play=play):
        self._user_stop, self.out = stopped, out
        self.engine, self.play = engine or PiperEngine(), play
        self._closed = threading.Event()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._busy = False
        self._quiet_at = float("-inf")
        self._failed = False
        self.count = 0
        self._thread = threading.Thread(target=self._run, name="freefall-speak", daemon=True)
        self._thread.start()

    def stopped(self) -> bool:
        return self._closed.is_set() or self._user_stop()

    def say(self, text: str) -> None:
        if text.strip() and not self.stopped():
            self.count += 1
            self._queue.put(text)

    def speaking(self) -> bool:
        return self._busy or time.monotonic() - self._quiet_at < ECHO_TAIL_S

    def _run(self) -> None:
        while (text := self._queue.get()) is not None:
            if self.stopped() or self._failed:
                continue
            try:
                for rate, samples in self.engine.synthesize(text):
                    if self.stopped():
                        break
                    self._busy = True
                    self.play(rate, samples, self.stopped)
            except Exception as exc:
                self._failed = True
                self.out(f"spoken replies are off: {exc}")
            finally:
                self._busy = False
                self._quiet_at = time.monotonic()

    def finish(self, timeout: float = 60) -> None:
        """Wait for what is queued, at most `timeout` seconds."""
        self._queue.put(None)
        self._thread.join(timeout)
        self.close()

    def close(self) -> None:
        """Stop talking now."""
        self._closed.set()
        self._queue.put(None)

    async def mute(self, source):
        """Microphone chunks with silence while a reply plays, so Freefall
        does not take its own voice for yours."""
        try:
            async for pcm, rate in source:
                yield (bytes(len(pcm)) if self.speaking() else pcm), rate
        finally:
            await source.aclose()


def main(argv: list[str]) -> int:
    if argv != ["install"]:
        print("usage: python -m freefall.audio.speak install")
        return 2
    try:
        install()
    except Exception as exc:
        print(f"could not download the voices: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
