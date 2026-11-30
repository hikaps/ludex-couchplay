"""gbe_fork's per-user identity file: the name and Steam id a game announces on the LAN."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

SECTION = "[user::general]"
KEYS = ("account_name", "account_steamid")


def user_ini(pfx: Path) -> Path:
    """``configs.user.ini`` inside a Wine prefix (gbe reads it from the user's roaming AppData)."""
    return pfx / "drive_c/users/steamuser/AppData/Roaming/GSE Saves/settings/configs.user.ini"


def set_user(path: Path, name: str, steam_id: int) -> None:
    """Set ``account_name`` and ``account_steamid`` in ``[user::general]``, keeping every other line.

    gbe reads the file with a case-insensitive ini parser where the last assignment wins, so earlier assignments
    of these keys are removed whatever their case.
    """
    if not name or any(c in name for c in "\r\n="):
        raise ValueError(f"{name!r} cannot be a gbe account name")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    if not any(line.strip().lower() == SECTION for line in lines):
        lines.append(SECTION)
    out: list[str] = []
    ours = False
    first = True
    for line in lines:
        text = line.strip().lower()
        if text.startswith("["):
            ours = text == SECTION
        elif ours and line.partition("=")[0].strip().lower() in KEYS:
            continue
        out.append(line)
        if ours and text == SECTION and first:
            out += [f"account_name={name}", f"account_steamid={steam_id}"]
            first = False
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write("\n".join(out) + "\n")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
