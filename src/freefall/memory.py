"""What `freefall talk` remembers between requests and restarts.

In one file in the data folder (talk-memory.json) on this computer: facts the
user asked it to remember, until they say forget; requests saved as a shortcut;
and the latest requests of the conversation that goes on (chats.py), so "also
tell them ..." has a "them". After a day without one, a new conversation starts.
The facts and those requests go to the chosen model with each request, never to
the run log.

"Remember that ...", "forget ..." and "what do you remember" are answered here
and are not sent to the model as requests.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .chats import FOLDER, LEFT_OUT, Chats, secret, write_json
from .chats import line as _line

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
# "Conversation", not "chat": a new chat can be one in the app on the screen.
_NEW = re.compile(
    r"/(?:new|clear)|(?:please\s+)?(?:(?:start|begin|open)\s+)?(?:an?\s+)?(?:new|fresh)\s+conversation(?:\s+please)?",
    re.I,
)
_RESUME = re.compile(
    r"/resume\s+(.+)|(?:please\s+)?(?:resume|continue|reopen|go\s+back\s+to)\s+(?:the\s+|my\s+|our\s+)?"
    r"(?:(?:last|previous|old|earlier)\s+)?conversation(?:\s+(?:about|called|named|on)\s+(.+))?",
    re.I,
)
_RENAME = re.compile(
    r"/rename\s+(.+)|(?:please\s+)?(?:re)?name\s+(?:this|the)\s+conversation\s+(?:to\s+|as\s+)?(.+)", re.I
)
# Not "save that as report": that is a file.
_SAVE = re.compile(
    r"/save\s+(.+)|(?:please\s+)?save\s+(?:that|this|it|the\s+last\s+request)\s+as\s+(?:a\s+|the\s+)?"
    r"(?:shortcut|command|routine)\s+(?:called\s+|named\s+)?(.+)",
    re.I,
)
_RUN = re.compile(r"(?:please\s+)?run\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:shortcut|command|routine))?", re.I)
_SLASH = re.compile(r"/(\w+)(?:\s+(.+))?", re.I)
HELP = "/new, /history, /resume WORDS, /rename NAME, /save NAME, /memory, /settings, /stop"
TAKEN = {"new", "clear", "history", "chats", "resume", "rename", "save", "memory", "settings", "stop", "help", "quit"}


class Memory:
    def __init__(self, path: Path | None = None, now=time.time):
        self.path, self.now = path, now  # no path: for this session only
        self.facts: list[str] = []
        self._recent: list[list] = []  # [when, request, result]
        self.chat: str | None = None  # the conversation that goes on
        self.commands: dict[str, str] = {}  # shortcuts: name -> request
        self.problem: str | None = None
        if path is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.facts = [_line(f, MAX_FACT) for f in data["facts"]][-MAX_FACTS:]
                self._recent = [[float(t), str(q), str(a)] for t, q, a in data["recent"]][-MAX_RECENT:]
                self.chat = str(data["chat"]) if data.get("chat") else None
                self.commands = {str(k): str(v) for k, v in dict(data.get("commands") or {}).items()}
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.path = None  # keep the file as it is for the user to look at
                self.problem = f"cannot read {path} ({type(exc).__name__}): new memories last for this session only"
        self.chats = Chats(self.path.with_name(FOLDER) if self.path else None, now)

    def _fresh(self) -> bool:
        chat = self.chats.load(self.chat)
        return chat is not None and self.now() - chat["updated"] < RECENT_S

    def recent(self) -> list[tuple[str, str, bool]]:
        """(request, result, from the user), oldest first: what history_hint takes."""
        return [(q, a, True) for t, q, a in self._recent if 0 <= self.now() - t < RECENT_S]

    def add(self, request: str, result: str, reply: str = "", status: str = "done") -> None:
        """`result` is for the model, `reply` (all that was said) for the user."""
        self._recent = [r for r in self._recent if 0 <= self.now() - r[0] < RECENT_S]
        if not self._recent and not self._fresh():
            self.chat = None  # a day went by
        try:
            self.chat = self.chats.add(self.chat, request, reply or result, status)
        except OSError as exc:
            self.problem = f"could not save the conversation: {exc}"
        self._recent = [*self._recent, [self.now(), _line(request, MAX_RESULT), _line(result, MAX_RESULT)]][
            -MAX_RECENT:
        ]
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        # The words of a request with a password stay in this session.
        recent = [r for r in self._recent if not secret(f"{r[1]} {r[2]}")]
        data = {"facts": self.facts, "recent": recent, "chat": self.chat, "commands": self.commands}
        try:
            write_json(self.path, data)
        except OSError as exc:
            self.problem = f"could not save the memory: {exc}"

    # ---- conversations
    def new(self) -> str:
        self._recent, self.chat = [], None
        self._save()
        return "New conversation. The earlier ones are in the conversations window."

    def resume(self, id: str) -> str:
        """Go on with an old one: its last requests are what the model knows again."""
        chat = self.chats.load(id)
        if chat is None:
            return "That conversation is gone."
        self.chat = id
        turns = chat["turns"][-MAX_RECENT:]
        rows = [(t["you"], f"{t['status']}: {t['freefall']}") for t in turns]
        self._recent = [[self.now(), _line(q, MAX_RESULT), _line(r, MAX_RESULT)] for q, r in rows]
        self._save()
        return f"Going on with: {chat['title']}"

    def delete(self, id: str) -> None:
        self.chats.delete(id)
        if id == self.chat:
            self.new()

    def delete_all(self) -> None:
        for chat in self.chats.list():
            self.chats.delete(chat["id"])
        self.new()

    def unfact(self, fact: str) -> None:
        self.facts = [f for f in self.facts if f != fact]
        self._save()

    def uncommand(self, name: str) -> None:
        self.commands.pop(name, None)
        self._save()

    def tidy(self) -> None:
        """Once per session: the requests from before there were conversations
        become one, and old conversations go."""
        try:
            if self.chat is None and not self.chats.list():
                for t, q, r in self._recent:
                    status, _, said = r.partition(": ")
                    self.chat = self.chats.add(self.chat, q, said or r, status if said else "done", t)
                if self.chat:
                    self._save()
            self.chats.tidy()
        except OSError as exc:
            self.problem = f"could not tidy the conversations: {exc}"

    def expand(self, text: str) -> str | None:
        """The request a shortcut stands for: "/morning", "run morning"."""
        text = " ".join(text.split()).strip(" .!?")
        if m := _SLASH.fullmatch(text):
            if request := self.commands.get(m[1].casefold()):
                return f"{request} {m[2]}" if m[2] else request
        if m := _RUN.fullmatch(text):
            return self.commands.get(m[1].casefold())
        return None

    def for_chats(self, text: str) -> bool:
        """It is about conversations or shortcuts, and not a request in itself."""
        text = " ".join(text.split()).strip(" .!?")
        patterns = (_NEW, _RESUME, _RENAME, _SAVE, _SLASH)
        return any(p.fullmatch(text) for p in patterns) or self.expand(text) is not None

    def _chat_command(self, text: str) -> str | None:
        if _NEW.fullmatch(text):
            return self.new()
        if m := _RESUME.fullmatch(text):
            words = m[1] or m[2] or ""
            chat = self.chats.find(words, but=self.chat)
            if chat is None:
                return (
                    f"I found no other conversation about {_line(words, 60)}." if words else "There is no earlier one."
                )
            return self.resume(chat["id"])
        if m := _RENAME.fullmatch(text):
            title = m[1] or m[2]
            if self.chats.rename(self.chat, title):
                return f"This conversation is now called {_line(title, 60)}."
            return "This conversation is still empty."
        if m := _SAVE.fullmatch(text):
            name = _line(m[1] or m[2], 30).casefold()
            chat = self.chats.load(self.chat)
            if chat is None:
                return "There is no request to save yet."
            request = chat["turns"][-1]["you"]
            if request == LEFT_OUT:
                return "I do not keep requests with a password or a code."
            if name.split()[0] in TAKEN:
                return f"/{name.split()[0]} is one of mine. Pick another name."
            if len(self.commands) >= MAX_FACTS and name not in self.commands:
                return f"I can keep {MAX_FACTS} shortcuts. Delete one first."
            self.commands[name] = request
            self._save()
            return f'Saved. Say "run {name}" for: {_line(request, 80)}'
        if m := _SLASH.fullmatch(text):
            name = m[1].casefold()
            if name == "memory":
                return self.command("what do you remember")
            mine = "".join(f", /{n}" for n in self.commands)
            return ("" if name == "help" else f"There is no /{name}. ") + HELP + mine
        return None

    def command(self, text: str) -> str | None:
        """Does a memory command and says what happened; None for any other request."""
        text = " ".join(text.split()).strip(" .!?")
        if (reply := self._chat_command(text)) is not None:
            return reply
        if _RECALL.fullmatch(text):
            return (
                "I remember: " + "; ".join(self.facts) if self.facts else "You have not asked me to remember anything."
            )
        if _FORGET_ALL.fullmatch(text):
            self.facts = []
            self.new()
            return "Forgotten, and this is a new conversation. The old ones stay listed until you delete them."
        if m := _REMEMBER.fullmatch(text):
            if secret(m[1]):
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
