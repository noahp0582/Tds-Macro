"""Lobby flow: Play -> mode -> wait for Ready -> walk to the map model and vote -> Ready.

The map vote only exists in the in-game lobby, after your character walks to the map
selection model and presses E. Walk routes live in settings ("routes") so you can retune
them when the lobby layout changes.

What each screenshot name means, and its words: config.DETECTABLES. Mode buttons are found by
modes/<Mode>.png or the mode's name; map cards by maps/<Map>.png (optional) or the first result.
"""

from . import textread, vision
from .context import NeedRecovery

HARD_MODES = ("hardcore", "voidcore")
DIFFICULTY_WORDS = {"easy", "normal", "hard", "insane", "nightmare"}  # badges on map cards ("Very Easy" has "Easy")


# Correction search when the E prompt is missing after a route: offsets in ms from where the
# route ended, x = right (d) minus left (a), y = forward (w) minus back (s).
CORRECTIONS = [(-150, 0), (150, 0), (0, 150), (0, -150), (-300, 0), (300, 0),
               (0, 300), (0, -300), (-150, 150), (150, 150), (-150, -150), (150, -150)]


def map_changed(ctx):
    """Green confirmation text after picking a map. On a miss, looks in a larger box and logs
    where the green actually was (region suggestion for the auto-tuner)."""
    client, region, color = ctx.client(), ctx.cfg["regions"]["map_changed"], ctx.cfg["map_changed_color"]
    for _ in range(2):
        if vision.color_present(client, region, color):
            return True
        ctx.sleep(200)
    box = vision.color_bbox(client, vision.grow(region), color)
    if box is None:
        ctx.dev.event("region_miss", region="map_changed", fraction=region)
        return False
    suggestion = vision.to_fraction(client, box, pad=0.15)
    ctx.dev.event("region_suggestion", region="map_changed", current=region, suggestion=suggestion)
    return True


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


def _move(ctx, dx, dy):
    if dx:
        ctx.hold("d" if dx > 0 else "a", abs(dx))
    if dy:
        ctx.hold("w" if dy > 0 else "s", abs(dy))
    ctx.sleep(150)


def find_e_prompt(ctx, route):
    """Confirm the E prompt shows after a route. If not, search nearby with short moves and log
    the correction that worked (the auto-tuner folds repeated corrections into the route)."""
    if ctx.wait_for("e_prompt.png", 1.0, confidence=0.7):
        return True
    x = y = 0
    for tx, ty in CORRECTIONS:
        _move(ctx, tx - x, ty - y)
        x, y = tx, ty
        if ctx.wait_for("e_prompt.png", 0.6, confidence=0.7):
            ctx.log(f"E prompt found after correcting {route} by x={x} y={y} ms")
            ctx.dev.event("route_correction", route=route, keys=ctx.cfg["routes"][route], x=x, y=y, success=True)
            return True
    ctx.dev.event("route_correction", route=route, keys=ctx.cfg["routes"][route], x=x, y=y, success=False)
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


def first_card_spot(words, search):
    """Click point on the first map card in the search results, or None. Cards have no map name, but
    each has a difficulty badge (Easy, Normal...) at its top right. The filter tabs under the search box
    use the same words, so only badges clearly below the tab row count."""
    h = max(search.h, 1)
    left = search.x - search.w / 2
    tabs = textread.find_phrase(words, ["all maps"])
    below = tabs[1] + tabs[3] * 1.5 if tabs else search.y + h / 2 + 3 * h
    badges = []
    for text, (x, y, w, bh) in words:
        cx, cy = x + w / 2, y + bh / 2
        if textread._norm(text) in DIFFICULTY_WORDS and cy > below and left - search.w <= cx <= left + 4 * search.w:
            badges.append((cx, cy, max(bh, 1)))
    if not badges:
        return None
    top = min(cy for _, cy, _ in badges)
    cx, cy, bh = min(b for b in badges if b[1] - top < b[2])  # leftmost badge in the top row
    return int(cx), int(cy + 3 * bh)  # a little below the badge is inside the card


def choose_map_normal(ctx, strat):
    """Walk to the map model, open it, search the map, confirm, then vote at the board."""
    go_to_map_model(ctx)
    pick_map(ctx, strat)
    apply_modifiers(ctx, strat)
    vote_at_board(ctx)


def go_to_map_model(ctx):
    """From the lobby spawn: reset, align the camera and walk until the E prompt shows."""
    from .match import align_camera

    reset_character(ctx)
    ctx.sleep(7500)
    align_camera(ctx, zoom=True)
    ctx.walk("map_model")
    if not find_e_prompt(ctx, "map_model"):
        raise NeedRecovery("E prompt not found at the map model; check the map_model route")


def pick_map(ctx, strat):
    """Standing at the map model: open it, search the map, click its card and check it changed."""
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
        spot = None if card or ctx.dry_run else first_card_spot(textread.words_in(ctx.client()), search)
        if card:
            ctx.click_match(card)
        elif spot:
            ctx.click(*spot)
        else:
            ctx.log("No map card found by its difficulty badge, clicking below the search box")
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


def vote_at_board(ctx):
    """From the map model: walk to the vote board and vote."""
    ctx.walk("vote_board")
    if not find_e_prompt(ctx, "vote_board"):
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
        if not slot:
            slot = board_from_larger_read(ctx, strat.map)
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
    if not find_e_prompt(ctx, f"hardcore_slot_{slot}"):
        ctx.log("E prompt not confirmed at the board, pressing E anyway")
    apply_modifiers(ctx, strat)
    hold_e(ctx)


def board_from_larger_read(ctx, map_name):
    """None of the four boards read the map. Read the whole board area once, pick the board whose
    region center is nearest the map text, and log a region suggestion for it."""
    client = ctx.client()
    regions = [ctx.cfg["regions"][f"hardcore_slot_{n}"] for n in range(1, 5)]
    area = [min(r[0] for r in regions), min(r[1] for r in regions), 0, 0]
    area[2] = max(r[0] + r[2] for r in regions) - area[0]
    area[3] = max(r[1] + r[3] for r in regions) - area[1]
    wanted = {w.lower() for w in map_name.split() if len(w) >= 3}
    boxes = [box for word, box in vision.ocr_words(client, area) if word.lower().strip(".,:!") in wanted]
    if not boxes:
        return 0
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    found = vision.to_fraction(client, (x0, y0, x1 - x0, y1 - y0))
    cx = found[0] + found[2] / 2
    number = min(range(1, 5), key=lambda n: abs(regions[n - 1][0] + regions[n - 1][2] / 2 - cx))
    suggestion = vision.to_fraction(client, (x0, y0, x1 - x0, y1 - y0), pad=0.15)
    ctx.dev.event("region_suggestion", region=f"hardcore_slot_{number}", current=regions[number - 1],
                  suggestion=suggestion, expected=[map_name])
    return number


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
    name = ctx.ocr_expect("map_name", [strat.map])
    if strat.map.lower() in name.lower():
        return True
    ctx.log(f"Map check failed: expected {strat.map}, read {name!r}")
    return False
