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


def test_corrupt_settings_fall_back_to_defaults(tmp_path):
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
