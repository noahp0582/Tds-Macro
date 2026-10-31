import pytest

pytest.importorskip("tkinter")
gui = pytest.importorskip("gui")

from tds import config  # noqa: E402
from tds.strat import parse  # noqa: E402


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STRATS", tmp_path / "strats")
    monkeypatch.setattr(config, "TEMPLATES", tmp_path / "templates")
    for folder in (config.STRATS / "community", config.STRATS / "quarantine", config.TEMPLATES / "modes"):
        folder.mkdir(parents=True)
    return tmp_path


def test_setup_status_counts_missing(folders):
    cfg = config.load("/nonexistent")
    strat = parse("[Settings]\nmap=Crossroads\ndifficulty=Easy\n[Steps]\nSleep(1)\n")
    (config.TEMPLATES / "e_prompt.png").write_bytes(b"x")
    status = gui.setup_status(cfg, strat, tesseract=False)
    assert status["missing"] == ["tower_menu.png"]  # everything with words is found by its text
    assert status["required"] == gui.REQUIRED
    assert status["routes"] == list(gui.ROUTES) and not status["done"]
    for name in status["required"]:
        (config.TEMPLATES / name).write_bytes(b"x")
    cfg["ui"]["routes_ok"] = {name: True for name in gui.ROUTES}
    assert gui.setup_status(cfg, strat, tesseract=True)["done"]


def test_list_strats_skips_quarantine(folders):
    (config.STRATS / "a.strat").write_text("x")
    (config.STRATS / "community" / "b.strat").write_text("x")
    (config.STRATS / "quarantine" / "c.strat").write_text("x")
    assert [p.name for p in gui.list_strats()] == ["a.strat", "b.strat"]


def test_every_phase_has_plain_words():
    phases = {"idle", "launch", "lobby", "selecting_mode", "lobby_load", "selecting_map", "match_start",
              "playing_step", "waiting_for_end"}
    assert phases <= set(gui.PHASES)


def test_parse_route():
    assert gui.parse_route("s 1900, A 1800") == [["s", 1900], ["a", 1800]]
    assert gui.route_text([["s", 1900], ["a", 1800]]) == "s 1900, a 1800"
    with pytest.raises(ValueError):
        gui.parse_route("s fast")


# ---------------------------------------------------------------- phone control glue

STRAT_TEXT = "[Info]\ntitle={title}\n[Settings]\nmap={map}\ndifficulty=Easy\n[Steps]\nSleep(1)\n"


@pytest.fixture
def app(folders, monkeypatch, tmp_path):
    import tkinter

    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config.load, "__defaults__", (tmp_path / "settings.json",))
    monkeypatch.setattr(config.save, "__defaults__", (tmp_path / "settings.json",))
    monkeypatch.setattr(gui.launcher, "tesseract_ok", lambda: True)
    monkeypatch.setattr(config, "LOAD_WARNING", "")
    for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel"):
        # a modal dialog would wait forever on a build machine
        monkeypatch.setattr(gui.messagebox, name, lambda *a, **k: pytest.fail(f"unexpected dialog: {a}"))
    (config.STRATS / "a.strat").write_text(STRAT_TEXT.format(title="Coin farm", map="Dead Ahead"))
    (config.STRATS / "community" / "b.strat").write_text(STRAT_TEXT.format(title="Mini rush", map="Crossroads"))
    try:
        window = gui.App()
    except tkinter.TclError:
        pytest.skip("no display")
    window.withdraw()
    yield window
    window.destroy()


def from_phone(app, fn):
    """Run fn on a worker thread (like the Discord bot) while the GUI loop keeps running."""
    import threading
    import time

    box = {}
    worker = threading.Thread(target=lambda: box.setdefault("value", fn()))
    worker.start()
    deadline = time.time() + 15
    while worker.is_alive() and time.time() < deadline:
        app.update()
        time.sleep(0.01)
    return box.get("value")


def test_phone_list_matches_home_dropdown(app):
    bridge = gui.GuiBridge(app)
    rows = from_phone(app, bridge.list_strats)
    assert [title for title, _, _ in rows] == list(app.home.picker.cget("values"))
    assert rows[1] == ("Mini rush  (community)", "Crossroads", "Easy")


def test_phone_status_pause_and_stop_when_idle(app):
    bridge = gui.GuiBridge(app)
    assert from_phone(app, bridge.status)["running"] is False
    assert from_phone(app, bridge.pause) == "Not running."
    assert from_phone(app, bridge.stop) == "Not running."


def test_phone_switch_selects_on_home(app):
    bridge = gui.GuiBridge(app)
    reply = from_phone(app, lambda: bridge.switch(1))
    assert reply == "Selected Mini rush. Send !start to begin."
    assert app.home.strat.get() == "Mini rush  (community)"
    assert "gone" in from_phone(app, lambda: bridge.switch(9))


def test_phone_switch_while_running_waits_for_match(app, monkeypatch):
    switched = []
    app.home.runner = type("R", (), {"switch_strat": lambda self, s: switched.append(s.title)})()
    monkeypatch.setattr(app.home, "running", lambda: True)
    reply = from_phone(app, lambda: gui.GuiBridge(app).switch(0))
    assert reply == "Switching to Coin farm after this match." and switched == ["Coin farm"]


def test_phone_start_without_dialogs(app):
    app.home.strat.set("")  # any dialog would fail the test through the fixture
    assert "Pick a strat" in app.home.start(interactive=False)


def test_timed_out_phone_command_never_runs_later(app):
    ran = []
    result = app.call_wait(lambda: ran.append(1) or "done", timeout=0.05)  # GUI loop not pumped: times out
    assert result is None
    app.drain()
    assert ran == []


def test_terms_asked_once_per_version(monkeypatch):
    from types import SimpleNamespace

    from tds import community

    saved, asked = [], []
    monkeypatch.setattr(config, "save", lambda cfg: saved.append(cfg["community"]["terms_version"]))
    app = SimpleNamespace(cfg=config.load("/nonexistent"))

    assert not gui.ensure_terms(app, ask=lambda a, text: asked.append(text) or False)  # Cancel
    assert saved == [] and app.cfg["community"]["terms_version"] == 0

    assert gui.ensure_terms(app, ask=lambda a, text: asked.append(text) or True)
    assert gui.ensure_terms(app, ask=lambda a, text: pytest.fail("asked again for the same version"))
    assert saved == [community.TERMS_VERSION] and len(asked) == 2

    monkeypatch.setattr(community, "TERMS_VERSION", community.TERMS_VERSION + 1)
    assert gui.ensure_terms(app, ask=lambda a, text: asked.append(text) or True) and len(asked) == 3
