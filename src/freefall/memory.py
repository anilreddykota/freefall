"""What `freefall talk` remembers between requests and restarts.

Two things, in one file in the data folder (talk-memory.json) on this computer:
facts the user asked it to remember, until they say forget; and the latest
requests with how they ended, for a day, so "also tell them ..." has a "them".
Both go to the chosen model with each request, never to the run log.

"Remember that ...", "forget ..." and "what do you remember" are answered here
and are not sent to the model as requests.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

FILE_NAME = "talk-memory.json"
MAX_FACTS = 30
MAX_FACT = 200
MAX_RECENT = 6
MAX_RESULT = 300
RECENT_S = 24 * 3600

_REMEMBER = re.compile(r"(?:please\s+)?remember(?:\s+that|\s+this)?\b[\s:,]+(.+)", re.I | re.S)
_FORGET_ALL = re.compile(
    r"(?:please\s+)?(?:forget|clear|erase|delete)\s+(?:everything|all|(?:all\s+)?your\s+memory)", re.I
)
_FORGET = re.compile(r"(?:please\s+)?forget(?:\s+about|\s+that)?\s+(.+)", re.I | re.S)
_RECALL = re.compile(r"what\s+(?:do|can)\s+you\s+remember|show\s+(?:me\s+)?your\s+memory", re.I)
# Kept in plain text and sent to the model with every request: not for these.
_SECRET = re.compile(r"pass\s?(?:word|code|phrase)|\b(?:pin|otp|cvv|ssn)\b|api key|secret key|card number", re.I)


def _line(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Memory:
    def __init__(self, path: Path | None = None, now=time.time):
        self.path, self.now = path, now  # no path: for this session only
        self.facts: list[str] = []
        self._recent: list[list] = []  # [when, request, result]
        self.problem: str | None = None
        if path is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.facts = [_line(f, MAX_FACT) for f in data["facts"]][-MAX_FACTS:]
                self._recent = [[float(t), str(q), str(a)] for t, q, a in data["recent"]][-MAX_RECENT:]
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.path = None  # keep the file as it is for the user to look at
                self.problem = f"cannot read {path} ({type(exc).__name__}): new memories last for this session only"

    def recent(self) -> list[tuple[str, str, bool]]:
        """(request, result, from the user), oldest first: what history_hint takes."""
        return [(q, a, True) for t, q, a in self._recent if 0 <= self.now() - t < RECENT_S]

    def add(self, request: str, result: str) -> None:
        self._recent = [r for r in self._recent if 0 <= self.now() - r[0] < RECENT_S]
        self._recent = [*self._recent, [self.now(), _line(request, MAX_RESULT), _line(result, MAX_RESULT)]][
            -MAX_RECENT:
        ]
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=FILE_NAME + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"facts": self.facts, "recent": self._recent}, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            self.problem = f"could not save the memory: {exc}"

    def command(self, text: str) -> str | None:
        """Does a memory command and says what happened; None for any other request."""
        text = " ".join(text.split()).strip(" .!?")
        if _RECALL.fullmatch(text):
            return (
                "I remember: " + "; ".join(self.facts) if self.facts else "You have not asked me to remember anything."
            )
        if _FORGET_ALL.fullmatch(text):
            self.facts, self._recent = [], []
            self._save()
            return "I have forgotten everything."
        if m := _REMEMBER.fullmatch(text):
            if _SECRET.search(m[1]):
                return "I do not keep passwords, codes or card numbers."
            fact = _line(m[1], MAX_FACT)
            if len(self.facts) >= MAX_FACTS and fact not in self.facts:
                return f"I can keep {MAX_FACTS} things. Ask me to forget one first."
            self.facts = [f for f in self.facts if f.casefold() != fact.casefold()] + [fact]
            self._save()
            return f"I will remember: {fact}"
        if m := _FORGET.fullmatch(text):
            words = set(re.findall(r"\w+", m[1].casefold()))
            gone = [f for f in self.facts if words and words <= set(re.findall(r"\w+", f.casefold()))]
            if not gone:
                return f"I had nothing about {_line(m[1], 60)}."
            self.facts = [f for f in self.facts if f not in gone]
            self._save()
            return "Forgotten: " + "; ".join(gone)
        return None

    def hints(self) -> list[str]:
        """For the planner, fenced as untrusted data like the Mac app's memory."""
        from .server.session import history_hint, memory_hint

        out = [memory_hint("\n".join(f"- {f}" for f in self.facts))] if self.facts else []
        if recent := self.recent():
            out.append(history_hint(recent))
        return out
