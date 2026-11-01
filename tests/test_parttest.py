"""Test-each-part runner: every outcome becomes (ok, message), never an exception."""

from tds import config, lobby, parttest
from tds.context import Context, NeedRecovery
from tds.strat import parse

STRAT = parse("[Settings]\nmap=Crossroads\ndifficulty=Easy\n[Steps]\nSleep(1)\n")


def ctx():
    return Context(config.load("/nonexistent"), log=lambda _: None)


def test_every_part_has_a_label_place_and_test():
    keys = [p[0] for p in parttest.PARTS]
    assert len(keys) == len(set(keys))
    assert all(label and where and callable(test) for _, label, where, test, _ in parttest.PARTS)


def test_parts_that_need_a_strat_say_so():
    ok, message = parttest.run_part(ctx(), "pick_map", None)
    assert not ok and "Pick a strat on Home" in message


def test_pass_and_fail_become_messages(monkeypatch):
    monkeypatch.setattr(lobby, "pick_map", lambda c, s: None)
    assert parttest.run_part(ctx(), "pick_map", STRAT) == (True, "Map changed to Crossroads")

    def broken(c):
        raise NeedRecovery("E prompt not found at the map model; check the map_model route")

    monkeypatch.setattr(lobby, "go_to_map_model", broken)
    ok, message = parttest.run_part(ctx(), "map_model", STRAT)
    assert not ok and "map_model route" in message


def test_stop_key_during_the_start_delay():
    c = ctx()
    c.stop_event.set()
    assert parttest.run_part(c, "camera", STRAT, delay_ms=3000) == (False, "Stopped")


def test_money_part_explains_a_missing_area():
    ok, message = parttest.run_part(ctx(), "money", STRAT)
    assert not ok and "money area" in message
