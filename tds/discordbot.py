"""Discord phone control and alerts (design: docs/superpowers/specs/2026-10-31-discord-control-design.md).

A background thread reads one Discord channel every few seconds through the REST API with a bot
token, obeys only the configured user id, and posts replies, alerts and a daily summary.
It never clicks or types: actions go through a bridge object supplied by the GUI.

Bridge interface (all methods are called from the bot thread):
  status() -> {"text": str, "counts": str, "running": bool}
  screenshot() -> PNG bytes or None
  start() / pause() / resume() / stop() -> reply text
  list_strats() -> [(title, map, mode)]
  switch(index) -> reply text
"""

import json
import queue
import threading
from datetime import datetime

API = "https://discord.com/api/v10"
POLL_S = 3
NETWORK_RETRY_S = 30
PERMISSION_RETRY_S = 60
MAX_TEXT = 1900
HELP = ("Commands: !status, !screenshot, !start, !pause, !resume, !stop, !strats, "
        "!switch <number or name>, !help")


class DiscordError(Exception):
    def __init__(self, kind, message, retry_after=0.0):
        super().__init__(message)
        self.kind, self.retry_after = kind, retry_after


class DiscordApi:
    def __init__(self, token, http=None):
        if http is None:
            import requests as http
        self.http = http
        self.headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (tds-macro, 1)"}

    def _call(self, method, path, **kwargs):
        try:
            response = self.http.request(method, API + path, headers=self.headers, timeout=15, **kwargs)
        except Exception as err:  # requests raises many connection error types
            raise DiscordError("network", f"cannot reach Discord: {err}") from None
        if response.status_code == 401:
            raise DiscordError("auth", "the bot token is wrong or was reset")
        if response.status_code == 403:
            raise DiscordError("permission", "the bot is missing a permission in this channel "
                                             "(View Channel, Send Messages, Attach Files, Read Message History) "
                                             "or Message Content Intent is off")
        if response.status_code == 404:
            raise DiscordError("permission", "channel not found: check the channel ID and that the bot is in your server")
        if response.status_code == 429:
            try:
                wait = float(response.json().get("retry_after", 5))
            except ValueError:
                wait = 5.0
            raise DiscordError("rate_limit", "Discord rate limit", wait)
        if response.status_code >= 400:
            raise DiscordError("network", f"Discord error {response.status_code}")
        return response

    def latest_message_id(self, channel):
        found = self._call("GET", f"/channels/{channel}/messages", params={"limit": 1}).json()
        return found[0]["id"] if found else "0"

    def messages_after(self, channel, after):
        found = self._call("GET", f"/channels/{channel}/messages", params={"after": after, "limit": 50}).json()
        return sorted(found, key=lambda m: int(m["id"]))

    def send(self, channel, text, png=None, mention=None):
        content = (f"<@{mention}> " if mention else "") + text
        body = {"content": content[:MAX_TEXT], "allowed_mentions": {"users": [mention] if mention else []}}
        if png:
            return self._call("POST", f"/channels/{channel}/messages", data={"payload_json": json.dumps(body)},
                              files={"files[0]": ("screenshot.png", png, "image/png")})
        return self._call("POST", f"/channels/{channel}/messages", json=body)


def parse_command(text, prefix="!"):
    """'!switch 2' -> ('switch', '2'). None when the text is not a command."""
    text = (text or "").strip()
    if not text.startswith(prefix) or len(text) == len(prefix):
        return None
    name, _, arg = text[len(prefix):].partition(" ")
    return name.lower(), arg.strip()


def format_strats(strats):
    return "\n".join(f"{i + 1}. {title} ({map_ or '?'} · {mode or '?'})" for i, (title, map_, mode) in enumerate(strats))


def resolve_choice(arg, strats):
    """Index for '!switch <arg>': a number from !strats or part of a title. (index, None) or (None, reply)."""
    listing = format_strats(strats)
    if not strats:
        return None, "No strats yet. Add one on the Home page first."
    if arg.isdigit():
        number = int(arg)
        if 1 <= number <= len(strats):
            return number - 1, None
        return None, f"There is no strat {number}. Pick one of these:\n{listing}"
    matches = [i for i, (title, _, _) in enumerate(strats) if arg and arg.lower() in title.lower()]
    if len(matches) == 1:
        return matches[0], None
    reason = "Several strats match" if matches else "No strat matches"
    return None, f"{reason} '{arg}'. Use a number:\n{listing}"


def parse_time(text):
    hour, minute = (int(part) for part in text.split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("summary time must be HH:MM")
    return hour, minute


class DiscordBot:
    def __init__(self, bridge, cfg, api=None, log=print, now=datetime.now):
        settings = cfg["discord"]
        self.bridge, self.log, self.now = bridge, log, now
        self.channel, self.user = settings["channel_id"], settings["user_id"]
        self.prefix = settings.get("prefix") or "!"
        self.summary_at = parse_time(settings.get("summary_time") or "08:00")
        self.api = api or DiscordApi(settings["token"])
        self.after = None
        self.events = queue.Queue()
        self.alerts = []  # (kind, data) waiting to be sent; kept until a send succeeds
        self.counters = self.fresh_counters()
        moment = self.now()
        # Already past today's summary time when starting: the first summary is tomorrow's.
        self.summary_day = moment.date() if (moment.hour, moment.minute) >= self.summary_at else None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name="discord-bot")
        self.problem = None
        self.status = "starting"

    @staticmethod
    def fresh_counters():
        return {"matches": 0, "wins": 0, "losses": 0, "coins": 0, "xp": 0, "relaunches": 0}

    # ------------------------------------------------ lifecycle

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()

    def run(self):
        while not self.stop_event.is_set():
            wait = POLL_S
            try:
                if self.after is None:
                    self.after = self.api.latest_message_id(self.channel)
                    self.log("Discord: connected, listening for commands")
                self.poll_once()
                self.flush_events()
                self.check_summary()
                self.report(None)
            except DiscordError as err:
                wait = self.handle_error(err)
                if wait is None:
                    return
            except Exception as err:  # never let one bad reply or screenshot end phone control
                self.report(f"unexpected error {err!r}")
                wait = NETWORK_RETRY_S
            self.stop_event.wait(wait)

    def handle_error(self, err):
        """Seconds to wait before trying again, or None to stop polling."""
        if err.kind == "rate_limit":
            return max(err.retry_after, POLL_S)
        self.report(f"{err}")
        if err.kind == "auth":
            self.status = "stopped: wrong token"
            return None
        return PERMISSION_RETRY_S if err.kind == "permission" else NETWORK_RETRY_S

    def report(self, problem):
        """Log a problem once until it changes, and once when it clears."""
        if problem != self.problem:
            if problem:
                self.log(f"Discord: {problem}")
            elif self.problem:
                self.log("Discord: working again")
            self.problem = problem
        self.status = f"problem: {problem}" if problem else "connected"

    # ------------------------------------------------ commands

    def poll_once(self):
        for message in self.api.messages_after(self.channel, self.after):
            if self.stop_event.is_set():
                return  # a replacement bot takes over from self.after
            self.after = message["id"]
            author = message.get("author", {})
            if author.get("bot") or str(author.get("id")) != str(self.user):
                continue
            command = parse_command(message.get("content"), self.prefix)
            if command:
                text, png = self.handle(*command)
                self.reply(text, png)

    def reply(self, text, png=None, mention=False):
        try:
            self.api.send(self.channel, text, png, self.user if mention else None)
        except DiscordError as err:
            if err.kind == "rate_limit":
                if self.stop_event.wait(min(err.retry_after, 10)):
                    return
                try:
                    self.api.send(self.channel, text, png, self.user if mention else None)
                except DiscordError:
                    pass  # dropped after one retry, as designed
            else:
                raise

    def handle(self, name, arg):
        bridge = self.bridge
        if name == "help":
            return HELP, None
        if name == "status":
            state = bridge.status()
            return f"{state['text']}\n{state['counts']}", None
        if name == "screenshot":
            png = bridge.screenshot()
            return ("Roblox window:" if png else "Roblox window not found."), png
        if name in ("start", "pause", "resume", "stop"):
            return getattr(bridge, name)(), None
        if name == "strats":
            strats = bridge.list_strats()
            if not strats:
                return "No strats yet. Add one on the Home page first.", None
            return format_strats(strats), None
        if name == "switch":
            index, problem = resolve_choice(arg, bridge.list_strats())
            return (problem if problem else bridge.switch(index)), None
        return f"Unknown command '{name}'. Try {self.prefix}help", None

    # ------------------------------------------------ runner events and alerts

    def on_event(self, kind, data):
        """Runner listener. Runs on the runner thread, so it only queues; the bot thread sends."""
        self.events.put((kind, data))

    def flush_events(self):
        """Count new events once, then send queued alerts. An alert stays queued until it is sent."""
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            self.count(kind, data)
            if kind in ("crash", "run_end", "switch_dropped") or (
                    kind == "recovery" and data.get("in_a_row", 0) and data["in_a_row"] % 3 == 0):
                self.alerts.append((kind, data))
        while self.alerts:
            self.handle_event(*self.alerts[0])
            self.alerts.pop(0)

    def count(self, kind, data):
        c = self.counters
        if kind == "result":
            c["matches"] += 1
            c["wins" if data.get("result") == "win" else "losses"] += 1
            c["coins"] += data.get("coins") or 0
            c["xp"] += data.get("xp") or 0
        elif kind == "recovery":
            c["relaunches"] += 1

    def handle_event(self, kind, data):
        if kind == "recovery":
            self.reply(f"Needs you: {data['in_a_row']} relaunches in a row. Last reason: {data.get('reason')}",
                       self.bridge.screenshot(), mention=True)
        elif kind == "switch_dropped":
            self.reply(f"The match limit was reached, so {data.get('strat')} did not start. "
                       f"It is selected on Home: send !start to run it.")
        elif kind == "crash":
            self.reply(f"Needs you: the macro stopped with an error: {data.get('error')}",
                       self.bridge.screenshot(), mention=True)
        elif kind == "run_end":
            minutes = data.get("seconds", 0) // 60
            self.reply(f"Run ended after {minutes // 60}h {minutes % 60}m: {data.get('matches', 0)} matches, "
                       f"{data.get('wins', 0)} wins, {data.get('losses', 0)} losses, "
                       f"+{data.get('coins', 0):,} coins, +{data.get('xp', 0):,} XP")

    def check_summary(self):
        moment = self.now()
        if (moment.hour, moment.minute) < self.summary_at or self.summary_day == moment.date():
            return
        c = self.counters
        if not any(c.values()):  # nothing ran: no ping
            self.summary_day = moment.date()
            return
        self.reply(f"Morning summary: {c['matches']} matches, {c['wins']} wins, {c['losses']} losses, "
                   f"+{c['coins']:,} coins, +{c['xp']:,} XP, {c['relaunches']} relaunches", mention=True)
        self.summary_day = moment.date()
        self.counters = self.fresh_counters()


def test_connection(cfg, http=None):
    """Settings 'Test' button: post 'Connected'. Returns None or an error message."""
    settings = cfg["discord"]
    for key, label in (("token", "bot token"), ("channel_id", "channel ID"), ("user_id", "your user ID")):
        if not str(settings.get(key, "")).strip():
            return f"Enter the {label} first."
    try:
        DiscordApi(settings["token"], http).send(settings["channel_id"], "TDS Macro connected. Send !help for commands.")
    except DiscordError as err:
        return str(err)
    return None
