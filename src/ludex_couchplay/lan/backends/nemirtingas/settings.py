"""Nemirtingas' Epic emulator identity: the ids and name a game announces, kept in ``NemirtingasEpicEmu.json``.

The emulator keeps that file in a ``nepice_settings`` folder next to the game's ``EOSSDK-*-Shipping.dll``, so every
seat of a session would read the same one. A seat gets its own by running the game's folder as a CouchPlay
``--mount FOLDER:overlay``: the file is written into that player's private layer, and the folder itself stays as it is.
"""

from __future__ import annotations

import contextlib
import filecmp
import hashlib
import json
import os
import posixpath
import stat
import tempfile
from pathlib import Path

from ludex_couchplay.lan import identity

FOLDER = "nepice_settings"
FILE = "NemirtingasEpicEmu.json"
DLLS = ("EOSSDK-Win64-Shipping.dll", "EOSSDK-Win32-Shipping.dll")


def epic_ids(player: str) -> tuple[str, str]:
    """A stable ``(EpicId, ProductUserId)`` for one player on this machine: 32 hex digits each, as the emulator makes."""
    def digest(role: str) -> str:
        return hashlib.sha256(f"{identity.machine_id()}:{player}:{role}".encode()).hexdigest()[:32]

    return digest("epic"), digest("product")


def layer_upper(storage: Path, player: str, source: str) -> Path:
    """Where CouchPlay keeps a player's writes to the overlay of ``source``: ``<player>/layers/<hash>/upper``.

    The hash is that of the cleaned path, as ``PlayerStore::layerDir`` makes it (Qt also folds a leading ``//``).
    """
    key = hashlib.sha256(("/" + posixpath.normpath(source).lstrip("/")).encode()).hexdigest()[:16]
    return storage / player / "layers" / key / "upper"


def has_link(base: Path, path: Path) -> bool:
    """Whether ``base`` or a folder from it down to ``path`` is a symlink. A game running in a seat can plant one in
    its layer, and a write through it would land wherever it points."""
    current = base
    if current.is_symlink():
        return True
    for part in path.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def emulator_folders(game: Path) -> list[Path]:
    """The folders of the game that hold an emulator DLL, relative to the game's folder."""
    found = []
    for directory, _, names in os.walk(game):
        if any(name in DLLS for name in names):
            found.append(Path(directory).relative_to(game))
    return sorted(found)


def patched(game: Path | None) -> bool | None:
    """Whether the game's EOS DLL was replaced (``ludex patches`` keeps the original as ``.bak``).

    A DLL equal to its backup was restored, so it counts as unpatched. None: the game's folder is unknown.
    """
    if game is None:
        return None
    for directory, _, names in os.walk(game):
        for name in names:
            dll, backup = Path(directory, name), Path(directory, name + ".bak")
            if name in DLLS and not dll.is_symlink() and dll.is_file() and not backup.is_symlink() and backup.is_file():
                with contextlib.suppress(OSError):
                    if not filecmp.cmp(dll, backup, shallow=False):
                        return True
    return False


def _read(path: Path) -> dict | None:
    """The settings in ``path``; None when it does not exist."""
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), encoding="utf-8") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise OSError(f"{path} is not a regular file")
            data = json.load(file)
    except FileNotFoundError:
        return None
    return data if isinstance(data, dict) else {}


def set_user(path: Path, name: str, epic_id: str, product_id: str, seed: Path | None = None) -> None:
    """Set the user of ``path``, keeping every other setting.

    A file that does not exist yet starts from ``seed`` (the game's own, if it has run) or from nothing: the emulator
    fills in what is missing.
    """
    data = _read(path)
    if data is None:  # only a file that does not exist yet starts from the game's own
        data = (_read(seed) if seed is not None else None) or {}
    emu = data.setdefault("EOSEmu", {})
    if not isinstance(emu, dict):
        emu = data["EOSEmu"] = {}
    user = emu.setdefault("User", {})
    if not isinstance(user, dict):
        user = emu["User"] = {}
    user.update({"EpicId": epic_id, "ProductUserId": product_id, "UserName": name})
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.write("\n")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
