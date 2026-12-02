from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from ludex_couchplay.lan import identity
from ludex_couchplay.lan.cli import main, parse_player


def test_a_player_with_an_id_keeps_it():
    assert parse_player("couch2=76561198000000001") == ("couch2", "76561198000000001")


def test_a_player_without_an_id_gets_the_derived_one():
    assert parse_player("couch2") == ("couch2", str(identity.steam_id("couch2")))


@pytest.mark.parametrize("value", ["=1", "p=abc", "p=-5", "p=٣"])
def test_a_nameless_player_or_a_non_numeric_id_is_refused(value):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_player(value)


def test_the_control_dir_override_is_a_base_with_one_folder_per_player(monkeypatch, tmp_path):
    monkeypatch.setenv("LUDEX_LAN_CONTROL_DIR", str(tmp_path))
    assert identity.control_dir("a") == tmp_path / "a" != identity.control_dir("b")


def test_the_fallback_control_dir_is_per_user(monkeypatch):
    monkeypatch.delenv("LUDEX_LAN_CONTROL_DIR", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert identity.control_dir("a") == Path(f"/tmp/couchplay-lan-{os.getuid()}") / "a"


def test_an_explicit_id_is_stored_canonically():
    assert parse_player("p=0076561198000000001") == ("p", "76561198000000001")
    assert parse_player(f"p={2**64 - 1}") == ("p", str(2**64 - 1))


@pytest.mark.parametrize("value", ["p=0", "p=000", f"p={2**64}"])
def test_an_id_outside_unsigned_64_bit_is_refused(value):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_player(value)


def test_two_players_with_the_same_canonical_id_are_refused(capsys):
    with pytest.raises(SystemExit):
        main(["agent", "--player", "a=76561198000000001", "--player", "b=076561198000000001"])
    assert "same Steam id" in capsys.readouterr().err
