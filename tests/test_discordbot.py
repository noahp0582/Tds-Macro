import json
from datetime import datetime

import pytest

from tds import config, devlog, discordbot
from tds.discordbot import DiscordApi, DiscordBot, DiscordError, parse_command, resolve_choice

CHANNEL, ME = "111", "222"


class Response:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeDiscord:
    def __init__(self):
        self.messages = []
        self.sent = []
        self.next_id = 100
        self.fail = None  # status code to return once

    def post(self, author, content, bot=False):
        self.next_id += 1
        self.messages.append({"id": str(self.next_id), "content": content, "author": {"id": author, "bot": bot}})

    def request(self, method, url, headers=None, timeout=None, params=None, json=None, data=None, files=None):
        assert headers["Authorization"] == "Bot tok"
        if self.fail:
            status, self.fail = self.fail, None
            return Response(status, {"retry_after": 0.01})
        if method == "GET":
            if params.get("limit") == 1:
                return Response(200, self.messages[-1:][::-1])
            after = int(params["after"])
            return Response(200, [m for m in reversed(self.messages) if int(m["id"]) > after])
        body = json if json is not None else __import__("json").loads(data["payload_json"])
        self.sent.append({"content": body["content"], "png": bool(files), "mentions": body["allowed_mentions"]["users"]})
        return Response(200, {"id": "x"})


class Bridge:
    def __init__(self):
        self.calls = []
        self.strats = [("Coin farm", "Dead Ahead", "Easy"), ("Minigunner suicide", "Wretched Front", "Hardcore")]

    def status(self):
        return {"text": "Playing · step 3 of 15", "counts": "Matches 2", "running": True}

    def screenshot(self):
        return b"\x89PNG"

    def __getattr__(self, name):
        if name in ("start", "pause", "resume", "stop"):
            return lambda: self.calls.append(name) or f"{name} ok"
        raise AttributeError(name)

    def list_strats(self):
        return self.strats

    def switch(self, index):
        self.calls.append(("switch", index))
        return f"Switching to {self.strats[index][0]} after this match."


def cfg(**discord):
    c = config.load("/nonexistent")
    c["discord"].update({"enabled": True, "token": "tok", "channel_id": CHANNEL, "user_id": ME, **discord})
    return c


def make_bot(fake, bridge=None, now=None, **settings):
    return DiscordBot(bridge or Bridge(), cfg(**settings), DiscordApi("tok", fake), log=lambda _: None,
                      now=now or (lambda: datetime(2026, 10, 31, 7, 0)))


def connect(bot):
    bot.after = bot.api.latest_message_id(CHANNEL)


# ---------------------------------------------------------------- parsing

def test_parse_command():
    assert parse_command("!switch 2") == ("switch", "2")
    assert parse_command("!STATUS") == ("status", "")
    assert parse_command("hello") is None and parse_command("!") is None
    assert parse_command("?status", "?") == ("status", "")


def test_resolve_choice():
    strats = Bridge().strats
    assert resolve_choice("2", strats) == (1, None)
    assert resolve_choice("mini", strats) == (1, None)
    index, reply = resolve_choice("9", strats)
    assert index is None and "1. Coin farm" in reply
    index, reply = resolve_choice("i", strats)  # matches both
    assert index is None and "Several" in reply
    assert resolve_choice("1", [])[0] is None


# ---------------------------------------------------------------- polling

def test_only_my_commands_and_not_old_ones():
    fake = FakeDiscord()
    fake.post(ME, "!stop")  # sent before the bot started: never handled
    bot = make_bot(fake)
    connect(bot)
    fake.post("999", "!stop")
    fake.post(ME, "!stop", bot=True)
    fake.post(ME, "just chatting")
    fake.post(ME, "!pause")
    bot.poll_once()
    assert bot.bridge.calls == ["pause"]
    assert [s["content"] for s in fake.sent] == ["pause ok"]


def test_commands_reply():
    fake = FakeDiscord()
    bot = make_bot(fake)
    connect(bot)
    for text in ("!status", "!screenshot", "!strats", "!switch mini", "!switch 7", "!nope", "!help"):
        fake.post(ME, text)
    bot.poll_once()
    replies = [s["content"] for s in fake.sent]
    assert replies[0].startswith("Playing · step 3 of 15")
    assert fake.sent[1]["png"]
    assert "2. Minigunner suicide (Wretched Front · Hardcore)" in replies[2]
    assert replies[3] == "Switching to Minigunner suicide after this match."
    assert "There is no strat 7" in replies[4]
    assert "Unknown command" in replies[5] and "!status" in replies[6]
    assert ("switch", 1) in bot.bridge.calls


def test_rate_limit_waits_and_auth_stops():
    fake = FakeDiscord()
    bot = make_bot(fake)
    assert bot.handle_error(DiscordError("rate_limit", "x", 7)) == 7
    assert bot.handle_error(DiscordError("network", "down")) == discordbot.NETWORK_RETRY_S
    assert bot.handle_error(DiscordError("auth", "bad token")) is None
    fake.fail = 401
    with pytest.raises(DiscordError) as err:
        bot.api.latest_message_id(CHANNEL)
    assert err.value.kind == "auth"


def test_problem_logged_once():
    logs = []
    bot = DiscordBot(Bridge(), cfg(), DiscordApi("tok", FakeDiscord()), log=logs.append,
                     now=lambda: datetime(2026, 10, 31, 7, 0))
    for _ in range(3):
        bot.handle_error(DiscordError("network", "cannot reach Discord"))
    bot.report(None)
    assert logs == ["Discord: cannot reach Discord", "Discord: working again"]


# ---------------------------------------------------------------- alerts and summary

def test_needs_you_after_three_relaunches_and_on_crash():
    fake = FakeDiscord()
    bot = make_bot(fake)
    for n in (1, 2, 3):
        bot.on_event("recovery", {"reason": "Disconnected", "in_a_row": n})
    bot.on_event("crash", {"error": "RuntimeError('boom')"})
    bot.flush_events()
    assert len(fake.sent) == 2
    assert fake.sent[0]["content"].startswith(f"<@{ME}> Needs you: 3 relaunches") and fake.sent[0]["png"]
    assert fake.sent[0]["mentions"] == [ME] and "boom" in fake.sent[1]["content"]


def test_morning_summary_once_per_day():
    fake = FakeDiscord()
    clock = {"now": datetime(2026, 10, 31, 7, 59)}
    bot = make_bot(fake, now=lambda: clock["now"])
    bot.on_event("result", {"result": "win", "coins": 400, "xp": 100})
    bot.on_event("result", {"result": "loss", "coins": None, "xp": None})
    bot.on_event("recovery", {"reason": "x", "in_a_row": 1})
    bot.flush_events()
    bot.check_summary()
    assert fake.sent == []
    clock["now"] = datetime(2026, 10, 31, 8, 0)
    bot.check_summary()
    bot.check_summary()
    assert len(fake.sent) == 1
    assert "2 matches, 1 wins, 1 losses, +400 coins, +100 XP, 1 relaunches" in fake.sent[0]["content"]
    clock["now"] = datetime(2026, 11, 1, 8, 5)
    bot.check_summary()
    assert len(fake.sent) == 1  # nothing ran since: no ping
    bot.on_event("result", {"result": "win", "coins": 1, "xp": 1})
    bot.flush_events()
    clock["now"] = datetime(2026, 11, 2, 8, 5)
    bot.check_summary()
    assert len(fake.sent) == 2 and "1 matches" in fake.sent[1]["content"]


def test_no_summary_right_after_starting_late():
    fake = FakeDiscord()
    bot = make_bot(fake, now=lambda: datetime(2026, 10, 31, 15, 0))
    bot.check_summary()
    assert fake.sent == []


def test_run_end_summary():
    fake = FakeDiscord()
    bot = make_bot(fake)
    bot.on_event("run_end", {"matches": 5, "wins": 4, "losses": 1, "coins": 2000, "xp": 900, "seconds": 3900})
    bot.flush_events()
    assert fake.sent[0]["content"] == "Run ended after 1h 5m: 5 matches, 4 wins, 1 losses, +2,000 coins, +900 XP"


# ---------------------------------------------------------------- settings helpers

def test_test_connection():
    assert "bot token" in discordbot.test_connection(cfg(token=""))
    fake = FakeDiscord()
    assert discordbot.test_connection(cfg(), http=fake) is None and "connected" in fake.sent[0]["content"]
    fake.fail = 403
    assert "permission" in discordbot.test_connection(cfg(), http=fake)


def test_token_removed_from_dev_logs():
    clean = devlog.sanitize(cfg())
    assert clean["discord"]["token"] == "<removed>"


def test_bad_summary_time_rejected():
    with pytest.raises(ValueError):
        discordbot.parse_time("25:00")


# ---------------------------------------------------------------- review fixes

def test_unexpected_error_keeps_the_bot_alive(monkeypatch):
    fake = FakeDiscord()
    logs = []
    bot = DiscordBot(Bridge(), cfg(), DiscordApi("tok", fake), log=logs.append, now=lambda: datetime(2026, 10, 31, 7, 0))
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyError("boom")
        bot.stop()

    monkeypatch.setattr(bot, "poll_once", flaky)
    monkeypatch.setattr(discordbot, "NETWORK_RETRY_S", 0)
    bot.run()
    assert calls["n"] == 2 and any("unexpected error" in line for line in logs)


def test_alert_kept_until_sent_and_counted_once():
    fake = FakeDiscord()
    bot = make_bot(fake)
    for n in (1, 2, 3):
        bot.on_event("recovery", {"reason": "Disconnected", "in_a_row": n})
    fake.fail = 500  # the alert send hits the outage
    with pytest.raises(DiscordError):
        bot.flush_events()
    assert fake.sent == [] and len(bot.alerts) == 1
    bot.flush_events()  # connection back
    assert len(fake.sent) == 1 and "3 relaunches" in fake.sent[0]["content"]
    assert bot.counters["relaunches"] == 3


def test_needs_you_repeats_every_three_relaunches():
    fake = FakeDiscord()
    bot = make_bot(fake)
    for n in range(1, 8):
        bot.on_event("recovery", {"reason": "x", "in_a_row": n})
    bot.flush_events()
    assert [s["content"].split(":")[1].strip()[:15] for s in fake.sent] == ["3 relaunches in", "6 relaunches in"]


def test_stopped_bot_handles_no_more_messages():
    fake = FakeDiscord()
    bot = make_bot(fake)
    connect(bot)
    fake.post(ME, "!pause")
    bot.stop()
    bot.poll_once()
    assert bot.bridge.calls == []


def test_rate_limited_reply_stops_waiting_when_stopped():
    fake = FakeDiscord()
    bot = make_bot(fake)
    bot.stop()
    fake.fail = 429
    bot.reply("hello")  # returns at once instead of sleeping, nothing resent
    assert fake.sent == []


def test_switch_dropped_alert():
    fake = FakeDiscord()
    bot = make_bot(fake)
    bot.on_event("switch_dropped", {"strat": "Minigunner"})
    bot.flush_events()
    assert "Minigunner did not start" in fake.sent[0]["content"]
