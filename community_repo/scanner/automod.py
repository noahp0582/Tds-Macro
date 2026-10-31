"""Auto-moderation for the TDS community strats repo. Run by .github/workflows/automod.yml.

Safe with pull_request_target: it never checks out or runs code from a pull request. PR files
are fetched through the API as data and scanned with this repo's own scanner (main branch).

Rules live in moderation/rules.json. Every action is appended to moderation/log.md as auto-mod.
"""

import base64
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(__file__))
import scan  # noqa: E402
import wordfilter  # noqa: E402

API = "https://api.github.com"
BOT = "auto-mod"
DEFAULT_RULES = {"auto_merge": "trusted", "trusted_ids": [], "max_prs_per_day": 5, "hide_after_reports": 3,
                 "ban_after_danger": 2, "min_account_age_days": 7, "max_comment_length": 2000,
                 **wordfilter.DEFAULT_RULES}
GOOD_AFTER_DAYS = 7
MAX_PHRASES = 5000
LINK = scan.LINK
DELETE_TITLE = "Delete my uploads"
UPLOAD_ID = re.compile(r"^[0-9a-f]{12}$")


class Repo:
    def __init__(self, repo, token, http=None, block_token=""):
        if http is None:
            import requests as http
        self.http, self.repo, self.block_token = http, repo, block_token
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def call(self, method, path, ok404=False, **kwargs):
        url = path if path.startswith("http") else f"{API}/repos/{self.repo}{path}"
        response = self.http.request(method, url, headers=self.headers, timeout=60, **kwargs)
        if response.status_code == 404 and ok404:
            return None
        if response.status_code >= 400:
            raise RuntimeError(f"{method} {path}: {response.status_code} {response.text[:200]}")
        return response

    def json(self, method, path, ok404=False, **kwargs):
        response = self.call(method, path, ok404, **kwargs)
        return None if response is None or response.status_code == 204 else response.json()

    def read(self, path, default):
        found = self.json("GET", f"/contents/{quote(path)}", ok404=True)
        if not found:
            return default, None
        return base64.b64decode(found["content"]).decode(), found["sha"]

    def write(self, path, text, message, sha):
        body = {"message": message, "content": base64.b64encode(text.encode()).decode(), "branch": "main"}
        if sha:
            body["sha"] = sha
        self.json("PUT", f"/contents/{quote(path)}", json=body)


class AutoMod:
    def __init__(self, repo, owner=""):
        self.repo = repo
        self.owner = owner
        text, _ = repo.read("moderation/rules.json", "{}")
        self.rules = {**DEFAULT_RULES, **json.loads(text or "{}")}
        self.actions = []
        self.warnings = []
        self.allowed = wordfilter.parse_list(repo.read("moderation/allowed_words.txt", "")[0])
        self.local_words = wordfilter.parse_list(repo.read("moderation/blocked_words.txt", "")[0])
        self.remote_words = self.fetch_remote_words()
        self.learned, self.learned_sha = repo.read("moderation/blocked_words_learned.txt", "")
        self.compile()

    def fetch_remote_words(self):
        """Maintained profanity list (LDNOOBW, CC BY 4.0). On failure the local lists still apply."""
        try:
            response = self.repo.http.request("GET", wordfilter.LDNOOBW_URL, timeout=10)
            if response.status_code == 200:
                return wordfilter.parse_list(response.content.decode("utf-8", "replace"))
            self.warnings.append(f"profanity list download failed: HTTP {response.status_code}")
        except Exception as err:  # network trouble must never stop moderation
            self.warnings.append(f"profanity list download failed: {err}")
        return []

    def compile(self):
        words = self.local_words + self.remote_words + wordfilter.parse_list(self.learned)
        self.filter = wordfilter.compile_filter(words, self.allowed)

    # ------------------------------------------------ learning

    def load_learning(self):
        text, sha = self.repo.read("moderation/learning.json", "{}")
        data = json.loads(text or "{}")
        data.setdefault("phrases", {})
        data.setdefault("daily", {})
        return data, sha

    def save_learning(self, data, sha, message):
        if len(data["phrases"]) > MAX_PHRASES:  # keep the file small: drop the weakest evidence first
            ranked = sorted(data["phrases"].items(), key=lambda kv: (kv[1]["bad"], len(kv[1]["users"])), reverse=True)
            data["phrases"] = dict(ranked[:MAX_PHRASES])
        self.repo.write("moderation/learning.json", json.dumps(data, indent=1, sort_keys=True), message, sha)

    def learn_bad(self, texts_by_user):
        """Count removed comments [(text, user)], then auto-block phrases with enough evidence."""
        if not self.rules["learn"] or not texts_by_user:
            return
        data, sha = self.load_learning()
        for text, user in texts_by_user:
            wordfilter.record_bad(data["phrases"], text, user, self.filter, self.allowed)
        self.apply_learning(data)
        self.save_learning(data, sha, "auto-mod learning")

    def apply_learning(self, data):
        today = time.strftime("%Y-%m-%d")
        learned = wordfilter.parse_list(self.learned)
        room = self.rules["learn_max_per_day"] - data["daily"].get(today, 0)
        known = set(learned) | set(self.allowed) | set(self.local_words)
        ready = [(p, e) for p, e, level in wordfilter.classify(data["phrases"], self.rules, known) if level == "block"]
        new = ready[:max(0, room)]
        if not new:
            return
        self.learned = self.learned.rstrip("\n") + "\n" + "\n".join(p for p, _ in new) + "\n"
        self.repo.write("moderation/blocked_words_learned.txt", self.learned, "auto-mod learned words", self.learned_sha)
        self.learned_sha = self.repo.read("moderation/blocked_words_learned.txt", "")[1]
        data["daily"] = {today: data["daily"].get(today, 0) + len(new)}
        for phrase, entry in new:
            data["phrases"].pop(phrase, None)
            self.log("learn", phrase, f"{entry['bad']} removed comments from {len(entry['users'])} users, 0 kept")
        self.compile()

    def recount_good(self):
        """Good examples: comments still up after 7 days on strat issues (reports excluded)."""
        if not self.rules["learn"]:
            return
        cutoff = time.time() - GOOD_AFTER_DAYS * 86400
        kept = []
        for issue in self.repo.json("GET", "/issues", params={"labels": "strat", "state": "all", "per_page": 100}) or []:
            for c in self.repo.json("GET", f"/issues/{issue['number']}/comments", params={"per_page": 100}) or []:
                created = datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")).timestamp()
                body = c.get("body") or ""
                if created < cutoff and not body.strip().lower().startswith("report:"):
                    kept.append(body)
        data, sha = self.load_learning()
        if data["phrases"]:
            wordfilter.recount_good(data["phrases"], kept)
            self.apply_learning(data)
            self.save_learning(data, sha, "auto-mod learning (good examples)")

    # ------------------------------------------------ shared state

    def banned(self):
        text, sha = self.repo.read("moderation/banned.json", '{"ids": {}, "users": {}, "strikes": {}}')
        data = json.loads(text)
        for key in ("ids", "users", "strikes"):
            data.setdefault(key, {})
        return data, sha

    def save_banned(self, data, sha, message):
        self.repo.write("moderation/banned.json", json.dumps(data, indent=2), message, sha)

    def log(self, action, target, reason):
        text, sha = self.repo.read("moderation/log.md", "# Moderation log\n\n| time (UTC) | moderator | action | target | reason |\n|---|---|---|---|---|\n")
        row = f"| {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} | {BOT} | {action} | {target} | {reason.replace('|', '/')} |\n"
        self.repo.write("moderation/log.md", text + row, f"auto-mod: {action} {target}", sha)
        self.actions.append((action, target, reason))

    def comment(self, number, body):
        self.repo.json("POST", f"/issues/{number}/comments", json={"body": body})

    def close_pr(self, number, reason, details=""):
        self.comment(number, f"Closed automatically: {reason}\n\n{details}".strip())
        self.repo.json("PATCH", f"/pulls/{number}", json={"state": "closed"})
        self.log("close PR", f"#{number}", reason)

    def block(self, login):
        if not self.repo.block_token:
            return False
        response = self.repo.http.request("PUT", f"{API}/user/blocks/{quote(login)}", timeout=30,
                                          headers={"Authorization": f"Bearer {self.repo.block_token}",
                                                   "Accept": "application/vnd.github+json"})
        return response.status_code == 204

    def ban(self, data, upload_id, login, reason):
        today = time.strftime("%Y-%m-%d")
        if upload_id:
            data["ids"][upload_id] = {"reason": reason, "by": BOT, "date": today}
        if login and login != self.owner:
            data["users"][login] = {"reason": reason, "by": BOT, "date": today, "blocked": self.block(login)}
        self.log("ban", f"{upload_id or '-'} / {login}", reason + (" (account blocked)" if data["users"].get(login, {}).get("blocked") else ""))

    # ------------------------------------------------ pull requests

    def scan_pr(self, number):
        """Scan every file in a PR as data. Returns (report, upload_id)."""
        report = scan.Report(f"PR #{number}")
        upload_id, meta_files, contents = None, {}, {}
        files = self.repo.json("GET", f"/pulls/{number}/files", params={"per_page": 100}) or []
        for f in files:
            name = f["filename"]
            if f.get("status") == "removed":
                report.add(scan.DANGER, f"{name}: uploads may not delete files")
                continue
            if not name.startswith(("community/", "debug/")):
                report.add(scan.DANGER, f"{name}: uploads may only add files under community/ or debug/")
                continue
            data = self.repo.call("GET", f["raw_url"]).content
            if name.endswith("/meta.json"):
                try:
                    meta = json.loads(data)
                    upload_id, meta_files = meta.get("upload_id"), meta.get("files", {})
                except ValueError:
                    report.add(scan.DANGER, f"{name}: not valid JSON")
                continue
            contents[name] = data
        trusted = upload_id in self.rules["trusted_ids"]
        for name, data in contents.items():
            lower = name.lower()
            if lower.endswith(scan.IMAGE_EXTS):
                sub, _ = scan.scan_image(data, name, trusted, antivirus_scan=False)
            elif lower.endswith(".zip"):
                sub = scan.scan_zip(data, name, trusted, antivirus_scan=False)
            else:
                sub = scan.scan_strat(data, name, antivirus_scan=False)
            report.extend(sub, f"{name}: ")
            if name.startswith("community/"):
                rel = name.split("/", 3)[3] if name.count("/") >= 3 else name
                if meta_files and meta_files.get(rel) != hashlib.sha256(data).hexdigest():
                    report.add(scan.DANGER, f"{name}: does not match its checksum in meta.json")
        if any(n.startswith("community/") for n in contents) and not upload_id:
            report.add(scan.DANGER, "community upload without a meta.json upload ID")
        return report, upload_id

    def prs_today(self, login):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        pulls = self.repo.json("GET", "/pulls", params={"state": "all", "per_page": 100}) or []
        return sum(1 for p in pulls if p["user"]["login"] == login and p.get("created_at", today).startswith(today))

    def handle_pr(self, number):
        pr = self.repo.json("GET", f"/pulls/{number}")
        if pr.get("state") != "open":
            return
        login = pr["user"]["login"]
        data, sha = self.banned()
        if login in data["users"]:
            return self.close_pr(number, "the author is banned from this repo")
        if login != self.owner and self.prs_today(login) > self.rules["max_prs_per_day"]:
            return self.close_pr(number, f"daily limit of {self.rules['max_prs_per_day']} uploads reached, try again tomorrow")
        report, upload_id = self.scan_pr(number)
        if upload_id in data["ids"]:
            return self.close_pr(number, "this uploader ID is banned")
        if report.level == scan.DANGER:
            self.close_pr(number, "the safety scan found a problem", f"```\n{report.text()}\n```")
            strikes = data["strikes"]
            for key in filter(None, [upload_id, f"user:{login}"]):
                strikes[key] = strikes.get(key, 0) + 1
            if max(strikes.get(upload_id or "", 0), strikes.get(f"user:{login}", 0)) >= self.rules["ban_after_danger"]:
                self.ban(data, upload_id, login, f"{self.rules['ban_after_danger']} uploads failed the safety scan")
            self.save_banned(data, sha, f"auto-mod strikes for {login}")
            return
        mode = self.rules["auto_merge"]
        if report.level == scan.CLEAN and (mode == "all" or (mode == "trusted" and upload_id in self.rules["trusted_ids"])):
            self.repo.json("PUT", f"/pulls/{number}/merge", json={"merge_method": "squash"})
            self.log("merge", f"PR #{number}", f"clean scan, auto_merge={mode}")
        else:
            self.comment(number, f"Safety scan: {report.level}. Waiting for a moderator.\n\n```\n{report.text()}\n```")
            self.log("hold", f"PR #{number}", f"scan {report.level}, auto_merge={mode}")

    # ------------------------------------------------ issues and comments

    def handle_comment(self, issue, comment):
        login, body = comment["user"]["login"], comment.get("body") or ""
        if login.endswith("[bot]") or login == self.owner:
            return
        data, _ = self.banned()
        if login in data["users"]:
            self.repo.call("DELETE", f"/issues/comments/{comment['id']}")
            self.log("delete comment", f"#{issue['number']}", f"{login} is banned")
            return self.learn_bad([(body, login)])
        reason = ("contains a link" if LINK.search(body) else
                  "contains a blocked word" if self.filter and self.filter.search(body) else
                  "too long" if len(body) > self.rules["max_comment_length"] else None)
        if reason:
            self.repo.call("DELETE", f"/issues/comments/{comment['id']}")
            self.comment(issue["number"], f"@{login}'s comment was removed automatically: {reason}.")
            self.log("delete comment", f"#{issue['number']}", f"{login}: {reason}")
            if reason != "too long":  # long comments are often honest write-ups, not scams
                self.learn_bad([(body, login)])
            return
        if body.strip().lower().startswith("report:"):
            labels = {label["name"] for label in issue.get("labels", [])}
            if "reported" not in labels:
                self.repo.json("POST", f"/issues/{issue['number']}/labels", json={"labels": ["reported"]})
            self.count_reports(issue)

    def count_reports(self, issue):
        comments = self.repo.json("GET", f"/issues/{issue['number']}/comments", params={"per_page": 100}) or []
        reporters = {c["user"]["login"] for c in comments if (c.get("body") or "").strip().lower().startswith("report:")}
        labels = {label["name"] for label in issue.get("labels", [])}
        if len(reporters) >= self.rules["hide_after_reports"] and "hidden" not in labels:
            self.repo.json("POST", f"/issues/{issue['number']}/labels", json={"labels": ["hidden"]})
            self.log("hide", issue["title"], f"{len(reporters)} different users reported it")
            reasons = " ".join((c.get("body") or "").lower() for c in comments if (c.get("body") or "").strip().lower().startswith("report:"))
            if "spam" in reasons or "malware" in reasons:
                meta, _ = self.repo.read(f"community/{issue['title']}/meta.json", "{}")
                uploader = json.loads(meta or "{}").get("github_user")
                # Only the uploader's own comments: others on a scam upload are usually warnings.
                self.learn_bad([(c.get("body") or "", uploader) for c in comments
                                if uploader and c["user"]["login"] == uploader])

    def handle_delete_request(self, issue):
        """'Delete my uploads <id>': remove community/<id>/ and debug/<id>/ when the issue author made them.
        Anyone can read uploader IDs from folder names, so ownership is checked through commit authors."""
        number, login = issue["number"], issue["user"]["login"]
        uid = issue["title"][len(DELETE_TITLE):].strip()
        if not UPLOAD_ID.match(uid):
            self.comment(number, "Not removed: the uploader ID must be 12 characters, 0-9 and a-f.")
            return
        folders = [f"community/{uid}", f"debug/{uid}"]
        authors = set()
        for folder in folders:
            for commit in self.repo.json("GET", "/commits", params={"path": folder, "per_page": 100}) or []:
                authors.add((commit.get("author") or {}).get("login"))  # None when GitHub cannot match the email
        tree = self.repo.json("GET", "/git/trees/main", params={"recursive": "1"}) or {}
        files = [(e["path"], e["sha"]) for e in tree.get("tree", [])
                 if e.get("type") == "blob" and e["path"].startswith(tuple(f + "/" for f in folders))]
        if not files:
            self.comment(number, f"Nothing to remove: there are no uploads for {uid}.")
        elif login not in authors or authors - {login, self.owner, "github-actions[bot]"}:
            self.comment(number, "Waiting for a moderator: these uploads were not all made by your GitHub account.")
            self.log("hold delete", f"#{number} {uid}", f"requested by {login}, uploaded by {sorted(map(str, authors))}")
            return
        else:
            for path, sha in files:
                self.repo.json("DELETE", f"/contents/{quote(path)}",
                               json={"message": f"Delete uploads of {uid} (#{number})", "sha": sha, "branch": "main"})
            self.comment(number, f"Removed {len(files)} files.")
            self.log("delete uploads", uid, f"requested by {login} in #{number}, {len(files)} files")
        self.repo.json("PATCH", f"/issues/{number}", json={"state": "closed"})

    def handle_issue(self, issue):
        login = issue["user"]["login"]
        if issue["title"].startswith(DELETE_TITLE) and issue.get("state") == "open":
            return self.handle_delete_request(issue)  # banned people may still remove their own data
        data, _ = self.banned()
        if login in data["users"] and issue.get("state") == "open":
            self.comment(issue["number"], "Closed automatically: the author is banned from this repo.")
            self.repo.json("PATCH", f"/issues/{issue['number']}", json={"state": "closed"})
            self.log("close issue", f"#{issue['number']}", f"{login} is banned")

    def pending_blocks(self):
        data, sha = self.banned()
        done = [login for login, entry in data["users"].items() if not entry.get("blocked") and self.block(login)]
        for login in done:
            data["users"][login]["blocked"] = True
        if done:
            self.save_banned(data, sha, f"auto-mod blocked {', '.join(done)}")
            self.log("block accounts", ", ".join(done), "pending bans")

    def sweep(self):
        for pr in self.repo.json("GET", "/pulls", params={"state": "open", "per_page": 100}) or []:
            self.handle_pr(pr["number"])
        for issue in self.repo.json("GET", "/issues", params={"labels": "reported", "state": "open", "per_page": 100}) or []:
            self.count_reports(issue)
        self.pending_blocks()
        self.recount_good()


def run(event_name, payload, repo_name, token, block_token="", http=None):
    repo = Repo(repo_name, token, http, block_token)
    mod = AutoMod(repo, owner=payload.get("repository", {}).get("owner", {}).get("login", repo_name.split("/")[0]))
    if event_name == "pull_request_target":
        mod.handle_pr(payload["pull_request"]["number"])
    elif event_name == "issue_comment":
        if payload.get("action") == "created":
            mod.handle_comment(payload["issue"], payload["comment"])
    elif event_name == "issues":
        mod.handle_issue(payload["issue"])
    else:  # schedule, workflow_dispatch
        mod.sweep()
    for warning in mod.warnings:
        print(f"warning: {warning}")
    return mod.actions


if __name__ == "__main__":
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        event = json.load(f)
    for action in run(os.environ["GITHUB_EVENT_NAME"], event, os.environ["GITHUB_REPOSITORY"],
                      os.environ["GITHUB_TOKEN"], os.environ.get("BLOCK_TOKEN", "")):
        print(*action, sep=" | ")
