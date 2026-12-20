"""The setup window of the Windows app: the model and its key, the speech
model, and the shortcuts. Opens on the first start and from the bar."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import webbrowser
from pathlib import Path

from . import settings

# name, vendor, where its keys are made
MODELS = [
    ("Claude", "anthropic", "https://platform.claude.com/settings/keys"),
    ("OpenAI", "openai", "https://platform.openai.com/api-keys"),
    ("Gemini", "gemini", "https://aistudio.google.com/apikey"),
    ("OpenRouter", "openrouter", "https://openrouter.ai/settings/keys"),
]
SPEECH = "parakeet:v2"
TITLE = "Freefall setup"
WIDTH = 560
HOLD_KEYS = ["Ctrl+Space", "Ctrl+Shift+Space", "Alt+Shift+Space", "F8", "F9", "F10"]
CLOSED = 5  # exit code: the user closed it without finishing


def provider_now(data_dir: Path) -> str:
    from .app_win import DEFAULT_PROVIDER

    # A choice made in the window wins: else changing it there would do nothing.
    return settings.load(data_dir).get("provider") or os.environ.get("FREEFALL_PROVIDER") or DEFAULT_PROVIDER


def key_now(data_dir: Path) -> str:
    from .talk import KEY, parse_key

    key = str(settings.load(data_dir).get("key") or KEY)
    try:
        parse_key(key)
    except ValueError:
        return KEY
    return key


def speech_ready() -> bool:
    from .audio import local_speech

    return any(local_speech.problem(s) is None for s in (SPEECH, "parakeet:v3"))


def needed(data_dir: Path) -> bool:
    """Whether Freefall cannot run yet: no key for its model, or no speech model."""
    from .cli import _vendor_has_key
    from .config import load_config

    cfg = load_config(None, {"provider": provider_now(data_dir)})
    return not _vendor_has_key(cfg, cfg.provider) or not speech_ready()


def check_key(vendor: str, key: str) -> str | None:
    """Why the key does not work, or None. Sends the model one word."""
    from .cli import DEFAULT_PING_MODELS, _ping
    from .config import DEFAULT_KEY_ENVS, load_config

    spec = DEFAULT_PING_MODELS[vendor]
    before = {name: os.environ.get(name) for name in DEFAULT_KEY_ENVS[vendor]}
    try:
        for name in before:
            os.environ[name] = key
        ok, why = asyncio.run(_ping(spec, load_config(None, {"provider": spec})))
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return None if ok else why.replace(key, "***")


def app_command() -> tuple[str, str]:
    """(program, arguments) of the app, for a shortcut."""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    return str(Path(sys.executable).with_name("pythonw.exe")), "-m freefall.app_win"


def shortcut(folder: str) -> Path:
    """`folder`: Desktop or Startup."""
    from win32com.client import dynamic

    return Path(dynamic.Dispatch("WScript.Shell").SpecialFolders(folder)) / "Freefall.lnk"


def set_shortcut(folder: str, on: bool) -> None:
    from win32com.client import dynamic

    path = shortcut(folder)
    if not on:
        path.unlink(missing_ok=True)
        return
    program, arguments = app_command()
    link = dynamic.Dispatch("WScript.Shell").CreateShortcut(str(path))
    link.TargetPath, link.Arguments = program, arguments
    link.WorkingDirectory = str(Path(program).parent)
    frozen = getattr(sys, "frozen", False)  # the app carries its icon
    link.IconLocation = program if frozen else str(Path(__file__).with_name("freefall.ico"))
    link.WindowStyle = 1
    link.Description = "Hold Ctrl+Space and speak"
    link.Save()


def run(first: bool = False) -> bool:
    """Show the window. True once everything Freefall needs is there and the
    user pressed the button."""
    import ctypes

    import customtkinter as ctk

    from . import ui_win as ui
    from ._win32 import ensure_dpi_aware
    from .audio import local_speech
    from .cli import DEFAULT_PING_MODELS, KEY_ENV_FOR
    from .config import DEFAULT_KEY_ENVS

    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    if open_one := user32.FindWindowW(None, TITLE):
        user32.SetForegroundWindow(open_one)
        return False

    data_dir = settings.data_folder()
    ui.theme(data_dir)
    root = ctk.CTk(fg_color=ui.PAGE)
    root.withdraw()
    root.title(TITLE)
    root.resizable(False, False)
    root.iconbitmap(str(ui.ICON))
    scale = root.winfo_fpixels("1i") / 96
    vendor_now = provider_now(data_dir).partition(":")[0]
    done = {"ok": False}
    names = [name for name, _, _ in MODELS]
    chosen = ctk.StringVar(value=next((n for n, v, _ in MODELS if v == vendor_now), names[0]))

    def vendor() -> tuple[str, str]:
        return next((v, url) for n, v, url in MODELS if n == chosen.get())

    def words(parent, text="", size=13, colour=ui.DIM, weight="normal", **kw):
        kw = {"justify": "left", "anchor": "w", "wraplength": WIDTH - 88, "height": 20, **kw}
        return ctk.CTkLabel(parent, text=text, font=ui.font(size, weight), text_color=colour, **kw)

    def card(page: str, number: int, title: str):
        box = ctk.CTkFrame(body if first else pages[page], fg_color=ui.CARD, corner_radius=12)
        box.pack(fill="x", pady=(0, 10))
        inside = ctk.CTkFrame(box, fg_color="transparent")
        inside.pack(fill="x", padx=16, pady=12)
        words(inside, f"{number}.  {title}" if first else title, 15, ui.TEXT, "bold").pack(fill="x", pady=(0, 6))
        return inside

    sky = ctk.CTkLabel(root, text="", cursor="hand2")
    sky.pack(fill="x")
    pills: dict = {}

    def paint() -> None:
        picture, boxes = ui.banner(round(WIDTH * scale), round(112 * scale), names, chosen.get(), scale)
        sky.configure(image=ui.image(picture, scale))
        pills.clear()
        pills.update(boxes)

    def on_sky(e) -> None:
        for name, (x1, y1, x2, y2) in pills.items():
            if x1 <= e.x <= x2 and y1 <= e.y <= y2:
                chosen.set(name)

    sky.bind("<Button-1>", on_sky)
    body = ctk.CTkFrame(root, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=28, pady=(14, 18))
    words(body, "Set up Freefall" if first else "Settings", 24, ui.TEXT, "bold", height=32).pack(fill="x")
    words(body, f"Hold {key_now(data_dir).title()}, say what you want, and it does it on your screen.", 14).pack(
        fill="x", pady=(0, 12)
    )
    pages: dict = {}
    if not first:
        names_of = ["Model", "Voice", "Look", "General"]
        tabs = ctk.CTkSegmentedButton(body, values=names_of, command=lambda p: pages[p].tkraise())
        tabs.configure(font=ui.font(13), height=34, fg_color=ui.QUIET, unselected_color=ui.QUIET, text_color=ui.TEXT)
        tabs.configure(unselected_hover_color=ui.QUIET_HOVER, selected_hover_color=ui.BRAND_HOVER)
        tabs.configure(selected_color=ui.BRAND)
        tabs.set("Model")
        tabs.pack(fill="x", pady=(0, 12))
        stack = ctk.CTkFrame(body, fg_color="transparent")  # all in one place: the window keeps its size
        stack.pack(fill="both", expand=True)
        stack.grid_columnconfigure(0, weight=1)
        for page in reversed(names_of):
            pages[page] = ctk.CTkFrame(stack, fg_color=ui.PAGE, corner_radius=0)
            pages[page].grid(row=0, column=0, sticky="nsew")

    picks: dict = {}

    def choice(parent, name: str, label: str, labels: dict[str, str], now: str, note: str = "") -> None:
        """One setting: its label, and its values side by side."""
        line = ctk.CTkFrame(parent, fg_color="transparent")
        line.pack(fill="x", pady=4)
        text = ctk.CTkFrame(line, fg_color="transparent")
        text.pack(side="left")
        words(text, label, 13, ui.TEXT, wraplength=0).pack(anchor="w")
        if note:
            words(text, note, 11, wraplength=220, height=16).pack(anchor="w")
        seg = ctk.CTkSegmentedButton(line, values=list(labels.values()), font=ui.font(13), height=30)
        seg.configure(fg_color=ui.QUIET, unselected_color=ui.QUIET, unselected_hover_color=ui.QUIET_HOVER)
        seg.configure(selected_color=ui.BRAND, selected_hover_color=ui.BRAND_HOVER, text_color=ui.TEXT)
        seg.set(labels.get(now, next(iter(labels.values()))))
        seg.pack(side="right")
        picks[name] = lambda: next(v for v, shown in labels.items() if shown == seg.get())

    def saved(name: str) -> str:
        return settings.pref(data_dir, name)

    # 1. The model and its key.
    model = card("Model", 1, "Pick a model")
    row = ctk.CTkFrame(model, fg_color="transparent")
    row.pack(fill="x")
    menu = ctk.CTkOptionMenu(
        row, variable=chosen, values=names, width=130, height=34, corner_radius=8, font=ui.font(13)
    )
    menu.configure(fg_color=ui.QUIET, button_color=ui.QUIET, button_hover_color=ui.QUIET_HOVER, text_color=ui.TEXT)
    menu.configure(dropdown_font=ui.font(13))
    menu.pack(side="left")
    key = ctk.CTkEntry(row, show="\u2022", height=34, corner_radius=8, border_width=1, font=ui.font(13))
    key.configure(border_color=ui.LINE, fg_color=ui.PAGE, text_color=ui.TEXT)
    ui.quiet_button(row, "Get a key", lambda: webbrowser.open(vendor()[1]), width=92, height=34).pack(side="right")
    key.pack(side="left", fill="x", expand=True, padx=8)
    key_note = words(model)
    key_note.pack(fill="x", pady=(6, 0))

    def has_key(v: str) -> bool:
        return any(os.environ.get(n) for n in DEFAULT_KEY_ENVS[v])

    def show_key(*_) -> None:
        paint()
        if has_key(vendor()[0]):
            key_note.configure(text="A key is saved. Leave this empty to keep it.", text_color=ui.GOOD)
        else:
            key_note.configure(text="Paste your API key. The provider bills you for its use.", text_color=ui.DIM)

    chosen.trace_add("write", show_key)
    show_key()

    # 2. The speech model.
    speech = card("Voice", 2, "Understand your voice")
    speech_note = words(speech)
    speech_note.pack(fill="x")
    speech_row = ctk.CTkFrame(speech, fg_color="transparent")
    progress = ctk.CTkProgressBar(speech_row, progress_color=ui.BRAND, fg_color=ui.QUIET, height=8)
    progress.set(0)

    def show_speech() -> None:
        if speech_ready():
            speech_row.pack_forget()
            speech_note.configure(text="Ready. Your voice stays on this computer.", text_color=ui.GOOD)
        else:
            speech_row.pack(fill="x", pady=(8, 0))
            text = "English, 650 MB from Hugging Face. Your voice stays on this computer."
            speech_note.configure(text=text, text_color=ui.DIM)

    def download() -> None:
        get.configure(state="disabled", text="Downloading...")
        progress.pack(side="left", fill="x", expand=True, padx=(12, 0))
        state: dict = {"p": 0.0}

        def work() -> None:
            try:
                local_speech.install(SPEECH, lambda p: state.update(p=p))
            except Exception as exc:
                state["error"] = str(exc) or type(exc).__name__
            state["end"] = True

        threading.Thread(target=work, daemon=True).start()

        def poll() -> None:
            progress.set(state["p"])
            if "end" not in state:
                root.after(200, poll)
                return
            get.configure(state="normal", text="Try again")
            progress.pack_forget()
            show_speech()
            if "error" in state:
                speech_note.configure(text=f"The download failed: {state['error']}", text_color=ui.BAD)

        poll()

    get = ui.quiet_button(speech_row, "Download", download, width=120, height=34)
    get.pack(side="left")
    show_speech()

    # 3. Shortcuts.
    start = card("General", 3, "How it runs")
    boxes = {}
    for folder, text in (("Desktop", "Icon on the desktop"), ("Startup", "Start when I sign in to Windows")):
        boxes[folder] = ctk.BooleanVar(value=shortcut(folder).exists() or (first and folder == "Desktop"))
        switch = ctk.CTkSwitch(start, text=text, variable=boxes[folder], font=ui.font(13), text_color=ui.TEXT)
        switch.configure(progress_color=ui.BRAND, button_color="#ffffff", button_hover_color="#ffffff")
        switch.pack(anchor="w", pady=2)

    if not first:
        on_off = {"on": "On", "off": "Off"}
        talking = card("Voice", 0, "Talking to Freefall")
        line = ctk.CTkFrame(talking, fg_color="transparent")
        line.pack(fill="x", pady=4)
        words(line, "Key to hold", 13, ui.TEXT, wraplength=0).pack(side="left")
        hold = ctk.StringVar(value=key_now(data_dir).title())
        keys = ctk.CTkOptionMenu(line, variable=hold, values=HOLD_KEYS, width=170, height=30, corner_radius=8)
        keys.configure(font=ui.font(13), dropdown_font=ui.font(13), text_color=ui.TEXT, fg_color=ui.QUIET)
        keys.configure(button_color=ui.QUIET, button_hover_color=ui.QUIET_HOVER)
        keys.pack(side="right")
        picks["key"] = lambda: hold.get().lower()
        note = "The microphone is open from the start"
        choice(talking, "hands", "Start hands-free", on_off, saved("hands"), note)
        replies = card("Voice", 0, "Its replies")
        choice(replies, "voice", "Read aloud", on_off, saved("voice"))
        choice(replies, "pace", "Reading speed", {"slow": "Slow", "normal": "Normal", "fast": "Fast"}, saved("pace"))
        look = card("Look", 0, "Windows")
        choice(look, "theme", "Theme", {"system": "As Windows", "light": "Light", "dark": "Dark"}, saved("theme"))
        sizes = {"small": "Small", "normal": "Normal", "large": "Large"}
        choice(look, "text", "Text size of conversations", sizes, saved("text"))
        resting = card("Look", 0, "On the desktop")
        note = "Sleeps at the edge of the screen between requests"
        choice(resting, "cat", "The cat", on_off, saved("cat"), note)
        bar = "mini" if settings.load(data_dir).get("bar") == "mini" else "full"
        choice(resting, "bar", "Bar at the start", {"full": "Full", "mini": "Mini"}, bar)
        speed = "fastest" if settings.load(data_dir).get("speed") == "fastest" else "normal"
        choice(start, "speed", "Speed of its work", {"normal": "Normal", "fastest": "Fastest"}, speed)
        kept = card("General", 0, "Conversations")
        days = {"7": "7 days", "30": "30 days", "90": "90 days", "always": "Always"}
        choice(kept, "keep", "Keep them for", days, saved("keep"), "Unused ones older than this are deleted")

    words(
        body if first else model,
        "While it works, Freefall sends pictures of your screen and your request to the model you pick. "
        "The key is kept in the Windows Credential Manager.",
        12,
        wraplength=WIDTH - 56,
    ).pack(fill="x", pady=(2, 10))
    foot = ctk.CTkFrame(body, fg_color="transparent")
    foot.pack(fill="x")
    end = words(foot, "" if first else "Used from your next request.", wraplength=WIDTH - 220)
    end.pack(side="left", fill="x", expand=True)

    def finish() -> None:
        v, _ = vendor()
        if v != vendor_now:
            settings.save(data_dir, provider=DEFAULT_PING_MODELS[v])
        settings.save(data_dir, **{name: pick() for name, pick in picks.items()})
        for folder, on in boxes.items():
            if on.get() != shortcut(folder).exists() or on.get():
                set_shortcut(folder, on.get())
        done["ok"] = True
        root.quit()

    def submit(_=None) -> None:
        v, _ = vendor()
        typed = key.get().strip()
        if not typed and not has_key(v):
            end.configure(text="Paste an API key first.", text_color=ui.BAD)
        elif not speech_ready():
            end.configure(text="Download the speech model first.", text_color=ui.BAD)
        elif not typed:
            finish()
        else:
            save.configure(state="disabled")
            end.configure(text="Checking the key...", text_color=ui.DIM)
            state: dict = {}

            def work() -> None:
                try:
                    state["why"] = check_key(v, typed)
                except Exception as exc:
                    state["why"] = type(exc).__name__

            threading.Thread(target=work, daemon=True).start()

            def poll() -> None:
                if "why" not in state:
                    root.after(100, poll)
                elif state["why"]:
                    save.configure(state="normal")
                    end.configure(text=f"That key did not work. {state['why'][:160]}", text_color=ui.BAD)
                else:
                    settings.save_key(KEY_ENV_FOR[v], typed)
                    finish()

            poll()

    save = ui.main_button(foot, "Save and start" if first else "Save", submit, width=140)
    save.pack(side="right")
    root.protocol("WM_DELETE_WINDOW", root.quit)
    root.update_idletasks()
    wide, high = root.winfo_reqwidth(), root.winfo_reqheight()
    x, y = (root.winfo_screenwidth() - wide) // 2, max(0, (root.winfo_screenheight() - high) // 3)
    root.wm_geometry(f"+{x}+{y}")
    # customtkinter hides it again as its loop starts: show it from inside.
    root.after(10, lambda: ui.front(root))
    root.mainloop()
    return done["ok"]


if __name__ == "__main__":
    from .app_win import prepare

    prepare()
    sys.exit(0 if run(first="--first" in sys.argv) else CLOSED)
