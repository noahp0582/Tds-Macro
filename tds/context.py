"""Shared state for one macro session: settings, log, stop/pause, phase watchdog, input helpers.

Every module talks to the game through a Context, so dry run (log only, no input)
works everywhere from one switch.
"""

import threading
import time

from . import inputs, vision, window


class Stopped(Exception):
    """User pressed Stop."""


class NeedRecovery(Exception):
    """Watchdog or a step asked for Roblox to be relaunched."""


class Context:
    def __init__(self, cfg, log=print, dry_run=False):
        self.cfg = cfg
        self.log = log
        self.dry_run = dry_run
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.lock = threading.RLock()  # background abilities and steps share the mouse
        self.phase_name = "idle"
        self.phase_deadline = None
        self._phase_lock = threading.Lock()
        self.recovery_reason = None
        self.owner = None  # thread that handles recovery; other threads never consume it
        self._dry_client = (0, 0, 1920, 1080)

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
        seconds = self.cfg["timeouts"].get(timeout_key or name)
        with self._phase_lock:
            self.phase_name = name
            self.phase_deadline = time.time() + seconds if seconds else None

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
        return vision.find(name, self.client(), area, confidence or self.cfg["options"]["confidence"])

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
        return None

    def ocr(self, region_key):
        if self.dry_run:
            return ""
        return vision.ocr(self.client(), self.cfg["regions"][region_key])

    # ------------------------------------------------ input

    def focus(self):
        if not self.dry_run:
            window.focus()

    def click(self, x, y, button="left", delay=True):
        self.check()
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
        if self.dry_run:
            self.log(f"  [dry] press {key}")
        else:
            inputs.press(key)
        self.sleep(60)

    def hold(self, key, ms):
        self.check()
        if self.dry_run:
            self.log(f"  [dry] hold {key} {ms}ms")
        else:
            inputs.hold(key, ms)

    def write(self, text):
        self.check()
        if self.dry_run:
            self.log(f"  [dry] type {text!r}")
        else:
            inputs.write(text)

    def walk(self, route_name):
        """Hold each key in a route for its time. Routes live in settings."""
        for key, ms in self.cfg["routes"][route_name]:
            self.hold(key, ms)
            self.sleep(150)

    def key(self, name):
        return self.cfg["keys"][name]
