# ludex-couchplay

A [ludex](https://github.com/hikaps/ludex) plugin that adds **Play split-screen** to every game CouchPlay can start (Steam, Heroic, Epic and local games), started through [CouchPlay](https://github.com/hikaps/couchplay).

It adds the same button to a game's page in `ludex gui` and the commands `ludex action GAME couchplay:split-screen` (and `couchplay:quick`). It needs a CouchPlay with `--game`, `--quick` and `--quick … -- PROGRAM` and `--mount` (hikaps/couchplay#181, #182, #202 and #203).

- **Play split-screen**: on every game. With a profile set (`couchplay.profile`) and a Steam, Heroic or Epic game, CouchPlay starts that saved profile with this game replacing the game of the players who use the game's launcher; the profile itself is not changed. Without a profile it starts a quick session: N players (2 to 4) named `player1`..`playerN` (created if missing), controllers assigned automatically, default layout and display. Nothing is saved.
- **Local games** (no store launcher) always start in a quick session: CouchPlay runs the game's program once per player. The game needs an executable set in ludex (`ludex game set GAME --exe FILE`). A Windows game also needs its runner and `umu-run`, as for a normal launch, and each player gets its own Wine prefix in its own home (the prefix ludex uses for a normal launch is not passed on). A runner inside your home is mounted into each player's sandbox with `--mount` (hikaps/couchplay#203).
- **Quick split-screen (N players)**: with a profile set, also offered on Steam, Heroic and Epic games to skip the profile.
- **Play split-screen with LAN invites**: opt-in (`ludex config couchplay.lan yes`), Steam games only. Gives each seat its own gbe_fork identity in its Wine prefix and runs the [`ludex_couchplay.lan` agent](LAN.md) for the length of the session. With the game's executable (and runner) set in Ludex (`ludex game set GAME --exe … --runner …`) it starts a quick session of `players` seats that each run the program through `umu-run`, with no Steam client or sign-in (the seats are `player1..N`, their prefix `Games/umu/umu-APPID`). Without an executable it starts the profile, whose seats must be signed in to Steam (`--exit-after-session`). The game must already run with gbe_fork (`ludex patches patch … gbe_fork --app-id APPID`, from the separate [ludex-patches](https://github.com/hikaps/ludex-patches) plugin); this plugin never patches, and warns at the start when the game's `steam_api` DLL still equals the original, or when a `steam_settings/configs.user.ini` in the game folder would give every seat the same identity. A seat with no prefix yet gets its identity the next time, after the game has started once. CouchPlay must not already be open: a second launch is only forwarded to the open one, so the action refuses to start. The controller overlay is not started: it needs a CouchPlay with `pad capture`.
- **Play split-screen with separate Epic players**: the same opt-in (`couchplay.lan`), Epic games with the game's executable and runner set in Ludex. The game must run with Nemirtingas' emulator (`ludex patches patch … nemirtingas_epic`, from [ludex-patches](https://github.com/hikaps/ludex-patches)). The emulator keeps its identity in a `nepice_settings` folder inside the game's folder, which every seat would share, so the action starts a quick session with `--mount GAMEFOLDER:overlay` (a private layer per seat; needs a CouchPlay with that option, [hikaps/couchplay#208](https://github.com/hikaps/couchplay/pull/208)) and writes each seat's own `NemirtingasEpicEmu.json` into its layer. Whether the seats then find each other in the game is not verified, and the invite overlay has no Epic backend yet.

## Install

```sh
ludex plugin add ludex-couchplay        # runs with your permissions
ludex config couchplay.players 3                    # players in a quick session (2, 3 or 4; default 2)
ludex config couchplay.profile "My profile"         # optional: use this saved profile on Steam, Heroic and Epic games
```

The profile is the name of a saved CouchPlay profile (its players, controllers and screens).

A player whose launcher is "None (choose when starting)" in the profile (hikaps/couchplay#183) gets the launcher of the game you start, so one profile serves Steam and Heroic games. A player with a fixed launcher only gets games from that launcher; if no player matches, CouchPlay refuses to start.

CouchPlay is found as the `couchplay-gamemode` command, else as the Flatpak `io.github.hikaps.couchplay`.

| ludex store | CouchPlay `--game` |
| --- | --- |
| `steam` | `steam:APPID` |
| `heroic` (sideloads) | `heroic:sideload:APPNAME` |
| `epic` | `heroic:legendary:APPNAME` |

Needs ludex 0.67.0 or later (plugin `actions` with the game `context`).

## Develop

```sh
uv venv && uv pip install -e ".[test]" /path/to/ludex/packages/core
.venv/bin/python -m pytest
```

## License

GPL-3.0-or-later.
