"""Opening and keeping apps in front on Windows (act/windows_apps.py), offline."""

from __future__ import annotations

import asyncio

import pytest

from freefall.act import windows_apps
from freefall.act.executor import Executor
from freefall.act.windows_apps import Focus, best
from freefall.brain.prompt import system_prompt
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.safety import KillSwitch


class Win:
    """hwnd -> (program, title, class). Each window is its own process."""

    def __init__(self, **apps):
        self.windows = {1: ("chrome", "Notepad tips - Google Chrome", "Chrome"), 2: ("claude", "Claude", "C")}
        self.installed = {"Notepad": "np!App", "FileZilla": "fz"}
        self.in_front, self.started, self.allow = 2, [], True
        self.under = 1
        self.admins, self.prompts = set(), []

    def front(self):
        return self.in_front

    def exists(self, h):
        return h in self.windows

    def pid(self, h):
        return h or 0

    def exe(self, h):
        return self.windows[h][0]

    def title(self, h):
        return self.windows[h][1]

    def window_class(self, h):
        return self.windows[h][2]

    def at(self, x, y):
        return self.under

    def all(self):
        return [h for h, w in self.windows.items() if w[2] not in windows_apps.SHELL_CLASSES]

    def admin(self, h):
        return h in self.admins

    def prompt(self):
        return bool(self.prompts) and self.prompts.pop()

    def bring(self, h):
        if self.allow:
            self.in_front = h
        return self.allow

    def apps(self):
        return self.installed

    def start(self, target):
        self.started.append(target)
        if target.endswith("np!App"):
            self.windows[3] = ("notepad", "Untitled - Notepad", "Notepad")


def test_switches_to_an_open_app_by_its_name():
    win = Win()
    f = Focus(win)
    assert f.open("Google Chrome") == "app" and win.in_front == 1 and win.started == []
    win.in_front = 2
    assert f.open("chrome") == "app" and f.target == 1


def test_a_page_title_never_counts_as_the_app():
    win = Win()
    assert Focus(win).open("Notepad") == "app"
    assert win.started == ["shell:AppsFolder\\np!App"] and win.in_front == 3


def test_links_open_in_the_browser_and_commands_are_never_run():
    win = Win()
    f = Focus(win)
    assert f.open("https://example.com") == "url" and win.started == ["https://example.com"]
    for name in ("cmd /c del x", "C:\\Windows\\System32\\cmd.exe", "file:///c:/x", "ms-settings:"):
        with pytest.raises(OSError):
            f.open(name)
    assert win.started == ["https://example.com"]


def test_best_prefers_the_exact_name():
    assert best("word", [("WordPad", 1), ("Word", 2)]) == 2
    assert best("visual studio", [("Visual Studio Code", 1), ("Visual Studio 2026", 2)]) in (1, 2)
    assert best("pad", [("WordPad", 1)]) is None and best("", [("A", 1)]) is None


def test_restore_puts_the_working_window_back():
    win = Win()
    f = Focus(win)
    assert f.restore()  # nothing to restore
    f.open("chrome")
    win.in_front = 2
    assert f.restore() and win.in_front == 1
    del win.windows[1]
    assert f.restore() and f.target is None


def test_a_click_on_the_taskbar_or_the_windows_key_lets_go():
    win = Win()
    f = Focus(win)
    f.clicked(5, 5)
    assert f.target == 1
    f.pressed(["ctrl", "l"])
    assert f.target == 1
    f.pressed(["cmd"])
    assert f.target is None
    win.windows[9] = ("explorer", "", "Shell_TrayWnd")
    f.target, win.under = 1, 9
    f.clicked(5, 5)
    assert f.target is None


def test_nothing_is_typed_when_the_window_cannot_come_back():
    class Backend:
        name, events = "recorder", []

        def post(self, e):
            self.events.append(e)

    async def main():
        ex = Executor(Backend(), SessionClock(), KillSwitch(), live=True)
        ex.focus = Focus(Win())
        ex.focus.target = 1
        ex.focus.win.allow = False
        res = await ex.execute(parse_line('type "secret"'), None)
        assert "nothing was typed" in res.error and Backend.events == []

    asyncio.run(main())


def test_the_prompt_offers_open_only_where_it_works():
    assert 'open "Name"' in system_prompt(platform="windows", can_open=True)
    assert 'open "Name"' not in system_prompt(platform="windows")
    assert 'open "Name"' not in system_prompt(platform="linux", can_open=True)


APPS = ["Antigravity IDE", "Adobe Photoshop 2026", "Excel", "Word", "WordPad", "Calculator", "FileZilla"]


@pytest.mark.parametrize(
    "said, app",
    [
        ("Anti Gravity", "Antigravity IDE"),
        ("Anti-Gravity ID", "Antigravity IDE"),
        ("photo shop", "Adobe Photoshop 2026"),
        ("exel", "Excel"),
        ("calculater", "Calculator"),
        ("file zilla", "FileZilla"),
        ("word", "Word"),
        ("word pad", "WordPad"),
        ("mart", None),
        ("pad", None),
        ("-", None),
    ],
)
def test_names_as_people_say_them(said, app):
    assert best(said, [(a, a) for a in APPS], loose=True) == app


def test_an_installed_app_by_its_exact_name_beats_a_similar_open_window():
    win = Win()
    win.windows[4] = ("notepadplus", "x - Notepadplus", "N")
    assert Focus(win).open("notepad") == "app" and win.in_front == 3


def test_a_miss_names_the_closest_apps():
    with pytest.raises(OSError, match="closest names are Notepad"):
        Focus(Win()).open("notebad x")


def test_after_a_miss_the_run_goes_on_and_skips_what_was_meant_for_that_app(monkeypatch):
    from brain_host import as_brain_host
    from test_brain import make

    as_brain_host(monkeypatch, "windows")
    scripts = ['open "Mart"\ntype "secret"\ndone "typed"\n', 'open "Notepad"\ntype "hello"\ndone "typed"\n']
    brain, provider, backend, _ = make(scripts, platform="windows", early_done_threshold=None, verify_done=False)
    brain.cfg.dry_run, brain.cfg.can_open = False, True
    brain.executor.live, brain.executor.focus = True, Focus(Win())
    result = asyncio.run(brain.run("open my notes"))
    assert not brain.killswitch.stopped and result.turns >= 2
    typed = [e.text for e in backend.posted if e.kind == "unicode"]
    assert "secret" not in typed and "hello" in typed
    assert "open_not_found" in provider.calls[1]["messages"][1].content


XAMPP = ["Uninstall XAMPP", "XAMPP Control Panel", "XAMPP htdocs folder", "Zoom Workplace", "Notepad", "Calendar"]


@pytest.mark.parametrize("heard", ["Zam", "Samp", "Zamp", "Xamp"])
def test_a_misheard_name_brings_up_the_apps_that_sound_like_it(heard):
    win = Win()
    win.installed = dict.fromkeys(XAMPP, "id")
    found = windows_apps.sounds_like(heard, XAMPP)
    assert found[0] == "XAMPP Control Panel" and "Uninstall XAMPP" not in found
    if heard == "Zam":
        with pytest.raises(OSError, match="closest names are XAMPP Control Panel"):
            Focus(win).open(heard)
        assert not win.started  # it only says so: the model, or the user, picks


def test_names_that_sound_like_nothing():
    assert windows_apps.sounds_like("Photoshop", XAMPP) == [] and windows_apps.sounds_like("a", XAMPP) == []


def test_an_app_that_runs_as_administrator_is_said_to_be_out_of_reach():
    win = Win()
    win.admins = {1}
    with pytest.raises(OSError, match="runs as administrator"):
        Focus(win).open("Chrome")
    assert win.in_front == 1


def test_the_start_of_an_app_waits_for_the_answer_to_windows_prompt(monkeypatch):
    monkeypatch.setattr(windows_apps, "START_S", 0.3)
    win = Win()
    win.prompts = [True] * 4  # longer than START_S

    def start(target):
        win.started.append(target)

    win.start = start
    all_ = win.all

    def windows():
        if win.started and not win.prompts:
            win.windows[7] = ("filezilla", "FileZilla", "F")
        return all_()

    win.all = windows
    assert Focus(win).open("FileZilla") == "app" and win.in_front == 7
