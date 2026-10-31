import glob
import io
import subprocess
import zipfile

import pytest

from tds import scanner
from tds.scanner import CLEAN, DANGER, WARNING

GOOD = b"""[Info]
title=Test
[Settings]
map=Crossroads
difficulty=Easy
[DO NOT EDIT]
width=1920
height=1080
[Steps]
SpawnTower(881, 364, 1, 1)
UpgradeTower(1)
Send("w", hold:=500)
"""


def strat(steps):
    return GOOD.replace(b'Send("w", hold:=500)\n', steps.encode() + b"\n")


def level(data, name="a.strat"):
    return scanner.scan_strat(data, name, antivirus_scan=False).level


def test_clean_strat():
    assert level(GOOD) == CLEAN


@pytest.mark.parametrize("data, name", [
    (b"MZ\x90\x00" + b"\x00" * 100, "a.strat"),                       # exe header
    (GOOD.replace(b"UpgradeTower(1)", b"UpgradeTower(1)\x00\x00"), "a.strat"),  # NUL bytes
    (GOOD, "a.exe"),                                                   # bad extension
    (strat("Jump(1)"), "a.strat"),                                     # unknown command
    (GOOD.replace(b"title=Test", b"title=powershell -enc abc"), "a.strat"),
    (GOOD.replace(b"title=Test", b"title=" + b"QUJD" * 60), "a.strat"),  # base64 blob
    (strat('Send("lwin", hold:=10)'), "a.strat"),
    (strat('Send("/", hold:=10)'), "a.strat"),
    (strat('Send("!f4", hold:=10)'), "a.strat"),
    (strat("Click(5000, 100)"), "a.strat"),                            # outside the window
    (strat("SpawnTower(10, -5, 1, 2)"), "a.strat"),
])
def test_danger(data, name):
    assert level(data, name) == DANGER


@pytest.mark.parametrize("steps", [
    'Send("enter", hold:=10)',
    "Sleep(900000)",
])
def test_step_warnings(steps):
    assert level(strat(steps)) == WARNING


@pytest.mark.parametrize("change", [
    (b"title=Test", b"title=join https://evil.example"),
    (b"title=Test", "title=Te‮st".encode()),
])
def test_text_warnings(change):
    assert level(GOOD.replace(*change)) == WARNING


def test_utf16_strat_is_fine():
    assert level(GOOD.decode().encode("utf-16")) == CLEAN


def test_antivirus_unavailable_is_a_warning(monkeypatch):
    monkeypatch.setattr(scanner.sys, "platform", "linux")
    assert scanner.scan_strat(GOOD, "a.strat").level == WARNING


def test_defender_threat_is_danger(monkeypatch, tmp_path):
    fake_defender = tmp_path / "MpCmdRun.exe"
    fake_defender.write_text("")
    monkeypatch.setattr(scanner.sys, "platform", "win32")
    monkeypatch.setattr(scanner, "DEFENDER", fake_defender)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 2, "", ""))
    report = scanner.scan_strat(GOOD, "a.strat")
    assert report.level == DANGER and "Defender" in report.text()


def test_real_community_strats_have_no_danger():
    paths = glob.glob("/home/user/ultimatemacro/ultimate-macro-new-era/Resources/Strats/*.strat")
    if not paths:
        pytest.skip("reference strats not available")
    for path in paths:
        report, _ = scanner.scan_file(path, antivirus_scan=False)
        assert report.level == CLEAN, report.text()


# ---------------------------------------------------------------- images

Image = pytest.importorskip("PIL.Image")


def png(size=(20, 10), **save):
    out = io.BytesIO()
    Image.new("RGB", size, (200, 10, 10)).save(out, format="PNG", **save)
    return out.getvalue()


def jpeg():
    out = io.BytesIO()
    Image.new("RGB", (20, 10)).save(out, format="JPEG")
    return out.getvalue()


def test_clean_png_is_reencoded():
    report, clean = scanner.scan_image(png(), "a.png", antivirus_scan=False)
    assert report.level == CLEAN
    assert clean.startswith(scanner.PNG_SIG)


def test_png_with_hidden_zip_is_danger():
    report, clean = scanner.scan_image(png() + b"PK\x03\x04secret", "a.png", antivirus_scan=False)
    assert report.level == DANGER and clean is None


@pytest.mark.parametrize("data", [jpeg(), b"MZ" + b"\x00" * 50])
def test_wrong_real_format_is_danger(data):
    assert scanner.scan_image(data, "a.png", antivirus_scan=False)[0].level == DANGER


def test_metadata_warning_and_stripped():
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "PC-NAME")
    report, clean = scanner.scan_image(png(pnginfo=info), "a.png", antivirus_scan=False)
    assert report.level == WARNING
    assert b"PC-NAME" not in clean


def test_trusted_skips_image_checks_but_still_reencodes():
    report, clean = scanner.scan_image(png() + b"extra", "a.png", trusted=True, antivirus_scan=False)
    assert report.level == CLEAN and b"extra" not in clean
    assert scanner.scan_image(b"MZ" + b"\x00" * 50, "a.png", trusted=True, antivirus_scan=False)[0].level == DANGER


# ---------------------------------------------------------------- zips

def make_zip(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def test_debug_zip_allowed_members():
    data = make_zip({"events.jsonl": "{}", "session.json": "{}", "shots/0001-x.jpg": jpeg(),
                     "crops/a.png": png(), "strats/a.strat": GOOD})
    assert scanner.scan_zip(data, "s.zip", antivirus_scan=False).level == CLEAN


@pytest.mark.parametrize("member", ["../evil.exe", "/etc/passwd", "run.bat", "shots/x.exe"])
def test_debug_zip_bad_members(member):
    assert scanner.scan_zip(make_zip({member: "x"}), "s.zip", antivirus_scan=False).level == DANGER


def test_debug_zip_scans_images_inside():
    data = make_zip({"crops/a.png": png() + b"PK\x03\x04hidden"})
    assert scanner.scan_zip(data, "s.zip", antivirus_scan=False).level == DANGER
