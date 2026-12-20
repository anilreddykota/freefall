"""Choices of the Windows app: a small JSON file in the data folder, and the
model key in the Windows Credential Manager (never in the file)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

FILE_NAME = "talk-settings.json"


# What the settings window offers, the default first. A bad value in the file is the default.
PREFS = {
    "theme": ("system", "light", "dark"),
    "text": ("normal", "small", "large"),  # of the conversations
    "voice": ("on", "off"),  # replies read aloud
    "pace": ("normal", "slow", "fast"),  # how fast they are read
    "hands": ("off", "on"),  # listens without the key from the start
    "cat": ("on", "off"),
    "keep": ("30", "7", "90", "always"),  # days, of a conversation nobody used
}


def pref(data_dir: str | Path, name: str) -> str:
    value = load(data_dir).get(name)
    return value if value in PREFS[name] else PREFS[name][0]


def data_folder() -> Path:
    return Path(os.environ.get("FREEFALL_DATA_DIR") or Path.home() / ".freefall")


def load(data_dir: str | Path) -> dict:
    try:
        data = json.loads((Path(data_dir) / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data_dir: str | Path, **changes) -> None:
    folder = Path(data_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=FILE_NAME + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({**load(folder), **changes}, f, indent=1)
        os.replace(tmp, folder / FILE_NAME)
    except OSError:
        pass  # a choice that is not kept is no reason to stop


def _target(env: str) -> str:
    return f"Freefall/{env}"


def save_key(env: str, key: str) -> None:
    import win32cred

    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": _target(env),
            "UserName": "Freefall",
            "CredentialBlob": key,
            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }
    )


def saved_key(env: str) -> str | None:
    import pywintypes
    import win32cred

    try:
        blob = win32cred.CredRead(_target(env), win32cred.CRED_TYPE_GENERIC)["CredentialBlob"]
    except pywintypes.error:
        return None
    return blob.decode("utf-16-le") or None


def adopt_keys(vendors: dict[str, list[str]], saved_as: dict[str, str]) -> None:
    """Use the keys typed in the setup window, under every name their vendor
    goes by. They win: the user typed them into this app."""
    for vendor, env in saved_as.items():
        if key := saved_key(env):
            for name in {env, *vendors.get(vendor, [])}:
                os.environ[name] = key
