# LAN invites (`ludex_couchplay.lan`)

Companion to [ludex](https://github.com/hikaps/ludex) for LAN co-op of Windows games under Proton, on one PC or
several. A small **agent** watches the LAN for players and routes invites; a controller **overlay** shows the accept
prompt and a peer picker in the player's own [CouchPlay](https://github.com/hikaps/couchplay) pane.

```text
game (gbe_fork steam_api.dll) <-- UDP/TCP 47584-47593 --> agent <-- TCP 47600 --> agents on other PCs
                                                           ^ control socket
                                                        overlay (LB+RB+Y)
```

## Backends

A backend turns "which players exist, which session each has joined" into `Presence` records and delivers an invite
into a game (`backends/__init__.py`). One backend serves a whole family of games.

| backend | games | state |
| --- | --- | --- |
| `gbe` | Steamworks games, via the pinned [gbe_fork](https://github.com/Detanup01/gbe_fork) `steam_api(64).dll` | works |

An invite is only handed to the game after the player accepts in the overlay.

### gbe

couchplay-lan does not patch or launch games. `ludex patches` comes from the separate
[ludex-patches](https://github.com/hikaps/ludex-patches) plugin (`ludex plugin add ludex-patches`). A game takes part
once it runs with gbe_fork's `steam_api(64).dll`:

```sh
ludex patches patch --directory "<game dir>" gbe_fork --app-id 49520    # ludex-patches: pinned gbe_fork, restorable
```

The agent matches each local player to the Steam id that player's game announces, so each player's game needs a known
id. gbe reads it from `configs.user.ini` in the Wine prefix, `drive_c/users/steamuser/AppData/Roaming/GSE Saves/settings/`
(one prefix per player, so players sharing a game folder keep their own id), or from the game's `steam_settings` folder:

```ini
[user::general]
account_name=Player 1
account_steamid=76561198000000001
```

A `configs.user.ini` in the game's own `steam_settings` folder is read first and is the same for every seat, so the
seats would announce one player. `couchplay-lan` warns when it finds one; rename or delete it (some repacks ship it).

The game runs through Proton, which can fail on its own: with GE-Proton's newer DXVK, Direct3D 9 games such as
Borderlands 2 and Don't Starve Together abort at start (`_wassert … sm3_parser.h` in the Proton log). Setting
`PROTON_USE_WINED3D=1` in the game's env (`ludex game set GAME --env PROTON_USE_WINED3D=1`) or an older runner avoids it.

Without it gbe makes up a random id and the agent cannot tell which player the game belongs to. ludex-couchplay's
"Play split-screen with LAN invites" writes it into each CouchPlay seat's prefix (see the README); standalone, write it
yourself. Games on an
old Steamworks SDK may also need a `steam_interfaces.txt`, which ludex-patches does not write (`[INFERENCE]`: Pummel
Party works without it, BL2 was not tried without).

Launching is not this tool's job: start each player's game however you like (ludex, `umu-run` with one `WINEPREFIX`
per player, or [ludex-couchplay](https://github.com/hikaps/ludex-couchplay) for split-screen). Players on different PCs
need only a shared network, such as a LAN or a VPN that passes UDP broadcast (gbe finds peers by broadcast).

The agent is another gbe peer. Players are listed as soon as their game announces itself, by Steam id until the game
sends its name. A game sends its name, app id and lobby when it creates or leaves a lobby, so **an invite can only be
sent once the inviter's game has a lobby or a joinable `connect` session** (host or open one first); the picker says so
otherwise. The invited player only needs to be running the same game.

### Agent

The commands live in the `ludex-couchplay` package, which imports `ludex` (the host, `ludex-core`) on load, so install that next to it (`pip install . ludex-core`); they need no running ludex.

```sh
couchplay-lan agent --player "Player 1=76561198000000001" --player "Player 2=76561198000000002"
```

One control socket per local player. `STEAMID` is that player's `account_steamid`; without `=STEAMID` the agent derives
an id from the name and this machine's id, which only helps when the same derivation wrote the player's ini.

Run one agent per PC. Agents find each other over the gbe announces and talk on TCP 47600.

Firewall: allow UDP and TCP 47584-47593 (gbe) and TCP 47600 (agents).

## Invite overlay

`couchplay-lan-overlay` lets one CouchPlay player answer invites and invite other players with the controller alone.
It shows its notices and lists in that player's pane.

The overlay waits for the player to hold LB + RB + Y for about 600 ms. CouchPlay then hands that player's pad to
the overlay (`couchplay pad capture --wait-chord`), so the game sees no input. What the hold opens:

- **An invite is pending** (a notice names the sender): A accepts, B declines.
- **No invite is pending**: a list of the players on the LAN. D-pad up/down moves, A invites the highlighted
  player, B closes. Players already in the game are marked and cannot be invited. The list says so when the game has
  nothing to invite to yet (start the game and host first).
- An invite that arrives while the list is open takes over the screen.

Doing nothing for 20 s gives the pad back; a pending invite stays pending.

```sh
couchplay-lan-overlay --player "Player 2" --pane 1920,0,1920,1080
```

- `--player`: the CouchPlay player name whose controller answers. It also selects the agent's control socket.
- `--pane`: `X,Y,WIDTH,HEIGHT` of that player's pane (default: asked of `couchplay pad panes`). The overlay is placed
  in its top-left corner with a KWin script, so it needs KDE Plasma.
- `--control-dir`: the agent's control directory for that player (default: `$XDG_RUNTIME_DIR/couchplay-lan/<player>`;
  `LUDEX_LAN_CONTROL_DIR` sets a base folder in which each player gets its own `<player>` folder).
- `--couchplay`: command that runs CouchPlay. Default: `couchplay`, else `flatpak run --die-with-parent
  io.github.hikaps.couchplay`.

Requires a CouchPlay with `pad capture` (not released yet). Run one overlay per player. Without `--pane` the pane is
asked of CouchPlay (`pad panes`); pass it by hand when that is unavailable.

## Epic games (Nemirtingas)

Only the identity part exists: "Play split-screen with separate Epic players" (`couchplay.lan yes`). Nemirtingas'
emulator (`ludex patches patch … nemirtingas_epic`, v1.19.0) keeps its ids and name in
`nepice_settings/NemirtingasEpicEmu.json`, in the game's folder next to `EOSSDK-*-Shipping.dll`. Every seat runs
the same folder, so every seat would be the same player. The action runs the game's program in a quick session with
`--mount GAMEFOLDER:overlay` (a private writable layer per seat, the folder itself untouched; needs a CouchPlay with
that option) and, before the start, writes each seat's `EpicId`, `ProductUserId` and `UserName` into the seat's
layer (`<storage>/<player>/layers/<first 16 hex of sha256 of the cleaned game folder path>/upper/…`), seeded from the game's own file.

There is no agent for Epic yet: the emulator's wire protocol has not been decoded, so the invite overlay cannot send or
receive Epic invites. Whether the seats find each other through the game's own lobby or browse screens depends on the
game and has not been verified.

## Development

```sh
uv venv && uv pip install -e ".[test]" /path/to/ludex/packages/core
.venv/bin/python -m pytest
```

The state machine (`flow.py`), the control-socket client (`control.py`), the agent and the gbe wire codec are tested
without Qt or a game. The overlay needs PySide6: from a checkout, `pip install ".[overlay]"` (the agent alone, `pip install . ludex-core`, needs no Qt).
