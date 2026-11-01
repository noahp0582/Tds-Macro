import pytest

from tds import config, recovery, runner
from tds.context import Context
from tds.recorder import uses_tower
from tds.strat import parse, parse_step


def test_launch_link_public():
    assert recovery.launch_link("") == f"roblox://placeID={config.TDS_PLACE_ID}"


def test_launch_link_share():
    link = "https://www.roblox.com/share?code=abc123DEF&type=Server"
    assert recovery.launch_link(link) == "roblox://navigation/share_links?code=abc123DEF&type=Server"


def test_launch_link_private_code():
    link = "https://www.roblox.com/games/3260590327/Tower-Defense-Simulator?privateServerLinkCode=987654"
    assert recovery.launch_link(link) == f"roblox://placeID={config.TDS_PLACE_ID}&linkCode=987654"


@pytest.mark.parametrize("link", [
    "http://www.roblox.com/share?code=abc&type=Server",
    "https://evil.example.com/share?code=abc&type=Server",
    "https://www.roblox.com/share?code=a;calc&type=Server",
    "notepad.exe",
])
def test_launch_link_rejects(link):
    with pytest.raises(ValueError):
        recovery.launch_link(link)


def test_stats(tmp_path):
    path = tmp_path / "stats.csv"
    for result, seconds in (("win", 600), ("loss", 300), ("win", 900)):
        runner.append_stat({"strat": "A", "result": result, "seconds": seconds}, path)
    summary = runner.summarize(runner.read_stats(path))
    assert (summary["games"], summary["wins"], summary["losses"]) == (3, 2, 1)
    assert summary["win_rate"] == pytest.approx(2 / 3)
    assert summary["avg_time"] == pytest.approx(600)


def test_webhook_rejects_non_discord():
    cfg = config.load("/nonexistent")
    cfg["webhook"]["url"] = "https://example.com/hook"
    assert "discord.com" in runner.send_webhook(cfg, "hi")


def test_settings_merge(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"keys": {"upgrade": "u"}, "options": {"rotation": true}}')
    cfg = config.load(path)
    assert cfg["keys"]["upgrade"] == "u"
    assert cfg["keys"]["sell"] == "x"
    assert cfg["options"]["rotation"] is True


def test_recorder_uses_tower():
    assert uses_tower(parse_step("SpawnTower(5, 5, 1, 5)"), "5")
    assert not uses_tower(parse_step("SpawnTower(5, 5, 1, 7)"), "5")
    assert uses_tower(parse_step("EnforcerReposition(1, 5, 2, 2)"), "5")
    assert not uses_tower(parse_step("Sleep(5)"), "5")


STRAT = "[Settings]\nmap=Crossroads\ndifficulty=Easy\n[Steps]\nSpawnTower(10, 10, 1, a)\nUpgradeTower(a)\n"


def fast_ctx(monkeypatch):
    import tds.context as C

    original = C.Context.sleep
    monkeypatch.setattr(C.Context, "sleep", lambda self, ms: original(self, min(ms, 1)))
    cfg = config.load("/nonexistent")
    lines = []
    return Context(cfg, log=lines.append, dry_run=True), lines


def test_runner_restart_when_same_strat(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    runner.Runner(ctx, [parse(STRAT)], max_matches=3).run()
    assert sum("Restarting the match" in line for line in lines) == 2
    assert sum("Selecting map" in line for line in lines) == 1


def test_runner_play_again_when_rotating(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    other = parse(STRAT.replace("Crossroads", "Grass Isle"))
    runner.Runner(ctx, [parse(STRAT), other], rotation=True, max_matches=3).run()
    assert sum("Play Again" in line for line in lines) == 2
    assert [line for line in lines if line.startswith("Selecting map")] == [
        "Selecting map: Crossroads", "Selecting map: Grass Isle", "Selecting map: Crossroads"]


def test_runner_relaunches_without_buttons(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    ctx.cfg["options"]["use_restart"] = False
    ctx.cfg["options"]["use_play_again"] = False
    runner.Runner(ctx, [parse(STRAT)], max_matches=2).run()
    assert sum(line == "Relaunching Roblox" for line in lines) == 1


def test_only_owner_thread_consumes_recovery():
    import threading

    from tds.context import NeedRecovery

    ctx = Context(config.load("/nonexistent"), dry_run=True)
    ctx.owner = threading.current_thread()
    ctx.request_recovery("Disconnected")
    other = threading.Thread(target=ctx.check)
    other.start()
    other.join()
    with pytest.raises(NeedRecovery, match="Disconnected"):
        ctx.check()


def test_watchdog_extends_deadline_while_paused():
    import time

    ctx = Context(config.load("/nonexistent"), dry_run=True)
    ctx.phase("step")
    ctx.phase_deadline = time.time() - 1  # already expired
    ctx.pause_event.set()
    recovery.Watchdog(ctx).tick(elapsed=10)
    assert not ctx.phase_expired()
    assert ctx.recovery_reason is None


def test_watchdog_flags_expired_phase():
    import time

    ctx = Context(config.load("/nonexistent"))
    ctx.phase("step")
    ctx.phase_deadline = time.time() - 1
    recovery.Watchdog(ctx).tick(elapsed=2)
    assert "timed out" in ctx.recovery_reason


def test_corrupt_settings_fall_back_to_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOAD_WARNING", "")  # restored afterwards, so later tests see no warning
    path = tmp_path / "settings.json"
    path.write_text('{"keys": {')
    assert config.load(path)["keys"]["upgrade"] == "e"
    assert len(list(tmp_path.glob("settings.json.bad-*"))) == 1
    assert "broken" in config.LOAD_WARNING


@pytest.mark.parametrize("text", ["[]", '"x"', '{"keys": "e"}'])
def test_wrong_shaped_settings_fall_back(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    cfg = config.load(path)
    assert cfg["keys"]["upgrade"] == "e"
    assert not path.exists()


def test_restart_flag_cleared_when_match_recovers(monkeypatch):
    from tds import lobby

    ctx, lines = fast_ctx(monkeypatch)
    run = runner.Runner(ctx, [parse(STRAT)])
    run.restarted = True
    monkeypatch.setattr(lobby, "check_map", lambda ctx, strat: False)
    with pytest.raises(runner.NeedRecovery):
        run.step("in_match")
    assert run.restarted is False


@pytest.mark.parametrize("url", ["https://canary.discord.com/api/webhooks/1/abc", "https://ptb.discord.com/api/webhooks/1/abc"])
def test_webhook_accepts_discord_variants(url, monkeypatch):
    import requests

    sent = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: sent.append(a) or type("R", (), {"raise_for_status": lambda s: None})())
    cfg = config.load("/nonexistent")
    cfg["webhook"]["url"] = url
    assert runner.send_webhook(cfg, "hi") is None and sent


def test_runner_skips_camera_align_after_restart(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    runner.Runner(ctx, [parse(STRAT)], max_matches=3).run()
    assert sum(line == "Aligning camera" for line in lines) == 2  # lobby align + first match only


# ---------------------------------------------------------------- keep awake

def test_keep_awake_on_during_run_and_off_after(monkeypatch):
    import ctypes
    import types

    from tds import window

    calls = []
    fake = types.SimpleNamespace(kernel32=types.SimpleNamespace(SetThreadExecutionState=calls.append))
    monkeypatch.setattr(window, "IS_WINDOWS", True)
    monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    ctx, _ = fast_ctx(monkeypatch)
    runner.Runner(ctx, [parse(STRAT)], max_matches=1).run()
    assert calls == [0x80000003, 0x80000000]

    calls.clear()

    def broken(self, state):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner.Runner, "step", broken)
    with pytest.raises(RuntimeError):
        runner.Runner(ctx, [parse(STRAT)], max_matches=1).run()
    assert calls == [0x80000003, 0x80000000]  # sleep allowed again even after a crash


# ---------------------------------------------------------------- rewards

def test_read_rewards_takes_the_higher_read(monkeypatch):
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    ctx.cfg["ui"]["regions_set"] = {"reward_coins": True, "reward_xp": True}
    reads = {"reward_coins": iter(["+400", "+420"]), "reward_xp": iter(["junk", "180 XP"])}
    monkeypatch.setattr(ctx, "ocr", lambda key: next(reads[key]))
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    run = runner.Runner(ctx, [parse(STRAT)])
    assert run.read_rewards() == (420, 180)


def test_read_rewards_off_until_areas_are_set(monkeypatch):
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "ocr", lambda key: pytest.fail("should not read"))
    assert runner.Runner(ctx, [parse(STRAT)]).read_rewards() == (None, None)


def test_stats_with_rewards_and_old_header_upgrade(tmp_path):
    path = tmp_path / "stats.csv"
    path.write_text("date,strat,map,mode,result,seconds\n2026-01-01,A,X,Easy,win,600\n")
    runner.append_stat({"strat": "A", "result": "win", "seconds": 1200, "coins": 400, "xp": 100}, path)
    rows = runner.read_stats(path)
    assert len(rows) == 2 and rows[0]["seconds"] == "600" and rows[1]["coins"] == "400"
    summary = runner.summarize(rows)
    assert summary["coins"] == 400 and summary["xp"] == 100
    assert summary["coins_per_hour"] == pytest.approx(1200)  # only matches with a coin read count


def test_runner_rates(monkeypatch):
    ctx, _ = fast_ctx(monkeypatch)
    run = runner.Runner(ctx, [parse(STRAT)])
    run.coins, run.xp = 500, 250
    run.started = run.started - 1800  # half an hour in
    assert run.rates() == (pytest.approx(1000, rel=0.01), pytest.approx(500, rel=0.01))


def test_record_saves_rewards_and_reports_them(monkeypatch, tmp_path):
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    ctx.cfg["ui"]["regions_set"] = {"reward_coins": True, "reward_xp": True}
    ctx.cfg["webhook"]["screenshot"] = False
    monkeypatch.setattr(ctx, "ocr", lambda key: {"reward_coins": "+420", "reward_xp": "180"}[key])
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(runner, "STATS_PATH", tmp_path / "stats.csv")
    monkeypatch.setattr(runner.append_stat, "__defaults__", (tmp_path / "stats.csv",))
    sent = []
    monkeypatch.setattr(runner, "send_webhook", lambda cfg, text, shot=None: sent.append(text))
    run = runner.Runner(ctx, [parse(STRAT)])
    run.record(parse(STRAT), "win", 600)
    rows = runner.read_stats(tmp_path / "stats.csv")
    assert rows[0]["coins"] == "420" and rows[0]["xp"] == "180"
    assert (run.coins, run.xp) == (420, 180)
    assert "+420 coins, +180 XP" in sent[0]


# ---------------------------------------------------------------- runner events and switching

def test_runner_events(monkeypatch):
    ctx, _ = fast_ctx(monkeypatch)
    events = []
    run = runner.Runner(ctx, [parse(STRAT)], max_matches=2)
    run.listeners.append(lambda kind, data: events.append((kind, data)))
    run.run()
    kinds = [kind for kind, _ in events]
    assert kinds == ["result", "result", "run_end"]
    assert events[-1][1]["matches"] == 2 and events[0][1]["result"] == "win"


def test_runner_crash_event(monkeypatch):
    ctx, _ = fast_ctx(monkeypatch)
    events = []
    run = runner.Runner(ctx, [parse(STRAT)], max_matches=1)
    run.listeners.append(lambda kind, data: events.append(kind))

    def broken(self, state):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner.Runner, "step", broken)
    with pytest.raises(RuntimeError):
        run.run()
    assert events == ["crash", "run_end"]


def test_listener_errors_never_stop_the_run(monkeypatch):
    ctx, _ = fast_ctx(monkeypatch)
    run = runner.Runner(ctx, [parse(STRAT)], max_matches=1)
    run.listeners.append(lambda kind, data: 1 / 0)
    run.run()
    assert run.matches == 1


def test_switch_strat_applies_after_the_match(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    other = parse(STRAT.replace("Crossroads", "Grass Isle"))
    run = runner.Runner(ctx, [parse(STRAT)], max_matches=2)
    run.listeners.append(lambda kind, data: run.switch_strat(other) if kind == "result" and run.matches == 1 else None)
    run.run()
    assert [line for line in lines if line.startswith("Selecting map")] == [
        "Selecting map: Crossroads", "Selecting map: Grass Isle"]
    assert "Play Again" in lines and not any("Restarting" in line for line in lines)
    assert run.strat is other


def test_pending_switch_applies_after_a_relaunch(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    other = parse(STRAT.replace("Crossroads", "Grass Isle"))
    run = runner.Runner(ctx, [parse(STRAT)])
    run.switch_strat(other)
    run.step("main_lobby")  # what happens right after a relaunch
    assert run.strat is other and "Selecting map: Grass Isle" in lines


def test_pending_switch_at_match_limit_is_reported(monkeypatch):
    ctx, lines = fast_ctx(monkeypatch)
    events = []
    other = parse(STRAT.replace("Crossroads", "Grass Isle"))
    run = runner.Runner(ctx, [parse(STRAT)], max_matches=1)
    run.listeners.append(lambda kind, data: (events.append((kind, data)),
                                             run.switch_strat(other) if kind == "result" else None))
    run.run()
    assert ("switch_dropped", {"strat": other.title}) in events


# ---------------------------------------------------------------- audit fixes 3 to 10

def test_watchdog_checks_disconnect_rarely_and_only_in_the_middle(monkeypatch):
    ctx = Context(config.load("/nonexistent"))
    ctx.phase("step")
    calls = []
    monkeypatch.setattr(ctx, "find", lambda name, area=None, confidence=None: calls.append((name, area)))
    dog = recovery.Watchdog(ctx)
    clock = {"t": 1000.0}
    monkeypatch.setattr(recovery.time, "time", lambda: clock["t"])
    for _ in range(5):  # five ticks 2 s apart: one disconnect check
        dog.tick(elapsed=2)
        clock["t"] += 2
    assert calls == [("disconnected.png", recovery.DISCONNECT_AREA)]
    dog.tick(elapsed=2)
    assert len(calls) == 2


def test_settings_save_leaves_no_temp_file(tmp_path):
    path = tmp_path / "settings.json"
    cfg = config.load("/nonexistent")
    cfg["vip_link"] = "x"
    config.save(cfg, path)
    config.save(cfg, path)  # replaces an existing file too
    assert config.load(path)["vip_link"] == "x"
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_claim_rewards_clicks_each_claim_and_stops(monkeypatch):
    from tds import extras, vision

    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    clicks = []
    monkeypatch.setattr(ctx, "click_match", lambda match: clicks.append(match))
    left = {"n": 3}

    def find(name, area=None, confidence=None):
        if name == "rewards.png":
            return vision.Match(1, 1, 1.0)
        if name == "claim.png" and left["n"]:
            left["n"] -= 1
            return vision.Match(2, 2, 1.0)
        return None

    monkeypatch.setattr(ctx, "find", find)
    assert extras.claim_rewards(ctx)
    assert len(clicks) == 4  # the rewards button, then three claims
    left["n"] = 99  # a claimed button that keeps matching
    clicks.clear()
    extras.claim_rewards(ctx)
    assert len(clicks) == 1 + extras.MAX_CLAIMS


def test_detectables_feed_setup_and_words():
    names = [name for name, _, _ in config.DETECTABLES]
    assert len(names) == len(set(names))
    targets = config.DEFAULTS["text_targets"]
    assert targets["rewards.png"] == ["rewards"] and targets["inventory.png"] == ["inventory"]
    assert "e_prompt.png" not in targets and "tower_menu.png" not in targets  # screenshot only
    assert config.DEFAULTS["record_keys"]["place"] == "<ctrl>+f"


def test_first_map_card_skips_the_filter_tabs():
    """Layout from a real TDS map menu screenshot (826x1198 crop)."""
    from tds import lobby, vision

    search = vision.Match(162, 40, 1.0, 214, 24)  # "Search for Maps"
    tabs = [("All", (20, 80, 28, 20)), ("Maps", (52, 80, 46, 20)), ("Easy", (133, 80, 44, 20)),
            ("Normal", (212, 80, 70, 20)), ("Hard", (318, 80, 46, 20)), ("Insane", (400, 80, 64, 20))]
    badges = [("Very", (64, 141, 40, 20)), ("Easy", (108, 141, 44, 20)), ("Easy", (270, 141, 44, 20)),
              ("Easy", (110, 300, 44, 20)), ("Normal", (720, 618, 70, 20))]
    x, y = lobby.first_card_spot(tabs + badges, search)
    assert 17 <= x <= 166 and 132 <= y <= 280  # inside the first card, not on the Easy tab
    # Without the All Maps tab read, the search box height still keeps the tab row out
    x, y = lobby.first_card_spot(tabs[2:] + badges, search)
    assert 132 <= y <= 280
    assert lobby.first_card_spot(tabs, search) is None  # no results: no card
