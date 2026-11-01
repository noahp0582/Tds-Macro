"""Test one part of the macro at a time (Setup page, step 5), so a broken step shows up on its own
instead of somewhere in a full run. Each test returns a short result or raises with the reason."""

from . import lobby, recovery, towers, window
from .context import Stopped
from .match import align_camera, match_result

READY_AREA = [0.25, 0.66, 0.5, 0.34]
END_AREA = [0, 0.5, 1, 0.5]


def find_window(ctx, strat):
    if not window.is_running():
        raise RuntimeError("Roblox is not open")
    left, top, width, height = ctx.client()
    ctx.focus()
    return f"Found Roblox: {width}x{height} at ({left}, {top})"


def play_and_mode(ctx, strat):
    lobby.join_from_main_lobby(ctx, strat)
    return f"Pressed Play and picked {strat.difficulty}"


def ready_button(ctx, strat):
    found = ctx.wait_for("ready.png", 15, READY_AREA, 0.7)
    if not found:
        raise RuntimeError("Ready button not found in 15 s")
    return f"Ready button found at ({found.x}, {found.y})"


def walk_to_map_model(ctx, strat):
    lobby.go_to_map_model(ctx)
    return "Reached the map model: the E prompt shows"


def pick_map(ctx, strat):
    if strat.difficulty.lower() in lobby.HARD_MODES:
        lobby.choose_map_hardcore(ctx, strat)
        return f"Walked to the board showing {strat.map}"
    lobby.pick_map(ctx, strat)
    return f"Map changed to {strat.map}"


def vote(ctx, strat):
    lobby.vote_at_board(ctx)
    return "Walked to the vote board and voted"


def check_map(ctx, strat):
    text = ctx.ocr_expect("map_name", [strat.map])
    if strat.map.lower() not in text.lower():
        raise RuntimeError(f"Expected {strat.map}, read {text!r}. Set the map name area in Setup step 4")
    return f"Read the map name: {text.strip()}"


def camera(ctx, strat):
    align_camera(ctx, strat)
    return "Camera turned straight down and zoomed all the way out: check it in Roblox"


def money(ctx, strat):
    value = towers.read_money(ctx)
    if value is None:
        raise RuntimeError("No money read. Set the money area in Setup step 4")
    return f"Money: {value:,}"


def result(ctx, strat):
    found = match_result(ctx)
    if not found:
        raise RuntimeError("Neither Victory nor Defeat is showing")
    return "Victory found" if found == "win" else "Defeat found"


def end_buttons(ctx, strat):
    found = [label for name, label in (("restart.png", "Restart"), ("play_again.png", "Play Again"))
             if ctx.find(name, END_AREA)]
    if not found:
        raise RuntimeError("Neither Restart nor Play Again found")
    return "Found " + " and ".join(found)


def relaunch(ctx, strat):
    recovery.relaunch(ctx)
    return "Roblox closed and opened again"


# (key, what it tests, where to stand, function, needs a strat)
PARTS = [
    ("window", "Find the Roblox window", "Roblox open anywhere", find_window, False),
    ("play", "Play button and mode", "TDS main lobby", play_and_mode, True),
    ("ready", "Lobby loaded (Ready button)", "In-game lobby", ready_button, False),
    ("map_model", "Walk to the map model", "In-game lobby (it resets you first)", walk_to_map_model, False),
    ("pick_map", "Search and pick the map", "At the map model, E prompt showing", pick_map, True),
    ("vote", "Walk to the vote board and vote", "At the map model, map picked", vote, False),
    ("check_map", "Read the map name", "In a match", check_map, True),
    ("camera", "Align the camera (straight down, max zoom out)", "Lobby or match", camera, False),
    ("money", "Read your money", "In a match", money, False),
    ("result", "Victory or Defeat screen", "End screen of a match", result, False),
    ("end_buttons", "Restart and Play Again buttons", "End screen of a match", end_buttons, False),
    ("relaunch", "Close and reopen Roblox", "Anywhere (closes Roblox!)", relaunch, False),
]


def run_part(ctx, key, strat, delay_ms=0):
    """(ok, message). Never raises, so the GUI can always show the outcome. delay_ms gives you time
    to click into Roblox; the stop key works during it."""
    _, _, _, test, needs_strat = next(p for p in PARTS if p[0] == key)
    if needs_strat and strat is None:
        return False, "Pick a strat on Home first (this part uses its map and mode)"
    try:
        ctx.sleep(delay_ms)
        return True, test(ctx, strat)
    except Stopped:
        return False, "Stopped"
    except Exception as err:  # NeedRecovery, StepFailed, a missing window: all mean this part failed
        return False, str(err) or type(err).__name__
