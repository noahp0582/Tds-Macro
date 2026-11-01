import json

import pytest

from tds import config, devlog, tuner, vision
from tds.context import Context
from tds.devlog import DevLog

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def dev_cfg(**dev):
    cfg = config.load("/nonexistent")
    cfg["dev"].update({"enabled": True, **dev})
    return cfg


def fake_grab(color=(40, 40, 40)):
    return lambda box: Image.new("RGB", (max(1, int(box[2])), max(1, int(box[3]))), color)


def events(log):
    return [json.loads(line) for line in (log.dir / "events.jsonl").read_text().splitlines()]


# ---------------------------------------------------------------- devlog

def test_disabled_devlog_writes_nothing(tmp_path):
    log = DevLog(config.load("/nonexistent"), root=tmp_path)
    log.event("x")
    log.shot("x", (0, 0, 10, 10))
    assert log.close() is None
    assert list(tmp_path.iterdir()) == []


def test_events_and_session_without_secrets(tmp_path):
    cfg = dev_cfg(token="ghp_secret")
    cfg["webhook"]["url"] = "https://discord.com/api/webhooks/1/secret"
    log = DevLog(cfg, root=tmp_path)
    log.event("phase", name="lobby")
    log.session_info(cfg, [], (0, 0, 1920, 1080))
    log.close()
    assert events(log)[0]["kind"] == "phase"
    session = (log.dir / "session.json").read_text()
    assert "ghp_secret" not in session and "webhooks/1/secret" not in session


def test_shot_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(devlog, "SHOT_CAP", 3)
    log = DevLog(dev_cfg(), root=tmp_path)
    log._grab = fake_grab()
    names = [log.shot(f"s{i}", (0, 0, 64, 64)) for i in range(5)]
    log.close()
    assert names[3] is None and names[4] is None
    assert len(list((log.dir / "shots").glob("*.jpg"))) == 3
    assert sum(e["kind"] == "shot_cap" for e in events(log)) == 1


def test_find_miss_crops_and_rate_limits_shots(tmp_path):
    log = DevLog(dev_cfg(), root=tmp_path)
    log._grab = fake_grab()
    client = (0, 0, 1920, 1080)
    near = vision.Match(100, 100, 0.66, 20, 20)
    for _ in range(3):
        log.find("ready.png", client, None, near, 0.7, None, 5)
    log.close()
    kinds = [e["kind"] for e in events(log)]
    assert kinds.count("find") == 3
    assert kinds.count("shot") == 1  # rate limited to one per template per 3 s
    assert len(list((log.dir / "crops").glob("ready.png-near-*.png"))) == 3


def test_disabled_context_passes_through():
    ctx = Context(config.load("/nonexistent"), log=lambda _: None, dry_run=True)
    ctx.log("hello")
    ctx.phase("lobby")  # no dev log, no error


# ---------------------------------------------------------------- route + region

def test_route_correction_finds_prompt(monkeypatch):
    from tds import lobby

    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    calls = {"n": 0}
    held = []

    def wait_for(name, timeout_s, area=None, confidence=None, interval_ms=300):
        calls["n"] += 1
        return vision.Match(1, 1, 0.9) if calls["n"] == 4 else None  # found on the 3rd correction

    monkeypatch.setattr(ctx, "wait_for", wait_for)
    monkeypatch.setattr(ctx, "hold", lambda key, ms: held.append((key, ms)))
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    recorded = []
    monkeypatch.setattr(ctx.dev, "event", lambda kind, **data: recorded.append((kind, data)))
    assert lobby.find_e_prompt(ctx, "map_model")
    assert held == [("a", 150), ("d", 300), ("a", 150), ("w", 150)]
    assert recorded[-1][1]["x"] == 0 and recorded[-1][1]["y"] == 150


def test_route_correction_gives_up(monkeypatch):
    from tds import lobby

    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "wait_for", lambda *a, **k: None)
    monkeypatch.setattr(ctx, "hold", lambda key, ms: None)
    monkeypatch.setattr(ctx, "sleep", lambda ms: None)
    assert not lobby.find_e_prompt(ctx, "vote_board")


def test_region_suggestion(monkeypatch):
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1000, 1000))
    monkeypatch.setattr(vision, "ocr", lambda client, fraction: "garbage")
    monkeypatch.setattr(vision, "ocr_words", lambda client, fraction: [("Crossroads", (400, 30, 100, 20))])
    recorded = []
    monkeypatch.setattr(ctx.dev, "event", lambda kind, **data: recorded.append((kind, data)))
    text = ctx.ocr_expect("map_name", ["Crossroads"])
    assert "Crossroads" in text
    kind, data = recorded[-1]
    assert kind == "region_suggestion"
    assert data["suggestion"] == [0.385, 0.027, 0.13, 0.026]  # word box + 15% padding


# ---------------------------------------------------------------- tuner

def write_session(root, name, records):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_text("\n".join(json.dumps(r) for r in records))
    return folder


def finds(template, scores, threshold=0.7):
    return [{"kind": "find", "template": template, "score": s, "threshold": threshold, "found": s >= threshold}
            for s in scores]


def test_confidence_lowered_with_limits():
    cfg = config.load("/nonexistent")
    events_ = finds("ready.png", [0.75, 0.74, 0.76, 0.66, 0.65, 0.67])
    assert tuner.tune_confidence(events_, cfg, set())["ready.png"][1] == 0.67
    assert tuner.tune_confidence(finds("ready.png", [0.75, 0.66, 0.65, 0.67]), cfg, set()) == {}  # 1 hit
    assert tuner.tune_confidence(events_, cfg, {"ready.png"}) == {}  # locked
    floor = finds("x.png", [0.62, 0.63, 0.64, 0.55, 0.56, 0.57], threshold=0.61)
    assert tuner.tune_confidence(floor, cfg, set())["x.png"][1] == 0.60


def test_timeouts_only_grow_and_cap():
    cfg = config.load("/nonexistent")
    ok = [{"kind": "phase", "prev_key": "lobby_load", "prev_ms": 80000, "prev_ok": True},
          {"kind": "phase", "prev_key": "step", "prev_ms": 10000, "prev_ok": True},
          {"kind": "phase", "prev_key": "lobby", "prev_ms": 999999, "prev_ok": True},
          {"kind": "phase", "prev_key": "selecting_map", "prev_ms": 999999, "prev_ok": False}]
    changes = tuner.tune_timeouts([ok], cfg)
    assert changes["lobby_load"][1] == 120
    assert "step" not in changes  # would shrink
    assert changes["lobby"][1] == 3 * config.DEFAULTS["timeouts"]["lobby"]  # capped
    assert "selecting_map" not in changes  # ended in a recovery


def test_routes_need_two_agreeing_corrections():
    cfg = config.load("/nonexistent")
    route = cfg["routes"]["map_model"] = [["s", 1900], ["a", 1800]]  # fixed here so new defaults don't matter

    def corr(x, y):
        return {"kind": "route_correction", "route": "map_model", "keys": route, "x": x, "y": y, "success": True}

    assert tuner.tune_routes([[corr(-150, 0)]], cfg) == {}
    changes = tuner.tune_routes([[corr(-150, 0)], [corr(-300, 150)]], cfg)
    assert changes["map_model"][1] == [["s", 1900], ["a", 2025]]  # a +225 ms (median), y not agreed
    big = tuner.tune_routes([[corr(-900, 0), corr(-900, 0)]], cfg)
    assert big["map_model"][1] == [["s", 1900], ["a", 2100]]  # capped at 300 ms
    stale = {**corr(-150, 0), "keys": [["s", 1]]}
    assert tuner.tune_routes([[stale, stale]], cfg) == {}  # made with an older route


def test_regions_need_two_overlapping_suggestions():
    cfg = config.load("/nonexistent")
    current = cfg["regions"]["map_name"]

    def sug(box):
        return {"kind": "region_suggestion", "region": "map_name", "current": current, "suggestion": box}

    assert tuner.tune_regions([[sug([0.4, 0.02, 0.2, 0.04])]], cfg) == {}
    changes = tuner.tune_regions([[sug([0.4, 0.02, 0.2, 0.04]), sug([0.41, 0.021, 0.2, 0.04])]], cfg)
    new = changes["map_name"][1]
    assert 0.40 <= new[0] <= 0.41 and new[2] == pytest.approx(0.2)
    message = [[{**sug([0.1, 0.1, 0.1, 0.1]), "region": "message", "current": cfg["regions"]["message"]}] * 2]
    assert tuner.tune_regions(message, cfg) == {}


def test_empty_log_changes_nothing(tmp_path):
    session = write_session(tmp_path, "20260101-000000", [])
    cfg = config.load("/nonexistent")
    new, changes, actions = tuner.tune([session], cfg, tmp_path / "candidates")
    assert new == cfg and changes == [] and actions == []


def crop_file(folder, name, value):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("L", (30, 20), value).save(path)
    return path


def test_template_refresh_and_candidate(tmp_path):
    pytest.importorskip("cv2")
    session = tmp_path / "s"
    crop_file(session, "crops/play.png-besthit.png", 200)
    records = finds("play.png", [0.72, 0.74, 0.73]) + [
        {"kind": "crop", "template": "play.png", "crop_kind": "besthit", "score": 0.74, "file": "crops/play.png-besthit.png"}]
    import numpy as np
    pattern = (np.indices((20, 30)).sum(axis=0) % 7 * 30).astype("uint8")
    for i in range(3):
        path = session / f"crops/ready.png-near-{i:03d}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(pattern).save(path)
        records.append({"kind": "crop", "template": "ready.png", "crop_kind": "near", "score": 0.66 - i / 100,
                        "file": f"crops/ready.png-near-{i:03d}.png"})
    records += finds("ready.png", [0.66, 0.65, 0.64])
    actions = tuner.tune_templates(records, session, set(), tmp_path / "candidates")
    kinds = {(a[0], a[1]) for a in actions}
    assert ("replace", "play.png") in kinds
    assert ("candidate", "ready.png") in kinds
    (tmp_path / "candidates").mkdir()
    (tmp_path / "candidates" / "ready.png.json").write_text("{}")
    actions = tuner.tune_templates(records, session, {"play.png"}, tmp_path / "candidates")
    assert [(a[0], a[1]) for a in actions] == [("replace", "ready.png")]  # 2nd session in a row; play locked


def test_apply_and_revert(tmp_path):
    templates = tmp_path / "templates"
    templates.mkdir()
    Image.new("L", (30, 20), 10).save(templates / "play.png")
    settings = tmp_path / "settings.json"
    devlogs = tmp_path / "devlogs"
    session = devlogs / "20260101-000000"
    crop_file(session, "crops/play.png-besthit.png", 200)
    records = finds("play.png", [0.72, 0.74, 0.73]) + [
        {"kind": "crop", "template": "play.png", "crop_kind": "besthit", "score": 0.74, "file": "crops/play.png-besthit.png"},
        {"kind": "phase", "prev_key": "lobby_load", "prev_ms": 80000, "prev_ok": True}]
    (session / "events.jsonl").write_text("\n".join(json.dumps(r) for r in records))
    cfg = config.load("/nonexistent")
    changes = tuner.apply_tune(cfg, session, log=lambda _: None, settings_path=settings, templates_dir=templates)
    assert {c["what"] for c in changes} == {"timeout lobby_load", "template play.png"}
    assert cfg["timeouts"]["lobby_load"] == 120
    assert Image.open(templates / "play.png").getpixel((0, 0)) == 200
    assert (session / "tuning.json").exists()
    message = tuner.revert_last_tune(cfg, devlogs, settings_path=settings, templates_dir=templates)
    assert "Reverted" in message
    assert cfg["timeouts"]["lobby_load"] == config.DEFAULTS["timeouts"]["lobby_load"]
    assert Image.open(templates / "play.png").getpixel((0, 0)) == 10


def test_normalize_route():
    assert tuner._normalize([["s", 100], ["w", 40], ["a", 10], ["a", 5], ["d", 15]]) == [["s", 60]]


# ---------------------------------------------------------------- upload

class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, json.dumps(body or {})

    def json(self):
        return self._body


class FakeGitHub:
    def __init__(self, branch_exists=False, fail_put=False):
        self.calls = []
        self.branch_exists = branch_exists
        self.fail_put = fail_put

    def request(self, method, url, headers=None, timeout=None, json=None, params=None):
        self.calls.append((method, url.split("/repos/noahp0582/Tds-Macro")[-1], json))
        if method == "GET" and "/branches/" in url:
            return FakeResponse(200 if self.branch_exists else 404)
        if method == "GET" and url.endswith("Tds-Macro"):
            return FakeResponse(200, {"default_branch": "main"})
        if method == "GET" and "/git/ref/heads/" in url:
            return FakeResponse(200, {"object": {"sha": "abc"}})
        if method == "GET" and "/contents/" in url:
            return FakeResponse(404)
        if method == "PUT" and self.fail_put:
            return FakeResponse(403, {"message": "denied"})
        return FakeResponse(201)


def test_upload_creates_branch_and_splits(tmp_path, monkeypatch):
    monkeypatch.setattr(devlog, "UPLOAD_PART_BYTES", 1000)
    session = tmp_path / "20260101-000000"
    (session / "video").mkdir(parents=True)
    (session / "events.jsonl").write_text("{}")
    (session / "video" / "match-001.mp4").write_bytes(b"x" * 2500)
    cfg = dev_cfg(token="t")
    http = FakeGitHub()
    assert devlog.upload_session(cfg, session, log=lambda _: None, http=http) is None
    posts = [c for c in http.calls if c[0] == "POST"]
    assert posts and posts[0][2] == {"ref": "refs/heads/devlogs", "sha": "abc"}
    puts = [c[1] for c in http.calls if c[0] == "PUT"]
    assert puts[0].endswith("devlogs/20260101-000000/20260101-000000.zip")
    assert [p.rsplit("/", 1)[-1] for p in puts[1:]] == ["match-001.mp4.part01", "match-001.mp4.part02", "match-001.mp4.part03"]


def test_upload_error_keeps_files(tmp_path):
    session = tmp_path / "20260101-000000"
    session.mkdir()
    (session / "events.jsonl").write_text("{}")
    error = devlog.upload_session(dev_cfg(token="t"), session, log=lambda _: None, http=FakeGitHub(True, fail_put=True))
    assert "403" in error
    assert (session / "events.jsonl").exists() and session.with_suffix(".zip").exists()


def test_upload_validates_repo():
    assert "owner/name" in devlog.upload_session(dev_cfg(token="t", repo="not a repo"), "x", log=lambda _: None)


# ---------------------------------------------------------------- vision + video

def test_best_match_reports_score_on_miss(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    rng = np.random.default_rng(1)
    screen = (rng.random((1080, 1920, 3)) * 255).astype("uint8")
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    patch = (rng.random((40, 80, 3)) * 255).astype("uint8")  # not on screen
    Image.fromarray(patch).save(tmp_path / "btn.png")
    monkeypatch.setattr(vision, "grab", lambda box: Image.fromarray(
        screen[int(box[1]):int(box[1] + box[3]), int(box[0]):int(box[0] + box[2])]))
    best = vision.best_match("btn.png", (0, 0, 1920, 1080))
    assert best is not None and best.score < 0.7 and best.w > 0
    assert vision.find("btn.png", (0, 0, 1920, 1080), confidence=0.7) is None


def test_video_records_and_enforces_budget(tmp_path):
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from tds.video import VideoRecorder

    cfg = dev_cfg(video_fps=10, video_budget_mb=1)
    ctx = Context(cfg, log=lambda _: None, dev=DevLog(cfg, root=tmp_path))
    ctx.client = lambda: (0, 0, 640, 360)
    frames = lambda client: (np.random.default_rng(0).random((360, 640, 3)) * 255).astype("uint8")
    recorder = VideoRecorder(ctx, grab=frames)
    recorder.start("match")
    import time
    time.sleep(0.6)
    recorder.stop()
    clip = recorder.dir / "match-001.mp4"
    capture = cv2.VideoCapture(str(clip))
    assert capture.read()[0]
    capture.release()
    (recorder.dir / "lobby-001.mp4").write_bytes(b"x" * 900_000)
    (recorder.dir / "lobby-002.mp4").write_bytes(b"x" * 900_000)
    recorder.enforce_budget()
    assert not (recorder.dir / "lobby-001.mp4").exists()


# ---------------------------------------------------------------- full dry run

def test_dry_run_with_dev_mode(tmp_path, monkeypatch):
    import tds.context as C
    from tds import runner
    from tds.strat import parse

    original = C.Context.sleep
    monkeypatch.setattr(C.Context, "sleep", lambda self, ms: original(self, min(ms, 1)))
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config, "TEMPLATES", tmp_path / "templates")
    cfg = dev_cfg(auto_tune=True)
    dev = DevLog(cfg, capture=False, root=tmp_path / "devlogs")
    ctx = Context(cfg, log=lambda _: None, dry_run=True, dev=dev)
    strat = parse("[Settings]\nmap=Crossroads\ndifficulty=Easy\n[Steps]\nSpawnTower(10, 10, 1, a)\nUpgradeTower(a)\n")
    runner.Runner(ctx, [strat], max_matches=1).run()
    kinds = {e["kind"] for e in events(dev)}
    assert {"log", "phase", "input", "walk", "step_start", "step_end", "result"} <= kinds
    assert (dev.dir / "session.json").exists()
    assert (dev.dir / "tuning.json").exists()


# ---------------------------------------------------------------- logs folder

def test_custom_logs_folder_used_everywhere(tmp_path):
    folder = tmp_path / "my logs"
    cfg = dev_cfg(folder=str(folder))
    assert devlog.logs_folder(cfg) == folder
    log = DevLog(cfg)
    log.close()
    assert log.dir.parent == folder
    assert devlog.latest_session(devlog.logs_folder(cfg)) == log.dir
    assert tuner.revert_last_tune(cfg) == "No auto-tune to revert"  # looks in the custom folder


def test_unwritable_logs_folder_refused(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(OSError):
        devlog.check_writable(blocker / "sub")


# ---------------------------------------------------------------- gave-up pictures

def gave_up_ctx(tmp_path, monkeypatch, capture=True):
    from tds import textread

    cfg = dev_cfg()
    ctx = Context(cfg, log=lambda _: None, dev=DevLog(cfg, capture=capture, root=tmp_path))
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    shots = []
    monkeypatch.setattr(ctx.dev, "shot", lambda label, client, marks=(): shots.append((label, marks)))
    words = [("Plays", (900, 700, 80, 30)), ("Shop", (1000, 700, 60, 30))]
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: words)
    return ctx, shots


def test_gave_up_picture_shows_where_it_looked_and_what_it_read(tmp_path, monkeypatch):
    ctx, shots = gave_up_ctx(tmp_path, monkeypatch)
    assert ctx.wait_for("play.png", 0) is None
    assert ctx.wait_for("play.png", 0) is None  # within 30 s: no second picture
    assert len(shots) == 1
    label, marks = shots[0]
    assert label == "gave-up-play.png"
    assert marks[0] == ((0, 0, 1920, 1080), "red", "looked for: play")
    assert [(color, text) for _, color, text in marks[1:]] == [("yellow", "Plays"), ("yellow", "Shop")]
    ctx.dev.close()
    gave = [e for e in events(ctx.dev) if e["kind"] == "gave_up"]
    assert len(gave) == 2 and gave[0]["read"] == "Plays Shop"


def test_no_gave_up_picture_in_a_test_run(tmp_path, monkeypatch):
    from tds import textread

    ctx, shots = gave_up_ctx(tmp_path, monkeypatch, capture=False)
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: pytest.fail("no extra screen read"))
    ctx.wait_for("play.png", 0)
    assert shots == []
