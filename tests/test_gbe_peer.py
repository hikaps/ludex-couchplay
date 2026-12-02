from __future__ import annotations

import asyncio

import pytest

from ludex_couchplay.lan.backends import Presence
from ludex_couchplay.lan.backends.gbe import peer as peer_mod
from ludex_couchplay.lan.backends.gbe import wire
from ludex_couchplay.lan.backends.gbe.peer import GbeBackend, _Peer

USER = 1 << 56 | 1 << 52


class FakeUdp:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendto(self, data: bytes, addr) -> None:
        self.sent.append(data)


def backend_with_peer():
    backend = GbeBackend()
    backend._udp = FakeUdp()
    backend._peers[5] = _Peer(("127.0.0.1", 47584), ("127.0.0.1", 0), 1, 1e18)
    return backend, Presence(id="5", name="x", game="1", session="", address="127.0.0.1")


def test_deliver_needs_a_known_inviter_and_nonzero_ids():
    backend, to = backend_with_peer()
    assert backend.deliver(to, "7", "lobby:9") is False  # inviter's Friend record unseen
    backend._friends[7] = wire.Friend(id=7, name="Host")
    assert backend.deliver(to, "0", "lobby:9") is False
    assert backend.deliver(to, "7", "lobby:0") is False
    assert backend._udp.sent == []
    assert backend.deliver(to, "7", "lobby:9") is True
    assert len(backend._udp.sent) == 2


def test_deliver_refuses_an_oversized_datagram():
    backend, to = backend_with_peer()
    backend._friends[7] = wire.Friend(id=7, name="Host")
    assert backend.deliver(to, "7", "connect:" + "x" * 20000) is False
    assert backend._udp.sent == []


def frames(*records: wire.Friend) -> bytes:
    return b"".join(wire.frame(wire.friend(1, r)) for r in records)


def test_the_friend_cache_is_capped_and_evicts_the_oldest(monkeypatch):
    monkeypatch.setattr(peer_mod, "MAX_FRIENDS", 3)

    async def go():
        backend = GbeBackend()
        reader = asyncio.StreamReader()
        reader.feed_data(frames(*(wire.Friend(id=i, name="n") for i in (1, 2, 3, 4, 5))))
        reader.feed_eof()

        class W:
            def close(self): pass

        await backend._read(reader, W(), None)
        return list(backend._friends)

    assert asyncio.run(go()) == [3, 4, 5]


def test_a_silent_inbound_connection_times_out_and_is_forgotten(monkeypatch):
    monkeypatch.setattr(peer_mod, "FRAME_TIMEOUT_S", 0.05)

    async def go():
        backend = GbeBackend()
        closed = []

        class W:
            def close(self): closed.append(1)

        writer = W()
        backend._inbound.add(writer)
        await backend._read(asyncio.StreamReader(), writer, None)
        return closed, backend._inbound

    closed, inbound = asyncio.run(go())
    assert closed and not inbound


def test_extra_inbound_connections_are_closed(monkeypatch):
    monkeypatch.setattr(peer_mod, "MAX_INBOUND", 1)

    async def go():
        backend = GbeBackend()
        backend._inbound.add(object())
        closed = []

        class W:
            def close(self): closed.append(1)

        await backend._accepted(asyncio.StreamReader(), W())
        return closed

    assert asyncio.run(go()) == [1]


def test_two_announces_before_the_dial_ends_open_one_connection(monkeypatch):
    async def go():
        backend = GbeBackend()
        backend._udp = FakeUdp()
        dials = []
        gate = asyncio.Event()

        async def fake_open(*tcp):
            dials.append(tcp)
            await gate.wait()
            raise OSError

        monkeypatch.setattr(asyncio, "open_connection", fake_open)
        data = wire.announce(USER | 5, True, 47585, 1)
        backend.on_datagram(data, ("10.0.0.2", 47584))
        backend.on_datagram(data, ("10.0.0.2", 47584))
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*backend._tasks)
        assert backend._dialing == set()
        return dials

    assert asyncio.run(go()) == [("10.0.0.2", 47585)]


@pytest.mark.parametrize("port", [0, 65536, 1 << 40])
def test_out_of_range_ports_are_not_dialled(port):
    async def go():
        backend = GbeBackend()
        backend._udp = FakeUdp()
        backend.on_datagram(wire.announce(USER | 5, True, port, 1), ("10.0.0.2", 47584))
        return backend._tasks

    assert asyncio.run(go()) == set()
