"""Client for the per-player control socket of the couchplay-lan agent.

The host listens on ``<control dir>/run-<pid>.sock``. One request is one newline-terminated line and gets one
reply line. A dead host leaves its socket file behind, so the newest sockets are tried first and refused ones
skipped.
"""

from __future__ import annotations

import json
import re
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path

PEER_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
MAX_REPLY = 64 * 1024
READ_ONLY = ("invites", "peers")


class ControlError(Exception):
    """No host answered."""


@dataclass(frozen=True)
class Invite:
    id: str
    name: str


@dataclass(frozen=True)
class Peer:
    id: str  # opaque backend id, e.g. a decimal SteamID64
    name: str
    with_me: bool = False  # already in the game's lobby or session
    this_pc: bool = False


@dataclass(frozen=True)
class Roster:
    can_invite: bool
    peers: list[Peer] = field(default_factory=list)


def _sockets(directory: Path) -> list[Path]:
    found = []
    for path in directory.glob("run-*.sock"):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue  # removed since the listing
    return [path for _, path in sorted(found, reverse=True)]


def request(directory: Path, line: str, timeout: float = 1.0) -> str:
    """Send one request to the newest answering host and return its reply line.

    One deadline covers every candidate and read. A reply must be a complete line of at most ``MAX_REPLY`` bytes.
    A host that closes without one is skipped for read-only requests; for the others the request may already
    have taken effect, so that is an error instead of a retry on an older host.
    """
    deadline = time.monotonic() + timeout
    read_only = line in READ_ONLY

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the control deadline passed")
        return left

    for path in _sockets(directory):
        sent = False
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(remaining())
                sock.connect(str(path))
                sock.settimeout(remaining())
                sock.sendall(line.encode() + b"\n")
                sent = True
                reply = b""
                while b"\n" not in reply:
                    if len(reply) > MAX_REPLY:
                        raise ControlError(f"reply from {path} is too long")
                    sock.settimeout(remaining())
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    reply += chunk
        except OSError as error:
            if sent and not read_only:
                raise ControlError(f"{path} failed after the request was sent: {error}") from error
            if time.monotonic() >= deadline:
                break
            continue  # stale socket, or a host that went away mid-request
        frame, newline, _ = reply.partition(b"\n")
        if not newline:
            if read_only:
                continue
            raise ControlError(f"{path} closed without a complete reply")
        if len(frame) > MAX_REPLY:
            raise ControlError(f"reply from {path} is too long")
        try:
            return frame.decode().strip()
        except UnicodeDecodeError as error:
            raise ControlError(f"{path} sent a reply that is not UTF-8") from error
    raise ControlError(f"no couchplay-lan agent answers in {directory}")


def invites(directory: Path) -> list[Invite]:
    """Pending invites. Empty when the host cannot track them or none are waiting."""
    reply = request(directory, "invites")
    if reply == "0":
        return []
    try:
        items = json.loads(reply)
        if not isinstance(items, list) or not all(isinstance(item, dict) and isinstance(item["id"], str) and isinstance(item["name"], str) for item in items):
            raise TypeError("not a list of invites")
        return [Invite(item["id"], item["name"]) for item in items]
    except (ValueError, KeyError, TypeError) as error:
        raise ControlError(f"unexpected reply to invites: {reply!r}") from error


def answer(directory: Path, invite: Invite, accept: bool) -> bool:
    """Accept or decline an invite. False when the host no longer knows it."""
    if not PEER_ID.fullmatch(invite.id):
        return False
    return request(directory, f"{'accept' if accept else 'decline'} {invite.id}") == "1"


def peers(directory: Path) -> Roster | None:
    """Who an invite could go to, or None when the host cannot say (no game running yet)."""
    reply = request(directory, "peers")
    if reply == "0":
        return None
    try:
        data = json.loads(reply)
        found = []
        if not isinstance(data["peers"], list):
            raise TypeError("peers is not a list")
        for item in data["peers"]:
            if not (isinstance(item["id"], str) and isinstance(item["name"], str)):
                raise TypeError("id or name is not a string")
            flags = (item["with_me"], item["this_pc"])
            if not all(isinstance(flag, bool) for flag in flags):
                raise TypeError("flag is not a boolean")
            found.append(Peer(item["id"], item["name"], *flags))
        if not isinstance(data["can_invite"], bool):
            raise TypeError("can_invite is not a boolean")
        return Roster(data["can_invite"], found)
    except (ValueError, KeyError, TypeError) as error:
        raise ControlError(f"unexpected reply to peers: {reply!r}") from error


def invite(directory: Path, peer: Peer) -> bool:
    """Ask the host to invite one player. True means queued for the game, not that the player received it."""
    if not PEER_ID.fullmatch(peer.id):
        return False
    return request(directory, f"invite {peer.id}") == "1"
