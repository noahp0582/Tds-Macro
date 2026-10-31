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
            best = Match(int(box[0] + loc[0] + w / 2), int(box[1] + loc[1] + h / 2), score)
    return best if best and best.score >= confidence else None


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
