"""Runs a CouchPlay session with gbe_fork LAN invites: gives each seat its own gbe identity, runs the
``ludex_lan`` agent next to the session and stops it when CouchPlay exits.

Started by the "Play split-screen with LAN invites" action (see ``ludex_couchplay.actions``).
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
import contextlib
import filecmp
import os
import re
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

from ludex_lan import identity
from ludex_lan.agent import Agent
from ludex_lan.backends.gbe.peer import GbeBackend
from ludex_lan.backends.gbe.settings import set_user, user_ini

FLATPAK_ID = "io.github.hikaps.couchplay"


@dataclass(frozen=True)
class Install:
    """Where one CouchPlay installation keeps its settings, profiles and (by default) its players."""

    config: Path  # couchplayrc
    data: Path  # holds profiles/
    players: Path  # the player storage used when couchplayrc sets no StorageDir

    @property
    def profiles(self) -> Path:
        return self.data / "profiles"


def install_for(couchplay: list[str], home: Path | None = None) -> Install:
    """The installation a CouchPlay command starts: the Flatpak when it is run through ``flatpak``, else a native one."""
    home = home or Path.home()
    if Path(couchplay[0]).name == "flatpak":
        app = home / ".var/app" / FLATPAK_ID
        data = app / "data/hikaps/CouchPlay"
        return Install(app / "config/couchplayrc", data, data / "players")
    return Install(home / ".config/couchplayrc", home / ".local/share/hikaps/CouchPlay", home / ".local/share/couchplay/players")


_ESCAPES = {"s": " ", "t": "\t", "n": "\n", "r": "\r", "\\": "\\"}


def _ini(path: Path) -> configparser.ConfigParser | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]  # Qt keys are case-sensitive
    try:
        parser.read_string(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, configparser.Error):
        return None
    return parser


def _value(parser: configparser.ConfigParser, section: str, key: str) -> str:
    """A KConfig string: quotes are literal, and a backslash starts an escape."""
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(0)), parser.get(section, key, fallback="").strip())


def storage_dir(install: Install) -> Path:
    """CouchPlay's player storage folder: ``[Players] StorageDir``, else the installation's default."""
    parser = _ini(install.config)
    configured = _value(parser, "Players", "StorageDir") if parser else ""
    return Path(configured) if configured.startswith("/") else install.players


def profile_players(install: Install, profile: str) -> list[str]:
    """The players of a saved CouchPlay profile, in seat order."""
    for path in sorted(install.profiles.glob("*.conf")):
        parser = _ini(path)
        if not parser or _value(parser, "General", "name") != profile:
            continue
        seats = []
        for section in parser.sections():
            number = section.removeprefix("Instance")
            player = _value(parser, section, "player") or _value(parser, section, "username")  # older profiles
            if section.startswith("Instance") and number.isascii() and number.isdigit() and player:
                seats.append((int(number), player))
        return [player for _, player in sorted(seats)]
    return []


def seat_prefixes(storage: Path, player: str, app_id: str) -> list[Path]:
    """The Wine prefixes of a game that belong to one player: those under the player's CouchPlay home.

    A prefix that resolves outside it (a link to the library shared with the host's Steam) is every player's, so
    writing one identity there would give all seats the same one.
    """
    home = (storage / player / "home").resolve()
    roots = (".local/share/Steam", ".steam/steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam", ".var/app/com.valvesoftware.Steam/.steam/steam")
    found = [
        *home.glob(f".couchplay/steam-libs/*/steamapps/compatdata/{app_id}/pfx"),
        *(home / root / f"steamapps/compatdata/{app_id}/pfx" for root in roots),
    ]
    return sorted({path.resolve() for path in found if path.is_dir() and path.resolve().is_relative_to(home)})


def couchplay_running() -> bool:
    """Whether a CouchPlay is already open. A second one only forwards its request to it and exits at once."""
    for comm in Path("/proc").glob("[0-9]*/comm"):
        with contextlib.suppress(OSError):
            if comm.read_text().strip() in ("couchplay", "couchplay-gamem"):  # comm is cut at 15 characters
                return True
    return False


def gbe_patched(app_id: str, home: Path | None = None) -> bool | None:
    """Whether the Steam game's ``steam_api`` DLL was replaced (``ludex patches`` keeps the original as ``.bak``).

    A DLL that equals its ``.bak`` was restored, so it counts as unpatched. None: the install was not found.
    """
    home = home or Path.home()
    roots = (".local/share/Steam", ".steam/steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam")
    libraries = [home / root for root in roots]
    for root in list(libraries):
        with contextlib.suppress(OSError):
            text = (root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
            libraries += [Path(path.replace("\\\\", "\\")) for path in re.findall(r'"path"\s+"([^"]+)"', text)]
    for library in libraries:
        try:
            manifest = (library / f"steamapps/appmanifest_{app_id}.acf").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        match = re.search(r'"installdir"\s+"([^"]+)"', manifest)
        if not match or "/" in match.group(1) or match.group(1) == "..":
            continue
        patched = False
        for folder, _, names in os.walk(library / "steamapps/common" / match.group(1)):
            for name in names:
                if name.lower() in ("steam_api.dll", "steam_api64.dll"):
                    dll = Path(folder, name)
                    backup = dll.with_name(name + ".bak")
                    with contextlib.suppress(OSError):
                        patched = patched or (backup.is_file() and not filecmp.cmp(dll, backup, shallow=False))
        return patched
    return None


def _report(message: str) -> None:
    print(message, flush=True)


async def _session(players: list[str], ids: dict[str, str], couchplay: list[str]) -> int:
    agent = asyncio.ensure_future(Agent(GbeBackend(), players, ids.__getitem__).serve())

    def stopped(task: asyncio.Future[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            print(f"LAN agent stopped: {task.exception()}", file=sys.stderr, flush=True)

    agent.add_done_callback(stopped)
    try:
        # Its own process group, so a stop signal sent to ours reaches CouchPlay once, through us: a second signal
        # makes CouchPlay quit without tearing its session down.
        process = await asyncio.create_subprocess_exec(*couchplay, start_new_session=True)
        for number in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(number, process.terminate)
        return await process.wait()
    finally:
        agent.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await agent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ludex-couchplay-lan", description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--app-id", required=True)
    parser.add_argument("couchplay", nargs=argparse.REMAINDER, help="after --: the CouchPlay command to run")
    args = parser.parse_args(argv)
    couchplay = args.couchplay[1:] if args.couchplay[:1] == ["--"] else args.couchplay
    if not (args.app_id.isascii() and args.app_id.isdigit()):
        parser.error("--app-id takes digits")
    if not couchplay:
        parser.error("the CouchPlay command is missing")
    install = install_for(couchplay)
    players = profile_players(install, args.profile)
    if not players:
        print(f"ludex-couchplay: CouchPlay profile '{args.profile}' not found or has no players", file=sys.stderr)
        return 2
    if couchplay_running():
        print("ludex-couchplay: CouchPlay is already open; close it first, or the LAN agent would stop as soon as it forwards the launch", file=sys.stderr)
        return 2
    storage = storage_dir(install)
    ids = {player: str(identity.steam_id(player)) for player in players}
    for player in players:
        prefixes = seat_prefixes(storage, player, args.app_id)
        if not prefixes:
            _report(f'{player}: no Wine prefix for app {args.app_id} yet; start the game once with "Play split-screen", then use LAN invites again')
        for prefix in prefixes:
            try:
                set_user(user_ini(prefix), player, int(ids[player]))
            except (OSError, ValueError) as error:
                _report(f"{player}: could not write the gbe identity: {error}")
            else:
                _report(f"{player}: gbe id {ids[player]} -> {user_ini(prefix)}")
    patched = gbe_patched(args.app_id)
    if patched is None:
        _report(f"warning: could not find the install of app {args.app_id}, so whether it runs gbe_fork is unknown")
    elif not patched:
        _report(f"warning: app {args.app_id} does not run gbe_fork, so LAN invites will find no players. Patch it first: ludex patches patch --directory <game folder> gbe_fork --app-id {args.app_id}")
    return asyncio.run(_session(players, ids, couchplay))
