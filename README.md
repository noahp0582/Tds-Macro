# TDS Macro

A Python macro for Roblox Tower Defense Simulator. It plays community `.strat` files, votes the map in the lobby, restarts or requeues after each match, and relaunches Roblox when something breaks.

Its features and flow follow [Ultimate Macro New Era](https://github.com/UltimateMacro/Ultimate-Macro-New-Era). This is an independent Python rewrite, not an official build. It contains none of their code or images. Credit for the original design and the `.strat` format goes to the Ultimate Macro team and Darksen.

It uses mouse clicks, key presses and screenshots only. Automating Roblox breaks Roblox's rules and can get your account banned. Use it at your own risk. Not affiliated with Roblox Corporation or Paradoxum Games.

MIT license: see [LICENSE](LICENSE). Uploading, rating, commenting or sharing logs in the community follows the [community terms](community_repo/TERMS.md), which the app shows once before your first post.

## Download the exe (easiest)
1. Open the repo's **Releases** page on GitHub and download `TDS-Macro-windows.zip` from the newest build.
2. Unzip it into its own folder, for example `Documents\TDS Macro`. Your settings, strats, templates and logs are saved next to the exe.
3. Nothing else to install on Windows 10/11: the macro finds buttons by reading their text with Windows' built-in reader. (Only if Setup says text reading is missing, install Tesseract OCR from https://github.com/UB-Mannheim/tesseract/wiki.)
4. Double-click `TDS Macro.exe`, open **Setup** in the side menu and follow the steps, then go back to **Home**, pick a strat and press **Start**. Windows SmartScreen warns because the exe is not signed: press **More info**, then **Run anyway**.

A new exe is built automatically whenever the code changes (GitHub Actions, `build-exe` workflow). If the app fails to start, the error is saved to `launcher-error.log` next to the exe.

## Setup from source (Windows)
1. Install Python 3.10 or newer.
2. Run `pip install -r requirements.txt`.
3. Run `python gui.py`.

Text reading uses Windows' built-in reader. Only if Setup says text reading is missing, install Tesseract OCR from https://github.com/UB-Mannheim/tesseract/wiki and add it to PATH.

Recommended: 1920x1080, 100% Windows scaling, Roblox maximized, TDS UI Scale Large, Screen Shake off.

## First run checklist
Open **Setup** in the side menu. Each step ticks off when it is done.
1. **Screenshots.** Press Capture next to each one and drag a box around that thing on screen. Only the E prompt and an open tower panel are required; a skip-button screenshot is recommended. Everything with words is found by reading the screen.
2. **Walk routes.** Stand at the lobby spawn after a reset and press Test walk next to `map_model`. Your character should end at the map model with the E prompt showing. Change the milliseconds until it does. Do the same for `vote_board`, and for the hardcore routes if you play Hardcore.
3. **Screen areas.** Press Pick next to each area and drag over it: money, rewards, map name, target text, the four hardcore boards.
4. **Keys.** Settings page, Keys: match them to your TDS keybinds.
5. **Test each part.** Stand where each row says and press Test: window, Play and mode, Ready, walk to the map model, pick the map, vote, map name, camera, money, Victory/Defeat, Restart/Play Again, relaunch. Each shows passed or the reason it failed. F8 stops a test.
6. On **Home**, pick a strat, open More options, tick **Test run**, press Start and read the log. Untick it when it looks right.

Optional screenshots, `maps/<Map>.png`, `modes/<Mode>.png` and `dj/<track>.png` are under **All settings** (Show advanced pages in Settings).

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
Strats page, **Record a strat**: fill in the map, mode and options, press Start recording, then play:
- Press a tower's number key, hover the spot, press Ctrl+F: places it and records SpawnTower.
- Hover a placed tower, press Ctrl+U to upgrade or Ctrl+X to sell.
- Set a target in game, hover the tower, press Ctrl+G.
- Ctrl+D asks for a DJ track. Ctrl+K toggles auto skip. Ctrl+B deletes the tower under the mouse from the recording.
- F8 finishes and asks where to save.

## Extras
Settings page: Restart and Play Again toggles, map check, auto equip, playtime rewards, VIP server link (share links and private server links), and party play (host invites friends, friends accept and press Ready).

## Stats and Discord
Every match adds a row to `stats.csv`. The **Stats** page (Show advanced pages in Settings) charts win rate per strat and match time. The Discord webhook in Settings posts each result, with an optional screenshot.

## Developer mode
**Developer** page (Show advanced pages in Settings). Turn it on, and each session records what the macro saw and did in `devlogs/<date-time>/`:
- `events.jsonl`: every log line, phase change and timing, click and key press, template search (hit or miss, with score), OCR read, strat step with a tower snapshot, walk route, ability press, recovery and error traceback.
- `shots/`: Roblox window screenshots at every phase change, before and after every strat step, after every walk route, on every template miss (search area in red, best spot in yellow with its score), when it gives up waiting for a button (red: where it looked; yellow: every word it read), and every 10 seconds.
- `crops/`: the exact screen patch of template hits and near misses, plus OCR crops.
- `video/`: one clip per match and lobby visit, stamped with time, phase and strat line (600 MB cap per session).

**Auto-tune** (checkbox) adjusts settings after each session, in small steps and only with repeated evidence: template confidence, phase timeouts, walk routes (from the correction search that runs when the E prompt is missing), OCR regions, and templates themselves (refreshed from strong matches, or replaced when the game UI changed, after 2 sessions in a row or when you press Accept). Every change is listed in the log and in `tuning.json`. "Revert last tune" undoes the last one. Lock a template to keep it out of tuning.

**Upload** sends the session to your GitHub repo on a `devlogs` branch. Make a fine-grained token at GitHub, Settings, Developer settings, Personal access tokens, Fine-grained tokens: pick only this repo and give it **Contents: Read and write**. Paste it on the Developer page and press Test upload.

**Code fixes**: open a Claude session on this repo and say "check the devlogs" (or run `/devlog-review`). It reads the uploaded logs, fixes the code on a `claude/devlog-fixes` branch, runs the tests and tells you what to recapture.

Privacy: everything is limited to the Roblox window, but your username, chat and other players can appear. Keep the repo private. The token and webhook URL are removed from uploads.

## Phone control (Discord)
Settings, **Phone control (Discord)**. Follow the 4 steps shown there to create a free Discord bot, paste the bot token, the channel ID and your user ID, press **Test**, then **Save**.

Send these in that channel from your phone (only your user ID is obeyed):
- `!status`: what the macro is doing, matches, wins, losses, coins/h, XP/h
- `!screenshot`: a picture of the Roblox window
- `!start`, `!pause`, `!resume`, `!stop`
- `!strats` then `!switch 2` (or `!switch name`): pick a strat; while running it switches after the current match
- `!help`

You get pinged when it needs you (3 relaunches in a row or a crash, with a screenshot), a summary when a run ends, and a morning summary every day at the time you set. The bot token stays on your PC and is removed from dev logs.

## Community strats
Strats page, **Community strats**. Strats live in the public repo [noahp0582/tds-community-strats](https://github.com/noahp0582/tds-community-strats).
- **Refresh** lists uploads with their map, mode, author, uploader ID, rating and comment count.
- **Download** checks every file against its checksum, scans it, then saves it to `strats/community/`. Templates go into `templates/` (old ones backed up). Anything dangerous goes to `strats/quarantine/` with a report and cannot be loaded. Warnings show a report and you decide.
- **Upload** scans your strat (and any templates you add) first. With push access it uploads directly. Everyone else gets a staging folder plus GitHub's upload page, which turns their files into a pull request.
- **Rate / Comment / Report** use GitHub Issues. Posting from the app needs a classic token with the `public_repo` scope (or your own token on your own repo); otherwise the issue opens in the browser.
- **Uploader ID**: a 12-character hash of your PC specs and name. The specs never leave your PC. Put a friend's ID under Trusted IDs to skip the image scan for their uploads (strat text is always scanned).
- Every strat you pick on Home is scanned too.

The scanner blocks: programs or archives renamed as strats, binary data, script or command text, hidden encoded blobs, keys that leave the game (Windows key, Alt, Ctrl, Tab, Delete, `/` for chat), clicks outside the game window, images with data hidden after their end or a fake extension, unsafe ZIP contents, and anything Windows Defender flags. It warns about links, hidden Unicode, Enter/Escape presses, very long sleeps and image metadata. Images that pass are re-encoded so nothing hidden survives.

**Moderation** page (Show advanced pages; needs push access on the community repo): review queue with scan results, approve/merge or reject, reported uploads, remove, unhide, lock comments, ban or unban uploader IDs and GitHub users, edit the auto-mod rules. Bans can also block the GitHub account for real with a fine-grained token that only has "Block another user".

**Auto-mod** runs on GitHub (see the community repo's README): closes dangerous pull requests, auto-merges clean ones from trusted IDs, limits uploads per day, hides uploads reported by 3 people, bans repeat offenders, and deletes comments with links or blocked words. Everything is logged in `moderation/log.md`. The comment filter starts with a generated list of Roblox scam and account-theft phrases plus a maintained profanity list, matches whole words only, and **learns** new spam phrases from comments that get removed. Strong evidence blocks a phrase automatically (logged, max 10 a day); weaker evidence shows up in the Moderation page's "Learned words" panel for you to Accept or Reject. Deleting a comment on the Moderation page teaches it too.

**Debug sharing**: Developer page, "Share debug logs with the developer". After you agree, your latest dev log (no video) is scanned and shared publicly in the community repo's `debug/` folder so problems can be fixed.

**Setting up the community repo (owner, once):** create a public repo named `tds-community-strats` on GitHub, then copy everything inside `community_repo/` into it and push. Optional: add the `BLOCK_TOKEN` secret described in its README.

## How the macro finds things on screen
Buttons and messages with words (Play, Ready, Restart, Play Again, Skip, Upgrade, Sell, Cannot place here, the victory and defeat text) are found by reading the screen's text, so you do not capture them. Only the E prompt and an open tower panel need a screenshot (Setup step 1). If TDS uses different words than expected, edit them in **All settings, Words to look for**, or capture a screenshot for that button.

Both work together: a captured screenshot is tried first (fast and exact), and if it misses (for example after TDS restyles a button) the macro also tries the words, at most every 2 seconds per button so fast checks stay light. Setup recommends a skip-button screenshot for that reason. Dev logs mark when the words found something a screenshot missed, which means that screenshot needs retaking.

## Tests
```
python -m pytest
```
