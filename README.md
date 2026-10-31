# TDS Macro

Plays Tower Defense Simulator from strat files. It uses mouse clicks, key presses and screenshots only. No strats ship with it. You make them in the Strat Editor or record them.

## Setup (Windows)
1. Install Python 3.10 or newer.
2. Install Tesseract OCR from https://github.com/UB-Mannheim/tesseract/wiki and add it to PATH.
3. Run `pip install -r requirements.txt`.
4. Run `python gui.py`.

Run Roblox fullscreen or at the same window size every time.

## Calibrate (Settings tab)
Click Pick next to each field, then click on the screen.
- Regions (two clicks, top-left then bottom-right): wave text, money text, tower target text, map name.
- Buttons (one click): skip wave, target button in the tower menu, ability button in the tower menu.
- Keys: upgrade, sell, stop (default f8), record_skip (default f6).
- Discord: paste a webhook URL and press Test webhook.

Press Save.

## Template screenshots
Crop each one tight and save it as PNG in `templates/`:

| File | What to crop |
|------|--------------|
| victory.png | victory screen text |
| defeat.png | defeat screen text |
| play_again.png | play again button |
| restart.png | restart button on the end screen (Keep going) |
| vote/<Map>.png | the map's vote button, for example vote/Crossroads.png (Keep going, optional) |
| return_lobby.png | return to lobby button |
| play.png | lobby Play button |
| start.png | Start button after picking a map |
| modes/<Mode>.png | each mode button, for example modes/Easy.png |
| maps/<Map>.png | each map card, for example maps/Crossroads.png |

The `map` and `mode` in a strat must match these file names.

## Strat files
```json
{
  "name": "My strat",
  "map": "Crossroads",
  "mode": "Easy",
  "steps": [
    {"wave": 1, "action": "place", "slot": 1, "pos": [0.42, 0.55], "cost": 350},
    {"wave": 1, "action": "skip"},
    {"wave": 3, "action": "target", "pos": [0.42, 0.55], "mode": "strongest"},
    {"wave": 4, "action": "upgrade", "pos": [0.42, 0.55], "cost": 600},
    {"wave": 8, "action": "ability", "pos": [0.42, 0.55], "repeat_every": 30},
    {"wave": 12, "action": "sell", "pos": [0.42, 0.55]}
  ]
}
```
- `pos` is a fraction of the screen, so 0.5, 0.5 is the center.
- Each step waits for its wave. `cost` also makes it wait for that much money.
- `target` modes: first, last, strongest, weakest, closest.
- `ability` with `repeat_every` repeats every N seconds until the match ends.

## Run tab
- Add strats to the queue. Each loop runs the next strat, then wraps around.
- If the next strat uses the same map and mode, the macro clicks Play Again. If not, it returns to the lobby and picks the next map.
- If the map on screen does not match, it switches to a queued strat for that map. If none match, it stops.
- Keep going ignores Loops and replays the first strat until you stop it. After each match it clicks Restart, then votes for the same map. With no vote template for the map, it skips the vote.
- Dry run logs every action and sends no input.
- Stop with the Stop button, the stop key, or by moving the mouse to a screen corner.

## Recording
Press Record strat and fill in the name, map and mode. Then play normally:
- Press a hotbar key (1 to 5), then click to place: records place.
- Click a tower, then press upgrade or sell: records upgrade or sell.
- Press record_skip when you skip a wave.
- Press the stop key to save.

Add targeting, abilities and costs after in the Strat Editor.

## Stats
Every match adds a row to `stats.csv`. The Stats tab shows win rate per strat and match time for the last 50 games.

## Tests
```
python -m pytest
```
