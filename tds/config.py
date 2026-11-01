"""settings.json with defaults. Missing keys always fall back to DEFAULTS."""

import copy
import json
import sys
import time
from pathlib import Path

# In the exe, user files live next to TDS Macro.exe, not in PyInstaller's temporary unpack folder.
ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "settings.json"
TEMPLATES = ROOT / "templates"
STRATS = ROOT / "strats"
STATS_PATH = ROOT / "stats.csv"

TDS_PLACE_ID = 3260590327

# Everything the macro looks for: (screenshot name, what it is, words that find it without a screenshot).
# Setup lists these; the words become the text_targets defaults. modes/ and maps/ use their own name.
DETECTABLES = [
    ("play.png", "Main lobby Play button", ["play"]),
    ("ready.png", "Ready button in the in-game lobby", ["ready"]),
    ("e_prompt.png", "The E interaction prompt", []),
    ("map_search.png", "Search box in the map menu", ["search for maps", "search"]),
    ("veto.png", "Veto button (map already in rotation)", ["veto"]),
    ("victory.png", "Victory screen text", ["victory", "triumph", "you won"]),
    ("defeat.png", "Defeat screen text", ["defeat", "you lost", "game over"]),
    ("restart.png", "Restart button on the end screen", ["restart"]),
    ("play_again.png", "Play Again button on the end screen", ["play again"]),
    ("revive.png", "Revive ticket prompt", ["revive"]),
    ("cancel.png", "Cancel button on the revive prompt", ["cancel"]),
    ("disconnected.png", "Roblox disconnect dialog", ["disconnected", "lost connection", "reconnect"]),
    ("skip.png", "Skip wave button", ["skip"]),
    ("tower_menu.png", "Any part of the open tower panel", []),
    ("upgrade_ready.png", "Upgrade button when affordable", ["upgrade"]),
    ("max_level.png", "Tower panel when fully upgraded", ["max level", "maxed"]),
    ("sell.png", "Sell button", ["sell"]),
    ("target_button.png", "Targeting button in the tower panel", ["target"]),
    ("cannot_place.png", "'Cannot place here' message", ["cannot place", "can't place"]),
    ("get_more.png", "'Not enough money' prompt", ["get more", "not enough"]),
    ("hologram_cooldown.png", "Hologram cooldown message", ["cooldown"]),
    ("ability_cooldown.png", "Ability cooldown message", ["cooldown"]),
    ("modifiers.png", "Modifiers button (optional)", ["modifiers"]),
    ("modifier_search.png", "Modifier search box (optional)", ["search"]),
    ("modifiers_done.png", "Modifier confirm button (optional)", ["done"]),
    ("inventory.png", "Inventory button (auto equip)", ["inventory"]),
    ("inventory_search.png", "Inventory search box (auto equip)", ["search"]),
    ("equip.png", "Equip button (auto equip)", ["equip"]),
    ("close.png", "Close button for menus", ["close"]),
    ("party.png", "Party button (party host)", ["party"]),
    ("party_name_box.png", "Party player name box", []),
    ("party_invite.png", "Party invite button", ["invite"]),
    ("accept_invite.png", "Accept invite button (party member)", ["accept"]),
    ("rewards.png", "Playtime rewards button", ["rewards"]),
    ("claim.png", "Claim button in rewards", ["claim"]),
    ("close_rewards.png", "Close button in rewards", ["close"]),
]

DEFAULTS = {
    # In-game TDS keybinds
    "keys": {
        "upgrade": "e",
        "upgrade_bottom": "z",
        "sell": "x",
        "cancel": "q",
        "chain": "c",
        "beat": "b",
        "caravan": "j",
        "van": "n",
        "raise_dead": "v",
        "hologram": "k",
        "reposition": "l",
        "zoom_out": "o",
    },
    # Macro hotkeys (pynput names)
    "hotkeys": {"stop": "f8", "pause": "f7"},
    # Recording hotkeys (pynput GlobalHotKeys format)
    "record_keys": {
        "place": "<ctrl>+f",
        "upgrade": "<ctrl>+u",
        "sell": "<ctrl>+x",
        "targets": "<ctrl>+g",
        "dj": "<ctrl>+d",
        "delete": "<ctrl>+b",
        "autoskip": "<ctrl>+k",
        "stop": "<f8>",
    },
    "options": {
        "use_restart": True,
        "use_play_again": True,
        "check_map": True,
        "rotation": False,
        "auto_equip": False,
        "collect_rewards": False,
        "zoom_out_ms": 3000,  # hold the zoom-out key this long; long enough to reach max zoom out
        "upgrade_delay_ms": 200,
        "action_delay_ms": 250,
        "confidence": 0.7,
        "template_confidence": {},  # per-template overrides, written by the auto-tuner
        "dry_run": False,
    },
    # Walk routes: list of [key, milliseconds]. Tune these in Settings if the lobby changes.
    "routes": {
        "map_model": [["w", 1900], ["d", 1500]],
        "vote_board": [["a", 1800], ["w", 2000], ["a", 750]],
        "hardcore_forward": [["w", 3550]],
        "hardcore_approach": [["w", 400]],
        "hardcore_slot_1": [["a", 1400]],
        "hardcore_slot_2": [["a", 500]],
        "hardcore_slot_3": [["d", 500]],
        "hardcore_slot_4": [["d", 1400]],
    },
    "e_hold_ms": 1000,
    # Screen regions as fractions of the Roblox client: [x, y, width, height]
    "regions": {
        "message": [0.2, 0.18, 0.5, 0.12],
        "map_changed": [0.2, 0.24, 0.5, 0.06],
        "map_name": [0.35, 0.0, 0.3, 0.08],
        "money": [0.0, 0.85, 0.2, 0.08],
        "target_text": [0.6, 0.45, 0.3, 0.1],
        "reward_coins": [0.35, 0.45, 0.3, 0.06],  # end screen; only read once set in Setup
        "reward_xp": [0.35, 0.52, 0.3, 0.06],
        "hardcore_slot_1": [0.0, 0.0, 0.3307, 0.6],
        "hardcore_slot_2": [0.3307, 0.0, 0.1729, 0.6],
        "hardcore_slot_3": [0.5036, 0.0, 0.1729, 0.6],
        "hardcore_slot_4": [0.6765, 0.0, 0.3235, 0.6],
    },
    "map_changed_color": "00EC00",
    # Words that find each button or message on screen when there is no screenshot for it.
    # Edit these in All settings if TDS uses different words. modes/ and maps/ use their own name.
    "text_targets": {name: words for name, _, words in DETECTABLES if words},
    "unfocus": [0.5, 0.12],
    # Seconds per phase before the watchdog relaunches Roblox
    "timeouts": {
        "launch": 120,
        "lobby": 90,
        "lobby_load": 90,
        "selecting_map": 420,
        "match_start": 180,
        "step": 600,
        "match_end": 1800,
    },
    "roblox": {"vip_link": "", "launch_wait_s": 25},
    "webhook": {"url": "", "screenshot": True},
    "party": {"enabled": False, "role": "Host", "members": ""},
    "dev": {
        "enabled": False,
        "every_step_shots": True,
        "heartbeat_s": 10,
        "record_video": True,
        "video_fps": 5,
        "video_budget_mb": 600,
        "auto_tune": False,
        "locked_templates": [],
        "auto_upload": False,
        "repo": "noahp0582/Tds-Macro",
        "branch": "devlogs",
        "token": "",
        "folder": "",  # empty = devlogs/ next to the macro
    },
    "community": {
        "repo": "noahp0582/tds-community-strats",
        "token": "",        # empty = use the dev token
        "block_token": "",  # fine-grained, only "Block another user" (for real account blocks)
        "trusted_ids": [],  # uploader IDs whose images skip the image scan
        "terms_version": 0,  # community terms version agreed to (0 = not yet)
    },
    "discord": {"enabled": False, "token": "", "channel_id": "", "user_id": "", "prefix": "!",
                "summary_time": "08:00"},
    "ui": {"theme": "dark", "advanced": False, "routes_ok": {}, "regions_set": {}},
}


LOAD_WARNING = ""  # set when load() had to reset a broken settings file


def _merge(base, saved):
    if not isinstance(saved, dict):
        raise ValueError("settings must be a JSON object")
    for key, value in saved.items():
        if isinstance(base.get(key), dict):
            if not isinstance(value, dict):
                raise ValueError(f"settings '{key}' must be an object")
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load(path=SETTINGS_PATH):
    global LOAD_WARNING
    cfg = copy.deepcopy(DEFAULTS)
    path = Path(path)
    if path.exists():
        try:
            _merge(cfg, json.loads(path.read_text()))
        except ValueError as err:
            backup = path.with_name(f"{path.name}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
            path.replace(backup)  # never overwrite an older backup
            LOAD_WARNING = f"{path.name} was broken ({err}). Saved it as {backup.name} and loaded defaults."
            return copy.deepcopy(DEFAULTS)
    return cfg


def save(cfg, path=SETTINGS_PATH):
    temp = Path(path).with_suffix(".tmp")  # a crash mid-write leaves the old settings whole
    temp.write_text(json.dumps(cfg, indent=2))
    temp.replace(path)
