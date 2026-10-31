import pytest

from tds import config, textread, vision
from tds.context import Context

WORDS = [("Wave", (10, 10, 40, 12)), ("12", (55, 10, 20, 12)),
         ("Play", (500, 600, 50, 20)), ("Again!", (555, 600, 60, 20)), ("READY", (900, 700, 70, 22))]


def test_find_phrase_multiword_case_and_punctuation():
    assert textread.find_phrase(WORDS, ["play again"]) == (500, 600, 115, 20)
    assert textread.find_phrase(WORDS, ["ready"]) == (900, 700, 70, 22)
    assert textread.find_phrase(WORDS, ["victory", "wave 12"]) == (10, 10, 65, 12)  # first phrase that is there
    assert textread.find_phrase(WORDS, ["again play"]) is None
    assert textread.find_phrase([], ["ready"]) is None


def test_phrases_for():
    targets = config.DEFAULTS["text_targets"]
    assert "play again" in textread.phrases_for("play_again.png", targets)
    assert textread.phrases_for("modes/Hardcore.png", targets) == ["Hardcore"]
    assert textread.phrases_for("maps/Dead Ahead.png", targets) == ["Dead Ahead"]
    assert textread.phrases_for("e_prompt.png", targets) == []  # no text: needs a screenshot


def test_words_in_reuses_a_recent_read(monkeypatch):
    reads = []
    monkeypatch.setattr(textread, "image_words", lambda image: reads.append(1) or [("Ready", (1, 2, 3, 4))])
    grab = lambda box: None  # noqa: E731
    textread._cache.clear()
    first = textread.words_in((100, 200, 300, 400), grab)
    second = textread.words_in((100, 200, 300, 400), grab)
    assert first == second == [("Ready", (101, 202, 3, 4))] and len(reads) == 1
    monkeypatch.setattr(textread.time, "time", lambda: 10 ** 10)  # much later: read again
    textread.words_in((100, 200, 300, 400), grab)
    assert len(reads) == 2


def test_context_find_uses_words_without_screenshot(monkeypatch, tmp_path):
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)  # no screenshots at all
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: WORDS)
    match = ctx.find("play_again.png")
    assert (match.x, match.y) == (557, 610)
    assert ctx.find("victory.png") is None
    assert ctx.find("e_prompt.png") is None  # nothing to read for it


def test_custom_words_from_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    ctx.cfg["text_targets"]["victory.png"] = ["wave 12"]
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: WORDS)
    assert ctx.find("victory.png") is not None


def test_screenshot_still_wins_when_captured(monkeypatch, tmp_path):
    (tmp_path / "ready.png").write_bytes(b"x")
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(vision, "best_match", lambda *a: vision.Match(1, 2, 0.95, 4, 4))
    monkeypatch.setattr(textread, "words_in", lambda *a, **k: pytest.fail("should use the screenshot"))
    assert ctx.find("ready.png").score == 0.95


def test_words_rescue_an_outdated_screenshot(monkeypatch, tmp_path):
    (tmp_path / "ready.png").write_bytes(b"x")
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(vision, "best_match", lambda *a: vision.Match(1, 2, 0.3, 4, 4))  # image misses
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: WORDS)
    events = []
    monkeypatch.setattr(ctx.dev, "event", lambda kind, **data: events.append((kind, data)))
    match = ctx.find("ready.png")
    assert (match.x, match.y) == (935, 711)
    assert ("find_text", True) in [(k, d.get("fallback")) for k, d in events]


def test_word_fallback_is_throttled_when_a_screenshot_exists(monkeypatch, tmp_path):
    (tmp_path / "skip.png").write_bytes(b"x")
    monkeypatch.setattr(vision, "TEMPLATES", tmp_path)
    ctx = Context(config.load("/nonexistent"), log=lambda _: None)
    monkeypatch.setattr(ctx, "client", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(vision, "best_match", lambda *a: vision.Match(1, 2, 0.3, 4, 4))
    reads = []
    monkeypatch.setattr(textread, "words_in", lambda box, grab=None: reads.append(1) or [])
    clock = {"now": 1000.0}
    monkeypatch.setattr("tds.context.time.time", lambda: clock["now"])
    for _ in range(4):  # four misses within half a second
        ctx.find("skip.png")
        clock["now"] += 0.1
    assert len(reads) == 1
    clock["now"] += 2.0
    ctx.find("skip.png")
    assert len(reads) == 2


def test_windows_reader_result_is_parsed(monkeypatch):
    import sys
    import types

    calls = []

    def recognize_pil_sync(image, lang):
        calls.append(lang)
        if lang == "en-US":
            raise AssertionError("language not installed")
        return {"lines": [{"words": [{"text": "Play", "bounding_rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
                                     {"text": "Again", "bounding_rect": {"x": 5, "y": 2, "width": 6, "height": 4}}]}]}

    monkeypatch.setitem(sys.modules, "winocr", types.SimpleNamespace(recognize_pil_sync=recognize_pil_sync))
    assert textread._windows_words(None) == [("Play", (1, 2, 3, 4)), ("Again", (5, 2, 6, 4))]
    assert calls == ["en-US", "en"]


def test_reader_failure_is_reported_not_raised(monkeypatch):
    def broken(image):
        raise RuntimeError("no reader")

    monkeypatch.setattr(textread, "backend", lambda: "windows")
    monkeypatch.setattr(textread, "_windows_words", broken)

    class Image:
        height, width = 500, 500

        def convert(self, mode):
            return self

    assert textread.image_words(Image()) == []
    assert "no reader" in repr(textread.last_error)
