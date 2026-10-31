# TDS Macro

A Python macro for Roblox Tower Defense Simulator. It plays community `.strat` files, votes the map in the lobby, restarts or requeues after each match, and relaunches Roblox when something breaks.

Its features and flow follow [Ultimate Macro New Era](https://github.com/UltimateMacro/Ultimate-Macro-New-Era). This is an independent Python rewrite, not an official build. It contains none of their code or images. Credit for the original design and the `.strat` format goes to the Ultimate Macro team and Darksen.

It uses mouse clicks, key presses and screenshots only. Automating Roblox breaks Roblox's rules and can get your account banned. Use it at your own risk.

## Setup (Windows)
1. Install Python 3.10 or newer.
2. Install Tesseract OCR from https://github.com/UB-Mannheim/tesseract/wiki and add it to PATH.
3. Run `pip install -r requirements.txt`.
4. Run `python gui.py`.

Recommended: 1920x1080, 100% Windows scaling, Roblox maximized, TDS UI Scale Large, Screen Shake off.

## First run checklist
1. **Templates.** Settings tab, Templates list. Select each missing one, press Capture selected, and drag a box around that thing on screen. Also capture `modes/<Mode>.png` for each mode you play, and optionally `maps/<Map>.png` and `dj/<track>.png`, with Capture custom.
2. **Regions.** Settings tab, press Pick next to each region and drag over the area: money, target text, map name, the four hardcore boards, the message area.
3. **Walk routes.** Stand at the lobby spawn after a reset. Press Test next to `map_model`. Your character should end at the map model with the E prompt showing. Change the milliseconds until it does. Do the same for `vote_board`, and for the hardcore routes if you play Hardcore.
4. **Keybinds.** Match the TDS keybinds in Settings to yours.
5. Load a strat, tick Dry run, press Start. Read the log. Untick Dry run when it looks right.

## How a session runs
1. Main lobby: claim rewards and equip towers if turned on, invite the party, click Play, pick the mode.
2. In-game lobby: wait for Ready, reset the character, walk to the map model, press E, search the map, pick it (veto if already in rotation), walk to the vote board, press E, press Ready. Hardcore and Voidcore read the four map boards and walk to the right one.
3. Match: align the camera, run every strat step, run auto skip and abilities in the background, wait for victory or defeat.
4. After the match:
   - Same strat next and Restart on: click Restart. No lobby.
   - Otherwise Play Again: back to the in-game lobby, vote the next strat's map.
   - Neither works: kill Roblox, relaunch TDS (or your VIP server), start from the main lobby.

A watchdog relaunches Roblox when any phase runs past its timeout or the disconnect screen shows. After three recoveries in a row it waits a minute.

Stop: F8, the Stop button, or move the mouse to a screen corner. Pause: F7.

## Strat files
Standard `.strat` files from the Ultimate Macro community work as they are. Put them in `strats/`.

```
[Info]
title=My farm
author=me

[Settings]
map=Crossroads
difficulty=Easy
requiredTowers=Scout, Commander
autoSkip=ON
autoChain=OFF
chainInterval=10

[DO NOT EDIT]
width=1920
height=1080

[Steps]
SpawnTower(881, 364, 1, 1)
UpgradeTower(1)
ChangeTargets(1, Strongest)
SellTower(1)
```

Supported steps: `SpawnTower(x, y, slot, id)`, `UpgradeTower(id[, true][, count][, path][, pathLevel])`, `SellTower(id)`, `ChangeTargets(id, target)`, `CloneTower(id, x, y[, wait])`, `BrawlerReposition(id, x, y)`, `EnforcerReposition(enforcer, tower, x, y)`, `ActivateRaiseTheDead([wait])`, `ActivateEnforcerVan([wait])`, `SetDJTrack(track)`, `ToggleAutoskip()`, `Click(x, y[, Right])`, `Send("key", hold:=ms)`, `Sleep(ms)`, `Commander := true`.

Steps have no wave numbers. Each one waits until the game allows it: a placement retries while you lack money, an upgrade waits for the button to light up.

## Recording
Record tab: fill in the map, mode and options, press Start recording, then play:
- Press a tower's number key, hover the spot, press `f`: places it and records SpawnTower.
- Hover a placed tower, press Ctrl+U to upgrade or Ctrl+X to sell.
- Set a target in game, hover the tower, press Ctrl+G.
- Ctrl+D asks for a DJ track. Ctrl+K toggles auto skip. Ctrl+B deletes the tower under the mouse from the recording.
- F8 finishes and asks where to save.

## Extras
Extras tab: Restart and Play Again toggles, map check, auto equip, playtime rewards, VIP server link (share links and private server links), and party play (host invites members, members accept and press Ready).

## Stats and Discord
Every match adds a row to `stats.csv`. The Stats tab charts win rate per strat and match time. The Discord tab posts each result to a webhook, with an optional screenshot.

## Developer mode
Developer tab. Turn it on, and each session records what the macro saw and did in `devlogs/<date-time>/`:
- `events.jsonl`: every log line, phase change and timing, click and key press, template search (hit or miss, with score), OCR read, strat step with a tower snapshot, walk route, ability press, recovery and error traceback.
- `shots/`: Roblox window screenshots at every phase change, before and after every strat step, after every walk route, on every template miss (search area in red, best spot in yellow with its score), and every 10 seconds.
- `crops/`: the exact screen patch of template hits and near misses, plus OCR crops.
- `video/`: one clip per match and lobby visit, stamped with time, phase and strat line (600 MB cap per session).

**Auto-tune** (checkbox) adjusts settings after each session, in small steps and only with repeated evidence: template confidence, phase timeouts, walk routes (from the correction search that runs when the E prompt is missing), OCR regions, and templates themselves (refreshed from strong matches, or replaced when the game UI changed, after 2 sessions in a row or when you press Accept). Every change is listed in the log and in `tuning.json`. "Revert last tune" undoes the last one. Lock a template to keep it out of tuning.

**Upload** sends the session to your GitHub repo on a `devlogs` branch. Make a fine-grained token at GitHub, Settings, Developer settings, Personal access tokens, Fine-grained tokens: pick only this repo and give it **Contents: Read and write**. Paste it in the Developer tab and press Test upload.

**Code fixes**: open a Claude session on this repo and say "check the devlogs" (or run `/devlog-review`). It reads the uploaded logs, fixes the code on a `claude/devlog-fixes` branch, runs the tests and tells you what to recapture.

Privacy: everything is limited to the Roblox window, but your username, chat and other players can appear. Keep the repo private. The token and webhook URL are removed from uploads.

## Tests
```
python -m pytest
```
