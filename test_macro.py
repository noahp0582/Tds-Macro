import json

import pytest

from macro import (
    StratError,
    append_stat,
    load_strat,
    parse_number,
    read_stats,
    summarize,
)


def good_strat():
    return {
        "name": "Test",
        "map": "Crossroads",
        "mode": "Easy",
        "steps": [
            {"wave": 1, "action": "place", "slot": 1, "pos": [0.4, 0.5], "cost": 350},
            {"wave": 1, "action": "skip"},
            {"wave": 3, "action": "target", "pos": [0.4, 0.5], "mode": "strongest"},
            {"wave": 4, "action": "upgrade", "pos": [0.4, 0.5], "cost": 600},
            {"wave": 8, "action": "ability", "pos": [0.4, 0.5], "repeat_every": 30},
            {"wave": 12, "action": "sell", "pos": [0.4, 0.5]},
        ],
    }


def write(tmp_path, strat):
    path = tmp_path / "strat.json"
    path.write_text(json.dumps(strat))
    return path


def test_load_valid_strat(tmp_path):
    assert load_strat(write(tmp_path, good_strat()))["name"] == "Test"


@pytest.mark.parametrize(
    "index, change, message",
    [
        (0, {"action": "jump"}, "unknown action"),
        (0, {"wave": 0}, "wave"),
        (0, {"pos": [0.4, 1.5]}, "pos"),
        (0, {"slot": 6}, "slot"),
        (2, {"mode": "random"}, "target mode"),
        (3, {"cost": -5}, "cost"),
    ],
)
def test_load_rejects_bad_step(tmp_path, index, change, message):
    strat = good_strat()
    strat["steps"][index].update(change)
    with pytest.raises(StratError, match=f"Step {index + 1}: .*{message}"):
        load_strat(write(tmp_path, strat))


def test_load_rejects_missing_map(tmp_path):
    strat = good_strat()
    del strat["map"]
    with pytest.raises(StratError, match="map"):
        load_strat(write(tmp_path, strat))


def test_load_rejects_bad_json(tmp_path):
    path = tmp_path / "strat.json"
    path.write_text("{not json")
    with pytest.raises(StratError, match="not valid JSON"):
        load_strat(path)


@pytest.mark.parametrize(
    "text, expected",
    [("Wave 12", 12), ("WAVE 3/40", 3), ("$1,250", 1250), ("~~", None), ("", None)],
)
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_stats_round_trip(tmp_path):
    path = tmp_path / "stats.csv"
    append_stat({"strat": "A", "result": "win", "seconds": 600}, path)
    append_stat({"strat": "A", "result": "loss", "seconds": 300}, path)
    append_stat({"strat": "A", "result": "win", "seconds": 900}, path)
    summary = summarize(read_stats(path))
    assert summary["games"] == 3
    assert summary["wins"] == 2
    assert summary["losses"] == 1
    assert summary["win_rate"] == pytest.approx(2 / 3)
    assert summary["avg_time"] == pytest.approx(600)


def test_summarize_empty():
    assert summarize([])["win_rate"] == 0.0
