"""The conversations window of `freefall talk`: read, search, continue, rename,
copy and delete them, and see what Freefall remembers.

Runs as its own process (talk.py starts it, with the data folder as argument)
and only reads the files. Changes go to the session as JSON lines on stdout:

    {"new": true}   {"resume": ID}   {"rename": ID, "title": "..."}   {"delete": ID}
    {"delete_all": true}   {"unfact": "..."}   {"uncommand": "..."}   {"run": "morning"}

A line on stdin brings it to the front; the end of stdin closes it.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path

from . import settings
from .chats import FOLDER, Chats, text_of
from .memory import FILE_NAME, Memory

TITLE = "Freefall conversations"
MAX_ROWS = 80
SHOWN = 30  # requests at first; a button shows the earlier ones
MAX_NAME = 31
DAY = 24 * 3600
ENDINGS = {"stopped": "Stopped", "error": "Did not work", "timeout": "Ran out of time", "max_turns": "Ran out of steps"}
ENDINGS |= {"unverified": "Not checked", "stuck": "Got stuck"}


def matching(chats: list[dict], words: str) -> list[dict]:
    words = words.casefold().split()
    return [c for c in chats if all(w in text_of(c).casefold() for w in words)]


def day_of(at: float, now: float) -> str:
    """The heading a conversation is listed under."""
    if time.localtime(at)[:3] == time.localtime(now)[:3]:
        return "Today"
    if time.localtime(at)[:3] == time.localtime(now - DAY)[:3]:
        return "Yesterday"
    return "Last 7 days" if now - at < 7 * DAY else "Older"


def stamp(folder: Path) -> tuple:
    """Changes when a file does."""
    found = []
    for p in [folder / FILE_NAME, *sorted((folder / FOLDER).glob("*.json"))]:
        try:
            found.append((p.name, p.stat().st_mtime_ns))
        except OSError:
            pass  # deleted just now
    return tuple(found)


def run(folder: Path) -> int:
    import customtkinter as ctk

    from . import ui_win as ui
    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    ui.theme(folder)
    ui.SIZE = {"small": 0.9, "large": 1.2}.get(settings.pref(folder, "text"), 1.0)
    root = ctk.CTk(fg_color=ui.PAGE)
    root.withdraw()
    root.title(TITLE)
    root.iconbitmap(str(ui.ICON))
    inbox: queue.Queue = queue.Queue()
    view = {"page": "chat", "id": None, "stamp": None, "sure": None, "chats": [], "now": None, "day": None}
    view |= {"all": False, "drawn": None, "wide": 0}
    wraps: list = []  # (label, share of the width) of the messages on screen

    def read() -> None:
        for _ in sys.stdin:
            inbox.put("show")
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()

    def say(**msg) -> None:
        print(json.dumps(msg), flush=True)

    def words(parent, text="", size=13, colour=ui.DIM, weight="normal", **kw):
        kw = {"justify": "left", "anchor": "w", "height": 20, **kw}
        return ctk.CTkLabel(parent, text=text, font=ui.font(size, weight), text_color=colour, **kw)

    def plain(parent, **kw):
        return ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0, **kw)

    def scroller(parent):
        frame = ctk.CTkScrollableFrame(parent, fg_color="transparent", corner_radius=0)
        ui.slim(frame)
        return frame

    def flat(parent, text: str, act, **kw):
        """A button that is only text until it is pointed at."""
        b = ctk.CTkButton(parent, text=text, command=act, font=ui.font(13), height=30, corner_radius=8, **kw)
        b.configure(fg_color="transparent", hover_color=ui.QUIET, text_color=ui.DIM)
        return b

    def twice(button, text: str, sure: str, act) -> None:
        """Asks for a second click: there is no way back."""

        def calm() -> None:
            if view["sure"] is button:
                view["sure"] = None
            if button.winfo_exists():
                button.configure(text=text, text_color=ui.DIM)

        def click() -> None:
            if view["sure"] is button:
                calm()
                act()
                return
            view["sure"] = button
            button.configure(text=sure, text_color=ui.BAD)
            root.after(4000, calm)

        button.configure(text=text, command=click)

    # Left: new, search, the list, and the memory at the bottom.
    side = ctk.CTkFrame(root, fg_color=ui.CARD, corner_radius=0, width=270)
    side.pack(side="left", fill="y")
    side.pack_propagate(False)
    new = ui.quiet_button(side, "+   New conversation", lambda: say(new=True), anchor="w", height=36)
    new.pack(fill="x", padx=12, pady=(14, 8))
    search = ctk.CTkEntry(side, placeholder_text="Search", height=34, corner_radius=9, border_width=1)
    search.configure(border_color=ui.LINE, fg_color=ui.PAGE, text_color=ui.TEXT, font=ui.font(13))
    search.pack(fill="x", padx=12, pady=(0, 6))
    below = plain(side)
    below.pack(side="bottom", fill="x", padx=12, pady=(6, 10))
    ctk.CTkFrame(below, fg_color=ui.LINE, height=1).pack(fill="x", pady=(0, 6))
    memory = flat(below, "Memory and shortcuts", lambda: show_page("memory"), anchor="w")
    memory.pack(fill="x")
    wipe = flat(below, "", None, anchor="w")
    wipe.pack(fill="x")
    twice(wipe, "Delete all conversations", "Click again: all will be deleted", lambda: say(delete_all=True))
    rows = scroller(side)
    rows.pack(fill="both", expand=True, padx=(8, 2))

    # Right: the one that is picked, or the memory.
    chat_page = plain(root)
    head = plain(chat_page)
    head.pack(fill="x", padx=(22, 16), pady=(14, 6))
    remove = flat(head, "", None, width=70)
    remove.pack(side="right")
    twice(remove, "Delete", "Sure?", lambda: view["id"] and say(delete=view["id"]))

    def copy() -> None:
        if chat := picked():
            root.clipboard_clear()
            root.clipboard_append(text_of(chat))
            copied.configure(text="Copied")
            root.after(1500, lambda: copied.configure(text="Copy"))

    copied = flat(head, "Copy", copy, width=70)
    copied.pack(side="right", padx=4)
    name = ctk.CTkEntry(head, height=34, border_width=0, font=ui.font(17, "bold"))
    name.configure(fg_color=ui.PAGE, text_color=ui.TEXT)
    name.pack(side="left", fill="x", expand=True)
    ctk.CTkFrame(chat_page, fg_color=ui.LINE, height=1, corner_radius=0).pack(fill="x")
    foot = plain(chat_page)
    foot.pack(side="bottom", fill="x", padx=24, pady=(8, 14))
    go_on = ui.main_button(foot, "Continue this conversation", lambda: view["id"] and say(resume=view["id"]))
    state = words(foot, size=12)
    talk = scroller(chat_page)
    talk.pack(fill="both", expand=True, padx=(16, 4), pady=(4, 0))
    memory_page = scroller(root)

    def picked() -> dict | None:
        return next((c for c in view["chats"] if c["id"] == view["id"]), None)

    def rename(_=None) -> None:
        chat, title = picked(), " ".join(name.get().split())
        if chat and title and title != chat["title"]:
            say(rename=chat["id"], title=title)

    name.bind("<Return>", lambda _: (rename(), root.focus_set()))
    name.bind("<FocusOut>", rename, add="+")

    def clear(frame) -> None:
        for old in frame.winfo_children():
            old.destroy()

    def wrap(*_) -> None:
        """The messages fill the window's width, up to a comfortable line."""
        scale = root.winfo_fpixels("1i") / 96
        wide = round(talk._parent_canvas.winfo_width() / scale)
        if wide > 1 and wide != view["wide"]:
            view["wide"] = wide
            for label, share in wraps:
                label.configure(wraplength=min(640, max(160, round((wide - 60) * share))))

    def bubble(turn: dict, date: str) -> None:
        if date:
            words(talk, date, 12, anchor="center").pack(fill="x", pady=(12, 2))
        mine = ctk.CTkFrame(talk, fg_color=ui.BUBBLE, corner_radius=16)
        mine.pack(anchor="e", padx=(50, 14), pady=(12, 0))
        asked = words(mine, turn["you"], 14, ui.TEXT, wraplength=400)
        asked.pack(padx=14, pady=8)
        reply = words(talk, turn["freefall"], 14, ui.TEXT, wraplength=500)
        reply.pack(anchor="w", padx=(8, 40), pady=(12, 0))
        clock = time.strftime("%H:%M", time.localtime(turn["t"]))
        ending = ENDINGS.get(turn["status"])
        small = words(talk, f"{ending}  \u00b7  {clock}" if ending else clock, 11)
        small.pack(anchor="w", padx=8, pady=(2, 6))
        wraps.extend([(asked, 0.68), (reply, 0.92)])

    def show_chat() -> None:
        chat = picked()
        turns = chat["turns"] if chat else []
        name.configure(state="normal")
        name.delete(0, "end")
        name.insert(0, chat["title"] if chat else "Conversations")
        name.configure(state="normal" if chat else "disabled")
        here = chat is not None and chat["id"] == view["now"]
        go_on.pack_forget()
        state.pack_forget()
        if chat is not None and not here:
            go_on.pack(side="left")
        elif chat is not None:
            state.configure(text="This is the conversation you are in. Hold the key and speak to go on.")
            state.pack(side="left")
        for b in (copied, remove):
            b.configure(state="normal" if chat else "disabled")
        look = (view["id"], len(turns), turns[-1]["t"] if turns else 0, view["all"])
        if look == view["drawn"]:
            return  # only its name or its place changed: keep the reading position
        view["drawn"], view["wide"] = look, 0
        wraps.clear()
        clear(talk)
        if chat is None:
            words(talk, "Nothing here yet", 17, ui.TEXT, "bold", anchor="center").pack(fill="x", pady=(120, 6))
            hint = "What you ask Freefall, and what came of it, is listed here. It stays on this computer."
            words(talk, hint, anchor="center").pack(fill="x")
        shown = turns if view["all"] else turns[-SHOWN:]
        if len(shown) < len(turns):
            more = flat(talk, f"Show {len(turns) - len(shown)} earlier", lambda: (view.update(all=True), show_chat()))
            more.pack(pady=(10, 0))
        before = ""
        for t in shown:
            date = time.strftime("%d %B", time.localtime(t["t"])).lstrip("0")
            bubble(t, "" if date == before else date)
            before = date
        root.update_idletasks()
        wrap()
        root.update_idletasks()
        talk._parent_canvas.yview_moveto(0 if view["all"] else 1)

    def pick(id: str) -> None:
        rename()
        view.update(id=id, all=False)
        show_page("chat")
        show_chat()

    def row(chat: dict) -> None:
        on = view["page"] == "chat" and chat["id"] == view["id"]
        title = chat["title"] if len(chat["title"]) <= MAX_NAME else chat["title"][: MAX_NAME - 3].rstrip() + "..."
        box = ctk.CTkFrame(rows, fg_color=ui.QUIET if on else "transparent", corner_radius=8, height=34)
        box.pack(fill="x", pady=1)
        box.pack_propagate(False)
        text = words(box, title, 13, ui.TEXT)
        text.pack(side="left", padx=(10, 4))
        parts = [box, text]
        if chat["id"] == view["now"]:
            dot = words(box, "\u25cf", 9, ui.BRAND)
            dot.pack(side="right", padx=(0, 10))
            parts.append(dot)
        for part in parts:
            part.configure(cursor="hand2")
            part.bind("<Button-1>", lambda _, i=chat["id"]: root.after(1, pick, i))
            part.bind("<Enter>", lambda _: box.configure(fg_color=ui.QUIET if on else ui.QUIET_HOVER), add="+")
            part.bind("<Leave>", lambda _: box.configure(fg_color=ui.QUIET if on else "transparent"), add="+")

    def show_list(*_) -> None:
        clear(rows)
        heading = ""
        found = matching(view["chats"], search.get())
        for chat in found[:MAX_ROWS]:
            if (day := day_of(chat["updated"], time.time())) != heading:
                words(rows, day, 11, weight="bold").pack(fill="x", padx=10, pady=(10 if heading else 4, 2))
                heading = day
            row(chat)
        if not found:
            words(rows, "Nothing found" if search.get() else "No conversations yet").pack(padx=10, pady=8, anchor="w")

    def show_memory() -> None:
        clear(memory_page)
        mind = Memory(folder / FILE_NAME)

        def part(title: str, empty: str, items: list, buttons) -> None:
            words(memory_page, title, 17, ui.TEXT, "bold").pack(fill="x", padx=14, pady=(16, 6))
            if not items:
                words(memory_page, empty, wraplength=460).pack(fill="x", padx=14)
            for item in items:
                box = ctk.CTkFrame(memory_page, fg_color=ui.CARD, corner_radius=10)
                box.pack(fill="x", padx=14, pady=3)
                for label, act in buttons(item):
                    flat(box, label, act, width=64).pack(side="right", padx=(0, 6), pady=6)
                text = plain(box)
                text.pack(side="left", padx=14, pady=8)
                if not isinstance(item, str):
                    words(text, item[0], 13, ui.TEXT, "bold").pack(anchor="w")
                    item = item[1]
                words(text, item, 13, ui.TEXT, wraplength=340).pack(anchor="w")

        part(
            "What Freefall remembers",
            'Nothing yet. Say "remember that Sam is my brother".',
            mind.facts,
            lambda fact: [("Forget", lambda: say(unfact=fact))],
        )
        part(
            "Your shortcuts",
            'Nothing yet. After a request, say "save that as a shortcut called morning". Then say "run morning".',
            list(mind.commands.items()),
            lambda c: [("Delete", lambda: say(uncommand=c[0])), ("Run", lambda: say(run=c[0]))],
        )

    def show_page(page: str) -> None:
        view["page"] = page
        shown, other = (memory_page, chat_page) if page == "memory" else (chat_page, memory_page)
        other.pack_forget()
        shown.pack(side="left", fill="both", expand=True)
        memory.configure(fg_color=ui.QUIET if page == "memory" else "transparent")
        show_list()

    search.bind("<KeyRelease>", show_list, add="+")
    talk._parent_canvas.bind("<Configure>", wrap, add="+")

    def refresh() -> None:
        view["stamp"] = stamp(folder)
        was = view["now"]
        view["chats"] = Chats(folder / FOLDER).list()
        view["now"] = Memory(folder / FILE_NAME).chat
        ids = [c["id"] for c in view["chats"]]
        if view["id"] not in ids or (view["id"] == was and view["now"] in ids):
            view["id"] = view["now"] if view["now"] in ids else (ids[0] if ids else None)
        show_list()
        if root.focus_get() is not name._entry:  # a name that is being typed
            show_chat()
        show_memory()

    def leave() -> None:
        """customtkinter runs callbacks before the main loop has begun, and a
        quit from then is forgotten: ask until it is over."""
        root.quit()
        root.after(100, leave)

    def tick() -> None:
        while not inbox.empty():
            if inbox.get() is None:
                leave()
                return
            ui.front(root)
        day = time.localtime()[:3]
        if stamp(folder) != view["stamp"] or day != view["day"]:
            view["day"] = day
            refresh()
        root.after(400, tick)

    scale = root.winfo_fpixels("1i") / 96
    wide, high = 900, 620
    x = (root.winfo_screenwidth() - round(wide * scale)) // 2
    y = max(0, (root.winfo_screenheight() - round(high * scale)) // 3)
    root.geometry(f"{wide}x{high}+{x}+{y}")
    root.minsize(680, 420)
    show_page("chat")
    root.protocol("WM_DELETE_WINDOW", root.quit)
    root.bind("<Escape>", lambda _: root.quit())

    def first() -> None:
        ui.front(root)
        root.update()
        # Old conversations are no business of the model that sees the screen.
        ui.polish(root, private=True)
        tick()

    root.after(10, first)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[-1])))
