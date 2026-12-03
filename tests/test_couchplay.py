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


def test_every_game_gets_the_same_button_and_a_profile_decides_what_it_starts(native):
    [play] = cp.actions("steam", "220", {}, CTX)
    assert (play.id, play.label) == ("split-screen", "Play split-screen")
    assert play.argv == [native, "--quick", "2", "--game", "steam:220"]
    play, quick = cp.actions("steam", "220", {"profile": "Couch", "players": "4"}, CTX)
    assert (play.id, play.label) == ("split-screen", "Play split-screen")
    assert play.argv == [native, "--profile", "Couch", "--start", "--game", "steam:220"]
    assert (quick.id, quick.label) == ("quick", "Quick split-screen (4 players)") and quick.argv[1:3] == ["--quick", "4"]


def test_nothing_is_offered_without_couchplay_or_a_launchable_game_and_bad_values_are_ignored(native, monkeypatch):
    assert cp.actions("local", "x", {"profile": "Couch"}, CTX) == []  # no executable known
    assert [a.id for a in cp.actions("steam", "220", {"profile": "  "}, CTX)] == ["split-screen"]
    [no_profile] = cp.actions("steam", "220", {"profile": "--game"}, CTX)  # a profile can never act as an option
    assert no_profile.argv[1] == "--quick"
    assert cp.actions("steam", "220", {"players": "9; rm"}, CTX) == []  # no profile, and a count CouchPlay would refuse
    monkeypatch.setattr(cp.shutil, "which", lambda name: None)
    assert cp.actions("steam", "220", {"profile": "Couch"}, CTX) == []


def _local(tmp_path, **kw):
    exe = tmp_path / "game" / "run.sh"
    exe.parent.mkdir(exist_ok=True)
    exe.write_text("")
    exe.chmod(0o755)
    return GameContext(title="G", folder=exe.parent, executable=kw.pop("executable", "run.sh"), **kw), exe


def test_a_local_game_runs_its_program_once_per_player_in_a_quick_session(native, tmp_path):
    context, exe = _local(tmp_path, args=("-w", "1"), env={"K": "v", "WINEPREFIX": "/host"})
    [play] = cp.actions("local", "x", {"profile": "Couch", "players": "3"}, context)  # a profile cannot run a program
    assert (play.id, play.label) == ("split-screen", "Play split-screen")
    assert play.argv == [native, "--quick", "3", "--env", "K=v", "--cwd", str(exe.parent), "--", str(exe), "-w", "1"]


def test_a_windows_local_game_goes_through_umu_with_its_runner_and_no_host_prefix(native, tmp_path, monkeypatch):
    context, exe = _local(tmp_path, runner="GE-Proton", prefix=tmp_path / "host-prefix")
    umu = tmp_path / "umu-run-link"
    umu.symlink_to(native)  # any existing file: the real path is what CouchPlay is given
    which = {"couchplay-gamemode": native, "umu-run": str(umu)}
    monkeypatch.setattr(cp.shutil, "which", lambda name: which.get(name))
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": Path("/runners") / ref})())
    monkeypatch.setattr(cp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    [play] = cp.actions("local", "x", {}, context)
    assert play.argv == [native, "--quick", "2", "--env", "PROTONPATH=/runners/GE-Proton", "--env", "GAMEID=umu-0",
                         "--cwd", str(exe.parent), "--", str(Path(native).resolve()), str(exe)]
    assert "WINEPREFIX" not in " ".join(play.argv)
    home_runner = tmp_path / "home" / "runners" / "GE-Proton"  # not visible in a player's sandbox, which has its own home
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": home_runner})())
    [play] = cp.actions("local", "x", {}, context)
    assert play.argv[3:7] == ["--mount", str(home_runner), "--env", f"PROTONPATH={home_runner}"]
    (tmp_path / "var-home").mkdir()
    (tmp_path / "link-home").symlink_to(tmp_path / "var-home")  # the home is spelled through a link, the runner is not
    monkeypatch.setattr(cp.Path, "home", classmethod(lambda cls: tmp_path / "link-home"))
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": tmp_path / "var-home" / ref})())
    [play] = cp.actions("local", "x", {}, context)
    assert play.argv[3:5] == ["--mount", str(tmp_path / "var-home" / "GE-Proton")]
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": Path("/runners") / ref})())
    del which["umu-run"]
    assert cp.actions("local", "x", {}, context) == []
    which["umu-run"] = str(umu)

    def missing(ref):
        raise cp.LudexError("runner_not_found", ref)

    monkeypatch.setattr(cp, "resolve_runner", missing)
    assert cp.actions("local", "x", {}, context) == []


def test_a_local_game_needs_an_executable_that_can_run(native, tmp_path):
    assert cp.actions("local", "x", {}, _local(tmp_path, executable=None)[0]) == []
    assert cp.actions("local", "x", {}, GameContext(title="G", folder=tmp_path, executable="missing.sh")) == []
    context, exe = _local(tmp_path)
    exe.chmod(0o644)  # a native program that cannot be executed
    assert cp.actions("local", "x", {}, context) == []


def test_a_windows_program_without_a_runner_is_not_offered(native, tmp_path):
    exe = tmp_path / "Game.EXE"
    exe.write_text("")
    exe.chmod(0o755)
    assert cp.actions("local", "x", {}, GameContext(title="G", folder=tmp_path, executable=str(exe))) == []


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
    assert [a.id for a in loaded["couchplay"].actions("steam", "220", context=CTX)] == ["split-screen"]  # settings are read per call; none is set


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


def test_a_steam_game_with_a_program_runs_without_steam_in_a_quick_session_for_lan_invites(native, tmp_path, monkeypatch):
    context, exe = _local(tmp_path, runner="GE-Proton", env={"GAMEID": "umu-other"})
    umu = tmp_path / "umu-run"
    umu.write_text("")
    which = {"couchplay-gamemode": native, "umu-run": str(umu)}
    monkeypatch.setattr(cp.shutil, "which", lambda name: which.get(name))
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": Path("/runners") / ref})())
    play, lan = cp.actions("steam", "49520", {"lan": "yes", "players": "3"}, context)  # no profile needed
    assert (play.id, lan.id) == ("split-screen", "split-screen-lan")
    assert lan.argv[5:10] == ["--players", "3", "--app-id", "49520", f"--game-dir={context.folder}"]
    session = lan.argv[lan.argv.index("--") + 1 :]
    assert session[:4] == [native, "--quick", "3", "--exit-after-session"]
    assert "GAMEID=umu-49520" in session and "GAMEID=umu-other" not in session  # the seat's prefix path depends on it
    assert session[-2:] == [str(umu.resolve()), str(exe)]
    [no_program] = [a for a in cp.actions("steam", "49520", {"lan": "yes", "profile": "Couch"}, CTX) if a.id == "split-screen-lan"]
    assert no_program.argv[5:7] == ["--profile", "Couch"]  # nothing to run without Steam: the profile's seats start Steam


def test_an_epic_game_with_a_program_gets_one_overlaid_game_folder_so_each_seat_keeps_its_own_identity(native, tmp_path, monkeypatch):
    context, exe = _local(tmp_path, runner="GE-Proton")
    umu = tmp_path / "umu-run"
    umu.write_text("")
    which = {"couchplay-gamemode": native, "umu-run": str(umu)}
    monkeypatch.setattr(cp.shutil, "which", lambda name: which.get(name))
    monkeypatch.setattr(cp, "resolve_runner", lambda ref: type("R", (), {"path": Path("/runners") / ref})())
    [epic] = [a for a in cp.actions("epic", "abc123", {"lan": "yes", "players": "2"}, context) if a.id == "split-screen-epic"]
    boot, session = epic.argv[: epic.argv.index("--")], epic.argv[epic.argv.index("--") + 1 :]
    assert boot[5:] == ["--emulator", "epic", "--players", "2", f"--game-dir={context.folder}"]
    assert session[:4] == [native, "--quick", "2", "--exit-after-session"]  # as many seats as the bootstrap seeds
    assert ["--mount", f"{context.folder}:overlay"] == session[session.index("--mount") : session.index("--mount") + 2]
    assert "GAMEID=umu-abc123" in session and session[-2:] == [str(umu.resolve()), str(exe)]
    for store, settings, ctx in (("epic", {}, context), ("epic", {"lan": "yes"}, CTX), ("heroic", {"lan": "yes"}, context)):
        assert "split-screen-epic" not in [a.id for a in cp.actions(store, "abc123", settings, ctx)]  # opt-in, needs the folder
