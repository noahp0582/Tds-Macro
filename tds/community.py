"""Community strats in a public GitHub repo: list, download, upload, debug sharing, feedback.

Repo layout:
  community/<upload_id>/<name>/<name>.strat, meta.json, templates/<maps|modes|dj>/<x>.png
  debug/<upload_id>/<session>.zip
  moderation/banned.json, rules.json, log.md

Everything downloaded is hash-checked against meta.json and scanned (tds/scanner.py) before it
is saved. Danger goes to quarantine; warnings are returned for the user to decide.
"""

import base64
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

from . import scanner
from .devlog import Uploader, safe_name, zip_session

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
TEMPLATE_PATH = re.compile(r"^(?:(?:maps|modes|dj)/)?[A-Za-z0-9 _().'-]+\.png$")
RATING = re.compile(r"^\s*Rating:\s*([1-5])\s*/\s*5", re.IGNORECASE)
REPORT_REASONS = ["malware or fishy", "broken", "stolen", "spam", "other"]
DELETE_TITLE = "Delete my uploads"  # automod.py matches this title

# Shown once before the first upload, rating, comment, report or debug share. community_repo/TERMS.md is a copy
# (a test keeps them equal). Raise TERMS_VERSION when the text changes so everyone is asked again.
TERMS_VERSION = 1
TERMS = """\
# TDS Macro community terms

Version 1. You agree to these terms before you upload, rate, comment, report or share debug logs.

## What this is
TDS Macro is an unofficial fan tool. It is not affiliated with Roblox Corporation or Paradoxum Games. Automating Roblox breaks Roblox's rules and can get your account banned. Use it at your own risk.

## No warranty
The macro and the community strats are provided as is. Nobody behind them is responsible for bans, lost progress or any other damage.

## Uploads
Only upload strats and images you made or are allowed to share. By uploading, you release them under CC0 1.0, which means anyone may use them for anything. Uploads are public.

## Rules
No links, no scripts, no keys that leave the game, clicks inside the game window only, and be kind in comments. The full rules are in the community repo's README.

## Moderation
Moderators and auto-mod can remove uploads, comments, ratings and reports, and can ban uploader IDs and block GitHub accounts, without notice.

## Privacy
These things become public:
- Your uploads, with your uploader ID. The ID is a one-way hash of your PC's specs; the specs never leave your PC.
- Your GitHub username on pull requests, comments, ratings and reports.
- Debug logs you choose to share. Their screenshots can show your Roblox username, chat and other players. Tokens and webhook links are removed first.

Nothing else is collected. Your settings stay on your PC. To remove your uploads and shared debug logs, press Delete my uploads in the Community tab. You can delete your own comments on GitHub. GitHub requires you to be 13 or older, and GitHub's Terms of Service also apply.

## Changes
When these terms change, the macro asks you to agree again.
"""


def upload_id():
    """Stable, anonymous ID for this PC: a hash of its specs. The specs never leave the PC."""
    parts = [platform.node(), getpass.getuser(), os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor(),
             platform.platform(), str(uuid.getnode())]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def token_for(cfg):
    return cfg["community"]["token"] or cfg["dev"]["token"]


class Api:
    """Small GitHub REST client. Reads work without a token (public repo)."""

    def __init__(self, repo, token="", http=None):
        if http is None:
            import requests as http
        self.http, self.repo, self.token = http, repo, token
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def call(self, method, path, ok404=False, **kwargs):
        url = path if path.startswith("http") else f"{API}/repos/{self.repo}{path}"
        response = self.http.request(method, url, headers=self.headers, timeout=60, **kwargs)
        if response.status_code == 404 and ok404:
            return None
        if response.status_code >= 400:
            raise RuntimeError(f"GitHub {method} {path} failed: {response.status_code} {response.text[:200]}")
        return response

    def json(self, method, path, ok404=False, **kwargs):
        response = self.call(method, path, ok404, **kwargs)
        if response is None or response.status_code == 204:
            return None
        return response.json()

    def raw(self, path, branch="main"):
        return self.call("GET", f"{RAW}/{self.repo}/{branch}/{quote(path)}").content

    def read_json_file(self, path, default):
        found = self.json("GET", f"/contents/{quote(path)}", ok404=True)
        if not found:
            return default, None
        return json.loads(base64.b64decode(found["content"]).decode()), found["sha"]

    def write_file(self, path, data, message, sha=None):
        body = {"message": message, "content": base64.b64encode(data).decode(), "branch": "main"}
        if sha:
            body["sha"] = sha
        return self.json("PUT", f"/contents/{quote(path)}", json=body)

    def has_push(self):
        if not self.token:
            return False
        repo = self.json("GET", "", ok404=True)
        return bool(repo and repo.get("permissions", {}).get("push"))

    def web(self, path=""):
        return f"https://github.com/{self.repo}{path}"


# ---------------------------------------------------------------- listing

def banned(api):
    data, _ = api.read_json_file("moderation/banned.json", {"ids": {}, "users": {}})
    return {"ids": data.get("ids", {}), "users": data.get("users", {})}


def issues_by_title(api):
    found = {}
    page = 1
    while True:
        batch = api.json("GET", "/issues", params={"labels": "strat", "state": "all", "per_page": 100, "page": page})
        for issue in batch or []:
            found[issue["title"]] = issue
        if not batch or len(batch) < 100:
            return found
        page += 1


def list_uploads(api):
    """Every visible upload with its meta.json, issue and files. Banned IDs and hidden uploads are left out."""
    tree = api.json("GET", "/git/trees/main", params={"recursive": "1"})
    paths = [item["path"] for item in tree.get("tree", []) if item["type"] == "blob"]
    blocked = banned(api)
    issues = issues_by_title(api)
    uploads = []
    for meta_path in paths:
        parts = meta_path.split("/")
        if len(parts) != 4 or parts[0] != "community" or parts[3] != "meta.json":
            continue
        uid, name = parts[1], parts[2]
        if uid in blocked["ids"]:
            continue
        key = f"{uid}/{name}"
        issue = issues.get(key)
        if issue and any(label["name"] == "hidden" for label in issue.get("labels", [])):
            continue
        try:
            meta = json.loads(api.raw(meta_path))
        except (RuntimeError, ValueError):
            continue
        if meta.get("github_user") in blocked["users"]:
            continue
        folder = f"community/{uid}/{name}/"
        uploads.append({"id": uid, "name": name, "key": key, "meta": meta, "issue": issue,
                        "files": [p[len(folder):] for p in paths if p.startswith(folder) and p != meta_path]})
    return uploads


# ---------------------------------------------------------------- download

def _backup_template(target, templates_dir):
    if target.exists():
        history = Path(templates_dir) / "history"
        history.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, history / f"{safe_name(str(target.relative_to(templates_dir)))}-{time.strftime('%Y%m%d-%H%M%S')}.png")


def quarantine(strats_dir, name, files, report):
    """Keep blocked files where they cannot be loaded, with the report next to them."""
    folder = Path(strats_dir) / "quarantine"
    folder.mkdir(parents=True, exist_ok=True)
    base = safe_name(name)
    for rel, data in files.items():
        (folder / f"{base}--{safe_name(rel)}.blocked").write_bytes(data)
    (folder / f"{base}.report.txt").write_text(report.text(), encoding="utf-8")
    return folder


def fetch_upload(api, upload, trusted_ids=(), antivirus_scan=True):
    """Download and check every file. Returns (report, files) with files = {rel: clean bytes}."""
    report = scanner.Report(upload["key"])
    expected = upload["meta"].get("files", {})
    trusted = upload["id"] in trusted_ids
    files = {}
    for rel in upload["files"]:
        data = api.raw(f"community/{upload['key']}/{rel}")
        if expected.get(rel) != sha256(data):
            report.add(scanner.DANGER, f"{rel}: does not match the checksum in meta.json (changed or tampered)")
            files[rel] = data
            continue
        if rel.endswith(".strat"):
            report.extend(scanner.scan_strat(data, rel, antivirus_scan), f"{rel}: ")
            files[rel] = data
        elif rel.startswith("templates/") and TEMPLATE_PATH.match(rel[len("templates/"):]):
            sub, clean = scanner.scan_image(data, rel, trusted, antivirus_scan)
            report.extend(sub, f"{rel}: ")
            files[rel] = clean if clean is not None else data
        else:
            report.add(scanner.DANGER, f"unexpected file {rel}")
            files[rel] = data
    if not any(rel.endswith(".strat") for rel in upload["files"]):
        report.add(scanner.DANGER, "upload has no .strat file")
    return report, files


def save_upload(upload, files, strats_dir, templates_dir):
    """Write checked files: the strat to strats/community/, templates into templates/ (old ones backed up)."""
    saved = []
    community = Path(strats_dir) / "community"
    community.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        if rel.endswith(".strat"):
            target = community / f"{safe_name(upload['name'])}.strat"
        else:
            target = Path(templates_dir) / rel[len("templates/"):]
            _backup_template(target, templates_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        saved.append(target)
    return saved


def download(api, upload, strats_dir, templates_dir, trusted_ids=(), antivirus_scan=True):
    """Returns (status, report, files): 'saved', 'ask' (warnings; call save_upload to keep) or 'quarantined'."""
    report, files = fetch_upload(api, upload, trusted_ids, antivirus_scan)
    if report.level == scanner.DANGER:
        quarantine(strats_dir, upload["key"], files, report)
        return "quarantined", report, files
    if report.level == scanner.WARNING:
        return "ask", report, files
    save_upload(upload, files, strats_dir, templates_dir)
    return "saved", report, files


# ---------------------------------------------------------------- upload

def prepare_upload(strat_path, template_paths, templates_dir, uid, github_user="", antivirus_scan=True):
    """Scan and package an upload. Returns (report, name, package) with package = {rel: bytes}."""
    from .strat import _decode, parse

    strat_path = Path(strat_path)
    data = strat_path.read_bytes()
    report = scanner.scan_strat(data, strat_path.name, antivirus_scan)
    name = safe_name(strat_path.stem)
    package = {f"{name}.strat": data}
    for path in template_paths:
        path = Path(path)
        rel = path.resolve().relative_to(Path(templates_dir).resolve()).as_posix()
        if not TEMPLATE_PATH.match(rel):
            report.add(scanner.DANGER, f"{rel}: only templates/*.png, maps/, modes/ or dj/ PNGs can be shared")
            continue
        sub, clean = scanner.scan_image(path.read_bytes(), rel, antivirus_scan=antivirus_scan)
        report.extend(sub, f"{rel}: ")
        if clean is not None:
            package[f"templates/{rel}"] = clean
    info = {}
    if report.level != scanner.DANGER:
        strat = parse(_decode(data))
        info = {"title": strat.title, "author": strat.info.get("author", ""), "map": strat.map, "mode": strat.difficulty}
    meta = {"upload_id": uid, "github_user": github_user, **info,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "files": {rel: sha256(content) for rel, content in package.items()}}
    package["meta.json"] = json.dumps(meta, indent=2).encode()
    return report, name, package


def publish(api, folder, package, staging_root, open_browser=None):
    """Put files in the repo directly (push access) or stage them and open GitHub's web upload page.
    Returns ('uploaded', [paths]) or ('browser', url, staging_folder)."""
    if api.has_push():
        uploader = Uploader(api.repo, "main", api.token, api.http)
        written = []
        for rel, data in package.items():
            written += uploader.put(f"{folder}/{rel}", data, f"Community upload {folder}")
        return ("uploaded", written)
    staging = Path(staging_root) / folder.replace("/", "__")
    if staging.exists():
        shutil.rmtree(staging)
    for rel, data in package.items():
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    url = api.web(f"/upload/main/{quote(folder)}")
    if open_browser:
        open_browser(url)
    return ("browser", url, staging)


def share_debug(api, session_dir, uid, staging_root, open_browser=None, antivirus_scan=True):
    """Zip a dev log session (no video), scan it, publish to debug/<uid>/. Returns (report, result or None)."""
    archive = zip_session(session_dir)
    data = archive.read_bytes()
    report = scanner.scan_zip(data, archive.name, antivirus_scan=antivirus_scan)
    if report.level == scanner.DANGER:
        return report, None
    return report, publish(api, f"debug/{uid}", {archive.name: data}, staging_root, open_browser)


# ---------------------------------------------------------------- ratings, comments, reports

def account_age_days(api, login, cache):
    if login not in cache:
        user = api.json("GET", f"{API}/users/{quote(login)}", ok404=True)
        created = user and user.get("created_at")
        cache[login] = ((datetime.now(timezone.utc) - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
                        if created else 0)
    return cache[login]


def get_feedback(api, issue, uploader="", min_age_days=7, age_cache=None):
    """Comments and the average rating. Only each user's latest rating counts; the uploader's own
    ratings and ratings from accounts younger than min_age_days are ignored."""
    if not issue:
        return {"average": None, "ratings": 0, "comments": []}
    comments = api.json("GET", f"/issues/{issue['number']}/comments", params={"per_page": 100}) or []
    cache = age_cache if age_cache is not None else {}
    latest = {}
    shown = []
    for c in comments:
        login, body = c["user"]["login"], c["body"] or ""
        shown.append({"id": c["id"], "user": login, "date": c["created_at"][:10], "body": body})
        match = RATING.match(body)
        if match and login != uploader:
            latest[login] = int(match.group(1))
    counted = [stars for login, stars in latest.items() if account_age_days(api, login, cache) >= min_age_days]
    return {"average": round(sum(counted) / len(counted), 2) if counted else None,
            "ratings": len(counted), "comments": shown}


def _new_issue_url(api, key, body, labels):
    return api.web("/issues/new?" + urlencode({"title": key, "labels": ",".join(labels), "body": body}))


def post_feedback(api, key, body, issue=None, labels=("strat",)):
    """Comment on the upload's issue (created on first use). Without a token returns
    ('browser', url) so the caller can open GitHub instead."""
    if not api.token:
        url = api.web(f"/issues/{issue['number']}") if issue else _new_issue_url(api, key, body, labels)
        return ("browser", url)
    if issue is None:
        issue = api.json("POST", "/issues", json={"title": key, "body": f"Feedback for community upload `{key}`.",
                                                  "labels": ["strat"]})
    api.json("POST", f"/issues/{issue['number']}/comments", json={"body": body})
    extra = [label for label in labels if label != "strat"]
    if extra:
        api.json("POST", f"/issues/{issue['number']}/labels", json={"labels": extra})
    return ("posted", issue)


def request_delete(api, uid):
    """Ask auto-mod to remove community/<uid>/ and debug/<uid>/. It checks the issue author made them.
    Returns ('posted', issue) or, without a token, ('browser', url)."""
    title = f"{DELETE_TITLE} {uid}"
    body = "Please remove all my community uploads and shared debug logs."
    if not api.token:
        return ("browser", _new_issue_url(api, title, body, ()))
    return ("posted", api.json("POST", "/issues", json={"title": title, "body": body}))


def rate(api, key, stars, text="", issue=None):
    if not 1 <= int(stars) <= 5:
        raise ValueError("Rating must be 1 to 5")
    return post_feedback(api, key, f"Rating: {int(stars)}/5\n\n{text}".strip(), issue)


def comment(api, key, text, issue=None):
    if not text.strip():
        raise ValueError("Write a comment first")
    return post_feedback(api, key, text.strip(), issue)


def report_upload(api, key, reason, text="", issue=None):
    if reason not in REPORT_REASONS:
        raise ValueError("Pick a report reason")
    return post_feedback(api, key, f"Report: {reason}\n\n{text}".strip(), issue, labels=("strat", "reported"))
