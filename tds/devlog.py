"""Developer mode: record what the macro saw, did and decided, then upload it.

Session folder devlogs/<YYYYmmdd-HHMMSS>/:
  events.jsonl   one JSON object per line (see README, Developer mode)
  shots/         Roblox window screenshots, labelled with why they were taken
  crops/         screen patches of template hits and near misses (normalized to 1080p)
  video/         per-match and per-lobby recordings (tds/video.py)
  session.json   environment and settings snapshot (secrets removed)
  tuning.json    what the auto-tuner changed (tds/tuner.py)

A disabled DevLog ignores every call, so callers never need an "if dev mode" check.
"""

import base64
import copy
import json
import platform
import re
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from pathlib import Path

from .config import ROOT

DEVLOGS = ROOT / "devlogs"
SHOT_CAP = 1500
CROPS_PER_TEMPLATE = 20
MISS_SHOT_EVERY_S = 3
GAVE_UP_SHOT_EVERY_S = 30  # some waits retry often (placing while short on money)
GAVE_UP_MAX_WORDS = 60
NEAR_MISS = 0.08
SHOT_WIDTH = 1280
UPLOAD_PART_BYTES = 90 * 1024 * 1024
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
BASE_HEIGHT = 1080


def logs_folder(cfg):
    """Where dev log sessions go: the Developer tab's folder, or devlogs/ next to the macro."""
    folder = cfg.get("dev", {}).get("folder", "").strip()
    return Path(folder).expanduser() if folder else DEVLOGS


def check_writable(folder):
    """Create the folder if needed and prove we can write there. Raises OSError with a clear message."""
    folder = Path(folder).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    probe = folder / ".write-test"
    probe.write_text("ok")
    probe.unlink()
    return folder


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")[:80] or "x"


def sanitize(cfg):
    """Settings copy that is safe to upload: token and webhook URL removed."""
    clean = copy.deepcopy(cfg)
    clean.get("dev", {})["token"] = "<removed>" if cfg.get("dev", {}).get("token") else ""
    clean.get("webhook", {})["url"] = "<removed>" if cfg.get("webhook", {}).get("url") else ""
    if "discord" in clean:
        clean["discord"]["token"] = "<removed>" if cfg["discord"].get("token") else ""
    return clean


class DevLog:
    def __init__(self, cfg, capture=True, root=None):
        dev = cfg["dev"]
        self.enabled = bool(dev["enabled"])
        self.capture = capture and self.enabled
        self.every_step = bool(dev.get("every_step_shots"))
        self.heartbeat_s = float(dev.get("heartbeat_s") or 0)
        self.line = None
        self.phase = ""
        if not self.enabled:
            return
        self.dir = Path(root or logs_folder(cfg)) / time.strftime("%Y%m%d-%H%M%S")
        (self.dir / "shots").mkdir(parents=True, exist_ok=True)
        (self.dir / "crops").mkdir(exist_ok=True)
        self.start = time.time()
        self.lock = threading.Lock()
        self.shots = 0
        self.cap_logged = False
        self.last_miss_shot = {}
        self.crop_counts = {}
        self.best_hits = {}
        self.last_heartbeat = 0.0
        self.file = (self.dir / "events.jsonl").open("a", encoding="utf-8")

    @classmethod
    def disabled(cls):
        return cls({"dev": {"enabled": False}})

    # ------------------------------------------------ events

    def event(self, kind, **data):
        if not self.enabled:
            return
        record = {
            "t": time.strftime("%H:%M:%S"),
            "ms": int((time.time() - self.start) * 1000),
            "thread": threading.current_thread().name,
            "phase": self.phase,
            "line": self.line,
            "kind": kind,
            **data,
        }
        with self.lock:
            if not self.file.closed:
                self.file.write(json.dumps(record, default=str) + "\n")
                self.file.flush()

    def error(self, where):
        """Log the exception currently being handled, with its traceback."""
        self.event("error", where=where, traceback=traceback.format_exc())

    # ------------------------------------------------ pictures

    def _grab(self, box):
        from . import vision

        return vision.grab(box)

    def shot(self, label, client, marks=()):
        """Save the Roblox window. marks: [(screen box, color, text)] drawn on top."""
        if not self.capture:
            return None
        with self.lock:
            if self.shots >= SHOT_CAP:
                if not self.cap_logged:
                    self.cap_logged = True
                    self.file.write(json.dumps({"kind": "shot_cap", "ms": int((time.time() - self.start) * 1000)}) + "\n")
                return None
            self.shots += 1
            number = self.shots
        try:
            from PIL import ImageDraw

            image = self._grab(client).convert("RGB")
            draw = ImageDraw.Draw(image)
            for (x, y, w, h), color, text in marks:
                x, y = x - client[0], y - client[1]
                draw.rectangle([x, y, x + w, y + h], outline=color, width=3)
                if text:
                    draw.text((x + 3, max(0, y - 14)), text, fill=color)
            if image.width > SHOT_WIDTH:
                image = image.resize((SHOT_WIDTH, round(image.height * SHOT_WIDTH / image.width)))
            name = f"{number:04d}-{safe_name(label)}.jpg"
            image.save(self.dir / "shots" / name, quality=70)
        except Exception:
            self.error("shot")
            return None
        self.event("shot", file=f"shots/{name}", label=label)
        return name

    def _crop(self, template, client, match, kind):
        """Save the screen patch under a match, scaled to 1080p so it can become a template."""
        key = safe_name(template)
        image = self._grab((match.x - match.w / 2, match.y - match.h / 2, match.w, match.h)).convert("L")
        factor = BASE_HEIGHT / client[3]
        if abs(factor - 1) > 0.01:
            image = image.resize((max(4, round(image.width * factor)), max(4, round(image.height * factor))))
        if kind == "hit" and match.score > self.best_hits.get(template, -1):
            self.best_hits[template] = match.score
            image.save(self.dir / "crops" / f"{key}-besthit.png")
            self.event("crop", template=template, crop_kind="besthit", score=round(match.score, 4),
                       file=f"crops/{key}-besthit.png")
        count = self.crop_counts.get((template, kind), 0)
        if count < CROPS_PER_TEMPLATE:
            self.crop_counts[(template, kind)] = count + 1
            name = f"{key}-{kind}-{count + 1:03d}.png"
            image.save(self.dir / "crops" / name)
            self.event("crop", template=template, crop_kind=kind, score=round(match.score, 4), file=f"crops/{name}")

    def find(self, template, client, area, best, threshold, found, ms):
        """Record one template search, with crops and a marked shot on a miss."""
        if not self.enabled:
            return
        from . import vision

        self.event("find", template=template, area=area, threshold=threshold, found=found is not None,
                   score=round(best.score, 4) if best else None, x=best.x if best else None,
                   y=best.y if best else None, search_ms=ms, missing_template=best is None)
        if not self.capture or best is None:
            return
        try:
            if found:
                self._crop(template, client, best, "hit")
            elif best.score >= threshold - NEAR_MISS:
                self._crop(template, client, best, "near")
        except Exception:
            self.error("crop")
        if not found and time.time() - self.last_miss_shot.get(template, 0) >= MISS_SHOT_EVERY_S:
            self.last_miss_shot[template] = time.time()
            search = vision.region_box(client, area) if area else client
            spot = (best.x - best.w / 2, best.y - best.h / 2, best.w, best.h)
            self.shot(f"miss-{template}", client, [(search, "red", f"search {template}"),
                                                  (spot, "yellow", f"best {best.score:.2f} < {threshold:.2f}")])

    def gave_up(self, name, client, area, phrases, words):
        """A wait ran out: picture of where it looked (red) and every word it read (yellow)."""
        if not self.capture:
            return
        from . import vision

        self.event("gave_up", template=name, area=area, phrases=phrases, read=" ".join(t for t, _ in words)[:300])
        key = f"gave-up-{name}"
        if time.time() - self.last_miss_shot.get(key, 0) < GAVE_UP_SHOT_EVERY_S:
            return
        self.last_miss_shot[key] = time.time()
        search = vision.region_box(client, area) if area else client
        marks = [(search, "red", "looked for: " + (" / ".join(phrases) or name))]
        marks += [(box, "yellow", text) for text, box in words[:GAVE_UP_MAX_WORDS]]
        self.shot(key, client, marks)

    def ocr(self, region, client, fraction, text):
        if not self.enabled:
            return
        from . import vision

        crop = None
        if self.capture:
            try:
                crop = f"crops/ocr-{safe_name(region)}-{self.ms():08d}.png"
                self._grab(vision.region_box(client, fraction)).save(self.dir / crop)
            except Exception:
                self.error("ocr crop")
                crop = None
        self.event("ocr", region=region, fraction=fraction, text=text, number=vision.parse_number(text), crop=crop)

    def heartbeat(self, client):
        if self.capture and self.heartbeat_s and time.time() - self.last_heartbeat >= self.heartbeat_s:
            self.last_heartbeat = time.time()
            self.shot("heartbeat", client)

    def ms(self):
        return int((time.time() - self.start) * 1000)

    # ------------------------------------------------ session

    def session_info(self, cfg, strats, client):
        if not self.enabled:
            return
        info = {
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "client": client,
            "scaling": _display_scaling(),
            "commit": _git_commit(),
            "settings": sanitize(cfg),
            "strats": [{"path": s.path, "title": s.title, "map": s.map, "mode": s.difficulty} for s in strats],
        }
        (self.dir / "session.json").write_text(json.dumps(info, indent=2, default=str))
        strat_dir = self.dir / "strats"
        strat_dir.mkdir(exist_ok=True)
        for strat in strats:
            if strat.path and Path(strat.path).exists():
                (strat_dir / Path(strat.path).name).write_bytes(Path(strat.path).read_bytes())

    def close(self):
        if not self.enabled:
            return None
        with self.lock:
            self.file.close()
        return self.dir


def _git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _display_scaling():
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        return ctypes.windll.shcore.GetScaleFactorForDevice(0)
    except (AttributeError, OSError):
        return None


def latest_session(root=DEVLOGS):
    sessions = sorted(p for p in Path(root).glob("*-*") if p.is_dir())
    return sessions[-1] if sessions else None


def recent_sessions(count, root=DEVLOGS):
    return sorted(p for p in Path(root).glob("*-*") if p.is_dir())[-count:]


# ---------------------------------------------------------------- upload

class Uploader:
    """Put files on a branch of a GitHub repo through the REST contents API."""

    def __init__(self, repo, branch, token, http=None):
        if not REPO_RE.match(repo or ""):
            raise ValueError("Repo must look like owner/name")
        if not BRANCH_RE.match(branch or "") or ".." in branch:
            raise ValueError("Branch name is not valid")
        if not token:
            raise ValueError("Add a GitHub token in the Developer tab first")
        if http is None:
            import requests as http
        self.http = http
        self.base = f"https://api.github.com/repos/{repo}"
        self.branch = branch
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def _call(self, method, url, **kwargs):
        response = self.http.request(method, url, headers=self.headers, timeout=120, **kwargs)
        if response.status_code >= 400 and response.status_code != 404:
            raise RuntimeError(f"GitHub {method} {url.split('/repos/')[-1]} failed: "
                               f"{response.status_code} {response.text[:200]}")
        return response

    def ensure_branch(self):
        if self._call("GET", f"{self.base}/branches/{self.branch}").status_code != 404:
            return
        default = self._call("GET", self.base).json()["default_branch"]
        sha = self._call("GET", f"{self.base}/git/ref/heads/{default}").json()["object"]["sha"]
        self._call("POST", f"{self.base}/git/refs", json={"ref": f"refs/heads/{self.branch}", "sha": sha})

    def put(self, path, data, message):
        """Create or replace one file. Returns the repo paths written (split when over 90 MB)."""
        chunks = [data[i:i + UPLOAD_PART_BYTES] for i in range(0, len(data), UPLOAD_PART_BYTES)] or [b""]
        names = [path] if len(chunks) == 1 else [f"{path}.part{i + 1:02d}" for i in range(len(chunks))]
        for name, chunk in zip(names, chunks):
            url = f"{self.base}/contents/{name}"
            existing = self._call("GET", url, params={"ref": self.branch})
            body = {"message": message, "branch": self.branch, "content": base64.b64encode(chunk).decode()}
            if existing.status_code == 200:
                body["sha"] = existing.json()["sha"]
            self._call("PUT", url, json=body)
        return names


def zip_session(session_dir):
    """Zip everything except video (videos upload as separate files)."""
    session_dir = Path(session_dir)
    target = session_dir.with_suffix(".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in session_dir.rglob("*"):
            if path.is_file() and "video" not in path.relative_to(session_dir).parts:
                archive.write(path, path.relative_to(session_dir))
    return target


def upload_session(cfg, session_dir, log=print, http=None):
    """Upload a session: devlogs/<name>/<name>.zip plus devlogs/<name>/video/*.mp4.
    Returns an error message, or None. Local files are never deleted."""
    dev = cfg["dev"]
    session_dir = Path(session_dir)
    try:
        uploader = Uploader(dev["repo"], dev["branch"], dev["token"], http)
        uploader.ensure_branch()
        archive = zip_session(session_dir)
        name = session_dir.name
        written = uploader.put(f"devlogs/{name}/{archive.name}", archive.read_bytes(), f"Dev log {name}")
        for video in sorted((session_dir / "video").glob("*.mp4")):
            written += uploader.put(f"devlogs/{name}/video/{video.name}", video.read_bytes(), f"Dev video {name}")
    except Exception as err:
        return f"Upload failed: {err}"
    log(f"Uploaded {len(written)} file(s) to {dev['repo']} branch {dev['branch']}")
    return None
