"""Freefall.exe: the hold-to-talk session as a Windows app, with no terminal.

    Freefall.exe                  set up if needed, then run
    Freefall.exe --dry-run        show what it would do, and do nothing
    Freefall.exe --helper MODULE  one of its own windows (overlay.helper_command)

What a terminal would show goes to talk.log in the data folder; the one of the
session before is kept as talk.old.log.
"""

from __future__ import annotations

import hashlib
import os
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Sequence

HELPERS = {
    "freefall.bar_win",
    "freefall.chats_win",
    "freefall.ink_win",
    "freefall.overlay_win",
    "freefall.setup_win",
    "freefall.ui_win",
}
DEFAULT_PROVIDER = "anthropic:claude-haiku-5-5"


def log_to(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "talk.log"
    try:
        if log.exists():
            os.replace(log, folder / "talk.old.log")
        sys.stdout = sys.stderr = log.open("w", encoding="utf-8", buffering=1)
    except OSError:  # another Freefall has it open: that one says so in a dialog
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")


def already_running(data_dir: Path) -> bool:
    """Another Freefall of this user has the same data folder: show its bar."""
    import win32api
    import win32event
    import win32gui
    import winerror

    from .bar_win import SHOW_MESSAGE, TRAY_CLASS

    name = "Local\\Freefall-" + hashlib.sha256(str(data_dir).lower().encode()).hexdigest()[:16]
    already_running.handle = win32event.CreateMutex(None, False, name)  # held until this process ends
    if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
        return False
    if tray := win32gui.FindWindow(TRAY_CLASS, None):
        win32gui.PostMessage(tray, win32gui.RegisterWindowMessage(SHOW_MESSAGE), 0, 0)
    else:  # it is still asking something: that window may be behind others
        for title in ("Freefall setup", "Freefall"):
            if window := win32gui.FindWindow("TkTopLevel", title):
                try:
                    win32gui.SetForegroundWindow(window)
                except win32gui.error:
                    pass  # Windows did not let it come to the front
                break
    return True


def prepare() -> None:
    """The saved variables and keys, as a terminal and a user would set them."""
    from . import settings
    from .cli import KEY_ENV_FOR, adopt_saved_env
    from .config import DEFAULT_KEY_ENVS

    names = {name for envs in DEFAULT_KEY_ENVS.values() for name in envs}
    try:
        adopt_saved_env(names)
    except OSError:
        pass
    settings.adopt_keys(DEFAULT_KEY_ENVS, KEY_ENV_FOR)


def talk_args(data_dir: Path, extra: Sequence[str] = ()) -> list[str]:
    from .setup_win import key_now, provider_now

    dry = "--dry-run" in extra
    args = ["talk", *([] if dry else ["--live"]), "--dialogs", "--runs-dir", str(data_dir / "runs")]
    args += ["--provider", provider_now(data_dir)]
    if not os.environ.get("FREEFALL_DECIDER"):
        args += ["--decider", "local"]
    if "--key" not in extra:
        args += ["--key", key_now(data_dir)]
    return [*args, *(a for a in extra if a != "--dry-run")]  # any other option of `freefall talk`


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--helper"]:
        if len(argv) < 2 or argv[1] not in HELPERS:
            return 2
        runpy.run_module(argv[1], run_name="__main__")
        return 0
    data_dir = Path(os.environ.get("FREEFALL_DATA_DIR") or Path.home() / ".freefall")
    if already_running(data_dir):
        return 0
    log_to(data_dir)
    from . import talk

    try:
        prepare()
        from . import cli, setup_win
        from .overlay import helper_command

        if setup_win.needed(data_dir):
            code = subprocess.run(
                [*helper_command("freefall.setup_win"), "--first"], stdin=subprocess.DEVNULL
            ).returncode
            if code == setup_win.CLOSED:
                return 0  # closed without finishing
            if code:
                raise RuntimeError("the setup window did not open")
        prepare()
        return cli.main(talk_args(data_dir, argv))
    except Exception as exc:
        import traceback

        traceback.print_exc()
        talk.tell(f"Freefall could not start: {type(exc).__name__}: {exc}\n\nDetails: {data_dir / 'talk.log'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
