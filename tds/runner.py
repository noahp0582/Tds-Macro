"""Main farming loop, strat rotation, stats and Discord reports.

States:
  launch      Roblox is closed or broken -> relaunch, then main_lobby
  main_lobby  TDS main lobby -> extras, Play, mode, map vote, Ready
  lobby       in-game lobby after Play Again -> map vote, Ready
  restart     Restart was clicked -> the same map reloads in place
  in_match    play the strat, then Restart / Play Again / relaunch
"""

import csv
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from . import devlog, extras, lobby, recovery, tuner, vision, window
from .config import STATS_PATH
from .context import NeedRecovery, Stopped
from .match import align_camera, next_action, play
from .video import VideoRecorder

STAT_FIELDS = ["date", "strat", "map", "mode", "result", "seconds", "coins", "xp"]
REWARD_AREAS = ("reward_coins", "reward_xp")
WEBHOOK_HOSTS = {"discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"}
NEXT_STATE = {"restart": "restart", "play_again": "lobby", "relaunch": "launch"}


# ---------------------------------------------------------------- stats

def append_stat(row, path=STATS_PATH):
    path = Path(path)
    new_file = not path.exists()
    if not new_file:
        with path.open(newline="") as f:
            header = next(csv.reader(f), [])
        if header != STAT_FIELDS:  # older stats.csv: rewrite it with the new columns, keeping every row
            rows = read_stats(path)
            temp = path.with_suffix(".tmp")
            with temp.open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=STAT_FIELDS)
                writer.writeheader()
                writer.writerows({k: r.get(k, "") for k in STAT_FIELDS} for r in rows)
            temp.replace(path)
    with path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=STAT_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in STAT_FIELDS})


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

    def per_hour(key):
        read = [r for r in rows if r.get(key) and r.get("seconds")]
        played = sum(float(r["seconds"]) for r in read)
        return sum(int(r[key]) for r in read) * 3600 / played if played else 0.0

    return {
        "games": games,
        "wins": wins,
        "losses": games - wins,
        "win_rate": wins / games if games else 0.0,
        "avg_time": sum(seconds) / len(seconds) if seconds else 0.0,
        "coins": sum(int(r["coins"]) for r in rows if r.get("coins")),
        "xp": sum(int(r["xp"]) for r in rows if r.get("xp")),
        "coins_per_hour": per_hour("coins"),
        "xp_per_hour": per_hour("xp"),
    }


# ---------------------------------------------------------------- discord

def send_webhook(cfg, text, screenshot=None):
    """Post to Discord. Returns an error string, or None when sent or turned off."""
    import requests

    url = cfg["webhook"]["url"].strip()
    if not url:
        return None
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname not in WEBHOOK_HOSTS
            or not parsed.path.startswith("/api/webhooks/")):
        return "Webhook URL must look like https://discord.com/api/webhooks/..."
    try:
        files = {"file": ("match.png", screenshot, "image/png")} if screenshot else None
        response = requests.post(url, data={"payload_json": json.dumps({"content": text})}, files=files, timeout=10)
        response.raise_for_status()
    except requests.RequestException as err:
        return f"Webhook failed: {err}"
    return None


# ---------------------------------------------------------------- hotkeys

def start_hotkeys(ctx):
    """F8 stops, F7 pauses/resumes (keys from settings)."""
    from pynput import keyboard

    stop_name = ctx.cfg["hotkeys"]["stop"]
    pause_name = ctx.cfg["hotkeys"]["pause"]

    def matches(key, name):
        return getattr(key, "name", None) == name or getattr(key, "char", None) == name

    def on_press(key):
        if matches(key, stop_name):
            ctx.log("Stop key pressed")
            ctx.stop_event.set()
        elif matches(key, pause_name):
            if ctx.pause_event.is_set():
                ctx.pause_event.clear()
                ctx.log("Resumed")
            else:
                ctx.pause_event.set()
                ctx.log("Paused")

    listener = keyboard.Listener(on_press=on_press)
    listener.start()
    return listener


# ---------------------------------------------------------------- runner

class Runner:
    def __init__(self, ctx, strats, rotation=False, max_matches=0):
        if not strats:
            raise ValueError("Pick at least one strat")
        self.ctx = ctx
        self.strats = strats
        self.rotation = rotation and len(strats) > 1
        self.max_matches = max_matches
        self.index = 0
        self.matches = 0
        self.wins = 0
        self.losses = 0
        self.failures = 0
        self.equipped = None
        self.restarted = False
        self.video = VideoRecorder(ctx)
        self.coins = self.xp = 0
        self.started = time.time()
        self.listeners = []   # called as listener(kind, data) for result, recovery, crash, run_end
        self.pending = None   # strat to switch to after the current match (Discord !switch)

    def emit(self, kind, **data):
        for listener in list(self.listeners):
            try:
                listener(kind, data)
            except Exception as err:  # a broken listener must never stop farming
                self.ctx.log(f"Event listener error: {err}")

    def switch_strat(self, strat):
        """Use this strat from the next match on. The current match is never interrupted."""
        self.pending = strat

    @property
    def strat(self):
        return self.strats[self.index]

    def run(self):
        ctx = self.ctx
        ctx.stop_event.clear()
        ctx.owner = threading.current_thread()
        dev = ctx.dev
        try:
            dev.session_info(ctx.cfg, self.strats, ctx.client() if (ctx.dry_run or window.is_running()) else None)
        except NeedRecovery:
            dev.session_info(ctx.cfg, self.strats, None)
        watchdog = recovery.Watchdog(ctx).start()
        state = "main_lobby" if (ctx.dry_run or window.is_running()) else "launch"
        ctx.log(f"Starting with {self.strat.title}")
        self.started = time.time()
        window.keep_awake(True)
        try:
            while not (self.max_matches and self.matches >= self.max_matches):
                try:
                    state = self.step(state)
                    self.failures = 0
                except NeedRecovery as err:
                    self.failures += 1
                    ctx.phase_ok = False
                    dev.event("recovery", reason=str(err), failed_phase=ctx.phase_name, in_a_row=self.failures)
                    self.shot("recovery")
                    ctx.log(f"Recovery: {err}")
                    self.emit("recovery", reason=str(err), in_a_row=self.failures)
                    if self.failures >= 3:
                        ctx.log("Three recoveries in a row, waiting 60s before trying again")
                        ctx.sleep(60000)
                    state = "launch"
        except Stopped:
            ctx.phase_ok = False
            ctx.log("Stopped")
        except Exception as err:
            dev.error("runner")
            self.emit("crash", error=repr(err))
            raise
        finally:
            window.keep_awake(False)
            watchdog.stop()
            self.video.stop()
            ctx.phase("idle")
            ctx.log(f"Done. {self.matches} matches, {self.wins} wins, {self.losses} losses")
            self.emit("run_end", matches=self.matches, wins=self.wins, losses=self.losses, coins=self.coins,
                      xp=self.xp, seconds=round(time.time() - self.started))
            self.finish_session()

    def shot(self, label):
        if not self.ctx.dry_run:
            try:
                self.ctx.dev.shot(label, self.ctx.client())
            except NeedRecovery:
                pass

    def finish_session(self):
        """Close the dev log, then auto-tune and upload if turned on."""
        ctx = self.ctx
        session = ctx.dev.close()
        if session is None:
            return
        ctx.log(f"Dev log saved in {session}")
        dev = ctx.cfg["dev"]
        if dev.get("auto_tune"):
            try:
                tuner.apply_tune(ctx.cfg, session, log=ctx.log)
            except Exception as err:
                ctx.log(f"Auto-tune failed: {err}")
        if dev.get("auto_upload"):
            error = devlog.upload_session(ctx.cfg, session, log=ctx.log)
            if error:
                ctx.log(error)

    def apply_pending(self):
        """Use the !switch strat now. True when there was one."""
        pending, self.pending = self.pending, None
        if pending is None:
            return False
        self.strats, self.index, self.rotation = [pending], 0, False
        self.ctx.log(f"Switching to {pending.title}")
        return True

    def step(self, state):
        if state in ("main_lobby", "lobby"):
            self.apply_pending()  # a relaunch or Play Again must not vote the old map
        ctx, strat = self.ctx, self.strat
        party = ctx.cfg["party"]
        member = party["enabled"] and party["role"] == "Member"

        if state == "launch":
            recovery.relaunch(ctx)
            return "main_lobby"

        self.video.start("match" if state == "in_match" else "lobby")
        if state == "main_lobby":
            self.lobby_extras()
            if member:
                if not extras.accept_party(ctx):
                    raise NeedRecovery("No party invite")
                ready = lobby.wait_for_ready(ctx)
                ctx.click(ready.x, ready.y)
                lobby.wait_for_match(ctx)
            else:
                if party["enabled"]:
                    extras.host_party(ctx, party["members"])
                lobby.join_from_main_lobby(ctx, strat)
                ready = lobby.wait_for_ready(ctx)
                lobby.select_map_and_ready(ctx, strat, ready)
            return "in_match"

        if state == "lobby":
            ready = lobby.wait_for_ready(ctx)
            if member:
                ctx.click(ready.x, ready.y)
                lobby.wait_for_match(ctx)
            else:
                lobby.select_map_and_ready(ctx, strat, ready)
            return "in_match"

        if state == "restart":
            lobby.wait_for_match(ctx)
            self.restarted = True
            return "in_match"

        # in_match
        restarted, self.restarted = self.restarted, False  # cleared even if this match ends in a recovery
        if not lobby.check_map(ctx, strat):
            raise NeedRecovery("Wrong map loaded")
        ctx.phase("playing_step", "step")
        if not restarted:
            align_camera(ctx, strat)  # after Restart the camera keeps its aligned position
        started = time.time()
        result = play(ctx, strat)
        seconds = round(time.time() - started)
        coins, xp = self.record(strat, result, seconds)
        self.emit("result", result=result, seconds=seconds, strat=strat.title, coins=coins, xp=xp)

        if self.max_matches and self.matches >= self.max_matches:
            if self.pending is not None:
                ctx.log(f"Match limit reached, so {self.pending.title} did not start")
                self.emit("switch_dropped", strat=self.pending.title)
                self.pending = None
            return "done"
        if self.apply_pending():
            return NEXT_STATE[next_action(ctx, same_strat=False)]
        next_index = (self.index + 1) % len(self.strats) if self.rotation else self.index
        action = next_action(ctx, same_strat=next_index == self.index)
        if next_index != self.index:
            self.index = next_index
            ctx.log(f"Rotating to {self.strat.title}")
        return NEXT_STATE[action]

    def lobby_extras(self):
        ctx, options = self.ctx, self.ctx.cfg["options"]
        if options["collect_rewards"]:
            extras.claim_rewards(ctx)
        towers = self.strat.required_towers
        if options["auto_equip"] and towers and self.equipped != towers:
            if extras.equip_towers(ctx, towers):
                self.equipped = towers

    def rewards_on(self):
        return any(self.ctx.cfg["ui"]["regions_set"].get(area) for area in REWARD_AREAS)

    def read_rewards(self):
        """Coins and XP from the end screen, or None where the area is not set or unreadable.
        Waits for the numbers to finish counting up, reads twice and keeps the higher value."""
        ctx = self.ctx
        if ctx.dry_run or not self.rewards_on():
            return None, None
        ctx.sleep(1500)
        values = []
        for area in REWARD_AREAS:
            if not ctx.cfg["ui"]["regions_set"].get(area):
                values.append(None)
                continue
            reads = [vision.parse_number(ctx.ocr(area)) for _ in range(2)]
            reads = [r for r in reads if r is not None]
            values.append(max(reads) if reads else None)
        return tuple(values)

    def rates(self):
        """(coins per hour, XP per hour) since Start."""
        hours = max(time.time() - self.started, 1) / 3600
        return self.coins / hours, self.xp / hours

    def record(self, strat, result, seconds):
        ctx = self.ctx
        self.matches += 1
        if result == "win":
            self.wins += 1
        else:
            self.losses += 1
        ctx.log(f"Result: {result} in {seconds // 60}m {seconds % 60}s")
        ctx.dev.event("result", result=result, seconds=seconds, strat=strat.title, map=strat.map)
        self.shot(f"result-{result}")
        if ctx.dry_run:
            return None, None
        coins, xp = self.read_rewards()
        self.coins += coins or 0
        self.xp += xp or 0
        append_stat({
            "date": datetime.now().isoformat(timespec="seconds"),
            "strat": strat.title,
            "map": strat.map,
            "mode": strat.difficulty,
            "result": result,
            "seconds": seconds,
            "coins": "" if coins is None else coins,
            "xp": "" if xp is None else xp,
        })
        text = (
            f"**{result.upper()}** on {strat.map} ({strat.difficulty}) with {strat.title}\n"
            f"Time {seconds // 60}m {seconds % 60}s\n"
            f"Session: {self.wins} wins, {self.losses} losses"
        )
        if coins is not None or xp is not None:
            per_coins, per_xp = self.rates()
            text += (f"\nEarned: +{coins or 0:,} coins, +{xp or 0:,} XP"
                     f"\nPer hour: {per_coins:,.0f} coins, {per_xp:,.0f} XP")
        shot = None
        if ctx.cfg["webhook"]["screenshot"]:
            from .vision import screenshot_png

            shot = screenshot_png()
        error = send_webhook(ctx.cfg, text, shot)
        if error:
            ctx.log(error)
        return coins, xp
