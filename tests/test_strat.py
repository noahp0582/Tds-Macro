import pytest

from tds import strat as S

SAMPLE = """[Info]
title=Test farm
author=me

[Settings]
map=Crossroads
difficulty=Easy
requiredTowers=Scout, Commander
autoSkip=ON
chainInterval=10

[DO NOT EDIT]
width=1920
height=1009

[Steps]
SpawnTower(881, 364, 1, 1)
UpgradeTower(1)
UpgradeTower(1, true, 3, 2, 4)  ; with a comment
SpawnTower(1092, 460, 2, DJ)
ChangeTargets(1, strongest)
CloneTower(1, 900, 400, 500)
CloneTower(1, 900, 400)
BrawlerReposition(1, 950, 410)
EnforcerReposition(1, 2, 960, 420)
ActivateRaiseTheDead()
ActivateEnforcerVan(1000)
SetDJTrack("red")
ToggleAutoskip()
Click(100, 200, Right)
Send("w", hold:=950)
Sleep(1500)
Commander := true
SellTower(1)
"""


def test_parse_sections():
    strat = S.parse(SAMPLE)
    assert strat.title == "Test farm"
    assert strat.map == "Crossroads"
    assert strat.difficulty == "Easy"
    assert strat.required_towers == ["Scout", "Commander"]
    assert strat.size == (1920, 1009)
    assert strat.flag("autoSkip")
    assert not strat.flag("autoChain")
    assert strat.number("chainInterval", 20) == 10
    assert len(strat.steps) == 18


def test_parse_step_args():
    steps = {s.raw: s for s in S.parse(SAMPLE).steps}
    assert steps["SpawnTower(881, 364, 1, 1)"].args == (881, 364, 1, "1")
    assert steps["UpgradeTower(1)"].args == ("1", False, 1, 0, 0)
    assert steps["UpgradeTower(1, true, 3, 2, 4)"].args == ("1", True, 3, 2, 4)
    assert steps["ChangeTargets(1, strongest)"].args == ("1", "Strongest")
    assert steps["CloneTower(1, 900, 400)"].args == ("1", 900, 400, 0)
    assert steps["ActivateRaiseTheDead()"].args == (0,)
    assert steps['SetDJTrack("red")'].args == ("red",)
    assert steps["Click(100, 200, Right)"].args == (100, 200, "right")
    assert steps['Send("w", hold:=950)'].args == ("w", 950)
    assert steps["Commander := true"].name == "Commander"


def test_round_trip():
    strat = S.parse(SAMPLE)
    again = S.parse(S.dumps(strat))
    assert [s.args for s in again.steps] == [s.args for s in strat.steps]
    assert [s.name for s in again.steps] == [s.name for s in strat.steps]
    assert again.settings == strat.settings
    assert again.size == strat.size


@pytest.mark.parametrize(
    "line, message",
    [
        ("Jump(1)", "unknown command"),
        ("SpawnTower(1, 2, 9, a)", "slot"),
        ("SpawnTower(1, two, 1, a)", "whole number"),
        ("UpgradeTower()", "tower id"),
        ("UpgradeTower(1, 0)", "count"),
        ("ChangeTargets(1, sideways)", "target"),
        ("ToggleAutoskip(1)", "no arguments"),
        ("hello", "not a command"),
    ],
)
def test_bad_lines_name_line_number(line, message):
    with pytest.raises(S.StratError, match=f"Line 7: .*{message}"):
        S.parse_step(line, 7)


def test_missing_steps():
    with pytest.raises(S.StratError, match="No \\[Steps\\]"):
        S.parse("[Settings]\nmap=x\n")


def test_default_size_when_missing():
    assert S.parse("[Steps]\nSleep(10)\n").size == S.DEFAULT_SIZE


def test_utf16_file(tmp_path):
    path = tmp_path / "a.strat"
    path.write_bytes(SAMPLE.encode("utf-16"))
    assert S.load(path).map == "Crossroads"


def test_scale_point():
    assert S.scale_point(960, 540, (1920, 1080), (0, 0, 1280, 720)) == (640, 360)
    assert S.scale_point(960, 540, (1920, 1080), (100, 50, 1920, 1080)) == (1060, 590)


def test_unknown_tower_refs():
    strat = S.parse("[Steps]\nUpgradeTower(5)\nSpawnTower(1,1,1,5)\nSellTower(5)\nSellTower(5)\n")
    problems = S.unknown_tower_refs(strat)
    assert problems == ["Line 2: tower 5 is not placed yet", "Line 5: tower 5 is not placed yet"]
