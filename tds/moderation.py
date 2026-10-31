"""Moderation for the community repo. Every action needs push access and is logged to
moderation/log.md in the repo.

Real GitHub account blocks use a separate fine-grained token whose only permission is
"Block another user" (community.block_token), so it cannot touch repos.
"""

import json
import time
from urllib.parse import quote

from . import scanner, wordfilter
from .community import API, banned

DEFAULT_RULES = {
    "auto_merge": "trusted",     # off | trusted | all
    "trusted_ids": [],
    "max_prs_per_day": 5,
    "hide_after_reports": 3,
    "ban_after_danger": 2,
    "min_account_age_days": 7,
    "max_comment_length": 2000,
    **wordfilter.DEFAULT_RULES,
}


def can_moderate(api):
    return api.has_push()


def log_action(api, moderator, action, target, reason=""):
    text, sha = _read_text(api, "moderation/log.md", "# Moderation log\n\n| time (UTC) | moderator | action | target | reason |\n|---|---|---|---|---|\n")
    row = f"| {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} | {moderator} | {action} | {target} | {reason.replace('|', '/')} |\n"
    api.write_file("moderation/log.md", (text + row).encode(), f"Moderation: {action} {target}", sha)


def _read_text(api, path, default):
    import base64

    found = api.json("GET", f"/contents/{quote(path)}", ok404=True)
    if not found:
        return default, None
    return base64.b64decode(found["content"]).decode(), found["sha"]


# ---------------------------------------------------------------- review queue

def _scan_remote(api, files, trusted_ids):
    report = scanner.Report("pull request")
    upload_id = None
    for f in files:
        name = f["filename"]
        if f.get("status") == "removed":
            continue
        data = api.call("GET", f["raw_url"]).content
        if name.endswith("meta.json"):
            try:
                upload_id = json.loads(data).get("upload_id")
            except ValueError:
                report.add(scanner.DANGER, f"{name}: not valid JSON")
            continue
        if not name.startswith(("community/", "debug/")):
            report.add(scanner.DANGER, f"{name}: uploads may only add files under community/ or debug/")
            continue
        lower = name.lower()
        if lower.endswith(scanner.IMAGE_EXTS):
            sub, _ = scanner.scan_image(data, name, upload_id in trusted_ids, antivirus_scan=False)
        elif lower.endswith(".zip"):
            sub = scanner.scan_zip(data, name, antivirus_scan=False)
        else:
            sub = scanner.scan_strat(data, name, antivirus_scan=False)
        report.extend(sub, f"{name}: ")
    return report, upload_id


def review_queue(api, trusted_ids=()):
    queue = []
    blocked = banned(api)
    for pr in api.json("GET", "/pulls", params={"state": "open", "per_page": 50}) or []:
        files = api.json("GET", f"/pulls/{pr['number']}/files", params={"per_page": 100}) or []
        report, upload_id = _scan_remote(api, files, trusted_ids)
        if upload_id in blocked["ids"] or pr["user"]["login"] in blocked["users"]:
            report.add(scanner.DANGER, "uploader is banned")
        runs = api.json("GET", f"/commits/{pr['head']['sha']}/check-runs") or {}
        conclusions = [r.get("conclusion") for r in runs.get("check_runs", []) if r.get("name", "").startswith("scan")]
        ci = "failure" if "failure" in conclusions else "success" if conclusions and all(c == "success" for c in conclusions) else "pending"
        queue.append({"number": pr["number"], "title": pr["title"], "user": pr["user"]["login"],
                      "upload_id": upload_id, "files": [f["filename"] for f in files], "ci": ci, "report": report})
    return queue


def merge_pr(api, item, moderator):
    if item["report"].level == scanner.DANGER or item["ci"] == "failure":
        raise ValueError("Cannot merge: a scan found danger")
    api.json("PUT", f"/pulls/{item['number']}/merge", json={"merge_method": "squash"})
    log_action(api, moderator, "merge", f"PR #{item['number']}", item["title"])


def close_pr(api, number, reason, moderator):
    api.json("POST", f"/issues/{number}/comments", json={"body": f"Closed by a moderator: {reason}"})
    api.json("PATCH", f"/pulls/{number}", json={"state": "closed"})
    log_action(api, moderator, "reject", f"PR #{number}", reason)


# ---------------------------------------------------------------- reports and uploads

def reports(api):
    issues = api.json("GET", "/issues", params={"labels": "reported", "state": "open", "per_page": 100}) or []
    return sorted(issues, key=lambda i: i["updated_at"], reverse=True)


def remove_upload(api, key, reason, moderator, issue=None):
    tree = api.json("GET", "/git/trees/main", params={"recursive": "1"})
    folder = f"community/{key}/"
    removed = 0
    for item in tree.get("tree", []):
        if item["type"] == "blob" and item["path"].startswith(folder):
            api.json("DELETE", f"/contents/{quote(item['path'])}",
                     json={"message": f"Remove {key}: {reason}", "sha": item["sha"], "branch": "main"})
            removed += 1
    if issue:
        api.json("POST", f"/issues/{issue['number']}/comments", json={"body": f"Removed by a moderator: {reason}"})
        api.json("PATCH", f"/issues/{issue['number']}", json={"state": "closed"})
    log_action(api, moderator, "remove", key, reason)
    return removed


def unhide(api, issue_number, moderator):
    api.call("DELETE", f"/issues/{issue_number}/labels/hidden", ok404=True)
    log_action(api, moderator, "unhide", f"issue #{issue_number}")


def delete_comment(api, comment, moderator, reason=""):
    """Delete a comment and count it as a bad example for auto-learn."""
    api.call("DELETE", f"/issues/comments/{comment['id']}")
    data, sha = _learning(api)
    allowed = wordfilter.parse_list(_read_text(api, "moderation/allowed_words.txt", "")[0])
    wordfilter.record_bad(data["phrases"], comment.get("body") or "", comment.get("user"), None, allowed)
    _save_learning(api, data, sha, "learning: moderator deleted a comment")
    log_action(api, moderator, "delete comment", str(comment["id"]), reason)


# ---------------------------------------------------------------- learned words

def _learning(api):
    data, sha = api.read_json_file("moderation/learning.json", {})
    data.setdefault("phrases", {})
    data.setdefault("daily", {})
    return data, sha


def _save_learning(api, data, sha, message):
    api.write_file("moderation/learning.json", json.dumps(data, indent=1, sort_keys=True).encode(), message, sha)


def _append_line(api, path, line, message):
    text, sha = _read_text(api, path, "")
    if line not in wordfilter.parse_list(text):
        api.write_file(path, (text.rstrip("\n") + "\n" + line + "\n").encode(), message, sha)


def _remove_line(api, path, line, message):
    text, sha = _read_text(api, path, "")
    lines = text.splitlines()
    kept = [entry for entry in lines if entry.strip().lower() != line]
    if len(kept) != len(lines):
        api.write_file(path, ("\n".join(kept) + "\n").encode(), message, sha)


def learned_words(api):
    """{'suggested': [(phrase, entry, level)], 'blocked': [(phrase, entry)]} for the Moderation tab."""
    data, _ = _learning(api)
    learned = wordfilter.parse_list(_read_text(api, "moderation/blocked_words_learned.txt", "")[0])
    known = (set(learned) | set(wordfilter.parse_list(_read_text(api, "moderation/allowed_words.txt", "")[0]))
             | set(wordfilter.parse_list(_read_text(api, "moderation/blocked_words.txt", "")[0])))
    return {"suggested": wordfilter.classify(data["phrases"], get_rules(api), known),
            "blocked": [(p, data["phrases"].get(p, {})) for p in learned]}


def accept_word(api, phrase, moderator):
    phrase = phrase.strip().lower()
    _append_line(api, "moderation/blocked_words.txt", phrase, f"Block {phrase}")
    data, sha = _learning(api)
    wordfilter.forget(data["phrases"], phrase)
    _save_learning(api, data, sha, f"learning: accepted {phrase}")
    log_action(api, moderator, "accept learned word", phrase)


def reject_word(api, phrase, moderator):
    """Never block this phrase: allow-list it and drop it from the learned list and the counts."""
    phrase = phrase.strip().lower()
    _append_line(api, "moderation/allowed_words.txt", phrase, f"Allow {phrase}")
    _remove_line(api, "moderation/blocked_words_learned.txt", phrase, f"Unlearn {phrase}")
    data, sha = _learning(api)
    wordfilter.forget(data["phrases"], phrase)
    _save_learning(api, data, sha, f"learning: rejected {phrase}")
    log_action(api, moderator, "reject learned word", phrase)


undo_learned = reject_word


def lock_issue(api, issue_number, moderator):
    api.call("PUT", f"/issues/{issue_number}/lock", json={"lock_reason": "resolved"})
    log_action(api, moderator, "lock", f"issue #{issue_number}")


# ---------------------------------------------------------------- bans and real blocks

def block_user(login, block_token, http=None, unblock=False):
    """Real GitHub account block with the narrow block token. Returns True when done."""
    if not block_token:
        return False
    if http is None:
        import requests as http
    response = http.request("DELETE" if unblock else "PUT", f"{API}/user/blocks/{quote(login)}",
                            headers={"Authorization": f"Bearer {block_token}", "Accept": "application/vnd.github+json"},
                            timeout=30)
    return response.status_code in (204, 404 if unblock else 204)


def _write_banned(api, data, sha, message):
    api.write_file("moderation/banned.json", json.dumps(data, indent=2).encode(), message, sha)


def ban(api, kind, value, reason, moderator, block_token=""):
    """kind 'ids' (uploader ID) or 'users' (GitHub username)."""
    if kind not in ("ids", "users") or not value.strip():
        raise ValueError("Ban needs an uploader ID or a GitHub username")
    data, sha = api.read_json_file("moderation/banned.json", {"ids": {}, "users": {}})
    entry = {"reason": reason, "by": moderator, "date": time.strftime("%Y-%m-%d")}
    if kind == "users":
        entry["blocked"] = block_user(value, block_token, api.http)
    data.setdefault(kind, {})[value.strip()] = entry
    _write_banned(api, data, sha, f"Ban {value}")
    log_action(api, moderator, f"ban {kind[:-1]}", value, reason + (" (account blocked)" if entry.get("blocked") else ""))
    return entry


def unban(api, kind, value, moderator, block_token=""):
    data, sha = api.read_json_file("moderation/banned.json", {"ids": {}, "users": {}})
    entry = data.get(kind, {}).pop(value, None)
    if entry is None:
        return False
    if kind == "users" and entry.get("blocked"):
        block_user(value, block_token, api.http, unblock=True)
    _write_banned(api, data, sha, f"Unban {value}")
    log_action(api, moderator, f"unban {kind[:-1]}", value)
    return True


def apply_pending_blocks(api, block_token, moderator="app"):
    """Banned users not yet blocked for real (no BLOCK_TOKEN secret in the repo): block them now."""
    if not block_token:
        return []
    data, sha = api.read_json_file("moderation/banned.json", {"ids": {}, "users": {}})
    done = []
    for login, entry in data.get("users", {}).items():
        if not entry.get("blocked") and block_user(login, block_token, api.http):
            entry["blocked"] = True
            done.append(login)
    if done:
        _write_banned(api, data, sha, f"Blocked {', '.join(done)}")
        log_action(api, moderator, "block accounts", ", ".join(done), "pending bans")
    return done


# ---------------------------------------------------------------- rules

def get_rules(api):
    rules, _ = api.read_json_file("moderation/rules.json", {})
    return {**DEFAULT_RULES, **rules}


def save_rules(api, rules, moderator):
    _, sha = api.read_json_file("moderation/rules.json", {})
    api.write_file("moderation/rules.json", json.dumps({**DEFAULT_RULES, **rules}, indent=2).encode(),
                   "Update moderation rules", sha)
    log_action(api, moderator, "rules", "rules.json", json.dumps(rules))
