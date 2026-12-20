"""The packaged Windows app: what it starts with, and its settings."""

from __future__ import annotations

import sys

import pytest

from freefall import app_win, overlay, settings

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for name in ("FREEFALL_PROVIDER", "FREEFALL_DECIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def test_it_runs_live_with_dialogs_and_keeps_its_files_together(tmp_path):
    args = app_win.talk_args(tmp_path)
    assert args[:3] == ["talk", "--live", "--dialogs"] and "--yes-live" not in args
    assert option(args, "--runs-dir") == str(tmp_path / "runs") and option(args, "--decider") == "local"
    assert option(args, "--provider") == app_win.DEFAULT_PROVIDER
    dry = app_win.talk_args(tmp_path, ["--dry-run", "--key", "f9"])
    assert "--live" not in dry and "--dry-run" not in dry and option(dry, "--key") == "f9"


def test_the_model_chosen_in_setup_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_PROVIDER", "openai:x")
    assert option(app_win.talk_args(tmp_path), "--provider") == "openai:x"
    settings.save(tmp_path, provider="gemini:y")
    assert option(app_win.talk_args(tmp_path), "--provider") == "gemini:y"


def test_settings_keep_each_other_and_survive_damage(tmp_path):
    settings.save(tmp_path, bar="mini")
    settings.save(tmp_path, provider="x:y")
    assert settings.load(tmp_path) == {"bar": "mini", "provider": "x:y"}
    (tmp_path / settings.FILE_NAME).write_text("[1", encoding="utf-8")
    assert settings.load(tmp_path) == {}


def test_only_its_own_windows_run_as_helpers(monkeypatch):
    ran = []
    monkeypatch.setattr(app_win.runpy, "run_module", lambda name, run_name: ran.append(name))
    assert app_win.main(["--helper", "freefall.bar_win"]) == 0 and ran == ["freefall.bar_win"]
    assert app_win.main(["--helper", "os"]) == 2 and app_win.main(["--helper"]) == 2 and len(ran) == 1


def test_helpers_start_without_python_in_the_packaged_app(monkeypatch):
    assert overlay.helper_command("freefall.bar_win")[1:] == ["-P", "-m", "freefall.bar_win"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert overlay.helper_command("freefall.bar_win") == [sys.executable, "--helper", "freefall.bar_win"]


def test_a_key_typed_in_setup_wins(monkeypatch):
    monkeypatch.setattr(settings, "saved_key", lambda env: "typed" if env == "KEY_A" else None)
    monkeypatch.setenv("KEY_A2", "old")
    monkeypatch.setenv("KEY_B", "kept")
    monkeypatch.delenv("KEY_A", raising=False)
    settings.adopt_keys({"a": ["KEY_A2", "KEY_A"], "b": ["KEY_B"]}, {"a": "KEY_A", "b": "KEY_B"})
    assert [settings.os.environ[n] for n in ("KEY_A", "KEY_A2", "KEY_B")] == ["typed", "typed", "kept"]


@windows
def test_a_second_start_steps_back(tmp_path):
    assert not app_win.already_running(tmp_path / "one")
    first = app_win.already_running.handle
    assert app_win.already_running(tmp_path / "one") and not app_win.already_running(tmp_path / "two")
    first.Close()


@windows
def test_a_key_that_fails_is_not_left_behind_or_shown(monkeypatch):
    from freefall import cli, setup_win

    async def ping(spec, cfg):
        return False, f"FAIL 401 for {cfg.api_key('anthropic')}"

    monkeypatch.setattr(cli, "_ping", ping)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_API_KEY", "old")
    assert setup_win.check_key("anthropic", "typed-key") == "FAIL 401 for ***"
    assert "ANTHROPIC_API_KEY" not in setup_win.os.environ and setup_win.os.environ["CLAUDE_API_KEY"] == "old"


def test_the_key_from_settings(tmp_path):
    assert option(app_win.talk_args(tmp_path), "--key") == "ctrl+space"
    settings.save(tmp_path, key="f9")
    assert option(app_win.talk_args(tmp_path), "--key") == "f9"
    assert app_win.talk_args(tmp_path, ["--key", "f8"]).count("--key") == 1
    settings.save(tmp_path, key="q")
    assert option(app_win.talk_args(tmp_path), "--key") == "ctrl+space"


def test_every_key_on_offer_works():
    from freefall.setup_win import HOLD_KEYS
    from freefall.talk import parse_key

    assert all(parse_key(key) for key in HOLD_KEYS)


def test_preferences_fall_back_to_their_default(tmp_path):
    assert {n: settings.pref(tmp_path, n) for n in settings.PREFS} == {n: v[0] for n, v in settings.PREFS.items()}
    settings.save(tmp_path, theme="dark", keep="always", pace=7, voice="loud")
    assert settings.pref(tmp_path, "theme") == "dark" and settings.pref(tmp_path, "keep") == "always"
    assert settings.pref(tmp_path, "pace") == "normal" and settings.pref(tmp_path, "voice") == "on"
