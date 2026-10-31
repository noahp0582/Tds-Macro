# Discord phone control and alerts

Date: 2026-10-31. Status: approved design, waiting for spec review.

## Goal
Long AFK farming runs (overnight) where the user is away from the PC. From a phone, the user can check on the macro, control it and switch strats, and gets pinged when it needs them.

Success: `!status` answers within about 5 seconds; a stuck run (3 relaunches in a row) or a crash pings the user; a morning summary arrives once a day; nothing about Discord can stop or slow the farming.

## Approach
Polling (option A, chosen by the user). A background thread in the app reads the user's Discord channel every 3 seconds through the Discord REST API with a bot token, using the existing `requests` dependency. No new libraries.

## Components

### `tds/discordbot.py` (new)
- `DiscordApi(token, http=None)`: `latest_message_id(channel)`, `messages_after(channel, after_id)`, `send(channel, text, png=None)`. Header `Authorization: Bot <token>`. Raises `DiscordError(kind, message)` where kind is `auth` (401), `permission` (403, names the missing permission), `rate_limit` (429, carries `retry_after`), `network`.
- `parse_command(text, prefix="!") -> (name, arg) | None`: case-insensitive name, rest of the line as the argument.
- `DiscordBot(app_bridge, cfg, api)`: the polling thread.
  - Started by `App` when `discord.enabled` is on; runs while the app is open.
  - On start: remembers the newest message id, so old messages are never handled.
  - Every 3 s: new messages, oldest first; handles only messages whose author id equals `discord.user_id` and that are not from a bot.
  - Errors: `auth` stops polling and reports it; `permission` reports it once and keeps trying every 60 s; `rate_limit` waits `retry_after`; `network` retries every 30 s and logs once until it recovers.
- `AppBridge` (the small interface the bot uses, so it never touches tkinter): `status() -> dict`, `screenshot() -> bytes | None`, `start()`, `pause()`, `resume()`, `stop()`, `list_strats() -> [(title, map, mode)]`, `switch(index) -> str`. The GUI implements it with `app.call(...)` so every action runs on the tkinter thread.

### Commands
| Command | Reply |
|---|---|
| `!help` | the command list |
| `!status` | phase in plain words, run time, matches, wins, losses, coins/h, XP/h |
| `!screenshot` | PNG of the Roblox window (or "Roblox window not found") |
| `!start` | starts the strat selected on Home (or says why it cannot) |
| `!pause`, `!resume`, `!stop` | confirms, or "not running" |
| `!strats` | numbered list: `1. Title (Map · Mode)` |
| `!switch N` or `!switch text` | see Switching |
| anything else starting with `!` | "Unknown command, try !help" |

### Switching
- `!switch N` picks strat N from `!strats`; `!switch text` matches part of a title (case-insensitive). No match or several matches: reply with the numbered choices.
- The strat is safety-scanned (`tds/scanner.py`) first; a danger result is refused with the reason.
- Stopped: it becomes the selected strat on Home.
- Running: `Runner.switch_strat(strat)` stores it as pending. At the end of the current match the runner replaces its strat list with it, so `next_action` sees a different strat and uses Play Again, and the lobby votes the new map. Reply: "Switching to <title> after this match."

### Alerts (each @mentions the user)
- **Needs you**: on the 3rd recovery in a row and on a runner crash: reason plus a screenshot when available. The runner exposes recovery and crash events through an `on_event(kind, data)` callback the bot subscribes to.
- **Run ended**: matches, wins, losses, coins, XP, run time.
- **Morning summary**: at `discord.summary_time` (local time, default 08:00), once per calendar day: matches, wins, losses, coins, XP and relaunches since the previous summary. Counters are kept in the bot and reset after sending.

### Settings
- `tds/config.py`: `"discord": {"enabled": False, "token": "", "channel_id": "", "user_id": "", "prefix": "!", "summary_time": "08:00"}`.
- Settings page section **Phone control (Discord)**: enabled checkbox, token (hidden), channel ID, your user ID, summary time, **Test** button (posts "Connected" and reports any error), and a short how-to: create the bot in the Discord Developer Portal, turn on **Message Content Intent**, invite it with View Channel, Send Messages, Attach Files and Read Message History, turn on Discord Developer Mode to copy the IDs.
- Validation on Save: IDs are digits only; summary time is HH:MM.
- `tds/devlog.sanitize` also removes `discord.token`.

## Data flow
Discord channel → `DiscordApi.messages_after` → `parse_command` → `DiscordBot` handler → `AppBridge` → `app.call` → Home page / Runner. Replies and alerts go back through `DiscordApi.send`. Runner events → `on_event` → bot alerts and counters.

## Error handling
Discord problems never raise into the runner or the GUI; they are logged (once per kind until it recovers) and shown next to the Test button. A failed reply is dropped after one retry. The macro keeps farming.

## Testing (fake Discord HTTP, like `tests/fake_github.py`)
- `parse_command` cases; only the configured user id is obeyed; bot authors ignored.
- Messages that existed before start are skipped.
- 429 waits `retry_after`; 401 stops polling; network errors retry without log spam.
- `!status`, `!strats`, `!screenshot` (attachment), `!pause/!resume/!stop/!start` call the bridge.
- `!switch` while stopped selects the strat; while running, the runner applies it after the match and uses Play Again; a danger strat is refused; bad number and ambiguous text return the choices.
- Needs-you alert after the 3rd recovery in a row and on crash; run-ended summary; morning summary sent exactly once per day with the right counts.
- Token removed from dev log settings snapshots.

## Not included
Slash commands or buttons (need a live gateway connection), several allowed users, controlling more than one PC.
