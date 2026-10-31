"""In-match steps: place, upgrade, sell, targets, clone, reposition, abilities, DJ, autoskip.

Each step blocks until the game allows it (enough money, button ready), with a time cap.
Templates used (templates/*.png, captured by you):
  tower_menu.png      any part of the open tower panel
  upgrade_ready.png   the upgrade button when it can be bought
  max_level.png       the panel when the tower is fully upgraded
  sell.png            the sell button
  target_button.png   the targeting button in the panel
  cannot_place.png    the "cannot place here" message
  get_more.png        the "not enough money" prompt
  hologram_cooldown.png, ability_cooldown.png   cooldown messages
  dj/<track>.png      DJ track buttons, e.g. dj/red.png
"""

import time
from dataclasses import dataclass, field

from . import textread, vision

from .strat import TARGETS, scale_point

PLACE_ATTEMPTS = 13
STEP_CAP_S = 300
NUDGES = [(0, 0), (0, -8), (8, 0), (0, 8), (-8, 0), (8, -8), (-8, 8), (8, 8), (-8, -8),
          (0, -16), (16, 0), (0, 16), (-16, 0)]


class StepFailed(Exception):
    """A step could not finish safely. The match stops instead of guessing."""


@dataclass
class Tower:
    x: int
    y: int
    slot: int
    level: int = 0
    path: int = 0


@dataclass
class MatchState:
    strat: object
    towers: dict = field(default_factory=dict)
    autoskip: bool = False
    commander: bool = False
    last_opened: str = None

    def point(self, ctx, x, y):
        return scale_point(x, y, self.strat.size, ctx.client())

    def tower(self, ctx, tower_id):
        tower = self.towers.get(tower_id)
        if tower is None:
            ctx.log(f"Tower {tower_id} is not placed, skipping")
        return tower


# ---------------------------------------------------------------- helpers

def open_menu(ctx, state, tower_id, tower):
    """Click the tower until its panel shows. Returns False if it never opens."""
    if state.last_opened == tower_id and (ctx.dry_run or ctx.visible("tower_menu.png")):
        return True
    if state.last_opened:
        ctx.unfocus()
    for attempt in range(15):
        ctx.click(tower.x, tower.y + (attempt % 5 - 2) * 3)
        if ctx.dry_run or ctx.wait_for("tower_menu.png", 0.6):
            state.last_opened = tower_id
            return True
    ctx.log(f"Tower {tower_id} menu did not open")
    state.last_opened = None
    return False


def close_menu(ctx, state):
    if state.last_opened:
        ctx.unfocus()
        state.last_opened = None


def read_money(ctx):
    """Cash on screen, or None (money area not set or unreadable)."""
    if ctx.dry_run or not ctx.cfg["ui"]["regions_set"].get("money"):
        return None
    return vision.parse_number(ctx.ocr("money"))


def upgrade_price(ctx):
    """The number next to the word 'Upgrade' in the open tower panel, or None."""
    if ctx.dry_run:
        return None
    words = textread.words_in(ctx.client())
    hit = textread.find_phrase(words, ["upgrade"])
    if hit is None:
        return None
    x, y, w, h = hit
    middle = y + h / 2
    prices = [(abs(bx - (x + w)) + abs(by + bh / 2 - middle), vision.parse_number(text))
              for text, (bx, by, bw, bh) in words
              if vision.parse_number(text) is not None and abs(by + bh / 2 - middle) <= 2 * h
              and x <= bx <= x + w + 400]
    return min(prices)[1] if prices else None


def placed_at(ctx, x, y):
    """Did a tower really land here? Click the spot and see whether a tower panel opens."""
    ctx.click(x, y)
    if ctx.wait_for("tower_menu.png", 0.6):
        ctx.unfocus()
        return True
    return False


def _deadline(ctx):
    """Start a capped wait. Refreshes the step phase so the watchdog allows the full cap."""
    ctx.phase("playing_step", "step")
    return time.time() + STEP_CAP_S


# ---------------------------------------------------------------- steps

def spawn(ctx, state, x, y, slot, tower_id):
    sx, sy = state.point(ctx, x, y)
    ctx.log(f"Placing {tower_id} (slot {slot}) at {x},{y}")
    close_menu(ctx, state)
    deadline = _deadline(ctx)
    # With the tower panel screenshot we can check that the tower really landed; without it we
    # can only trust the error messages (shortcut: capture tower_menu.png in Setup to verify).
    verify = not ctx.dry_run and vision.template_exists("tower_menu.png")
    attempt = 0
    while attempt < PLACE_ATTEMPTS:
        if time.time() > deadline:
            raise StepFailed(f"Placing {tower_id} timed out after 5 minutes")
        dx, dy = NUDGES[attempt]
        ctx.press(str(slot))
        ctx.sleep(120)
        ctx.click(sx + dx, sy + dy)
        ctx.sleep(300)
        if ctx.dry_run:
            break
        if ctx.visible("cannot_place.png"):
            ctx.press(ctx.key("cancel"))
            attempt += 1
            continue
        if not verify:
            if ctx.visible("get_more.png"):
                ctx.press(ctx.key("cancel"))
                ctx.sleep(1000)
                continue
            break
        ctx.press(ctx.key("cancel"))  # leave placement mode if nothing was placed
        if placed_at(ctx, sx + dx, sy + dy):
            break
        ctx.sleep(1000)  # not placed and no "cannot place": not enough money yet, same spot again
    else:
        ctx.press(ctx.key("cancel"))
        raise StepFailed(f"Could not place {tower_id} after {PLACE_ATTEMPTS} spots")
    dx, dy = NUDGES[attempt]
    state.towers[tower_id] = Tower(sx + dx, sy + dy, slot)
    ctx.unfocus()


def upgrade(ctx, state, tower_id, skip_open=False, count=1, path=0, path_level=0):
    tower = state.tower(ctx, tower_id)
    if tower is None:
        return
    ctx.log(f"Upgrading {tower_id} x{count}" + (f" (path {path})" if path else ""))
    if not skip_open and not open_menu(ctx, state, tower_id, tower):
        return
    if path:
        tower.path = path
    key = ctx.key("upgrade_bottom") if tower.path == 2 else ctx.key("upgrade")
    for _ in range(count):
        deadline = _deadline(ctx)
        while True:
            if ctx.dry_run:
                ctx.press(key)
                break
            if ctx.visible("max_level.png"):
                ctx.log(f"{tower_id} is fully upgraded")
                return
            if time.time() > deadline:
                ctx.log(f"Upgrade of {tower_id} waited 5 minutes, moving on")
                return
            if not ctx.visible("tower_menu.png"):
                state.last_opened = None
                if not open_menu(ctx, state, tower_id, tower):
                    return
            if not ctx.visible("upgrade_ready.png"):
                ctx.sleep(250)
                continue
            money, price = read_money(ctx), upgrade_price(ctx)
            if money is not None and price is not None and money < price:
                ctx.sleep(500)  # cannot afford it yet
                continue
            ctx.press(key)
            ctx.sleep(max(ctx.cfg["options"]["upgrade_delay_ms"], 350))  # past the 0.3 s screen-read cache
            if money is None and price is None:
                break  # nothing to check against: trust the press (old behaviour)
            after_money, after_price = read_money(ctx), upgrade_price(ctx)
            money_dropped = money is not None and after_money is not None and after_money < money
            price_changed = price is not None and after_price != price and (
                after_price is not None or ctx.visible("max_level.png"))
            if money_dropped or price_changed:
                break
            ctx.sleep(1000)  # the press bought nothing: wait for money, then try again
        tower.level += 1


def sell(ctx, state, tower_id):
    tower = state.tower(ctx, tower_id)
    if tower is None:
        return
    ctx.log(f"Selling {tower_id}")
    if not open_menu(ctx, state, tower_id, tower):
        return
    button = ctx.find("sell.png")
    if button:
        ctx.click_match(button)
    else:
        ctx.press(ctx.key("sell"))
    state.towers.pop(tower_id, None)
    state.last_opened = None


def change_targets(ctx, state, tower_id, target):
    tower = state.tower(ctx, tower_id)
    if tower is None:
        return
    ctx.log(f"Setting {tower_id} target to {target}")
    if not open_menu(ctx, state, tower_id, tower):
        return
    for _ in range(len(TARGETS) + 1):
        if ctx.dry_run or target.lower() in ctx.ocr_expect("target_text", TARGETS).lower():
            close_menu(ctx, state)
            return
        button = ctx.find("target_button.png")
        if not button:
            break
        ctx.click_match(button)
        ctx.sleep(200)
    ctx.log(f"Could not confirm target {target} for {tower_id}")
    close_menu(ctx, state)


def clone(ctx, state, tower_id, x, y, wait_ms):
    tower = state.tower(ctx, tower_id)
    if tower is None:
        return
    if wait_ms:
        ctx.sleep(wait_ms)
    ctx.log(f"Cloning {tower_id} to {x},{y}")
    close_menu(ctx, state)
    deadline = _deadline(ctx)
    while True:
        if time.time() > deadline:
            raise StepFailed("Clone waited 5 minutes for the hologram ability")
        ctx.press(ctx.key("cancel"))
        ctx.press(ctx.key("hologram"))
        ctx.sleep(300)
        if not ctx.dry_run and ctx.visible("hologram_cooldown.png"):
            ctx.log("Hologram on cooldown, retrying in 5s")
            ctx.sleep(5000)
            continue
        ctx.click(tower.x, tower.y)
        ctx.click(*state.point(ctx, x, y))
        ctx.unfocus()
        return


def reposition(ctx, state, tower_id, x, y, moved_id=None):
    """Open tower_id, press the reposition key, click the new spot.

    Brawler moves itself. Enforcer (top path, level 5+) moves another tower: moved_id is
    clicked first, then the new spot.
    """
    tower = state.tower(ctx, tower_id)
    moved = state.tower(ctx, moved_id) if moved_id else tower
    if tower is None or moved is None:
        return
    ctx.log(f"Repositioning {moved_id or tower_id} to {x},{y}" + (f" with {tower_id}" if moved_id else ""))
    deadline = time.time() + 95
    while True:
        if not open_menu(ctx, state, tower_id, tower):
            return
        ctx.press(ctx.key("reposition"))
        ctx.sleep(300)
        if not ctx.dry_run and ctx.visible("ability_cooldown.png"):
            if time.time() > deadline:
                ctx.log(f"Reposition of {tower_id} stayed on cooldown, skipping")
                close_menu(ctx, state)
                return
            close_menu(ctx, state)
            ctx.sleep(2000)
            continue
        break
    if moved_id:
        ctx.click(moved.x, moved.y)
        ctx.sleep(350)
    sx, sy = state.point(ctx, x, y)
    ctx.click(sx, sy)
    moved.x, moved.y = sx, sy
    state.last_opened = None
    ctx.unfocus()


def press_ability(ctx, state, key_name, label, wait_ms):
    if wait_ms:
        ctx.sleep(wait_ms)
    ctx.log(f"Activating {label}")
    close_menu(ctx, state)
    ctx.press(ctx.key("cancel"))
    ctx.press(ctx.key(key_name))
    ctx.sleep(200)


def enforcer_van(ctx, state, wait_ms):
    has_van = any(
        t.path == 2 and t.level >= 5 and tid.lower().startswith(("enforcer", "evolvedenforcer"))
        for tid, t in state.towers.items()
    )
    if not has_van:
        ctx.log("SWAT Van skipped: no bottom-path Enforcer at level 5+")
        return
    press_ability(ctx, state, "van", "SWAT Van", wait_ms)


def set_dj_track(ctx, state, track):
    tower = state.tower(ctx, "DJ")
    if tower is None:
        return
    name = f"dj/{track.lower()}.png"
    ctx.log(f"DJ track: {track}")
    if not open_menu(ctx, state, "DJ", tower):
        return
    button = ctx.find(name)
    if button:
        ctx.click_match(button)
    elif not ctx.dry_run:
        ctx.log(f"Missing template templates/{name}")
    close_menu(ctx, state)


def run_step(ctx, state, step):
    """Run one parsed .strat step."""
    name, a = step.name, step.args
    with ctx.lock:
        if name == "SpawnTower":
            spawn(ctx, state, *a)
        elif name == "UpgradeTower":
            upgrade(ctx, state, *a)
        elif name == "SellTower":
            sell(ctx, state, a[0])
        elif name == "ChangeTargets":
            change_targets(ctx, state, *a)
        elif name == "CloneTower":
            clone(ctx, state, *a)
        elif name == "BrawlerReposition":
            reposition(ctx, state, *a)
        elif name == "EnforcerReposition":
            reposition(ctx, state, a[0], a[2], a[3], moved_id=a[1])
        elif name == "ActivateRaiseTheDead":
            press_ability(ctx, state, "raise_dead", "Raise the Dead", a[0])
        elif name == "ActivateEnforcerVan":
            enforcer_van(ctx, state, a[0])
        elif name == "SetDJTrack":
            set_dj_track(ctx, state, a[0])
        elif name == "ToggleAutoskip":
            state.autoskip = not state.autoskip
            ctx.log(f"Auto skip {'ON' if state.autoskip else 'OFF'}")
        elif name == "Click":
            ctx.click(*state.point(ctx, a[0], a[1]), button=a[2])
        elif name == "Send":
            ctx.hold(a[0], a[1])
        elif name == "Sleep":
            ctx.sleep(a[0])
        elif name == "Commander":
            state.commander = True
