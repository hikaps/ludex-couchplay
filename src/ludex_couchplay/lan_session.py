"""Runs a CouchPlay session whose seats are different LAN players: gives each seat its own emulator identity and,
for gbe_fork (Steam) games, runs the ``ludex_couchplay.lan`` agent next to the session. It stops the agent when
CouchPlay exits.

Started by the "Play split-screen with LAN invites" and "...with separate Epic players" actions (see
``ludex_couchplay.actions``).
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
import contextlib
import fcntl
import filecmp
import os
import re
import signal
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ludex_couchplay.lan import identity
from ludex_couchplay.lan.agent import Agent
from ludex_couchplay.lan.backends.gbe.peer import GbeBackend
from ludex_couchplay.lan.backends.gbe.settings import set_user, user_ini
from ludex_couchplay.lan.backends.nemirtingas import settings as epic

FLATPAK_ID = "io.github.hikaps.couchplay"
COUCHPLAY_COMMS = ("couchplay", "couchplay-gamem")  # /proc comm is cut at 15 characters


@dataclass(frozen=True)
class Install:
    """Where one CouchPlay installation keeps its settings, profiles and (by default) its players."""

    config: Path  # couchplayrc
    data: Path  # holds profiles/
    players: Path  # the player storage used when couchplayrc sets no StorageDir

    @property
    def profiles(self) -> Path:
        return self.data / "profiles"


def _xdg(variable: str, default: Path) -> Path:
    value = os.environ.get(variable, "")
    return Path(value) if value.startswith("/") else default


def install_for(couchplay: list[str], home: Path | None = None) -> Install:
    """The installation a CouchPlay command starts: the Flatpak when it is run through ``flatpak``, else a native one."""
    home = home or Path.home()
    if Path(couchplay[0]).name == "flatpak":
        app = home / ".var/app" / FLATPAK_ID
        data = app / "data/hikaps/CouchPlay"
        return Install(app / "config/couchplayrc", data, data / "players")
    return Install(
        _xdg("XDG_CONFIG_HOME", home / ".config") / "couchplayrc",
        _xdg("XDG_DATA_HOME", home / ".local/share") / "hikaps/CouchPlay",
        home / ".local/share/couchplay/players",  # CouchPlay's fixed native default
    )


_ESCAPES = {"s": " ", "t": "\t", "n": "\n", "r": "\r", "\\": "\\"}
_GROUP = re.compile(r"(\[\$[a-z]+\])+(?=\s*$)", re.IGNORECASE)  # KConfig's [$i] after a group header
_KEY = re.compile(r"(\[\$[a-z]+\])+(?=\s*=)", re.IGNORECASE)  # ... and before a key's "="


def _unlock(text: str) -> str:
    """Drop KConfig's ``[$i]`` modifiers from headers and keys; a value keeps its brackets."""
    out = []
    for line in text.splitlines():
        if line.startswith("["):
            line = _GROUP.sub("", line)
        else:
            key, equals, value = line.partition("=")
            line = _KEY.sub("", key + equals) + value
        out.append(line)
    return "\n".join(out)


def _ini(path: Path) -> configparser.ConfigParser | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]  # Qt keys are case-sensitive
    try:
        parser.read_string(_unlock(path.read_text(encoding="utf-8")))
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


def _safe_name(player: str) -> bool:
    return player not in ("", ".", "..") and "/" not in player and "\0" not in player


def profile_players(install: Install, profile: str) -> list[str]:
    """The players of a saved CouchPlay profile, in seat order.

    CouchPlay opens ``<profile>.conf`` itself and reads its ``instanceCount`` (default 2) seats ``Instance0``...
    """
    if not _safe_name(profile):
        return []
    parser = _ini(install.profiles / f"{profile}.conf")
    if parser:
        count = _value(parser, "General", "instanceCount")
        seats = range(int(count) if count.isascii() and count.isdigit() else 2)
        players = [_value(parser, f"Instance{n}", "player") or _value(parser, f"Instance{n}", "username") for n in seats]  # username: older profiles
        return [player for player in players if _safe_name(player)]
    return []


def seat_prefixes(storage: Path, player: str, app_id: str) -> list[Path]:
    """The Wine prefixes of a game that belong to one player: those under the player's CouchPlay home.

    Either the prefix of a game run through ``umu-run`` (``Games/umu/umu-<id>``) or one of Steam's ``compatdata``.

    A prefix that resolves outside it (a link to the library shared with the host's Steam) is every player's, so
    writing one identity there would give all seats the same one.
    """
    home = (storage / player / "home").resolve()
    roots = (".local/share/Steam", ".steam/steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam", ".var/app/com.valvesoftware.Steam/.steam/steam")
    found = [
        home / f"Games/umu/umu-{app_id}",  # the prefix umu-run makes for GAMEID umu-<id>, a game run without Steam
        *home.glob(f".couchplay/steam-libs/*/steamapps/compatdata/{app_id}/pfx"),
        *(home / root / f"steamapps/compatdata/{app_id}/pfx" for root in roots),
    ]
    return sorted({path.resolve() for path in found if path.is_dir() and path.resolve().is_relative_to(home)})


def _processes() -> Iterator[tuple[int, int, str, int]]:
    """``(pid, parent pid, comm, owner uid)`` of every process."""
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError, ValueError, IndexError):
            text = stat.read_text()
            comm = text[text.index("(") + 1 : text.rindex(")")]
            yield int(stat.parent.name), int(text[text.rindex(")") + 2 :].split()[1]), comm, stat.stat().st_uid


def couchplay_running() -> bool:
    """Whether this user already has a CouchPlay open. A second one only forwards its request to it and exits at once."""
    return any(comm in COUCHPLAY_COMMS and uid == os.getuid() for _, _, comm, uid in _processes())


def _descendants(pid: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for child, parent, _, _ in _processes():
        children.setdefault(parent, []).append(child)
    found, queue = [], [pid]
    while queue:
        for child in children.get(queue.pop(), []):
            found.append(child)
            queue.append(child)
    return found


def stop_couchplay(launcher: asyncio.subprocess.Process) -> None:
    """Ask CouchPlay itself to end. Its launcher (``bwrap`` under Flatpak, a shell script in Game Mode) would
    not pass a signal on, and ending only the launcher leaves the session running."""
    comms = {pid for pid, _, comm, _ in _processes() if comm in COUCHPLAY_COMMS}
    targets = [pid for pid in _descendants(launcher.pid) if pid in comms]
    for pid in targets:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    if not targets:
        with contextlib.suppress(ProcessLookupError):
            launcher.terminate()


@contextlib.contextmanager
def launch_lock() -> Iterator[bool]:
    """One LAN launch at a time per user: two could both see no CouchPlay, and the loser would end the agent."""
    path = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / f"ludex-couchplay-lan-{os.getuid()}.lock"
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def gbe_patched(folder: Path | None) -> bool | None:
    """Whether the game's ``steam_api`` DLL was replaced (``ludex patches`` keeps the original as ``.bak``, other
    tools as ``<name>_o.dll``).

    A DLL that equals its backup was restored, so it counts as unpatched. None: the game's folder is unknown.
    """
    if folder is None:
        return None
    patched = False
    for directory, _, names in os.walk(folder):
        for name in names:
            if name.lower() in ("steam_api.dll", "steam_api64.dll"):
                dll = Path(directory, name)
                for backup in (dll.with_name(name + ".bak"), dll.with_name(dll.stem + "_o.dll")):
                    with contextlib.suppress(OSError):
                        patched = patched or (backup.is_file() and not filecmp.cmp(dll, backup, shallow=False))
    return patched


def shared_identity(folder: Path | None) -> Path | None:
    """A ``steam_settings/configs.user.ini`` in the game's folder: gbe reads it before the seat's own identity, so
    every seat would announce the same player."""
    if folder is not None:
        for directory, _, names in os.walk(folder):
            if Path(directory).name == "steam_settings" and "configs.user.ini" in names:
                return Path(directory, "configs.user.ini")
    return None


def _report(message: str) -> None:
    print(message, flush=True)


async def _session(players: list[str], ids: dict[str, str], couchplay: list[str], serve: bool = True) -> int:
    """Run CouchPlay; with ``serve`` the LAN agent runs next to it (only the gbe backend has one)."""
    agent = asyncio.ensure_future(Agent(GbeBackend(), players, ids.__getitem__).serve()) if serve else None

    def stopped(task: asyncio.Future[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            print(f"LAN agent stopped: {task.exception()}", file=sys.stderr, flush=True)

    if agent is not None:
        agent.add_done_callback(stopped)
    started: list[asyncio.subprocess.Process] = []
    early: list[bool] = []

    def stop() -> None:
        if started:
            stop_couchplay(started[0])
        else:
            early.append(True)  # asked to stop while CouchPlay was still being spawned

    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(number, stop)
        # Its own process group, so a stop signal sent to ours does not also reach it directly.
        process = await asyncio.create_subprocess_exec(*couchplay, start_new_session=True)
        started.append(process)
        if early:
            stop_couchplay(process)
        return await process.wait()
    finally:
        if agent is not None:
            agent.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await agent


def _seed_epic(storage: Path, players: list[str], game: Path) -> bool:
    """Give each seat its own ``NemirtingasEpicEmu.json`` in its private overlay layer of the game's folder.

    False when a seat could not get one (or the game has no EOS DLL to take it): every seat would then be the same player.
    """
    if not epic.patched(game):
        _report(f'warning: {game} does not run the Epic emulator, so the seats will not find each other. Patch it first: ludex patches patch --directory "{game}" nemirtingas_epic')
    folders = epic.emulator_folders(game)
    if not folders:
        _report(f"{game} has no EOSSDK-Win64/Win32-Shipping.dll, so there is no emulator identity to give the seats")
        return False
    done = True
    for player in players:
        epic_id, product_id = epic.epic_ids(player)
        root = storage / player
        upper = epic.layer_upper(storage, player, str(game))
        for folder in folders:
            target = upper / folder / epic.FOLDER / epic.FILE
            if epic.has_link(root, target.parent):
                _report(f"{player}: skipped {target}: a folder on its way is a symlink")
                done = False
                continue
            try:
                epic.set_user(target, player, epic_id, product_id, seed=game / folder / epic.FOLDER / epic.FILE)
            except (OSError, ValueError) as error:
                _report(f"{player}: could not write the Epic identity: {error}")
                done = False
            else:
                _report(f"{player}: Epic id {epic_id} -> {target}")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ludex-couchplay-lan", description=__doc__)
    seats = parser.add_mutually_exclusive_group(required=True)
    seats.add_argument("--profile", help="the seats of this saved CouchPlay profile")
    seats.add_argument("--players", type=int, choices=range(2, 5), help="the seats of a quick session: player1..playerN")
    parser.add_argument("--emulator", choices=("gbe", "epic"), default="gbe", help="gbe: a Steam game with gbe_fork; epic: an Epic game with Nemirtingas' emulator")
    parser.add_argument("--app-id", help="gbe: the Steam app id")
    parser.add_argument("--game-dir", type=Path, help="the folder the game is installed in, as Ludex reports it (epic: also the folder CouchPlay overlays)")
    parser.add_argument("couchplay", nargs=argparse.REMAINDER, help="after --: the CouchPlay command to run")
    args = parser.parse_args(argv)
    couchplay = args.couchplay[1:] if args.couchplay[:1] == ["--"] else args.couchplay
    if args.emulator == "epic":
        if not args.players or args.game_dir is None:
            parser.error("--emulator epic needs --players and --game-dir")
    elif not (args.app_id and args.app_id.isascii() and args.app_id.isdigit()):
        parser.error("--app-id takes digits")
    if not couchplay:
        parser.error("the CouchPlay command is missing")
    install = install_for(couchplay)
    players = [f"player{n}" for n in range(1, args.players + 1)] if args.players else profile_players(install, args.profile)
    if not players:
        print(f"ludex-couchplay: CouchPlay profile '{args.profile}' not found or has no players", file=sys.stderr)
        return 2
    with launch_lock() as free:
        if not free:
            print("ludex-couchplay: another LAN launch is in progress", file=sys.stderr)
            return 2
        if couchplay_running():
            print("ludex-couchplay: CouchPlay is already open; close it first, or the LAN agent would stop as soon as it forwards the launch", file=sys.stderr)
            return 2
        storage = storage_dir(install)
        if args.emulator == "epic":
            if not _seed_epic(storage, players, args.game_dir):
                return 2
            return asyncio.run(_session(players, {}, couchplay, serve=False))
        ids = {player: str(identity.steam_id(player)) for player in players}
        for player in players:
            prefixes = seat_prefixes(storage, player, args.app_id)
            if not prefixes:
                _report(f'{player}: no Wine prefix for app {args.app_id} yet; start the game once with "Play split-screen", then use LAN invites again')
            for prefix in prefixes:
                ini = user_ini(prefix)
                if not ini.parent.resolve().is_relative_to(prefix):
                    _report(f"{player}: skipped {ini}: it leaves the player's prefix")
                    continue
                try:
                    set_user(ini, player, int(ids[player]))
                except (OSError, ValueError) as error:
                    _report(f"{player}: could not write the gbe identity: {error}")
                else:
                    _report(f"{player}: gbe id {ids[player]} -> {ini}")
        patched = gbe_patched(args.game_dir)
        if patched is None:
            _report(f"warning: Ludex did not report where app {args.app_id} is installed, so whether it runs gbe_fork is unknown")
        elif not patched:
            _report(f'warning: app {args.app_id} does not run gbe_fork, so LAN invites will find no players. Patch it first: ludex patches patch --directory "{args.game_dir}" gbe_fork --app-id {args.app_id}')
        if (shared := shared_identity(args.game_dir)) is not None:
            _report(f"warning: {shared} overrides the seats' identities, so every seat would be the same player. Rename or delete it")
        return asyncio.run(_session(players, ids, couchplay))
