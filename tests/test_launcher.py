import importlib
import sys
from pathlib import Path

import launcher
from tds import config


def test_root_is_next_to_the_exe(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "TDS Macro.exe"))
    try:
        frozen = importlib.reload(config)
        assert frozen.ROOT == tmp_path
        assert frozen.SETTINGS_PATH == tmp_path / "settings.json"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
    assert config.ROOT == Path(__file__).resolve().parent.parent


def test_tesseract_missing_is_false(monkeypatch):
    import pytest

    pytesseract = pytest.importorskip("pytesseract")
    monkeypatch.setattr(launcher, "TESSERACT_DEFAULT", Path("/nonexistent/tesseract.exe"))
    monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "/nonexistent/tesseract")
    assert launcher.tesseract_ok() is False
