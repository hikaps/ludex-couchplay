from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from ludex_couchplay import lan_session
from ludex_couchplay.lan_session import Install
from ludex_couchplay.lan import identity
from ludex_couchplay.lan.backends.gbe.settings import set_user, user_ini


def test_set_user_replaces_the_identity_and_keeps_everything_else(tmp_path):
    path = tmp_path / "configs.user.ini"
    path.write_text("[user::general]\n# c\nlanguage=english\naccount_steamid=1\n[other]\naccount_name=keep\n")
    set_user(path, "couch2", 42)
    lines = path.read_text().splitlines()
    assert lines[:2] == ["[user::general]", "account_name=couch2"]
    assert lines.count("account_steamid=42") == 1 and "account_steamid=1" not in lines
    assert {"# c", "language=english", "[other]", "account_name=keep"} <= set(lines)


def test_set_user_replaces_an_identity_written_in_other_case_because_gbe_ignores_case(tmp_path):
    path = tmp_path / "configs.user.ini"
    path.write_text("[USER::General]\nAccount_SteamID = 1\nAccount_Name=old\n")
    set_user(path, "couch2", 42)
    assert path.read_text().lower().count("account_steamid") == 1
    assert "account_steamid=42" in path.read_text() and "old" not in path.read_text()
    assert list(tmp_path.iterdir()) == [path]  # no temporary file is left behind


def test_set_user_creates_the_file_and_rejects_names_that_break_the_format(tmp_path):
    path = user_ini(tmp_path / "pfx")
    set_user(path, "couch5", 7)
    assert path.read_text() == "[user::general]\naccount_name=couch5\naccount_steamid=7\n"
    with pytest.raises(ValueError):
        set_user(path, "a=b", 1)


@pytest.fixture
def install(tmp_path):
    found = Install(tmp_path / "couchplayrc", tmp_path / "data", tmp_path / "data/players")
    found.profiles.mkdir(parents=True)
    (found.profiles / "steam.conf").write_text("[General]\nname=steam\n[Instance1]\nplayer=couch5\n[Instance0]\nplayer=couch2\n")
    (found.profiles / "steam.conf.bak").write_text("[General]\nname=steam\n[Instance0]\nplayer=old\n")
    return found


def test_a_profiles_players_come_in_seat_order_and_an_unknown_profile_has_none(install):
    assert lan_session.profile_players(install, "steam") == ["couch2", "couch5"]
    assert lan_session.profile_players(install, "nope") == []


def test_an_older_profile_names_its_seats_with_username(install):
    (install.profiles / "old.conf").write_text("[General]\nname=old\n[Instance0]\nusername=couch9\n")
    assert lan_session.profile_players(install, "old") == ["couch9"]


def test_storage_is_the_configured_folder_else_the_installations_default(install, tmp_path):
    assert lan_session.storage_dir(install) == install.players
    install.config.write_text("[Players]\nStorageDir=/mnt/a\\sb\n")
    assert lan_session.storage_dir(install) == Path("/mnt/a b")


def test_the_installation_follows_the_command_that_starts_couchplay(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    flatpak = lan_session.install_for(["/usr/bin/flatpak", "run", lan_session.FLATPAK_ID], tmp_path)
    native = lan_session.install_for(["/usr/bin/couchplay-gamemode"], tmp_path)
    assert flatpak.config == tmp_path / ".var/app/io.github.hikaps.couchplay/config/couchplayrc"
    assert native.config == tmp_path / ".config/couchplayrc" and native.players == tmp_path / ".local/share/couchplay/players"


def test_seat_prefixes_are_those_of_the_game_under_any_steam_root(tmp_path):
    shared = tmp_path / "couch2/home/.couchplay/steam-libs/1/steamapps/compatdata/49520/pfx"
    other = tmp_path / "couch2/home/.steam/steam/steamapps/compatdata/49520/pfx"
    for path in (shared, other, tmp_path / "couch2/home/.couchplay/steam-libs/1/steamapps/compatdata/7/pfx"):
        path.mkdir(parents=True)
    assert lan_session.seat_prefixes(tmp_path, "couch2", "49520") == sorted([shared.resolve(), other.resolve()])


def test_a_game_run_through_umu_has_its_prefix_under_the_seats_games_folder(tmp_path):
    umu = tmp_path / "player1/home/Games/umu/umu-49520"
    (umu / "drive_c").mkdir(parents=True)
    (tmp_path / "player1/home/Games/umu/umu-7").mkdir()
    assert lan_session.seat_prefixes(tmp_path, "player1", "49520") == [umu.resolve()]


def test_a_quick_session_has_the_seats_player1_to_playern(session, install):
    pfx = install.players / "player2/home/Games/umu/umu-49520"
    pfx.mkdir(parents=True)
    assert lan_session.main(["--players", "2", "--app-id", "49520", "--", sys.executable, "-c", "pass"]) == 0
    assert f"account_steamid={identity.steam_id('player2')}" in user_ini(pfx).read_text().splitlines()
    assert not user_ini(session).exists()  # couch2 is not a seat of a quick session
    for argv in (["--players", "5"], ["--players", "2", "--profile", "steam"]):
        with pytest.raises(SystemExit):
            lan_session.main([*argv, "--app-id", "49520", "--", "true"])


def test_a_prefix_shared_with_the_host_is_not_a_seats_and_gets_no_identity(tmp_path):
    shared = tmp_path / "shared/compatdata/49520/pfx"
    shared.mkdir(parents=True)
    library = tmp_path / "couch2/home/.couchplay/steam-libs/0/steamapps"
    library.mkdir(parents=True)
    (library / "compatdata").symlink_to(shared.parents[1])
    assert lan_session.seat_prefixes(tmp_path, "couch2", "49520") == []


@pytest.fixture
def session(install, tmp_path, monkeypatch):
    monkeypatch.setattr(lan_session, "install_for", lambda command: install)
    monkeypatch.setattr(lan_session, "couchplay_running", lambda: False)
    monkeypatch.setattr(lan_session, "gbe_patched", lambda folder: True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    async def idle(self):
        await asyncio.sleep(3600)

    monkeypatch.setattr(lan_session.Agent, "serve", idle)
    pfx = install.players / "couch2/home/.couchplay/steam-libs/1/steamapps/compatdata/49520/pfx"
    pfx.mkdir(parents=True)
    return pfx


def test_main_writes_each_seats_identity_and_returns_the_sessions_exit_code(session):
    argv = ["--profile", "steam", "--app-id", "49520", "--", sys.executable, "-c", "raise SystemExit(3)"]
    assert lan_session.main(argv) == 3
    assert f"account_steamid={identity.steam_id('couch2')}" in user_ini(session).read_text().splitlines()
    assert lan_session.main(["--profile", "nope", "--app-id", "1", "--", "true"]) == 2


def test_main_does_not_start_while_couchplay_is_open_because_it_would_only_forward_the_launch(session, monkeypatch):
    monkeypatch.setattr(lan_session, "couchplay_running", lambda: True)
    assert lan_session.main(["--profile", "steam", "--app-id", "49520", "--", "true"]) == 2
    assert not user_ini(session).exists()


def test_the_session_survives_an_agent_that_cannot_start(session, monkeypatch):
    async def broken(self):
        raise OSError("no free gbe port")

    monkeypatch.setattr(lan_session.Agent, "serve", broken)
    argv = ["--profile", "steam", "--app-id", "49520", "--", sys.executable, "-c", "raise SystemExit(4)"]
    assert lan_session.main(argv) == 4


def test_a_game_is_patched_when_its_dll_differs_from_the_backup_ludex_patches_keeps(tmp_path):
    binaries = tmp_path / "Binaries"
    binaries.mkdir()
    (binaries / "steam_api.dll").write_bytes(b"original")
    assert lan_session.gbe_patched(tmp_path) is False
    (binaries / "steam_api.dll.bak").write_bytes(b"original")  # restored: dll equals its backup
    assert lan_session.gbe_patched(tmp_path) is False
    (binaries / "steam_api.dll").write_bytes(b"gbe")
    assert lan_session.gbe_patched(tmp_path) is True


def test_a_64_bit_dll_counts_and_an_unknown_folder_is_unknown(tmp_path):
    (tmp_path / "steam_api64.dll").write_bytes(b"gbe")
    (tmp_path / "steam_api64.dll.bak").write_bytes(b"original")
    assert lan_session.gbe_patched(tmp_path) is True
    assert lan_session.gbe_patched(None) is None


def test_a_dll_kept_as_name_o_dll_by_another_patcher_counts(tmp_path):
    (tmp_path / "steam_api64.dll").write_bytes(b"gbe")
    (tmp_path / "steam_api64_o.dll").write_bytes(b"original")
    assert lan_session.gbe_patched(tmp_path) is True
    (tmp_path / "steam_api64.dll").write_bytes(b"original")
    assert lan_session.gbe_patched(tmp_path) is False


def test_main_warns_but_still_starts_when_the_game_is_not_patched(session, monkeypatch, capsys):
    monkeypatch.setattr(lan_session, "gbe_patched", lambda folder: False)
    argv = ["--profile", "steam", "--app-id", "49520", "--", sys.executable, "-c", "raise SystemExit(5)"]
    assert lan_session.main(argv) == 5
    assert "does not run gbe_fork" in capsys.readouterr().out


def test_only_the_seats_up_to_instance_count_are_players_and_unsafe_names_are_dropped(install):
    (install.profiles / "two.conf").write_text("[General]\ninstanceCount=2\n[Instance0]\nplayer=a\n[Instance1]\nplayer=b\n[Instance2]\nplayer=stale\n")
    (install.profiles / "bad.conf").write_text("[General]\ninstanceCount=3\n[Instance0]\nplayer=..\n[Instance1]\nplayer=a/b\n[Instance2]\nplayer=ok\n")
    assert lan_session.profile_players(install, "two") == ["a", "b"]
    assert lan_session.profile_players(install, "bad") == ["ok"]


def test_a_profile_is_opened_by_its_file_name_as_couchplay_does(install):
    (install.profiles / "file.conf").write_text("[General]\nname=Other\n[Instance0]\nplayer=x\n")
    assert lan_session.profile_players(install, "file") == ["x"]
    assert lan_session.profile_players(install, "Other") == []  # CouchPlay would not find Other.conf


def test_a_locked_kconfig_group_or_key_still_reads(install):
    install.config.write_text("[Players][$i]\nStorageDir[$i]=/mnt/locked\n")
    assert lan_session.storage_dir(install) == Path("/mnt/locked")
    install.config.write_text("[Players]\nStorageDir=/mnt/odd[$i]\n")
    assert lan_session.storage_dir(install) == Path("/mnt/odd[$i]")  # a value keeps its brackets


def test_native_paths_follow_absolute_xdg_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")  # ignored: not absolute
    found = lan_session.install_for(["couchplay"], tmp_path)
    assert found.profiles == tmp_path / "data/hikaps/CouchPlay/profiles"
    assert found.config == tmp_path / ".config/couchplayrc"


def test_a_second_launch_is_refused_while_another_holds_the_lock(session):
    with lan_session.launch_lock() as first, lan_session.launch_lock() as second:
        assert (first, second) == (True, False)
    with lan_session.launch_lock() as again:
        assert again is True


def test_an_identity_file_that_leaves_the_prefix_is_not_written(session, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (session / "drive_c/users/steamuser/AppData").mkdir(parents=True)
    (session / "drive_c/users/steamuser/AppData/Roaming").symlink_to(outside)
    assert lan_session.main(["--profile", "steam", "--app-id", "49520", "--", sys.executable, "-c", "pass"]) == 0
    assert list(outside.rglob("*")) == []


def test_set_user_replaces_identities_under_headers_gbe_also_reads(tmp_path):
    path = tmp_path / "configs.user.ini"
    path.write_text("[user::general]\naccount_steamid=1\n[ User::General ] ; again\nACCOUNT_NAME=old\naccount_steamid=2\n")
    set_user(path, "couch2", 42)
    text = path.read_text()
    assert text.lower().count("account_steamid") == 1 and "old" not in text and "account_steamid=42" in text


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_descendants_find_grandchildren_through_a_launcher():
    import subprocess

    child = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); time.sleep(30)"])
    try:
        import time

        for _ in range(100):
            found = lan_session._descendants(child.pid)
            if found:
                break
            time.sleep(0.05)
        assert len(found) == 1 and found[0] != child.pid
    finally:
        for pid in [*lan_session._descendants(child.pid), child.pid]:
            os.kill(pid, 9)
        child.wait()


def test_set_user_does_not_follow_a_symlink_or_split_on_unicode_separators(tmp_path):
    outside = tmp_path / "outside.ini"
    outside.write_text("secret=1\n")
    link = tmp_path / "configs.user.ini"
    link.symlink_to(outside)
    with pytest.raises(OSError):
        set_user(link, "couch2", 5)
    assert outside.read_text() == "secret=1\n"
    plain = tmp_path / "plain.ini"
    plain.write_text("[main]\nnote=a\u2028b\n")
    set_user(plain, "couch2", 5)
    assert "note=a\u2028b\n" in plain.read_text()


def test_a_user_ini_in_the_games_steam_settings_is_found_because_it_overrides_the_seats(tmp_path):
    assert lan_session.shared_identity(tmp_path) is None and lan_session.shared_identity(None) is None
    settings = tmp_path / "bin64/steam_settings"
    settings.mkdir(parents=True)
    (settings / "configs.app.ini").write_text("")
    assert lan_session.shared_identity(tmp_path) is None
    (settings / "configs.user.ini").write_text("")
    assert lan_session.shared_identity(tmp_path) == settings / "configs.user.ini"


def test_each_epic_seat_gets_its_own_identity_in_its_layer_and_the_game_folder_is_left_alone(tmp_path):
    from ludex_couchplay.lan.backends.nemirtingas import settings as epic

    game = tmp_path / "Game"
    (game / "nepice_settings").mkdir(parents=True)
    (game / "EOSSDK-Win64-Shipping.dll").write_bytes(b"emulator")
    (game / "EOSSDK-Win64-Shipping.dll.bak").write_bytes(b"original")
    original = '{"EOSEmu": {"Application": {"AppId": "X"}, "User": {"EpicId": "00", "Language": "en"}}}'
    (game / "nepice_settings/NemirtingasEpicEmu.json").write_text(original)
    storage = tmp_path / "players"
    lan_session._seed_epic(storage, ["player1", "player2"], game)
    seen = {}
    for player in ("player1", "player2"):
        data = json.loads((epic.layer_upper(storage, player, str(game)) / "nepice_settings/NemirtingasEpicEmu.json").read_text())
        assert data["EOSEmu"]["Application"] == {"AppId": "X"} and data["EOSEmu"]["User"]["Language"] == "en"  # the game's own file is the seed
        seen[player] = data["EOSEmu"]["User"]
    assert [seen[p]["UserName"] for p in seen] == ["player1", "player2"]
    assert all(seen["player1"][key] != seen["player2"][key] for key in ("EpicId", "ProductUserId"))
    assert (seen["player1"]["EpicId"], seen["player1"]["ProductUserId"]) == epic.epic_ids("player1")
    assert (game / "nepice_settings/NemirtingasEpicEmu.json").read_text() == original
    assert epic.patched(game) is True and epic.patched(tmp_path / "nope") is False and epic.patched(None) is None


def test_the_layer_of_a_folder_is_named_as_couchplay_names_it(tmp_path):
    from ludex_couchplay.lan.backends.nemirtingas import settings as epic

    # PlayerStore::layerDir: first 16 hex digits of sha256 of the cleaned path
    expected = tmp_path / "player1/layers/" / hashlib.sha256(b"/mnt/g/Game").hexdigest()[:16] / "upper"
    for spelled in ("/mnt/g//Game/", "//mnt/g/Game", "/mnt/g/./Game"):
        assert epic.layer_upper(tmp_path, "player1", spelled) == expected


def test_an_epic_session_runs_without_the_gbe_agent_and_needs_a_folder_and_seats(session, tmp_path, monkeypatch):
    seeded = []
    monkeypatch.setattr(lan_session, "_seed_epic", lambda *args: seeded.append(args))

    started = []

    async def no_agent(self):
        started.append(self)

    monkeypatch.setattr(lan_session.Agent, "serve", no_agent)
    argv = ["--emulator", "epic", "--players", "2", f"--game-dir={tmp_path}", "--", sys.executable, "-c", "raise SystemExit(4)"]
    monkeypatch.setattr(lan_session, "_seed_epic", lambda *args: seeded.append(args) or True)
    assert lan_session.main(argv) == 4 and seeded[0][1:] == (["player1", "player2"], tmp_path)
    assert started == []  # the gbe agent is not started for an Epic game
    monkeypatch.setattr(lan_session, "_seed_epic", lambda *args: False)
    assert lan_session.main(argv) == 2  # a seat without its own identity would be the same player: do not start
    for bad in (["--emulator", "epic", "--players", "2"], ["--emulator", "epic", "--profile", "steam", f"--game-dir={tmp_path}"]):
        with pytest.raises(SystemExit):
            lan_session.main([*bad, "--", "true"])


def test_set_user_for_epic_does_not_follow_a_symlink_and_writes_into_a_fresh_file(tmp_path):
    from ludex_couchplay.lan.backends.nemirtingas.settings import set_user as set_epic

    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(outside)
    with pytest.raises(OSError):
        set_epic(link, "player1", "a" * 32, "b" * 32)
    assert outside.read_text() == "{}"
    fresh = tmp_path / "new/NemirtingasEpicEmu.json"
    set_epic(fresh, "player1", "a" * 32, "b" * 32)
    assert json.loads(fresh.read_text()) == {"EOSEmu": {"User": {"EpicId": "a" * 32, "ProductUserId": "b" * 32, "UserName": "player1"}}}


def _epic_game(tmp_path):
    game = tmp_path / "Game"
    game.mkdir(parents=True, exist_ok=True)
    (game / "EOSSDK-Win64-Shipping.dll").write_bytes(b"emulator")
    (game / "EOSSDK-Win64-Shipping.dll.bak").write_bytes(b"original")
    return game


def test_a_layer_a_seat_turned_into_a_symlink_is_not_written_through(tmp_path, capsys):
    from ludex_couchplay.lan.backends.nemirtingas import settings as epic

    game, storage = _epic_game(tmp_path), tmp_path / "players"
    victim = tmp_path / "victim"
    victim.mkdir()
    upper = epic.layer_upper(storage, "player1", str(game))
    upper.mkdir(parents=True)
    (upper / "nepice_settings").symlink_to(victim)  # what a game running in the seat could leave behind
    assert lan_session._seed_epic(storage, ["player1"], game) is False
    assert list(victim.iterdir()) == [] and "symlink" in capsys.readouterr().out
    upper_link = tmp_path / "players2/player1"
    upper_link.parent.mkdir()
    upper_link.symlink_to(victim)
    assert lan_session._seed_epic(tmp_path / "players2", ["player1"], game) is False
    assert list(victim.iterdir()) == []


def test_a_game_without_an_emulator_dll_or_with_an_unreadable_file_does_not_start(tmp_path):
    from ludex_couchplay.lan.backends.nemirtingas import settings as epic

    game, storage = tmp_path / "Empty", tmp_path / "players"
    game.mkdir()
    assert lan_session._seed_epic(storage, ["player1"], game) is False
    game = _epic_game(tmp_path)
    upper = epic.layer_upper(storage, "player1", str(game))
    (upper / "nepice_settings").mkdir(parents=True)
    (upper / "nepice_settings/NemirtingasEpicEmu.json").write_text("{not json")
    assert lan_session._seed_epic(storage, ["player1"], game) is False


def test_a_seats_existing_empty_settings_are_not_replaced_by_the_games_and_a_linked_dll_is_not_read(tmp_path):
    from ludex_couchplay.lan.backends.nemirtingas.settings import patched, set_user as set_epic

    seed = tmp_path / "game.json"
    seed.write_text('{"EOSEmu": {"Application": {"AppId": "X"}}}')
    mine = tmp_path / "mine.json"
    mine.write_text("{}")
    set_epic(mine, "player1", "a" * 32, "b" * 32, seed=seed)
    assert "Application" not in json.loads(mine.read_text())["EOSEmu"]  # only a missing file starts from the game's
    game = _epic_game(tmp_path / "g")
    (game / "EOSSDK-Win64-Shipping.dll").unlink()
    (game / "EOSSDK-Win64-Shipping.dll").symlink_to(tmp_path / "game.json")
    assert patched(game) is False
