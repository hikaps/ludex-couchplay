"""gbe_fork's per-user identity file: the name and Steam id a game announces on the LAN."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

SECTION = "user::general"
KEYS = ("account_name", "account_steamid")


def user_ini(pfx: Path) -> Path:
    """``configs.user.ini`` inside a Wine prefix (gbe reads it from the user's roaming AppData)."""
    return pfx / "drive_c/users/steamuser/AppData/Roaming/GSE Saves/settings/configs.user.ini"


def _section(line: str) -> str | None:
    """The lower-cased name of a ``[section]`` line, or None. Like gbe's ini parser: space inside the brackets and
    text after the closing one are ignored."""
    text = line.strip()
    if not text.startswith("[") or "]" not in text:
        return None
    return text[1 : text.index("]")].strip().lower()


def set_user(path: Path, name: str, steam_id: int) -> None:
    """Set ``account_name`` and ``account_steamid`` in ``[user::general]``, keeping every other line.

    gbe reads the file with a case-insensitive ini parser where the last assignment wins, so earlier assignments
    of these keys are removed whatever their case.
    """
    if not name or any(c in name for c in "\r\n="):
        raise ValueError(f"{name!r} cannot be a gbe account name")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), encoding="utf-8", newline="") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise OSError(f"{path} is not a regular file")
            text = file.read()
        lines = text.replace("\r\n", "\n").split("\n")
        if lines[-1] == "":
            lines.pop()
    except FileNotFoundError:
        lines = []
    if not any(_section(line) == SECTION for line in lines):
        lines.append(f"[{SECTION}]")
    out: list[str] = []
    ours = False
    first = True
    for line in lines:
        section = _section(line)
        if section is not None:
            ours = section == SECTION
        elif ours and line.partition("=")[0].strip().lower() in KEYS:
            continue
        out.append(line)
        if ours and section is not None and first:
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
