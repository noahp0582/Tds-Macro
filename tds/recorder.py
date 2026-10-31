"""Record a .strat while you play.

Hotkeys (Settings > record_keys):
  place     select a tower with its number key, hover the spot, press place -> SpawnTower
  upgrade   hover a placed tower -> UpgradeTower (also upgrades it in game)
  sell      hover a placed tower -> SellTower (also sells it)
  targets   set the target in game first, hover the tower, press -> ChangeTargets (read by OCR)
  dj        hover anywhere -> asks for the track -> SetDJTrack
  delete    hover a tower -> removes it and its steps from the recording
  autoskip  ToggleAutoskip()
  stop      finish recording
"""

import math
import threading

from . import inputs
from .strat import TARGETS, Step, Strat, format_step

NEAR_PX = 60


def uses_tower(step, tower_id):
    if step.name == "SpawnTower":
        return step.args[3] == tower_id
    if step.name == "EnforcerReposition":
        return tower_id in step.args[:2]
    if step.name in ("UpgradeTower", "SellTower", "ChangeTargets", "CloneTower", "BrawlerReposition"):
        return step.args[0] == tower_id
    return False


class Recorder:
    def __init__(self, ctx, info, settings, ask=None, on_step=None):
        self.ctx = ctx
        self.info = info
        self.settings = settings
        self.ask = ask or (lambda prompt: None)
        self.on_step = on_step or (lambda text: None)
        self.steps = []
        self.towers = {}     # id -> (client x, client y)
        self.slot = 1
        self.next_id = 1
        self.finished = threading.Event()
        self._listeners = []

    # ------------------------------------------------ helpers

    def _mouse(self):
        left, top, _, _ = self.ctx.client()
        x, y = inputs.mouse_position()
        return int(x - left), int(y - top)

    def _nearest(self):
        x, y = self._mouse()
        best = min(self.towers.items(), key=lambda kv: math.dist(kv[1], (x, y)), default=None)
        if best and math.dist(best[1], (x, y)) <= NEAR_PX:
            return best[0]
        self.ctx.log("No recorded tower under the mouse")
        return None

    def _add(self, name, args):
        step = Step(len(self.steps) + 1, name, tuple(args), "")
        step.raw = format_step(step)
        self.steps.append(step)
        self.ctx.log(f"Recorded {step.raw}")
        self.on_step(step.raw)

    def _screen(self, tower_id):
        left, top, _, _ = self.ctx.client()
        x, y = self.towers[tower_id]
        return x + left, y + top

    # ------------------------------------------------ actions

    def place(self):
        x, y = self._mouse()
        tower_id = str(self.next_id)
        self.next_id += 1
        self.towers[tower_id] = (x, y)
        self._add("SpawnTower", (x, y, self.slot, tower_id))
        self.ctx.click(*self._screen(tower_id), delay=False)

    def upgrade(self):
        tower_id = self._nearest()
        if tower_id:
            self._add("UpgradeTower", (tower_id, False, 1, 0, 0))
            self.ctx.click(*self._screen(tower_id), delay=False)
            self.ctx.sleep(250)
            self.ctx.press(self.ctx.key("upgrade"))

    def sell(self):
        tower_id = self._nearest()
        if tower_id:
            self._add("SellTower", (tower_id,))
            self.ctx.click(*self._screen(tower_id), delay=False)
            self.ctx.sleep(250)
            self.ctx.press(self.ctx.key("sell"))
            self.towers.pop(tower_id, None)

    def targets(self):
        tower_id = self._nearest()
        if not tower_id:
            return
        text = self.ctx.ocr("target_text").lower()
        target = next((t for t in TARGETS if t.lower() in text), None)
        if target is None:
            answer = (self.ask(f"Target for tower {tower_id} ({', '.join(TARGETS)}):") or "").strip()
            target = next((t for t in TARGETS if t.lower() == answer.lower()), None)
        if target:
            self._add("ChangeTargets", (tower_id, target))
        else:
            self.ctx.log("Target not recorded")

    def dj(self):
        track = (self.ask("DJ track name (matches templates/dj/<track>.png):") or "").strip()
        if track:
            self._add("SetDJTrack", (track,))

    def delete(self):
        tower_id = self._nearest()
        if not tower_id:
            return
        self.steps = [s for s in self.steps if not uses_tower(s, tower_id)]
        self.towers.pop(tower_id, None)
        self.ctx.log(f"Removed tower {tower_id} and its steps")

    def autoskip(self):
        self._add("ToggleAutoskip", ())

    # ------------------------------------------------ lifecycle

    def _safe(self, action):
        def run():
            try:
                action()
            except Exception as err:
                self.ctx.log(f"Recorder error: {err}")
        return lambda: threading.Thread(target=run, daemon=True).start()

    def start(self):
        from pynput import keyboard

        keys = self.ctx.cfg["record_keys"]
        actions = {
            "place": self.place, "upgrade": self.upgrade, "sell": self.sell, "targets": self.targets,
            "dj": self.dj, "delete": self.delete, "autoskip": self.autoskip,
        }
        mapping = {keys[name]: self._safe(action) for name, action in actions.items()}
        mapping[keys["stop"]] = self.finished.set

        def on_press(key):
            char = getattr(key, "char", None)
            if char and char in "123456":
                self.slot = int(char)

        self._listeners = [keyboard.GlobalHotKeys(mapping), keyboard.Listener(on_press=on_press)]
        for listener in self._listeners:
            listener.start()
        self.ctx.log(f"Recording. Press {keys['stop']} to finish.")

    def stop(self):
        for listener in self._listeners:
            listener.stop()
        self.finished.set()
        _, _, width, height = self.ctx.client()
        return Strat(info=dict(self.info), settings=dict(self.settings), size=(width, height), steps=list(self.steps))
