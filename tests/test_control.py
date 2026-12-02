from __future__ import annotations

import os
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import pytest

from ludex_couchplay.lan import control
from ludex_couchplay.lan.control import ControlError, Invite, Peer, Roster


_hosts: list[tuple[socket.socket, threading.Thread, threading.Event]] = []


@pytest.fixture
def directory():
    path = Path(tempfile.mkdtemp(prefix="ll-", dir="/tmp"))  # tmp_path can exceed the unix socket path limit
    yield path
    for server, thread, stop in _hosts:
        stop.set()
        server.close()
        thread.join(timeout=2)
        assert not thread.is_alive()
    _hosts.clear()
    shutil.rmtree(path, ignore_errors=True)


def serve(directory: Path, name: str, replies: dict[str, str | bytes]) -> list[str]:
    """A host that answers each request line from ``replies`` and records what it was asked.

    Bytes replies are sent as they are; str replies get a newline. The fixture closes it and joins its thread."""
    asked: list[str] = []
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(directory / name))
    server.listen()
    server.settimeout(0.02)
    stop = threading.Event()

    def run() -> None:
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                line = conn.makefile().readline().strip()
                asked.append(line)
                reply = replies.get(line, "0")
                try:
                    conn.sendall(reply if isinstance(reply, bytes) else reply.encode() + b"\n")
                except OSError:
                    pass  # the client gave up on an oversized reply

    thread = threading.Thread(target=run)
    thread.start()
    _hosts.append((server, thread, stop))
    return asked


def test_invites_are_parsed(directory):
    serve(directory, "run-1.sock", {"invites": '[{"id":"7","name":"Bob"}]'})
    assert control.invites(directory) == [Invite("7", "Bob")]


def test_no_invites_and_an_unavailable_host_both_give_an_empty_list(directory):
    serve(directory, "run-1.sock", {"invites": "[]"})
    assert control.invites(directory) == []
    other = directory / "other"
    other.mkdir()
    serve(other, "run-2.sock", {"invites": "0"})
    assert control.invites(other) == []


def test_a_stale_socket_is_skipped_for_one_that_answers(directory):
    serve(directory, "run-1.sock", {"invites": '[{"id":"7","name":"Bob"}]'})
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(directory / "run-2.sock"))
    stale.close()  # leaves the file, nobody listens
    os.utime(directory / "run-2.sock", (9e9, 9e9))  # newest, so it is tried first
    assert control.invites(directory) == [Invite("7", "Bob")]


def test_no_socket_is_an_error(directory):
    with pytest.raises(ControlError):
        control.invites(directory)


def test_a_garbled_reply_is_an_error(directory):
    serve(directory, "run-1.sock", {"invites": "nope"})
    with pytest.raises(ControlError):
        control.invites(directory)


def test_accept_and_decline_send_the_invite_id_and_report_whether_it_was_queued(directory):
    asked = serve(directory, "run-1.sock", {"accept 7": "1", "decline 8": "0"})
    assert control.answer(directory, Invite("7", "Bob"), accept=True) is True
    assert control.answer(directory, Invite("8", "Eve"), accept=False) is False
    assert asked == ["accept 7", "decline 8"]


PEERS = (
    '{"can_invite":true,"peers":[{"id":"%s","name":"Sam","with_me":false,"this_pc":true}]}'
    % ("a" * 32)
)


def test_peers_are_parsed(directory):
    serve(directory, "run-1.sock", {"peers": PEERS})
    assert control.peers(directory) == Roster(True, [Peer("a" * 32, "Sam", False, True)])


def test_an_unavailable_roster_is_none_not_empty(directory):
    serve(directory, "run-1.sock", {"peers": "0"})
    assert control.peers(directory) is None


def test_a_garbled_roster_is_an_error(directory):
    serve(directory, "run-1.sock", {"peers": '{"can_invite":true}'})
    with pytest.raises(ControlError):
        control.peers(directory)


def test_invite_sends_the_peer_id_and_reports_whether_it_was_queued(directory):
    asked = serve(directory, "run-1.sock", {"invite " + "a" * 32: "1"})
    assert control.invite(directory, Peer("a" * 32, "Sam")) is True
    assert control.invite(directory, Peer("b" * 32, "Eve")) is False
    assert asked == ["invite " + "a" * 32, "invite " + "b" * 32]


def test_a_malformed_peer_id_is_never_sent(directory):
    asked = serve(directory, "run-1.sock", {})
    assert control.invite(directory, Peer("a b", "Bad")) is False
    assert asked == []


def test_a_reply_without_its_newline_is_an_error_for_a_state_changing_request(directory):
    serve(directory, "run-1.sock", {"accept 7": b"1"})
    with pytest.raises(ControlError):
        control.answer(directory, Invite("7", "Bob"), True)


def test_a_read_only_request_falls_back_to_an_older_healthy_host(directory):
    serve(directory, "run-1.sock", {"invites": '[{"id":"7","name":"Bob"}]'})
    os.utime(directory / "run-1.sock", (1, 1))
    serve(directory, "run-2.sock", {"invites": b'[{"id":"9"'})  # newest, closes mid-reply
    assert control.invites(directory) == [Invite("7", "Bob")]


def test_a_non_utf8_reply_is_a_control_error(directory):
    serve(directory, "run-1.sock", {"invites": b"\xff\xfe\n"})
    with pytest.raises(ControlError):
        control.invites(directory)


def test_an_oversized_reply_is_refused(directory):
    serve(directory, "run-1.sock", {"invites": b"x" * (control.MAX_REPLY + 5000) + b"\n"})  # complete frame, too long
    with pytest.raises(ControlError, match="too long"):
        control.invites(directory)


@pytest.mark.parametrize("reply", ["{}", '[{"id":1,"name":"a"}]', '[{"id":"i1"}]'])
def test_an_invite_list_of_the_wrong_shape_is_refused(directory, reply):
    serve(directory, "run-1.sock", {"invites": reply})
    with pytest.raises(ControlError):
        control.invites(directory)


@pytest.mark.parametrize(
    "reply",
    [
        '{"can_invite":"yes","peers":[]}',
        '{"can_invite":true,"peers":[{"id":"a","name":"S","with_me":1,"this_pc":false}]}',
        '{"can_invite":true,"peers":[{"id":"a","name":"S","with_me":false,"this_pc":"no"}]}',
    ],
)
def test_roster_flags_must_be_json_booleans(directory, reply):
    serve(directory, "run-1.sock", {"peers": reply})
    with pytest.raises(ControlError):
        control.peers(directory)


def test_an_unsafe_invite_id_is_never_sent(directory):
    asked = serve(directory, "run-1.sock", {})
    assert control.answer(directory, Invite("7\ninvite 1", "Bob"), True) is False
    assert asked == []
