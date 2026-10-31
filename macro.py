"""TDS Macro engine.

Plays Tower Defense Simulator from strat files using only mouse clicks,
key presses and screenshots. The GUI (gui.py) drives the Macro class.

Screen positions are fractions of the screen (0 to 1), so a strat works
at any resolution.
"""

import csv
import io
import itertools
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG_PATH = ROOT / "config.json"
STATS_PATH = ROOT / "stats.csv"
TEMPLATES = ROOT / "templates"

ACTIONS = {"place", "upgrade", "sell", "skip", "target", "ability"}
TARGET_MODES = ["first", "last", "strongest", "weakest", "closest"]
STAT_FIELDS = ["date", "strat", "map", "mode", "result", "seconds", "last_wave"]

DEFAULT_CONFIG = {
    "keys": {"upgrade": "e", "sell": "x", "stop": "f8", "record_skip": "f6"},
    "wave_region": [0.44, 0.02, 0.56, 0.06],
    "money_region": [0.02, 0.88, 0.14, 0.93],
    "target_text_region": [0.70, 0.55, 0.85, 0.59],
    "map_name_region": [0.40, 0.06, 0.60, 0.10],
    "skip_pos": [0.50, 0.12],
    "target_button_pos": [0.78, 0.57],
    "ability_button_pos": [0.78, 0.65],
    "action_delay": 0.4,
    "poll_interval": 0.5,
    "match_confidence": 0.8,
    "requeue_timeout": 120,
    "webhook_url": "",
    "webhook_screenshot": True,
}


# ---------------------------------------------------------------- config

def load_config(path=CONFIG_PATH):
    """Read config.json on top of the defaults, so missing keys still work."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = Path(path)
    if path.exists():
        saved = json.loads(path.read_text())
        keys = {**cfg["keys"], **saved.get("keys", {})}
        cfg.update(saved)
        cfg["keys"] = keys
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    Path(path).write_text(json.dumps(cfg, indent=2))


# ---------------------------------------------------------------- strats

class StratError(ValueError):
    pass


def _is_pos(value):
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in value)
    )


def validate_strat(strat):
    """Check a strat dict. Raises StratError naming the first bad step."""
    if not isinstance(strat, dict) or not isinstance(strat.get("steps"), list):
        raise StratError("Strat needs a 'steps' list")
    for field in ("name", "map", "mode"):
        if not str(strat.get(field, "")).strip():
            raise StratError(f"Strat needs a '{field}'")

    for number, step in enumerate(strat["steps"], start=1):
        def bad(reason):
            raise StratError(f"Step {number}: {reason}")

        action = step.get("action")
        if action not in ACTIONS:
            bad(f"unknown action {action!r}")

        wave = step.get("wave")
        if not isinstance(wave, int) or wave < 1:
            bad("wave must be a whole number of 1 or more")

        if action != "skip" and not _is_pos(step.get("pos")):
            bad("pos must be [x, y] with values from 0 to 1")

        if action == "place":
            slot = step.get("slot")
            if not isinstance(slot, int) or not 1 <= slot <= 5:
                bad("slot must be 1 to 5")

        cost = step.get("cost", 0)
        if not isinstance(cost, (int, float)) or cost < 0:
            bad("cost must be 0 or more")

        if action == "target" and step.get("mode") not in TARGET_MODES:
            bad(f"target mode must be one of {', '.join(TARGET_MODES)}")

        repeat = step.get("repeat_every", 0)
        if action == "ability" and (not isinstance(repeat, (int, float)) or repeat < 0):
            bad("repeat_every must be 0 or more seconds")
    return strat


def load_strat(path):
    try:
        strat = json.loads(Path(path).read_text())
    except json.JSONDecodeError as err:
        raise StratError(f"{Path(path).name} is not valid JSON: {err}") from err
    return validate_strat(strat)


def save_strat(strat, path):
    validate_strat(strat)
    Path(path).write_text(json.dumps(strat, indent=2))


# ---------------------------------------------------------------- stats

def append_stat(row, path=STATS_PATH):
    path = Path(path)
    new_file = not path.exists()
    with path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=STAT_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow({field: row.get(field, "") for field in STAT_FIELDS})


def read_stats(path=STATS_PATH):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def summarize(rows):
    games = len(rows)
    wins = sum(1 for r in rows if r["result"] == "win")
    seconds = [float(r["seconds"]) for r in rows if r.get("seconds")]
    return {
        "games": games,
        "wins": wins,
        "losses": games - wins,
        "win_rate": wins / games if games else 0.0,
        "avg_time": sum(seconds) / len(seconds) if seconds else 0.0,
    }


# ---------------------------------------------------------------- screen

def parse_number(text):
    """First whole number in OCR text. '$1,250' -> 1250, 'Wave 3/40' -> 3."""
    match = re.search(r"\d[\d,]*", text or "")
    if not match:
        return None
    return int(match.group().replace(",", ""))


def to_px(pos):
    import pyautogui

    width, height = pyautogui.size()
    return int(pos[0] * width), int(pos[1] * height)


def to_box(region):
    """Fraction box [x1, y1, x2, y2] -> pixel (left, top, width, height)."""
    left, top = to_px(region[:2])
    right, bottom = to_px(region[2:])
    return left, top, max(1, right - left), max(1, bottom - top)


def read_text(region):
    import pyautogui
    import pytesseract

    image = pyautogui.screenshot(region=to_box(region)).convert("L")
    image = image.resize((image.width * 2, image.height * 2))  # OCR reads small HUD text better scaled up
    return pytesseract.image_to_string(image, config="--psm 7").strip()


def read_number(region):
    return parse_number(read_text(region))


def find_template(name, confidence):
    """Center of templates/<name> on screen, or None."""
    import pyautogui

    path = TEMPLATES / name
    if not path.exists():
        return None
    try:
        box = pyautogui.locateOnScreen(str(path), confidence=confidence)
    except pyautogui.ImageNotFoundException:
        return None
    return pyautogui.center(box) if box else None


def screenshot_png():
    import pyautogui

    buffer = io.BytesIO()
    pyautogui.screenshot().save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------- webhook

def send_webhook(cfg, text, screenshot=None):
    """Post to Discord. Returns an error string, or None on success."""
    import requests

    url = cfg.get("webhook_url", "").strip()
    if not url:
        return None
    try:
        payload = {"payload_json": json.dumps({"content": text})}
        files = {"file": ("match.png", screenshot, "image/png")} if screenshot else None
        response = requests.post(url, data=payload, files=files, timeout=10)
        response.raise_for_status()
    except requests.RequestException as err:
        return f"Webhook failed: {err}"
    return None


# ---------------------------------------------------------------- macro

def _pynput_key(name):
    from pynput import keyboard

    return getattr(keyboard.Key, name, None) or keyboard.KeyCode.from_char(name)


def _key_name(key):
    """pynput key -> config-style name ('e', 'f8', '1')."""
    char = getattr(key, "char", None)
    return char.lower() if char else getattr(key, "name", "")


class Stopped(Exception):
    pass


class Macro:
    def __init__(self, cfg, log=print, dry_run=False):
        self.cfg = cfg
        self.log = log
        self.dry_run = dry_run
        self.stop = threading.Event()
        self.wins = 0
        self.losses = 0
        self.wave = 0
        self._hotkey = None
        self._input_lock = threading.Lock()  # ability repeats and main steps share the mouse

    # ------------------------------------------------ helpers

    def start_stop_hotkey(self):
        from pynput import keyboard

        stop_key = _pynput_key(self.cfg["keys"]["stop"])

        def on_press(key):
            if key == stop_key:
                self.log("Stop key pressed")
                self.stop.set()

        self._hotkey = keyboard.Listener(on_press=on_press)
        self._hotkey.start()

    def stop_hotkey(self):
        if self._hotkey:
            self._hotkey.stop()
            self._hotkey = None

    def sleep(self, seconds):
        if self.stop.wait(seconds):
            raise Stopped

    def click(self, pos):
        import pyautogui

        x, y = to_px(pos)
        if self.dry_run:
            self.log(f"  click {x},{y}")
        else:
            pyautogui.click(x, y)
        self.sleep(self.cfg["action_delay"])

    def press(self, key):
        import pyautogui

        if self.dry_run:
            self.log(f"  press {key}")
        else:
            pyautogui.press(key)
        self.sleep(self.cfg["action_delay"])

    def match_over(self):
        conf = self.cfg["match_confidence"]
        if find_template("victory.png", conf):
            return "win"
        if find_template("defeat.png", conf):
            return "loss"
        return None

    def wait_for_wave(self, wave):
        while self.wave < wave:
            if not self.dry_run:
                self.wave = read_number(self.cfg["wave_region"]) or self.wave
                if self.match_over():
                    return False
            else:
                self.wave = wave
            if self.wave < wave:
                self.sleep(self.cfg["poll_interval"])
        return True

    def wait_for_money(self, cost):
        if not cost or self.dry_run:
            return True
        while True:
            money = read_number(self.cfg["money_region"])
            if money is not None and money >= cost:
                return True
            if self.match_over():
                return False
            self.sleep(self.cfg["poll_interval"])

    # ------------------------------------------------ actions

    def run_step(self, step):
        with self._input_lock:
            self._run_step(step)

    def _run_step(self, step):
        action = step["action"]
        keys = self.cfg["keys"]
        if action == "place":
            self.press(str(step["slot"]))
            self.click(step["pos"])
        elif action == "upgrade":
            self.click(step["pos"])
            self.press(keys["upgrade"])
        elif action == "sell":
            self.click(step["pos"])
            self.press(keys["sell"])
        elif action == "skip":
            self.click(self.cfg["skip_pos"])
        elif action == "target":
            self.set_target(step)
        elif action == "ability":
            self.click(step["pos"])
            self.click(self.cfg["ability_button_pos"])

    def set_target(self, step):
        self.click(step["pos"])
        if self.dry_run:
            self.log(f"  cycle target to {step['mode']}")
            return
        for _ in range(6):
            if step["mode"] in read_text(self.cfg["target_text_region"]).lower():
                return
            self.click(self.cfg["target_button_pos"])
        self.log(f"Warning: could not set target to {step['mode']}")

    def ability_loop(self, step, match_done):
        """Repeat an ability every repeat_every seconds until the match ends."""
        while not match_done.wait(step["repeat_every"]):
            if self.stop.is_set():
                return
            try:
                self.log(f"Ability repeat at {step['pos']}")
                self.run_step(step)
            except Stopped:
                return

    # ------------------------------------------------ match flow

    def play(self, strat):
        """Run one match. Returns 'win' or 'loss'."""
        self.wave = 0
        match_done = threading.Event()
        try:
            for number, step in enumerate(strat["steps"], start=1):
                if not self.wait_for_wave(step["wave"]):
                    break
                if not self.wait_for_money(step.get("cost", 0)):
                    break
                self.log(f"Wave {self.wave}: step {number} {step['action']}")
                self.run_step(step)
                if step["action"] == "ability" and step.get("repeat_every"):
                    threading.Thread(
                        target=self.ability_loop, args=(step, match_done), daemon=True
                    ).start()

            if self.dry_run:
                return "win"
            while True:
                result = self.match_over()
                if result:
                    return result
                self.sleep(self.cfg["poll_interval"])
        finally:
            match_done.set()

    def wait_for(self, check, what):
        deadline = time.time() + self.cfg["requeue_timeout"]
        while time.time() < deadline:
            found = check()
            if found:
                return found
            self.sleep(1)
        self.log(f"Timed out waiting for {what}")
        raise Stopped

    def wait_for_match_start(self):
        if self.dry_run:
            return
        self.wait_for(lambda: read_number(self.cfg["wave_region"]), "the match to start")

    def click_template(self, name):
        if self.dry_run:
            self.log(f"  click {name}")
            return
        conf = self.cfg["match_confidence"]
        point = self.wait_for(lambda: find_template(name, conf), name)
        self.click_px(point)

    def click_px(self, point):
        import pyautogui

        if self.dry_run:
            self.log(f"  click {point[0]},{point[1]}")
        else:
            pyautogui.click(point[0], point[1])
        self.sleep(self.cfg["action_delay"])

    def select_map(self, strat):
        """From the lobby: Play, mode, map, Start."""
        self.log(f"Selecting {strat['map']} ({strat['mode']})")
        if self.dry_run:
            return
        import pyautogui

        conf = self.cfg["match_confidence"]
        self.click_template("play.png")
        self.click_template(f"modes/{strat['mode']}.png")
        map_template = f"maps/{strat['map']}.png"
        for _ in range(6):
            point = find_template(map_template, conf)
            if point:
                self.click_px(point)
                break
            pyautogui.scroll(-5)
            self.sleep(self.cfg["action_delay"])
        else:
            self.log(f"Map {strat['map']} not found in the list")
            raise Stopped
        self.click_template("start.png")

    def check_map(self, strat, queue):
        """Return the queued strat for the map on screen, or None."""
        if self.dry_run:
            return strat
        name = read_text(self.cfg["map_name_region"]).lower()
        if strat["map"].lower() in name:
            return strat
        for other in queue:
            if other["map"].lower() in name:
                self.log(f"Map is {other['map']}, switching to {other['name']}")
                return other
        self.log(f"No strat in the queue for map '{name}'")
        return None

    def restart_and_vote(self, strat):
        """Keep going: click Restart, then vote for the same map if a vote template exists."""
        self.click_template("restart.png")
        vote = f"vote/{strat['map']}.png"
        if self.dry_run or (TEMPLATES / vote).exists():
            self.click_template(vote)

    def run(self, queue, loops, keep_going=False):
        """Play `loops` matches, rotating through the strat queue.

        keep_going replays the current strat with Restart and a map vote until stopped.
        """
        self.stop.clear()
        self.start_stop_hotkey()
        in_lobby = True
        strat = queue[0]
        try:
            for loop in itertools.count() if keep_going else range(loops):
                if self.stop.is_set():
                    raise Stopped
                if not keep_going:
                    strat = queue[loop % len(queue)]
                if in_lobby:
                    self.select_map(strat)
                self.wait_for_match_start()
                strat = self.check_map(strat, queue)
                if strat is None:
                    break  # shortcut: stops instead of leaving the match, add a leave flow if this happens often

                total = "until stopped" if keep_going else loops
                self.log(f"Match {loop + 1}/{total}: {strat['name']}")
                started = time.time()
                result = self.play(strat)
                seconds = round(time.time() - started)
                self.record_result(strat, result, seconds)

                if keep_going:
                    self.restart_and_vote(strat)
                    in_lobby = False
                    continue
                if loop + 1 == loops:
                    break
                upcoming = queue[(loop + 1) % len(queue)]
                same_map = (upcoming["map"], upcoming["mode"]) == (strat["map"], strat["mode"])
                self.click_template("play_again.png" if same_map else "return_lobby.png")
                in_lobby = not same_map
        except Stopped:
            self.log("Stopped")
        finally:
            self.stop_hotkey()
        self.log(f"Done. Wins {self.wins}, losses {self.losses}")

    def record_result(self, strat, result, seconds):
        if result == "win":
            self.wins += 1
        else:
            self.losses += 1
        self.log(f"Result: {result} in {seconds}s at wave {self.wave}")
        if self.dry_run:
            return
        append_stat({
            "date": datetime.now().isoformat(timespec="seconds"),
            "strat": strat["name"],
            "map": strat["map"],
            "mode": strat["mode"],
            "result": result,
            "seconds": seconds,
            "last_wave": self.wave,
        })
        text = (
            f"**{result.upper()}** on {strat['map']} ({strat['mode']}) with {strat['name']}\n"
            f"Time {seconds // 60}m {seconds % 60}s, wave {self.wave}\n"
            f"Session: {self.wins} wins, {self.losses} losses"
        )
        shot = screenshot_png() if self.cfg.get("webhook_screenshot") else None
        error = send_webhook(self.cfg, text, shot)
        if error:
            self.log(error)

    # ------------------------------------------------ recorder

    def record(self, path, name, map_name, mode):
        """Watch your inputs and write a strat. Stop key saves the file."""
        from pynput import keyboard, mouse
        import pyautogui

        keys = self.cfg["keys"]
        width, height = pyautogui.size()
        steps = []
        state = {"slot": None, "last_pos": None}
        done = threading.Event()

        def current_wave():
            return read_number(self.cfg["wave_region"]) or (steps[-1]["wave"] if steps else 1)

        def add(step):
            step = {"wave": current_wave(), **step}
            steps.append(step)
            self.log(f"Recorded {step}")

        def on_click(x, y, button, pressed):
            if not pressed or button != mouse.Button.left:
                return
            pos = [round(x / width, 4), round(y / height, 4)]
            if state["slot"]:
                add({"action": "place", "slot": state["slot"], "pos": pos})
                state["slot"] = None
            else:
                state["last_pos"] = pos

        def on_press(key):
            name_ = _key_name(key)
            if name_ == keys["stop"]:
                done.set()
                return False
            if len(name_) == 1 and name_ in "12345":
                state["slot"] = int(name_)
            elif name_ == keys["record_skip"]:
                add({"action": "skip"})
            elif name_ in (keys["upgrade"], keys["sell"]) and state["last_pos"]:
                action = "upgrade" if name_ == keys["upgrade"] else "sell"
                add({"action": action, "pos": state["last_pos"]})

        self.log(f"Recording. Press {keys['stop']} to save.")
        with mouse.Listener(on_click=on_click) as m, keyboard.Listener(on_press=on_press) as k:
            done.wait()
            m.stop()
            k.stop()

        strat = {"name": name, "map": map_name, "mode": mode, "steps": steps}
        save_strat(strat, path)
        self.log(f"Saved {len(steps)} steps to {path}")
        return strat
