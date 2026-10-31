"""Auto-tune settings and templates from developer-mode logs.

tune() only decides (pure, easy to test). apply_tune() writes files, backing everything up
first so revert_last_tune() can undo it. Hard limits keep every change small and safe:

  template confidence  lower by <= 0.03 per session, floor 0.60, needs 3 hits + 3 near misses; never raised
  phase timeouts       1.5x the longest normal duration, capped at 3x default; never lowered
  walk routes          needs 2 same-direction corrections on the current route; <= 300 ms per key;
                       total length <= 2x the default route
  regions              needs 2 overlapping suggestions for the current region; median box;
                       at most 2x the old size; inside the window
  templates            refresh from the best hit when 3+ hits had median < 0.80;
                       candidate from 3+ alike near misses with 0 hits, auto-accepted the 2nd
                       session in a row; locked templates are never touched
"""

import copy
import json
import shutil
import statistics
import time
from pathlib import Path

from . import config
from .devlog import DEVLOGS, NEAR_MISS, safe_name

FLOOR = 0.60
CONF_STEP = 0.03
ROUTE_STEP_MS = 300
REFRESH_BELOW = 0.80
SIMILAR = 0.90
CANDIDATES = config.TEMPLATES / "candidates"
HISTORY = config.TEMPLATES / "history"
LAST_TUNE = DEVLOGS / "last_tune.json"
PRE_TUNE = config.SETTINGS_PATH.with_name("settings.json.pre-tune")


def read_events(session_dir):
    path = Path(session_dir) / "events.jsonl"
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue  # a line cut off by a crash
    return events


# ---------------------------------------------------------------- decisions

def tune_confidence(events, cfg, locked):
    changes = {}
    by_template = {}
    for e in events:
        if e["kind"] == "find" and e.get("score") is not None:
            by_template.setdefault(e["template"], []).append(e)
    overrides = cfg["options"]["template_confidence"]
    for template, finds in by_template.items():
        if template in locked:
            continue
        hits = [f for f in finds if f["found"]]
        near = [f for f in finds if not f["found"] and f["score"] >= f["threshold"] - NEAR_MISS]
        if len(hits) < 3 or len(near) < 3:
            continue
        current = min(f["threshold"] for f in finds)
        new = round(max(FLOOR, current - CONF_STEP), 3)
        if new < current and new != overrides.get(template):
            changes[template] = (current, new, f"{len(near)} near misses, {len(hits)} hits")
    return changes


def tune_timeouts(sessions_events, cfg):
    longest = {}
    for events in sessions_events:
        for e in events:
            if e["kind"] == "phase" and e.get("prev_ok") and e.get("prev_key"):
                longest[e["prev_key"]] = max(longest.get(e["prev_key"], 0), e.get("prev_ms", 0))
    changes = {}
    for key, ms in longest.items():
        if key not in cfg["timeouts"] or key not in config.DEFAULTS["timeouts"]:
            continue
        current = cfg["timeouts"][key]
        new = min(3 * config.DEFAULTS["timeouts"][key], round(1.5 * ms / 1000))
        if new > current:
            changes[key] = (current, new, f"longest normal {key} took {ms / 1000:.0f}s")
    return changes


def _normalize(route):
    """Merge neighbouring segments of the same key, cancel opposite ones (a/d, w/s)."""
    opposite = {"a": "d", "d": "a", "w": "s", "s": "w"}
    out = []
    for key, ms in route:
        if out and out[-1][0] == key:
            out[-1][1] += ms
        elif out and opposite.get(out[-1][0]) == key:
            diff = out[-1][1] - ms
            if diff > 0:
                out[-1][1] = diff
            elif diff < 0:
                out[-1] = [key, -diff]
            else:
                out.pop()
        else:
            out.append([key, ms])
    return [[k, int(ms)] for k, ms in out if ms > 0]


def _agreed(values):
    """Median of the values that agree in sign, if at least 2 of them do."""
    for sign in (1, -1):
        same = [v for v in values if v * sign > 0]
        if len(same) >= 2:
            return statistics.median(same)
    return 0


def tune_routes(sessions_events, cfg):
    corrections = {}
    for events in sessions_events:
        for e in events:
            if e["kind"] == "route_correction" and e.get("success") and e.get("route") in cfg["routes"]:
                if e.get("keys") == cfg["routes"][e["route"]]:  # only corrections made with the route as it is now
                    corrections.setdefault(e["route"], []).append(e)
    changes = {}
    for name, found in corrections.items():
        x = max(-ROUTE_STEP_MS, min(ROUTE_STEP_MS, _agreed([e["x"] for e in found])))
        y = max(-ROUTE_STEP_MS, min(ROUTE_STEP_MS, _agreed([e["y"] for e in found])))
        if not x and not y:
            continue
        current = cfg["routes"][name]
        extra = ([["d" if x > 0 else "a", abs(int(x))]] if x else []) + ([["w" if y > 0 else "s", abs(int(y))]] if y else [])
        new = _normalize(copy.deepcopy(current) + extra)
        limit = 2 * sum(ms for _, ms in config.DEFAULTS["routes"].get(name, current))
        if sum(ms for _, ms in new) > limit or new == current:
            continue
        changes[name] = (current, new, f"{len(found)} corrections, median x={x:.0f} y={y:.0f} ms")
    return changes


def _overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def tune_regions(sessions_events, cfg):
    suggestions = {}
    for events in sessions_events:
        for e in events:
            if e["kind"] == "region_suggestion" and e.get("region") in cfg["regions"]:
                current = cfg["regions"][e["region"]]
                if [round(v, 4) for v in e["current"]] == [round(v, 4) for v in current]:
                    suggestions.setdefault(e["region"], []).append(e["suggestion"])
    changes = {}
    for name, boxes in suggestions.items():
        if name == "message" or len(boxes) < 2:
            continue
        median = [statistics.median(b[i] for b in boxes) for i in range(4)]
        if sum(_overlap(b, median) for b in boxes) < 2:
            continue
        old = cfg["regions"][name]
        cx, cy = median[0] + median[2] / 2, median[1] + median[3] / 2
        w, h = min(median[2], 2 * old[2]), min(median[3], 2 * old[3])
        x0, y0 = max(0.0, cx - w / 2), max(0.0, cy - h / 2)
        x1, y1 = min(1.0, cx + w / 2), min(1.0, cy + h / 2)
        new = [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
        if new != old and new[2] > 0 and new[3] > 0:
            changes[name] = (old, new, f"{len(boxes)} suggestions")
    return changes


def _similar(paths):
    import cv2

    images = [cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for p in paths]
    if any(i is None for i in images):
        return False
    first = images[0]
    for other in images[1:]:
        other = cv2.resize(other, (first.shape[1], first.shape[0]))
        score = cv2.matchTemplate(first, other, cv2.TM_CCOEFF_NORMED)[0][0]
        if score < SIMILAR:
            return False
    return True


def tune_templates(events, session_dir, locked, candidates_dir=None):
    """Template actions: ("replace", name, crop, reason), ("candidate", name, crop, reason),
    ("drop_candidate", name, None, reason)."""
    candidates_dir = Path(candidates_dir or CANDIDATES)
    session_dir = Path(session_dir)
    finds, crops = {}, {}
    for e in events:
        if e["kind"] == "find" and e.get("score") is not None:
            finds.setdefault(e["template"], []).append(e)
        elif e["kind"] == "crop":
            crops.setdefault((e["template"], e["crop_kind"]), []).append(e)

    actions = []
    for template, found in finds.items():
        if template in locked:
            continue
        hits = [f["score"] for f in found if f["found"]]
        candidate_meta = candidates_dir / f"{safe_name(template)}.json"
        if hits:
            if candidate_meta.exists():
                actions.append(("drop_candidate", template, None, "template matched again"))
            best = crops.get((template, "besthit"), [])
            if len(hits) >= 3 and statistics.median(hits) < REFRESH_BELOW and best:
                crop = session_dir / best[-1]["file"]
                if crop.exists():
                    actions.append(("replace", template, crop,
                                    f"{len(hits)} hits with median score {statistics.median(hits):.2f}"))
            continue
        near = sorted(crops.get((template, "near"), []), key=lambda c: -c["score"])
        paths = [session_dir / c["file"] for c in near]
        if len(paths) >= 3 and all(p.exists() for p in paths) and _similar(paths[:5]):
            reason = f"0 hits, {len(paths)} alike near misses (best {near[0]['score']:.2f})"
            if candidate_meta.exists():
                actions.append(("replace", template, paths[0], reason + ", second session in a row"))
            else:
                actions.append(("candidate", template, paths[0], reason))
    return actions


def tune(session_dirs, cfg, candidates_dir=None):
    """Decide all changes. session_dirs: oldest first, the current session last.
    Returns (new_cfg, changes, template_actions)."""
    sessions_events = [read_events(d) for d in session_dirs]
    current = sessions_events[-1] if sessions_events else []
    locked = set(cfg["dev"].get("locked_templates", []))
    new = copy.deepcopy(cfg)
    changes = []
    for template, (old, value, why) in tune_confidence(current, cfg, locked).items():
        new["options"]["template_confidence"][template] = value
        changes.append({"what": f"confidence {template}", "old": old, "new": value, "why": why})
    for key, (old, value, why) in tune_timeouts(sessions_events, cfg).items():
        new["timeouts"][key] = value
        changes.append({"what": f"timeout {key}", "old": old, "new": value, "why": why})
    for name, (old, value, why) in tune_routes(sessions_events, cfg).items():
        new["routes"][name] = value
        changes.append({"what": f"route {name}", "old": old, "new": value, "why": why})
    for name, (old, value, why) in tune_regions(sessions_events, cfg).items():
        new["regions"][name] = value
        changes.append({"what": f"region {name}", "old": old, "new": value, "why": why})
    actions = tune_templates(current, session_dirs[-1], locked, candidates_dir) if session_dirs else []
    return new, changes, actions


# ---------------------------------------------------------------- files

def apply_tune(cfg, session_dir, log=print, settings_path=None, templates_dir=None):
    """Run tune() on this session plus the 5 before it, apply it, and record how to undo it."""
    from . import vision
    from .devlog import recent_sessions

    settings_path = Path(settings_path or config.SETTINGS_PATH)
    templates_dir = Path(templates_dir or config.TEMPLATES)
    session_dir = Path(session_dir)
    sessions = [d for d in recent_sessions(6, session_dir.parent) if d != session_dir][-5:] + [session_dir]
    new_cfg, changes, actions = tune(sessions, cfg, templates_dir / "candidates")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = settings_path.with_name("settings.json.pre-tune")
    backup.write_text(json.dumps(cfg, indent=2))
    replaced = []
    for kind, template, crop, why in actions:
        safe = safe_name(template)
        target = templates_dir / template
        if kind == "replace":
            history = None
            if target.exists():
                (templates_dir / "history").mkdir(parents=True, exist_ok=True)
                history = templates_dir / "history" / f"{safe}-{stamp}.png"
                shutil.copy2(target, history)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(crop, target)
            replaced.append([template, str(history) if history else None])
            for leftover in (templates_dir / "candidates").glob(f"{safe}.*"):
                leftover.unlink()
            changes.append({"what": f"template {template}", "old": "replaced", "new": str(crop.name), "why": why})
        elif kind == "candidate":
            (templates_dir / "candidates").mkdir(parents=True, exist_ok=True)
            shutil.copy2(crop, templates_dir / "candidates" / f"{safe}.png")
            (templates_dir / "candidates" / f"{safe}.json").write_text(
                json.dumps({"template": template, "sessions": 1, "why": why}))
            changes.append({"what": f"template candidate {template}", "old": None, "new": str(crop.name), "why": why})
        elif kind == "drop_candidate":
            for leftover in (templates_dir / "candidates").glob(f"{safe}.*"):
                leftover.unlink()
    if replaced:
        vision.clear_template_cache()

    cfg.update(new_cfg)  # in place: the GUI and any running context share this dict
    config.save(cfg, settings_path)
    record = {"time": stamp, "session": session_dir.name, "changes": changes,
              "settings_backup": str(backup), "templates": replaced}
    (session_dir / "tuning.json").write_text(json.dumps(record, indent=2))
    session_dir.parent.joinpath("last_tune.json").write_text(json.dumps(record, indent=2))
    for change in changes:
        log(f"Auto-tune: {change['what']}: {change['old']} -> {change['new']} ({change['why']})")
    if not changes:
        log("Auto-tune: nothing to change")
    return changes


def revert_last_tune(cfg, devlogs=DEVLOGS, settings_path=None, templates_dir=None):
    """Undo the last apply_tune(): settings and replaced templates. Returns a message."""
    from . import vision

    settings_path = Path(settings_path or config.SETTINGS_PATH)
    templates_dir = Path(templates_dir or config.TEMPLATES)
    record_path = Path(devlogs) / "last_tune.json"
    if not record_path.exists():
        return "No auto-tune to revert"
    record = json.loads(record_path.read_text())
    backup = Path(record["settings_backup"])
    if backup.exists():
        restored = json.loads(backup.read_text())
        cfg.update(restored)
        config.save(cfg, settings_path)
    for template, history in record["templates"]:
        target = templates_dir / template
        if history and Path(history).exists():
            shutil.copy2(history, target)
        elif history is None and target.exists():
            target.unlink()
    vision.clear_template_cache()
    record_path.unlink()
    return f"Reverted auto-tune from {record['time']} ({len(record['changes'])} changes)"


def accept_candidate(template, templates_dir=None):
    """Developer tab Accept: candidate replaces the template (old one kept in history)."""
    from . import vision

    templates_dir = Path(templates_dir or config.TEMPLATES)
    safe = safe_name(template)
    candidate = templates_dir / "candidates" / f"{safe}.png"
    target = templates_dir / template
    if target.exists():
        (templates_dir / "history").mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, templates_dir / "history" / f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(candidate, target)
    reject_candidate(template, templates_dir)
    vision.clear_template_cache()


def reject_candidate(template, templates_dir=None):
    templates_dir = Path(templates_dir or config.TEMPLATES)
    for leftover in (templates_dir / "candidates").glob(f"{safe_name(template)}.*"):
        leftover.unlink()


def list_candidates(templates_dir=None):
    folder = Path(templates_dir or config.TEMPLATES) / "candidates"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))] if folder.exists() else []
