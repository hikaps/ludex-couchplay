from __future__ import annotations

from pathlib import Path

import pytest
from ludex.plugins import GameContext

import ludex_couchplay as cp

CTX = GameContext(title="Game")


@pytest.fixture
def native(monkeypatch, tmp_path):
    exe = tmp_path / "couchplay-gamemode"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(cp.shutil, "which", lambda name: str(exe) if name == "couchplay-gamemode" else None)
    return str(exe)


@pytest.mark.parametrize(
    ("store", "store_id", "expected"),
    [
        ("steam", "220", "steam:220"), ("steam", "0", None), ("steam", "12a", None), ("steam", "٣", None),
        ("heroic", "abc", "heroic:sideload:abc"), ("epic", "Fortnite", "heroic:legendary:Fortnite"),
        ("heroic", "", None), ("local", "x", None),
    ],
)
def test_game_argument_maps_each_store_to_couchplays_form(store, store_id, expected):
    assert cp.game_argument(store, store_id) == expected


def test_a_profile_adds_the_profile_action_and_a_quick_session_is_always_offered(native):
    [quick] = cp.actions("steam", "220", {}, CTX)
    assert (quick.id, quick.label) == ("quick", "Quick split-screen (2 players)")
    assert quick.argv == [native, "--quick", "2", "--game", "steam:220"]
    profile, quick = cp.actions("steam", "220", {"profile": "Couch", "players": "4"}, CTX)
    assert (profile.id, profile.label) == ("split-screen", "Play split-screen")
    assert profile.argv == [native, "--profile", "Couch", "--start", "--game", "steam:220"]
    assert quick.label == "Quick split-screen (4 players)" and quick.argv[1:3] == ["--quick", "4"]


def test_nothing_is_offered_for_an_unsupported_store_or_without_couchplay_and_bad_values_are_ignored(native, monkeypatch):
    assert cp.actions("local", "x", {"profile": "Couch"}, CTX) == []
    assert [a.id for a in cp.actions("steam", "220", {"profile": "  "}, CTX)] == ["quick"]
    assert [a.id for a in cp.actions("steam", "220", {"profile": "--game"}, CTX)] == ["quick"]  # a profile can never act as an option
    assert cp.actions("steam", "220", {"players": "9; rm"}, CTX) == []  # no profile, and a count CouchPlay would refuse
    monkeypatch.setattr(cp.shutil, "which", lambda name: None)
    assert cp.actions("steam", "220", {"profile": "Couch"}, CTX) == []


def test_the_flatpak_is_used_when_the_command_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(cp.shutil, "which", lambda name: "/usr/bin/flatpak" if name == "flatpak" else None)
    monkeypatch.setattr(cp, "_flatpak_installed", lambda home=None: True)
    action = cp.actions("heroic", "abc", {"profile": "P"}, CTX)[0]
    assert action.argv == ["/usr/bin/flatpak", "run", cp.FLATPAK_ID, "--profile", "P", "--start", "--game", "heroic:sideload:abc"]
    monkeypatch.setattr(cp, "_flatpak_installed", lambda home=None: False)
    assert cp.actions("heroic", "abc", {"profile": "P"}, CTX) == []


def test_flatpak_detection_looks_for_the_app_directory(tmp_path):
    assert cp._flatpak_installed(tmp_path) is False
    (tmp_path / ".local/share/flatpak/app" / cp.FLATPAK_ID).mkdir(parents=True)
    assert cp._flatpak_installed(tmp_path) is True


def test_ludex_loads_it_and_asks_for_its_settings(native, monkeypatch, tmp_path):
    from importlib.metadata import EntryPoint

    from ludex.loader import load_providers

    monkeypatch.setenv("LUDEX_HOME", str(tmp_path))
    loaded, problems = load_providers([EntryPoint("couchplay", "ludex_couchplay:PLUGIN", "ludex.providers")])
    assert problems == {} and loaded["couchplay"].capabilities == ("actions",)
    assert [a.id for a in loaded["couchplay"].actions("steam", "220", context=CTX)] == ["quick"]  # settings are read per call; none is set


def test_the_lan_action_is_an_opt_in_for_steam_games_with_a_profile(native):
    ids = [a.id for a in cp.actions("steam", "220", {"profile": "Couch", "lan": "yes"}, CTX)]
    assert ids == ["split-screen", "split-screen-lan", "quick"]
    lan = cp.actions("steam", "220", {"profile": "Couch", "lan": "yes"}, GameContext(title="Game", folder=Path("/games/-Game")))[1]
    assert lan.argv[:4] == [cp.sys.executable, "-P", "-c", cp.LAN_BOOT]
    assert lan.argv[5:11] == ["--profile", "Couch", "--app-id", "220", "--game-dir=/games/-Game", "--"]
    assert lan.argv[11:] == [native, "--profile", "Couch", "--start", "--exit-after-session", "--game", "steam:220"]
    unknown = cp.actions("steam", "220", {"profile": "Couch", "lan": "yes"}, CTX)[1]  # Ludex does not know the folder
    assert unknown.argv[5:10] == ["--profile", "Couch", "--app-id", "220", "--"]
    for store, settings in (("steam", {"profile": "Couch", "lan": "no"}), ("steam", {"lan": "yes"}), ("heroic", {"profile": "Couch", "lan": "yes"})):
        assert "split-screen-lan" not in [a.id for a in cp.actions(store, "220", settings, CTX)]
