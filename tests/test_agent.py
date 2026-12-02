from __future__ import annotations

import asyncio
import json
import os
import re
import time

import pytest

from ludex_couchplay.lan import agent as agent_module
from ludex_couchplay.lan.agent import INVITE_TTL_S, Agent
from ludex_couchplay.lan.backends import Presence

A = Presence("1", "A", "49520", "lobby:9", "10.0.0.1")
B = Presence("2", "B", "49520", "", "10.0.0.1")
C = Presence("3", "C", "49520", "lobby:9", "10.0.0.2")
OTHER_GAME = Presence("4", "D", "1", "lobby:1", "10.0.0.2")


class FakeBackend:
    name = "fake"

    def __init__(self) -> None:
        self.presences: list[Presence] = []
        self.delivered: list[tuple[Presence, str, str]] = []
        self.reachable = True

    async def run(self) -> None: ...

    def roster(self) -> list[Presence]:
        return self.presences

    def deliver(self, to: Presence, inviter_id: str, session: str) -> bool:
        self.delivered.append((to, inviter_id, session))
        return self.reachable


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def agent(backend) -> Agent:
    return Agent(backend, ["a", "b"], {"a": "1", "b": "2"}.__getitem__)


def ask(agent: Agent, player: str, line: str) -> str:
    return asyncio.run(agent.handle(player, line))


def test_peers_is_unavailable_until_the_players_game_shows_up(agent):
    assert ask(agent, "a", "peers") == "0"


def test_peers_lists_the_same_game_with_session_and_pc_flags(agent, backend):
    backend.presences = [A, B, C, OTHER_GAME]
    reply = json.loads(ask(agent, "a", "peers"))
    assert reply["can_invite"] is True
    assert reply["peers"] == [
        {"id": "2", "name": "B", "with_me": False, "this_pc": True},
        {"id": "3", "name": "C", "with_me": True, "this_pc": False},
    ]


def test_nothing_can_be_invited_to_before_a_session_exists(agent, backend):
    backend.presences = [A, B]
    assert json.loads(ask(agent, "b", "peers"))["can_invite"] is False
    assert ask(agent, "b", "invite 1") == "0"


def test_a_local_invite_is_listed_and_accepting_delivers_it(agent, backend):
    backend.presences = [A, B]
    assert ask(agent, "a", "invite 2") == "1"
    [listed] = json.loads(ask(agent, "b", "invites"))
    assert listed["name"] == "A" and ask(agent, "a", "invites") == "[]"
    assert ask(agent, "b", f"accept {listed['id']}") == "1"
    assert backend.delivered == [(B, "1", "lobby:9")]
    assert ask(agent, "b", f"accept {listed['id']}") == "0"


def test_declining_removes_the_invite(agent, backend):
    backend.presences = [A, B]
    ask(agent, "a", "invite 2")
    [listed] = json.loads(ask(agent, "b", "invites"))
    assert ask(agent, "b", f"decline {listed['id']}") == "1"
    assert ask(agent, "b", "invites") == "[]" and backend.delivered == []


def test_only_the_invited_player_can_answer_an_invite(agent, backend):
    backend.presences = [A, B]
    ask(agent, "a", "invite 2")
    [listed] = json.loads(ask(agent, "b", "invites"))
    assert ask(agent, "a", f"accept {listed['id']}") == "0"
    assert backend.delivered == []


def test_a_failed_delivery_reports_failure(agent, backend):
    backend.presences = [A, B]
    backend.reachable = False
    ask(agent, "a", "invite 2")
    [listed] = json.loads(ask(agent, "b", "invites"))
    assert ask(agent, "b", f"accept {listed['id']}") == "0"


def test_an_invite_for_a_stranger_is_rejected(agent):
    message = {"id": "x", "from_id": "3", "from_name": "C", "to_id": "99", "game": "1", "session": "lobby:1"}
    assert agent.receive(message) == "0"
    assert agent.receive({**message, "to_id": "2"}) == "1"
    assert agent.receive({"id": 5}) == "0"


def test_a_repeat_invite_from_the_same_player_replaces_the_old_one(agent, backend):
    message = {"id": "x", "from_id": "3", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    agent.receive(message)
    agent.receive({**message, "id": "y"})
    assert [i["name"] for i in json.loads(ask(agent, "b", "invites"))] == ["C"]
    assert len(agent._pending) == 1


def test_an_old_invite_expires(agent, monkeypatch):
    message = {"id": "x", "from_id": "3", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    agent.receive(message)
    later = time.monotonic() + INVITE_TTL_S + 1
    monkeypatch.setattr(agent_module.time, "monotonic", lambda: later)
    assert ask(agent, "b", "invites") == "[]"


def test_an_unreachable_remote_agent_fails_the_invite(agent, backend, monkeypatch):
    backend.presences = [A, C]
    calls = []

    async def refuse(host, port):
        calls.append((host, port))
        raise ConnectionRefusedError

    monkeypatch.setattr(agent_module.asyncio, "open_connection", refuse)
    assert ask(agent, "a", "invite 3") == "0"
    assert calls == [("10.0.0.2", agent_module.AGENT_PORT)]


def test_a_remote_invite_gets_a_local_framing_safe_id(agent):
    message = {"id": "x y\nz", "from_id": "3", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    assert agent.receive(message) == "1"
    [listed] = json.loads(ask(agent, "b", "invites"))
    assert re.fullmatch(r"[a-z0-9]+", listed["id"])


def test_a_sender_cannot_replace_another_pending_invite_by_reusing_its_id(agent):
    base = {"id": "x", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    agent.receive({**base, "from_id": "3"})
    agent.receive({**base, "from_id": "5"})
    assert len(json.loads(ask(agent, "b", "invites"))) == 2


def test_an_expired_invite_cannot_be_accepted(agent, backend, monkeypatch):
    backend.presences = [A, B]
    ask(agent, "a", "invite 2")
    [listed] = json.loads(ask(agent, "b", "invites"))
    later = time.monotonic() + INVITE_TTL_S + 1
    monkeypatch.setattr(agent_module.time, "monotonic", lambda: later)
    assert ask(agent, "b", f"accept {listed['id']}") == "0"
    assert backend.delivered == []


def test_an_expired_invite_is_dropped_when_a_new_one_arrives(agent, monkeypatch):
    message = {"id": "x", "from_id": "3", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    agent.receive(message)
    later = time.monotonic() + INVITE_TTL_S + 1
    monkeypatch.setattr(agent_module.time, "monotonic", lambda: later)
    agent.receive({**message, "from_id": "5"})
    assert [i.from_id for i in agent._pending.values()] == ["5"]


def test_accepting_an_invite_to_another_game_than_the_one_running_fails(agent, backend):
    backend.presences = [A, B]
    ask(agent, "a", "invite 2")
    [listed] = json.loads(ask(agent, "b", "invites"))
    backend.presences = [A, Presence("2", "B", "1", "", "10.0.0.1")]
    assert ask(agent, "b", f"accept {listed['id']}") == "0"
    assert backend.delivered == []


def test_a_private_dir_is_created_0700(tmp_path):
    path = tmp_path / "base" / "a"
    agent_module.private_dir(path)
    assert path.stat().st_mode & 0o777 == 0o700
    agent_module.private_dir(path)  # reusing our own is fine


def test_a_control_dir_open_to_others_is_refused(tmp_path):
    path = tmp_path / "a"
    path.mkdir()
    path.chmod(0o755)
    with pytest.raises(OSError):
        agent_module.private_dir(path)


def test_a_control_dir_owned_by_someone_else_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "a"
    agent_module.private_dir(path)
    other = os.getuid() + 1
    monkeypatch.setattr(agent_module.os, "getuid", lambda: other)
    with pytest.raises(OSError):
        agent_module.private_dir(path)


def test_a_restarted_agent_does_not_reuse_the_ids_an_overlay_still_shows(backend):
    message = {"id": "x", "from_id": "3", "from_name": "C", "to_id": "2", "game": "1", "session": "lobby:1"}
    ids = []
    for _ in range(2):
        fresh = Agent(backend, ["a", "b"], {"a": "1", "b": "2"}.__getitem__)
        fresh.receive(message)
        ids.append(json.loads(ask(fresh, "b", "invites"))[0]["id"])
    assert ids[0] != ids[1]
