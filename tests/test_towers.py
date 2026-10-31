"""Placement and upgrade decisions with a scripted fake screen (audit findings 1 and 2)."""

from tds import config, textread, towers, vision
from tds.context import Context
from tds.strat import parse

STRAT = parse("[Settings]\nmap=X\ndifficulty=Easy\n[DO NOT EDIT]\nwidth=1920\nheight=1080\n[Steps]\nSleep(1)\n")


def make(monkeypatch, tmp_path, menu_template=True):
    if menu_template:
        (tmp_path / "tower_menu.png").write_bytes(b"x")
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    monkeypatch.setattr(ctx, "phase", lambda *a, **k: None)
    ctx.inputs = []
    monkeypatch.setattr(ctx, "click", lambda x, y, button="left", delay=True: ctx.inputs.append(("click", x, y)))
    monkeypatch.setattr(ctx, "press", lambda key: ctx.inputs.append(("press", key)))
    return ctx, towers.MatchState(strat=STRAT)


def screen(monkeypatch, ctx, script):
    """script(name) -> bool for ctx.visible / found for ctx.find and ctx.wait_for."""
    monkeypatch.setattr(ctx, "visible", lambda name, area=None, confidence=None: script(name))
    match = vision.Match(1, 1, 1.0)
    monkeypatch.setattr(ctx, "find", lambda name, area=None, confidence=None: match if script(name) else None)
    monkeypatch.setattr(ctx, "wait_for", lambda name, t, area=None, confidence=None, interval_ms=300:
                        match if script(name) else None)


# ---------------------------------------------------------------- placement

def test_placement_counts_only_when_the_tower_opens(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path)
    tries = {"n": 0}

    def script(name):
        if name == "tower_menu.png":
            tries["n"] += 1
            return tries["n"] >= 3  # not enough money for the first two tries
        return False

    screen(monkeypatch, ctx, script)
    towers.spawn(ctx, state, 960, 540, 1, "a")
    assert "a" in state.towers and tries["n"] == 3
    assert ctx.inputs.count(("press", "1")) == 3  # tried three times, placed once


def test_cannot_place_moves_to_the_next_spot(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path)
    seen = {"cannot": 0}

    def script(name):
        if name == "cannot_place.png":
            seen["cannot"] += 1
            return seen["cannot"] == 1
        return name == "tower_menu.png" and seen["cannot"] >= 1

    screen(monkeypatch, ctx, script)
    towers.spawn(ctx, state, 960, 540, 1, "a")
    tower = state.towers["a"]
    assert (tower.x, tower.y) == (960, 532)  # second spot in NUDGES


def test_placement_without_panel_screenshot_keeps_old_behaviour(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path, menu_template=False)
    screen(monkeypatch, ctx, lambda name: False)
    towers.spawn(ctx, state, 960, 540, 1, "a")
    assert "a" in state.towers


# ---------------------------------------------------------------- upgrades

def test_upgrade_counts_only_when_price_changes(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path)
    state.towers["a"] = towers.Tower(960, 540, 1)
    state.last_opened = "a"
    prices = iter([400, 400, 400, 650, 650, 900])  # before/after each press
    monkeypatch.setattr(towers, "upgrade_price", lambda ctx: next(prices))
    monkeypatch.setattr(towers, "read_money", lambda ctx: None)
    screen(monkeypatch, ctx, lambda name: name in ("tower_menu.png", "upgrade_ready.png"))
    towers.upgrade(ctx, state, "a", count=2)
    assert state.towers["a"].level == 2
    assert ctx.inputs.count(("press", "e")) == 3  # the first press bought nothing


def test_upgrade_waits_until_affordable(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path)
    ctx.cfg["ui"]["regions_set"]["money"] = True
    state.towers["a"] = towers.Tower(960, 540, 1)
    state.last_opened = "a"
    money = iter([100, 200, 450, 50])
    monkeypatch.setattr(towers, "read_money", lambda ctx: next(money))
    monkeypatch.setattr(towers, "upgrade_price", lambda ctx: 400)
    screen(monkeypatch, ctx, lambda name: name in ("tower_menu.png", "upgrade_ready.png"))
    towers.upgrade(ctx, state, "a", count=1)
    assert ctx.inputs.count(("press", "e")) == 1 and state.towers["a"].level == 1


def test_money_drop_counts_even_if_price_unreadable(monkeypatch, tmp_path):
    ctx, state = make(monkeypatch, tmp_path)
    ctx.cfg["ui"]["regions_set"]["money"] = True
    state.towers["a"] = towers.Tower(960, 540, 1)
    state.last_opened = "a"
    money = iter([900, 500])
    monkeypatch.setattr(towers, "read_money", lambda ctx: next(money))
    monkeypatch.setattr(towers, "upgrade_price", lambda ctx: None)
    screen(monkeypatch, ctx, lambda name: name in ("tower_menu.png", "upgrade_ready.png"))
    towers.upgrade(ctx, state, "a", count=1)
    assert state.towers["a"].level == 1


def test_upgrade_price_read_next_to_the_word(monkeypatch, tmp_path):
    ctx, _ = make(monkeypatch, tmp_path)
    words = [("Upgrade", (1400, 800, 120, 30)), ("$1,250", (1530, 802, 90, 28)), ("Sell", (1400, 900, 60, 30)),
             ("$300", (1470, 902, 60, 28)), ("Wave", (900, 10, 60, 20)), ("12", (970, 10, 20, 20))]
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: words)
    assert towers.upgrade_price(ctx) == 1250


def test_any_input_drops_the_cached_screen_read(monkeypatch):
    textread._cache[(0, 0, 1, 1)] = (10 ** 12, [("old", (0, 0, 1, 1))])
    ctx = Context(config.load("/nonexistent"), log=lambda _: None, dry_run=True)
    ctx.press("e")
    assert textread._cache == {}
