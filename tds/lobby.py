"""Lobby flow: Play -> mode -> wait for Ready -> walk to the map model and vote -> Ready.

The map vote only exists in the in-game lobby, after your character walks to the map
selection model and presses E. Walk routes live in settings ("routes") so you can retune
them when the lobby layout changes.

Templates:
  play.png            main lobby Play button
  modes/<Mode>.png    mode buttons, e.g. modes/Easy.png, modes/Hardcore.png
  ready.png           Ready button in the in-game lobby
  e_prompt.png        the "E" interaction prompt
  map_search.png      search box in the map menu
  maps/<Map>.png      the map card in the search results (optional, falls back to first result)
  veto.png            veto button when the map is already in rotation
  modifiers.png, modifier_search.png, modifiers_done.png   modifier menu (only if a strat has modifiers)
"""

from . import vision
from .context import NeedRecovery

HARD_MODES = ("hardcore", "voidcore")


def map_changed(ctx):
    """Green confirmation text after picking a map."""
    for _ in range(2):
        if vision.color_present(ctx.client(), ctx.cfg["regions"]["map_changed"], ctx.cfg["map_changed_color"]):
            return True
        ctx.sleep(200)
    return False


def reset_character(ctx):
    ctx.log("Resetting character")
    ctx.focus()
    ctx.press("esc")
    ctx.sleep(550)
    ctx.press("r")
    ctx.sleep(550)
    ctx.press("enter")


def hold_e(ctx, ms=None):
    ctx.hold("e", ms or ctx.cfg["e_hold_ms"])


def find_e_prompt(ctx, nudge=None):
    """Confirm the E prompt shows. Optionally nudge once with a short key hold."""
    if ctx.wait_for("e_prompt.png", 1.0, confidence=0.7):
        return True
    if nudge:
        ctx.hold(nudge, 300)
        return ctx.wait_for("e_prompt.png", 1.0, confidence=0.7) is not None
    return False


def join_from_main_lobby(ctx, strat):
    """Main TDS lobby: click Play and pick the mode."""
    ctx.phase("lobby")
    ctx.log(f"Joining {strat.difficulty}")
    play = ctx.wait_for("play.png", ctx.cfg["timeouts"]["lobby"], confidence=0.65)
    if not play:
        raise NeedRecovery("Play button not found in the lobby")
    ctx.focus()
    ctx.click_match(play)
    ctx.phase("selecting_mode", "lobby")
    mode = ctx.wait_for(f"modes/{strat.difficulty}.png", 15)
    if not mode:
        raise NeedRecovery(f"Mode button templates/modes/{strat.difficulty}.png not found")
    ctx.click_match(mode)


def wait_for_ready(ctx):
    """Wait until the Ready button is seen twice in a row (lobby fully loaded)."""
    ctx.phase("lobby_load")
    if ctx.dry_run:
        return vision.Match(*ctx.frac(0.5, 0.83), 1.0)
    seen = 0
    while True:
        match = ctx.find("ready.png", [0.25, 0.66, 0.5, 0.34], 0.7)
        if match:
            seen += 1
            if seen >= 2:
                return match
        else:
            seen = 0
        ctx.sleep(300)


def apply_modifiers(ctx, strat):
    if not strat.modifiers:
        return
    ctx.log(f"Modifiers: {', '.join(strat.modifiers)}")
    button = ctx.find("modifiers.png")
    if not button and not ctx.dry_run:
        ctx.log("Modifier button template missing, skipping modifiers")
        return
    if button:
        ctx.click_match(button)
    search = ctx.wait_for("modifier_search.png", 3)
    if not search:
        ctx.log("Modifier search box not found, skipping modifiers")
        return
    for modifier in strat.modifiers:
        ctx.click_match(search)
        ctx.write(modifier)
        ctx.sleep(400)
        ctx.click(search.x, search.y + round(ctx.client()[3] * 0.074))  # first result below the box
    done = ctx.find("modifiers_done.png")
    if done:
        ctx.click_match(done)


def choose_map_normal(ctx, strat):
    """Walk to the map model, open it, search the map, confirm, then vote at the board."""
    from .match import align_camera

    reset_character(ctx)
    ctx.sleep(7500)
    align_camera(ctx, zoom=True)
    ctx.walk("map_model")
    if not find_e_prompt(ctx):
        raise NeedRecovery("E prompt not found at the map model; check the map_model route")
    hold_e(ctx)
    ctx.sleep(800)

    for attempt in range(5):
        search = ctx.wait_for("map_search.png", 5)
        if not search:
            raise NeedRecovery("Map search box not found")
        ctx.click_match(search)
        ctx.write(strat.map)
        ctx.sleep(600)
        card = ctx.find(f"maps/{strat.map}.png")
        if card:
            ctx.click_match(card)
        else:
            ctx.click(search.x - round(ctx.client()[2] * 0.047), search.y + round(ctx.client()[3] * 0.074))
        ctx.sleep(400)

        if ctx.dry_run or map_changed(ctx):
            ctx.log(f"Map changed to {strat.map}")
            break
        message = ctx.ocr("message").lower()
        if "already" in message or "rotation" in message:
            ctx.log(f"{strat.map} is already in rotation, vetoing")
            veto = ctx.find("veto.png")
            if veto:
                ctx.click_match(veto)
            ctx.sleep(300)
            hold_e(ctx, 760)
            ctx.sleep(400)
            continue
        raise NeedRecovery(f"Could not change the map to {strat.map}")
    else:
        raise NeedRecovery("Map selection did not settle after 5 tries")

    apply_modifiers(ctx, strat)
    ctx.walk("vote_board")
    if not find_e_prompt(ctx, nudge="a"):
        raise NeedRecovery("E prompt not found at the vote board; check the vote_board route")
    hold_e(ctx, 800)


def choose_map_hardcore(ctx, strat):
    """Hardcore/Voidcore: read the four map boards and walk to the one showing the map."""
    ctx.sleep(300)
    for attempt in range(5):
        ctx.focus()
        ctx.walk("hardcore_forward")
        ctx.log(f"Looking for {strat.map} on the boards")
        slot = 0
        for number in range(1, 5):
            text = ctx.ocr(f"hardcore_slot_{number}")
            if ctx.dry_run or strat.map.lower() in text.lower():
                slot = number
                break
        if slot:
            ctx.log(f"{strat.map} found on board {slot}")
            break
        ctx.log("Map not on the boards, resetting")
        reset_character(ctx)
        ctx.sleep(8000)
        ctx.hold("left", 1500)  # turn the camera back toward the boards
    else:
        raise NeedRecovery(f"{strat.map} not found on the boards after 5 tries")

    ctx.walk("hardcore_approach")
    ctx.walk(f"hardcore_slot_{slot}")
    apply_modifiers(ctx, strat)
    hold_e(ctx)


def select_map_and_ready(ctx, strat, ready):
    """From the loaded in-game lobby: vote the map, press Ready, wait for the match."""
    ctx.phase("selecting_map")
    ctx.log(f"Selecting map: {strat.map}")
    if strat.difficulty.lower() in HARD_MODES:
        choose_map_hardcore(ctx, strat)
    else:
        choose_map_normal(ctx, strat)
    ctx.sleep(100)
    left, top, width, _ = ctx.client()
    ctx.click(left + width // 2, ready.y)
    wait_for_match(ctx)


def wait_for_match(ctx):
    """Ready pressed: wait for the lobby to empty and the match to load."""
    ctx.phase("match_start")
    ctx.log("Waiting for the match to start")
    while not ctx.dry_run and ctx.visible("ready.png", [0.25, 0.66, 0.5, 0.34]):
        ctx.sleep(500)
    ctx.sleep(5000 if not ctx.dry_run else 0)


def check_map(ctx, strat):
    """Optional: read the map name in the match and compare."""
    if not ctx.cfg["options"]["check_map"] or ctx.dry_run:
        return True
    name = ctx.ocr("map_name")
    if strat.map.lower() in name.lower():
        return True
    ctx.log(f"Map check failed: expected {strat.map}, read {name!r}")
    return False
