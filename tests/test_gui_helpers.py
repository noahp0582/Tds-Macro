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
    (config.TEMPLATES / "play.png").write_bytes(b"x")
    status = gui.setup_status(cfg, strat, tesseract=False)
    assert "modes/Easy.png" in status["missing"] and "play.png" not in status["missing"]
    assert len(status["required"]) == len(gui.REQUIRED) + 1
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
