"""The conversations of `freefall talk`: one small JSON file each, in the data
folder (talk-chats/) on this computer. Nothing here is sent anywhere; what the
model gets of the one that goes on is in memory.py.

A request that names a password or a code is listed without its words. A
conversation nobody used for KEEP_DAYS (or as set) is deleted.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

FOLDER = "talk-chats"
KEEP_DAYS = 30
MAX_TURNS = 300  # of one conversation: the oldest go first
MAX_TEXT = 8000
MAX_TITLE = 60
LEFT_OUT = "(left out: it named a password or a code)"
_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
_SECRET = re.compile(r"pass\s?(?:word|code|phrase)|\b(?:pin|otp|cvv|ssn)\b|api key|secret key|card number", re.I)


def secret(text: str) -> bool:
    return bool(_SECRET.search(text))


def line(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def write_json(path: Path, data) -> None:
    """All of it or nothing. Raises OSError."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _checked(chat) -> dict:
    """A conversation as read from a file. Raises on anything else."""
    turns = [
        {"t": float(t["t"]), "you": str(t["you"]), "freefall": str(t["freefall"]), "status": str(t["status"])}
        for t in chat["turns"]
    ]
    return {"id": str(chat["id"]), "title": str(chat["title"]), "updated": float(chat["updated"]), "turns": turns}


class Chats:
    def __init__(self, folder: Path | None = None, now=time.time):
        self.folder, self.now = folder, now  # no folder: for this session only
        self._here: dict[str, dict] = {}
        self.keep_days: float | None = KEEP_DAYS  # None: for good

    def _path(self, id: str) -> Path | None:
        return self.folder / f"{id}.json" if self.folder is not None and _ID.fullmatch(id) else None

    def load(self, id: str | None) -> dict | None:
        if not id or (path := self._path(id)) is None:
            return self._here.get(id or "")
        try:
            chat = _checked(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return chat if chat["id"] == id else None

    def list(self) -> list[dict]:
        """The latest first."""
        if self.folder is None:
            found = list(self._here.values())
        else:
            found = [chat for p in self.folder.glob("*.json") if (chat := self.load(p.stem))]
        return sorted(found, key=lambda c: c["updated"], reverse=True)

    def _save(self, chat: dict) -> None:
        if (path := self._path(chat["id"])) is None:
            self._here[chat["id"]] = chat
        else:
            write_json(path, chat)

    def add(self, id: str | None, you: str, freefall: str, status: str, at: float | None = None) -> str:
        """One request and its answer, in `id` or a new conversation. Returns its id."""
        at = self.now() if at is None else at
        if secret(f"{you} {freefall}"):  # either may repeat it
            you = freefall = LEFT_OUT
        you, freefall = you[:MAX_TEXT], freefall[:MAX_TEXT]
        chat = self.load(id)
        if chat is None:
            new = time.strftime("%Y%m%d-%H%M%S-", time.localtime(at)) + secrets.token_hex(2)
            chat = {"id": new, "title": line(you, MAX_TITLE), "updated": at, "turns": []}
        turn = {"t": at, "you": you, "freefall": freefall, "status": status}
        chat["turns"] = [*chat["turns"], turn][-MAX_TURNS:]
        chat["updated"] = at
        self._save(chat)
        return chat["id"]

    def rename(self, id: str | None, title: str) -> bool:
        chat, title = self.load(id), line(title, MAX_TITLE)
        if chat is None or not title:
            return False
        self._save({**chat, "title": title})
        return True

    def delete(self, id: str) -> None:
        self._here.pop(id, None)
        if path := self._path(id):
            path.unlink(missing_ok=True)

    def find(self, words: str, but: str | None = None) -> dict | None:
        """The latest one with these words in its title, else anywhere in it."""
        wanted = set(re.findall(r"\w+", words.casefold()))
        chats = [c for c in self.list() if c["id"] != but]
        for text in (lambda c: c["title"], text_of):
            for chat in chats:
                if wanted <= set(re.findall(r"\w+", text(chat).casefold())):
                    return chat
        return None

    def tidy(self) -> None:
        if self.keep_days is None:
            return
        for chat in self.list():
            if self.now() - chat["updated"] > self.keep_days * 24 * 3600:
                self.delete(chat["id"])


def text_of(chat: dict) -> str:
    """All of it, to copy or search."""
    rows = [f"You: {t['you']}\nFreefall: {t['freefall']}" for t in chat["turns"]]
    return "\n\n".join([chat["title"], *rows])
