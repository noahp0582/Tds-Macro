"""Shared state for one macro session: settings, log, stop/pause, phase watchdog, input helpers.

Every module talks to the game through a Context, so dry run (log only, no input)
works everywhere from one switch.
"""

import threading
import time

from . import inputs, textread, vision, window
from .devlog import DevLog


TEXT_FALLBACK_EVERY_S = 2  # how often words are tried when a captured screenshot keeps missing


class Stopped(Exception):
    """User pressed Stop."""


class NeedRecovery(Exception):
    """Watchdog or a step asked for Roblox to be relaunched."""


class Context:
    def __init__(self, cfg, log=print, dry_run=False, dev=None):
        self.cfg = cfg
        self._log = log
        self.dry_run = dry_run
        self.dev = dev or DevLog.disabled()
        self.phase_ok = True  # False when the current phase ends in a recovery or stop
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.lock = threading.RLock()  # background abilities and steps share the mouse
        self.phase_name = "idle"
        self.phase_deadline = None
        self._phase_started = time.time()
        self._phase_key = "idle"
        self._phase_lock = threading.Lock()
        self.recovery_reason = None
        self.owner = None  # thread that handles recovery; other threads never consume it
        self._dry_client = (0, 0, 1920, 1080)
        self._fallback_at = {}  # template name -> last time its words were tried after an image miss

    def log(self, text):
        self._log(text)
        self.dev.event("log", text=text)

    # ------------------------------------------------ flow control

    def check(self):
        if self.stop_event.is_set():
            raise Stopped
        if self.recovery_reason and threading.current_thread() is (self.owner or threading.current_thread()):
            reason, self.recovery_reason = self.recovery_reason, None
            raise NeedRecovery(reason)
        while self.pause_event.is_set():
            if self.stop_event.wait(0.2):
                raise Stopped

    def sleep(self, ms):
        end = time.time() + ms / 1000
        while True:
            self.check()
            left = end - time.time()
            if left <= 0:
                return
            self.stop_event.wait(min(left, 0.1))

    def phase(self, name, timeout_key=None):
        """Mark what the macro is doing; the watchdog relaunches if it runs past its timeout."""
        key = timeout_key or name
        seconds = self.cfg["timeouts"].get(key)
        with self._phase_lock:
            previous, started, previous_key = self.phase_name, self._phase_started, self._phase_key
            self.phase_name, self._phase_started, self._phase_key = name, time.time(), key
            self.phase_deadline = time.time() + seconds if seconds else None
        ok, self.phase_ok = self.phase_ok, True
        self.dev.phase = name
        self.dev.event("phase", name=name, timeout_key=key, timeout_s=seconds, prev=previous,
                       prev_key=previous_key, prev_ms=int((time.time() - started) * 1000), prev_ok=ok)
        if name != previous and not self.dry_run and self.dev.capture:
            try:
                self.dev.shot(f"phase-{name}", self.client())
            except NeedRecovery:
                pass

    def extend_deadline(self, seconds):
        """Push the phase deadline back (used for paused time). Safe against a concurrent phase()."""
        with self._phase_lock:
            if self.phase_deadline is not None:
                self.phase_deadline += seconds

    def phase_expired(self):
        return self.phase_deadline is not None and time.time() > self.phase_deadline

    def request_recovery(self, reason):
        self.recovery_reason = reason

    # ------------------------------------------------ screen

    def client(self):
        if self.dry_run:
            return self._dry_client
        rect = window.client_rect()
        if rect is None:
            raise NeedRecovery("Roblox window not found")
        return rect

    def frac(self, fx, fy):
        left, top, width, height = self.client()
        return round(left + fx * width), round(top + fy * height)

    def find(self, name, area=None, confidence=None):
        if self.dry_run:
            return None
        threshold = self.cfg["options"]["template_confidence"].get(name) or confidence or self.cfg["options"]["confidence"]
        client = self.client()
        started = time.time()
        if not vision.template_exists(name):
            return self.find_text(name, client, area, started)
        best = vision.best_match(name, client, area)
        found = best if best and best.score >= threshold else None
        self.dev.find(name, client, area, best, threshold, found, int((time.time() - started) * 1000))
        if found is None and time.time() - self._fallback_at.get(name, 0) >= TEXT_FALLBACK_EVERY_S:
            # The screenshot may be outdated (TDS restyled the button): try its words too, but not on
            # every poll, so fast loops like auto skip stay light on the CPU.
            self._fallback_at[name] = time.time()
            return self.find_text(name, client, area, started, fallback=True)
        return found

    def find_text(self, name, client, area, started, fallback=False):
        """Look for a button's words on screen (no screenshot, or the screenshot missed)."""
        phrases = textread.phrases_for(name, self.cfg["text_targets"])
        if not phrases:
            return None
        box = vision.region_box(client, area) if area else client
        words = textread.words_in(box)
        hit = textread.find_phrase(words, phrases)
        self.dev.event("find_text", template=name, phrases=phrases, found=hit is not None, fallback=fallback,
                       read=" ".join(t for t, _ in words)[:300], search_ms=int((time.time() - started) * 1000))
        if hit is None:
            return None
        x, y, w, h = hit
        return vision.Match(int(x + w / 2), int(y + h / 2), 1.0, int(w), int(h))

    def visible(self, name, area=None, confidence=None):
        return self.find(name, area, confidence) is not None

    def wait_for(self, name, timeout_s, area=None, confidence=None, interval_ms=300):
        """Wait until a template shows. Returns the Match, or None after the timeout."""
        if self.dry_run:
            self.log(f"  [dry] wait for {name}")
            return vision.Match(*self.frac(0.5, 0.5), 1.0)
        end = time.time() + timeout_s
        while time.time() < end:
            match = self.find(name, area, confidence)
            if match:
                return match
            self.sleep(interval_ms)
        if self.dev.capture:
            client = self.client()
            phrases = textread.phrases_for(name, self.cfg["text_targets"])
            box = vision.region_box(client, area) if area else client
            self.dev.gave_up(name, client, area, phrases, textread.words_in(box) if phrases else [])
        return None

    def ocr(self, region_key):
        if self.dry_run:
            return ""
        client, fraction = self.client(), self.cfg["regions"][region_key]
        text = vision.ocr(client, fraction)
        self.dev.ocr(region_key, client, fraction, text)
        return text

    def ocr_expect(self, region_key, phrases):
        """OCR a region that should contain one of phrases. On a miss, read a larger box; if the
        text is there, use it and log a tighter region suggestion for the auto-tuner."""
        text = self.ocr(region_key)
        if self.dry_run or any(p.lower() in text.lower() for p in phrases):
            return text
        client, fraction = self.client(), self.cfg["regions"][region_key]
        grown = vision.grow(fraction)
        words = vision.ocr_words(client, grown)
        wanted = {w.lower() for p in phrases for w in p.split() if len(w) >= 3}
        boxes = [box for word, box in words if word.lower().strip(".,:!") in wanted]
        if not boxes:
            self.dev.event("region_miss", region=region_key, fraction=fraction, expected=phrases, text=text)
            return text
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        x1 = max(b[0] + b[2] for b in boxes)
        y1 = max(b[1] + b[3] for b in boxes)
        suggestion = vision.to_fraction(client, (x0, y0, x1 - x0, y1 - y0), pad=0.15)
        found_text = " ".join(word for word, _ in words)
        self.dev.event("region_suggestion", region=region_key, current=fraction, suggestion=suggestion,
                       expected=phrases, text=found_text)
        return found_text

    # ------------------------------------------------ input

    def focus(self):
        if not self.dry_run:
            window.focus()

    def click(self, x, y, button="left", delay=True):
        self.check()
        textread.invalidate()  # the screen changes after input
        self.dev.event("input", action="click", x=x, y=y, button=button)
        if self.dry_run:
            self.log(f"  [dry] click {x},{y} {button}")
        else:
            inputs.click(x, y, button)
        if delay:
            self.sleep(self.cfg["options"]["action_delay_ms"])

    def click_match(self, match):
        self.click(match.x, match.y)

    def unfocus(self):
        """Click empty sky to close any open tower menu."""
        self.click(*self.frac(*self.cfg["unfocus"]), delay=False)
        self.sleep(120)

    def press(self, key):
        self.check()
        textread.invalidate()  # the screen changes after input
        self.dev.event("input", action="press", key=key)
        if self.dry_run:
            self.log(f"  [dry] press {key}")
        else:
            inputs.press(key)
        self.sleep(60)

    def hold(self, key, ms):
        self.check()
        textread.invalidate()  # the screen changes after input
        self.dev.event("input", action="hold", key=key, ms=ms)
        if self.dry_run:
            self.log(f"  [dry] hold {key} {ms}ms")
        else:
            inputs.hold(key, ms)

    def write(self, text):
        self.check()
        textread.invalidate()  # the screen changes after input
        self.dev.event("input", action="type", text=text)
        if self.dry_run:
            self.log(f"  [dry] type {text!r}")
        else:
            inputs.write(text)

    def walk(self, route_name):
        """Hold each key in a route for its time. Routes live in settings."""
        route = self.cfg["routes"][route_name]
        self.dev.event("walk", route=route_name, keys=route)
        for key, ms in route:
            self.hold(key, ms)
            self.sleep(150)
        if not self.dry_run:
            self.dev.shot(f"after-walk-{route_name}", self.client())

    def key(self, name):
        return self.cfg["keys"][name]
