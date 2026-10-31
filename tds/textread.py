"""Read text on screen, so buttons and messages can be found by their words instead of screenshots.

Windows 10/11 has a built-in text reader (Windows.Media.Ocr, used through the winocr package),
so nothing extra is installed. Elsewhere, or if it is missing, Tesseract is used.
One screen read is reused for CACHE_S seconds, so checking "victory" and then "defeat" reads once.
"""

import re
import sys
import threading
import time

CACHE_S = 0.3
_cache = {}
_lock = threading.Lock()
_PUNCT = re.compile(r"[^\w']+")


def _norm(word):
    return _PUNCT.sub("", word.lower())


def backend():
    """'windows', 'tesseract' or None when no text reader is available."""
    if sys.platform == "win32":
        import importlib.util

        if importlib.util.find_spec("winocr") is not None:
            return "windows"
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return "tesseract"
    except Exception:  # module or program missing
        return None


def available():
    return backend() is not None


last_error = None  # the newest text-reader failure, shown by the exe self-test and the log


def _windows_words(image):
    """Windows' built-in reader. Raises when it cannot read at all."""
    import winocr

    error = None
    for lang in ("en-US", "en"):  # the language tag Windows has installed varies
        try:
            # recognize_pil returns a WinRT operation, not a coroutine; the _sync helper awaits it properly.
            result = winocr.recognize_pil_sync(image, lang)
            break
        except Exception as err:
            error = err
    else:
        raise RuntimeError(f"Windows text reader failed: {error!r}")
    return [(word["text"], (word["bounding_rect"]["x"], word["bounding_rect"]["y"],
                            word["bounding_rect"]["width"], word["bounding_rect"]["height"]))
            for line in result.get("lines", []) for word in line.get("words", [])]


def _tesseract_words(image):
    import pytesseract

    data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    return [(t.strip(), (x, y, w, h)) for t, x, y, w, h in
            zip(data["text"], data["left"], data["top"], data["width"], data["height"]) if t.strip()]


def image_words(image):
    """Words in a PIL image with boxes in image pixels: [(text, (x, y, w, h))]."""
    image = image.convert("RGB")
    factor = 2 if image.height < 300 else 1  # small HUD text reads better scaled up
    if factor > 1:
        image = image.resize((image.width * factor, image.height * factor))
    global last_error
    reader = _windows_words if backend() == "windows" else _tesseract_words
    try:
        words = reader(image)
    except Exception as err:  # a broken reader must not crash a match; it is reported instead
        if repr(err) != repr(last_error):
            print(f"Text reading failed: {err!r}")
        last_error = err
        return []
    last_error = None
    return [(text, tuple(v / factor for v in box)) for text, box in words]


def words_in(box, grab=None):
    """Words in a screen box with screen-pixel boxes, reusing a read from the last CACHE_S seconds."""
    if grab is None:
        from .vision import grab
    key = tuple(int(v) for v in box)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    words = [(text, (box[0] + x, box[1] + y, w, h)) for text, (x, y, w, h) in image_words(grab(key))]
    with _lock:
        _cache.clear()  # keep only the newest read; boxes rarely repeat exactly
        _cache[key] = (time.time(), words)
    return words


def invalidate():
    """Forget the cached screen read (the screen changes after any click or key press)."""
    with _lock:
        _cache.clear()


def read_text(box, grab=None):
    return " ".join(text for text, _ in words_in(box, grab))


def find_phrase(words, phrases):
    """Screen box (x, y, w, h) of the first phrase found as consecutive words, case and punctuation
    ignored. None when no phrase is on screen."""
    normed = [(_norm(text), box) for text, box in words]
    normed = [(t, b) for t, b in normed if t]
    for phrase in phrases:
        parts = [_norm(p) for p in phrase.split() if _norm(p)]
        if not parts:
            continue
        for i in range(len(normed) - len(parts) + 1):
            if all(normed[i + j][0] == part for j, part in enumerate(parts)):
                boxes = [normed[i + j][1] for j in range(len(parts))]
                x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
                x1 = max(b[0] + b[2] for b in boxes)
                y1 = max(b[1] + b[3] for b in boxes)
                return (x0, y0, x1 - x0, y1 - y0)
    return None


def phrases_for(name, targets):
    """Words that stand for a template: the settings list, or the mode/map name itself."""
    if name in targets:
        return targets[name]
    for folder in ("modes/", "maps/"):
        if name.startswith(folder) and name.endswith(".png"):
            return [name[len(folder):-4]]
    return []
