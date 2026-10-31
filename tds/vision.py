"""Screenshots, template search and OCR inside the Roblox client."""

import functools
import re
from dataclasses import dataclass

from .config import TEMPLATES

BASE_HEIGHT = 1080  # templates are captured at 1080p; other sizes are scaled to match


@dataclass
class Match:
    x: int
    y: int
    score: float
    w: int = 0   # matched template size on screen, for crops
    h: int = 0


def grab(box):
    """box = (left, top, width, height) in screen pixels -> PIL image."""
    import pyautogui

    return pyautogui.screenshot(region=tuple(int(v) for v in box))


def region_box(client, fraction):
    """Fraction region [x, y, w, h] of the client -> screen box."""
    left, top, width, height = client
    fx, fy, fw, fh = fraction
    return (left + fx * width, top + fy * height, max(1, fw * width), max(1, fh * height))


def template_exists(name):
    return (TEMPLATES / name).exists()


@functools.lru_cache(maxsize=128)
def _read_template(path, mtime, size):
    """Grayscale template, cached per file version (mtime + size; capture also clears the cache)."""
    import cv2

    return cv2.imread(path, cv2.IMREAD_GRAYSCALE)


def clear_template_cache():
    _read_template.cache_clear()


def _prepare(name, client, area):
    """(screen gray array, template gray array, screen box) or None if the template is missing/unreadable."""
    import cv2
    import numpy as np

    path = TEMPLATES / name
    if not path.exists():
        return None
    stat = path.stat()
    template = _read_template(str(path), stat.st_mtime, stat.st_size)
    if template is None:
        return None
    box = region_box(client, area) if area else client
    screen = cv2.cvtColor(np.array(grab(box)), cv2.COLOR_RGB2GRAY)
    return screen, template, box


def _scaled(template, factor, screen):
    import cv2

    w, h = int(template.shape[1] * factor), int(template.shape[0] * factor)
    if w < 4 or h < 4 or w > screen.shape[1] or h > screen.shape[0]:
        return None
    return cv2.resize(template, (w, h))


def find(name, client, area=None, confidence=0.7):
    """Search templates/<name> in the client (or a fraction area of it). Returns Match or None."""
    best = best_match(name, client, area)
    return best if best and best.score >= confidence else None


def best_match(name, client, area=None):
    """Best-scoring spot for a template, whatever its score. None if the template is missing."""
    import cv2

    prepared = _prepare(name, client, area)
    if prepared is None:
        return None
    screen, template, box = prepared
    best = None
    base = client[3] / BASE_HEIGHT
    for factor in (base * 0.9, base, base * 1.1):
        scaled = _scaled(template, factor, screen)
        if scaled is None:
            continue
        h, w = scaled.shape
        _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(screen, scaled, cv2.TM_CCOEFF_NORMED))
        if best is None or score > best.score:
            best = Match(int(box[0] + loc[0] + w / 2), int(box[1] + loc[1] + h / 2), float(score), w, h)
    return best


def find_all(name, client, area=None, confidence=0.8):
    """Every non-overlapping match of a template (for claim buttons and similar)."""
    import cv2
    import numpy as np

    prepared = _prepare(name, client, area)
    if prepared is None:
        return []
    screen, template, box = prepared
    template = _scaled(template, client[3] / BASE_HEIGHT, screen)
    if template is None:
        return []
    result = cv2.matchTemplate(screen, template, cv2.TM_CCOEFF_NORMED)
    h, w = template.shape
    matches = []
    for y, x in zip(*np.where(result >= confidence)):
        if all(abs(x - mx) > w / 2 or abs(y - my) > h / 2 for mx, my, _ in matches):
            matches.append((x, y, float(result[y, x])))
    return [Match(int(box[0] + x + w / 2), int(box[1] + y + h / 2), s) for x, y, s in matches]


def ocr(client, fraction):
    import pytesseract

    image = grab(region_box(client, fraction)).convert("L")
    image = image.resize((image.width * 2, image.height * 2))  # small HUD text reads better scaled up
    return pytesseract.image_to_string(image).strip()


def ocr_words(client, fraction):
    """Words Tesseract reads in a region, each with its screen box: [(text, (x, y, w, h))]."""
    import pytesseract

    box = region_box(client, fraction)
    image = grab(box).convert("L")
    image = image.resize((image.width * 2, image.height * 2))
    data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    words = []
    for text, x, y, w, h in zip(data["text"], data["left"], data["top"], data["width"], data["height"]):
        if text.strip():
            words.append((text.strip(), (box[0] + x / 2, box[1] + y / 2, w / 2, h / 2)))
    return words


def color_bbox(client, fraction, hex_color, tolerance=12):
    """Screen box around every pixel of a color in a region, or None."""
    import numpy as np

    box = region_box(client, fraction)
    target = np.array([int(hex_color[i:i + 2], 16) for i in (0, 2, 4)])
    pixels = np.array(grab(box).convert("RGB")).astype(int)
    ys, xs = np.where(np.abs(pixels - target).max(axis=2) <= tolerance)
    if not len(xs):
        return None
    return (box[0] + xs.min(), box[1] + ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)


def grow(fraction, factor=0.5):
    """Region grown by factor of its size on every side, clamped to the window."""
    x, y, w, h = fraction
    x0, y0 = max(0.0, x - w * factor), max(0.0, y - h * factor)
    x1, y1 = min(1.0, x + w * (1 + factor)), min(1.0, y + h * (1 + factor))
    return [x0, y0, x1 - x0, y1 - y0]


def to_fraction(client, box, pad=0.0):
    """Screen box -> client fraction region with padding, clamped to the window."""
    left, top, width, height = client
    x, y, w, h = box
    x, y, w, h = x - w * pad, y - h * pad, w * (1 + 2 * pad), h * (1 + 2 * pad)
    fx0, fy0 = max(0.0, (x - left) / width), max(0.0, (y - top) / height)
    fx1, fy1 = min(1.0, (x + w - left) / width), min(1.0, (y + h - top) / height)
    return [round(fx0, 4), round(fy0, 4), round(fx1 - fx0, 4), round(fy1 - fy0, 4)]


def parse_number(text):
    """First number in OCR text: '$1,250' -> 1250."""
    match = re.search(r"\d[\d,]*", text or "")
    return int(match.group().replace(",", "")) if match else None


def color_present(client, fraction, hex_color, tolerance=12):
    import numpy as np

    target = np.array([int(hex_color[i:i + 2], 16) for i in (0, 2, 4)])
    pixels = np.array(grab(region_box(client, fraction)).convert("RGB")).reshape(-1, 3).astype(int)
    return bool((np.abs(pixels - target).max(axis=1) <= tolerance).any())


def screenshot_png():
    import io

    import pyautogui

    buffer = io.BytesIO()
    pyautogui.screenshot().save(buffer, format="PNG")
    return buffer.getvalue()
