"""Play one match from a strat, detect the result, and pick how to continue.

What each screenshot name means, and its words: config.DETECTABLES.
"""

import time

from .abilities import AbilityLoop
from .towers import MatchState, StepFailed, run_step


def match_result(ctx):
    if ctx.dry_run:
        return None
    if ctx.visible("victory.png"):
        return "win"
    if ctx.visible("defeat.png"):
        return "loss"
    return None


def align_camera(ctx, strat=None, zoom=True):
    """Look straight down and zoom all the way out (easier tower placement, the same view every time),
    then the strat's optional start move."""
    ctx.log("Aligning camera")
    left, top, width, height = ctx.client()
    if ctx.dry_run:
        ctx.log("  [dry] right-drag camera down")
    else:
        from . import inputs

        inputs.right_drag(left + width // 2, top + height // 2, height)
    if zoom:
        ctx.sleep(200)
        ctx.hold(ctx.key("zoom_out"), ctx.cfg["options"]["zoom_out_ms"])
    if strat and strat.flag("moveEnabled", "0"):
        direction = strat.settings.get("moveDirection", "W").lower()
        ctx.sleep(200)
        ctx.hold(direction, int(strat.number("moveDuration", 0)))


def shot(ctx, label):
    if not ctx.dry_run:
        ctx.dev.shot(label, ctx.client())


def towers_snapshot(state):
    return {tid: [t.x, t.y, t.slot, t.level, t.path] for tid, t in state.towers.items()}


def play(ctx, strat):
    """Run every step, then wait for the end screen. Returns 'win' or 'loss'."""
    state = MatchState(strat=strat, autoskip=strat.flag("autoSkip", "ON"))
    abilities = AbilityLoop(ctx, state).start()
    try:
        for step in strat.steps:
            ctx.phase("playing_step", "step")
            result = match_result(ctx)
            if result:
                return result
            dev = ctx.dev
            dev.line = step.line
            dev.event("step_start", command=step.name, args=step.args, raw=step.raw)
            if dev.every_step:
                shot(ctx, f"L{step.line}-before-{step.name}")
            started = time.time()
            try:
                run_step(ctx, state, step)
            except StepFailed as err:
                ctx.log(f"Line {step.line}: {err}. Waiting for the match to end.")
                dev.event("step_failed", command=step.name, reason=str(err), towers=towers_snapshot(state))
                shot(ctx, f"L{step.line}-failed-{step.name}")
                break
            dev.event("step_end", command=step.name, ms=int((time.time() - started) * 1000),
                      towers=towers_snapshot(state))
            if dev.every_step:
                shot(ctx, f"L{step.line}-after-{step.name}")
        if ctx.dry_run:
            return "win"
        ctx.dev.line = None
        ctx.phase("waiting_for_end", "match_end")
        ctx.log("All steps done, waiting for the match to end")
        while True:
            result = match_result(ctx)
            if result:
                return result
            ctx.sleep(1000)
    finally:
        abilities.stop()
        ctx.dev.line = None


def next_action(ctx, same_strat):
    """After the end screen: 'restart' (same map, no lobby), 'play_again' (back to the
    in-game lobby for the map vote) or 'relaunch' (neither button usable)."""
    options = ctx.cfg["options"]
    ctx.focus()
    ctx.sleep(1500)
    ctx.press(ctx.key("cancel"))
    revive = ctx.find("revive.png")
    if revive:
        cancel = ctx.find("cancel.png")
        if cancel:
            ctx.click_match(cancel)
            ctx.sleep(250)

    lower_half = [0, 0.5, 1, 0.5]
    if options["use_restart"] and same_strat:
        button = ctx.find("restart.png", lower_half, 0.64)
        if button or ctx.dry_run:
            if button:
                ctx.click_match(button)
            ctx.log("Restarting the match")
            return "restart"
    if options["use_play_again"]:
        button = ctx.find("play_again.png", lower_half, 0.64)
        if button or ctx.dry_run:
            if button:
                ctx.click_match(button)
            ctx.log("Play Again")
            return "play_again"
    return "relaunch"
