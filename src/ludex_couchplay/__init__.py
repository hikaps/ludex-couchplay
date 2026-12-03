"""Offers "Play split-screen" on every game CouchPlay can start, through CouchPlay.

The same button for a Steam, Heroic, Epic or local game. With the ``profile`` setting it starts that saved
CouchPlay profile (its players, controllers and screens) with ``--game`` replacing the game of the players
whose launcher matches; without one it starts a quick session (``--quick N``: new default players,
controllers assigned automatically, nothing saved). A local game, one with no store launcher, only runs in a
quick session: CouchPlay starts its program once per player (``--quick N -- PROGRAM``). With a profile set,
"Quick split-screen" is also offered to skip the profile. CouchPlay is found as the ``couchplay-gamemode``
command, else as the Flatpak ``io.github.hikaps.couchplay``.
"""
from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from ludex.errors import LudexError
from ludex.plugins import ConfigField, GameAction, GameContext, Provider
from ludex.runners import resolve_runner

FLATPAK_ID = "io.github.hikaps.couchplay"


def _flatpak_installed(home: Path | None = None) -> bool:
    """Whether the Flatpak is installed for this user or the system (a directory check: no process is started)."""
    base = (home or Path.home()) / ".local/share/flatpak/app"
    return any((root / FLATPAK_ID).is_dir() for root in (base, Path("/var/lib/flatpak/app")))


def command() -> list[str] | None:
    """The argv that starts CouchPlay, before its options, or ``None`` when it is not installed."""
    native = shutil.which("couchplay-gamemode")
    if native:
        return [os.path.realpath(native)]
    flatpak = shutil.which("flatpak")
    if flatpak and _flatpak_installed():
        return [flatpak, "run", FLATPAK_ID]
    return None


def game_argument(store: str, store_id: str) -> str | None:
    """CouchPlay's ``--game`` value for a game, or ``None`` when its store is not one CouchPlay can start."""
    if store == "steam" and store_id.isascii() and store_id.isdigit() and int(store_id) > 0:
        return f"steam:{store_id}"
    if store == "heroic" and store_id:
        return f"heroic:sideload:{store_id}"
    if store == "epic" and store_id:  # ludex's own Epic launch also goes through Heroic's legendary runner
        return f"heroic:legendary:{store_id}"
    return None


PLAYERS = ("2", "3", "4")
# ludex puts this plugin's folder on sys.path only inside its own process, so the action hands it to the interpreter.
LAN_BOOT = "import sys; sys.path.insert(0, sys.argv.pop(1)); from ludex_couchplay.lan_session import main; sys.exit(main())"


def local_program(context: GameContext, game_id: str | None = None) -> tuple[list[str], list[str], Path] | None:
    """What ``--quick N`` needs to run a local game once per player: ``(options, program argv, folder)``.

    The game must have an executable set: a native one must be executable, a Windows one (``.exe``) needs a
    runner and ``umu-run``, as in Ludex's own launch. The prefix is left out: each player gets its own default prefix in its own home.
    A runner inside the home is mounted into each player's sandbox (``--mount``): it has a home of its own.
    ``game_id`` forces the umu ``GAMEID``, which names the prefix (``Games/umu/<GAMEID>`` in the player's home).
    """
    if not context.executable:
        return None
    exe = Path(context.executable)
    if not exe.is_absolute() and context.folder:
        exe = context.folder / exe
    if not exe.is_absolute() or not exe.is_file():
        return None
    if not context.runner and (exe.suffix.lower() == ".exe" or not os.access(exe, os.X_OK)):
        return None  # a Windows program needs a runner; a native one must be executable
    env = {k: v for k, v in context.env.items() if k != "WINEPREFIX"}
    program = [str(exe)]
    mounts: list[str] = []
    if context.runner:
        umu = shutil.which("umu-run")
        try:
            runner = resolve_runner(context.runner).path
        except LudexError:
            return None
        env["PROTONPATH"] = str(runner)
        if runner.resolve().is_relative_to(Path.home().resolve()):  # /home may be a link to /var/home
            mounts = ["--mount", str(runner)]
        if umu is None:
            return None
        env["GAMEID"] = game_id or env.get("GAMEID", "umu-0")
        program = [os.path.realpath(umu), *program]
    return [*mounts, *(part for k, v in env.items() for part in ("--env", f"{k}={v}"))], [*program, *context.args], exe.parent


def actions(store: str, store_id: str, settings: Mapping[str, str], context: GameContext) -> Sequence[GameAction]:
    start = command()
    game = game_argument(store, str(store_id))
    if start is None:
        return []
    profile = settings.get("profile", "").strip()
    profile = profile if profile and not profile.startswith("-") and "\0" not in profile else ""
    players = settings.get("players", PLAYERS[0])
    quick: list[str] | None = None
    if players in PLAYERS:
        if game:
            quick = [*start, "--quick", players, "--game", game]
        elif (local := local_program(context)) is not None:
            options, program, folder = local
            quick = [*start, "--quick", players, *options, "--cwd", str(folder), "--", *program]
    found = []
    if game and profile:
        found.append(GameAction("split-screen", "Play split-screen", [*start, "--profile", profile, "--start", "--game", game]))
    elif quick:
        found.append(GameAction("split-screen", "Play split-screen", quick))
    if game and store == "steam" and settings.get("lan") == "yes":
        boot = [sys.executable, "-P", "-c", LAN_BOOT, str(Path(__file__).resolve().parents[1])]
        where = [f"--game-dir={context.folder}"] if context.folder else []
        # A game patched with gbe_fork needs no Steam: run its program in each seat of a quick session, as a local
        # game. Without a program set, start Steam in the seats of the profile (they must be signed in).
        if players in PLAYERS and (local := local_program(context, f"umu-{store_id}")) is not None:
            options, program, folder = local
            found.append(GameAction(
                "split-screen-lan", "Play split-screen with LAN invites",
                [*boot, "--players", players, "--app-id", str(store_id), *where, "--",
                 *start, "--quick", players, "--exit-after-session", *options, "--cwd", str(folder), "--", *program],
            ))
        elif profile:
            found.append(GameAction(
                "split-screen-lan", "Play split-screen with LAN invites",
                [*boot, "--profile", profile, "--app-id", str(store_id), *where, "--",
                 *start, "--profile", profile, "--start", "--exit-after-session", "--game", game],
            ))
    elif store == "epic" and settings.get("lan") == "yes" and context.folder and players in PLAYERS:
        # An Epic game patched with Nemirtingas' emulator: its program runs in each seat of a quick session, with the game's
        # folder as a private overlay per seat, so each seat's emulator keeps its own identity (needs CouchPlay's --mount PATH:overlay).
        if (local := local_program(context, f"umu-{store_id}")) is not None:
            options, program, folder = local
            found.append(GameAction(
                "split-screen-epic", "Play split-screen with separate Epic players",
                [sys.executable, "-P", "-c", LAN_BOOT, str(Path(__file__).resolve().parents[1]),
                 "--emulator", "epic", "--players", players, f"--game-dir={context.folder}", "--",
                 *start, "--quick", players, "--exit-after-session", "--mount", f"{context.folder}:overlay",
                 *options, "--cwd", str(folder), "--", *program],
            ))
    if game and profile and quick:
        found.append(GameAction("quick", f"Quick split-screen ({players} players)", quick))
    return found


PLUGIN = Provider(
    name="couchplay",
    help="Play a game in split-screen with CouchPlay",
    config_fields=(),
    settings=(
        ConfigField("profile", "CouchPlay profile for \"Play split-screen\" on Steam, Heroic and Epic games (leave empty for a quick session)", optional=True),
        ConfigField("players", "Players in a quick session", optional=True, kind="choice", choices=PLAYERS),
        ConfigField("lan", "Also offer a LAN split-screen action: invites for Steam games (gbe_fork) and separate players for Epic games (Nemirtingas), run from the game's program", optional=True, kind="yes_no"),
    ),
    actions=actions,
)
