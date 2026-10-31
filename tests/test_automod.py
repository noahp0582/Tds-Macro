import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from .fake_github import REPO, FakeGitHub

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "community_repo" / "scanner"))
import automod  # noqa: E402

STRAT = b"[Settings]\nmap=Crossroads\ndifficulty=Easy\n[DO NOT EDIT]\nwidth=1920\nheight=1080\n[Steps]\nSpawnTower(10, 10, 1, a)\n"
BAD = STRAT + b'Send("lwin", hold:=1)\n'


def upload_files(uid, strat=STRAT, name="x"):
    meta = {"upload_id": uid, "files": {f"{name}.strat": hashlib.sha256(strat).hexdigest()}}
    return {f"community/{uid}/{name}/{name}.strat": strat,
            f"community/{uid}/{name}/meta.json": json.dumps(meta).encode()}


def add_pr(gh, number, files, user="mallory"):
    gh.pulls.append({"number": number, "title": f"upload {number}", "user": user, "sha": f"s{number}",
                     "files": files, "state": "open"})


def run_pr(gh, number, rules=None):
    if rules is not None:
        gh.files["moderation/rules.json"] = json.dumps(rules).encode()
    payload = {"pull_request": {"number": number}, "repository": {"owner": {"login": "noahp0582"}}}
    return automod.run("pull_request_target", payload, REPO, "tok", http=gh)


def pull(gh, number):
    return next(p for p in gh.pulls if p["number"] == number)


def test_copies_match_the_macro():
    assert (ROOT / "community_repo/scanner/scan.py").read_text() == (ROOT / "tds/scanner.py").read_text()
    assert (ROOT / "community_repo/scanner/strat.py").read_text() == (ROOT / "tds/strat.py").read_text()


def test_danger_pr_is_closed_with_report():
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa", BAD))
    run_pr(gh, 1)
    assert pull(gh, 1)["state"] == "closed"
    assert "safety scan" in pull(gh, 1)["comments"][0]["body"]
    assert "close PR" in gh.files["moderation/log.md"].decode()


def test_auto_merge_trusted_only_by_default():
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa"))
    add_pr(gh, 2, upload_files("bbbbbbbbbbbb"))
    rules = {"trusted_ids": ["aaaaaaaaaaaa"]}
    run_pr(gh, 1, rules)
    run_pr(gh, 2, rules)
    assert pull(gh, 1)["state"] == "merged"
    assert pull(gh, 2)["state"] == "open" and "Waiting for a moderator" in pull(gh, 2)["comments"][0]["body"]


def test_auto_merge_all_and_off():
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa"))
    run_pr(gh, 1, {"auto_merge": "all"})
    assert pull(gh, 1)["state"] == "merged"
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa"))
    run_pr(gh, 1, {"auto_merge": "off", "trusted_ids": ["aaaaaaaaaaaa"]})
    assert pull(gh, 1)["state"] == "open"


def test_daily_limit():
    gh = FakeGitHub()
    for n in range(1, 7):
        add_pr(gh, n, upload_files("aaaaaaaaaaaa", name=f"x{n}"), user="spammer")
    run_pr(gh, 6)
    assert pull(gh, 6)["state"] == "closed" and "daily limit" in pull(gh, 6)["comments"][0]["body"]


def test_second_danger_bans_id_and_user_and_blocks():
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa", BAD, "one"))
    add_pr(gh, 2, upload_files("aaaaaaaaaaaa", BAD, "two"))
    payload = {"pull_request": {"number": 1}, "repository": {"owner": {"login": "noahp0582"}}}
    automod.run("pull_request_target", payload, REPO, "tok", block_token="blk", http=gh)
    banned = json.loads(gh.files["moderation/banned.json"])
    assert banned["ids"] == {} and banned["strikes"]["aaaaaaaaaaaa"] == 1
    payload["pull_request"]["number"] = 2
    automod.run("pull_request_target", payload, REPO, "tok", block_token="blk", http=gh)
    banned = json.loads(gh.files["moderation/banned.json"])
    assert "aaaaaaaaaaaa" in banned["ids"] and banned["users"]["mallory"]["blocked"] is True
    assert "mallory" in gh.blocks


def test_ban_without_block_token_skips_block():
    gh = FakeGitHub()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa", BAD, "one"))
    add_pr(gh, 2, upload_files("aaaaaaaaaaaa", BAD, "two"))
    run_pr(gh, 1)
    run_pr(gh, 2)
    banned = json.loads(gh.files["moderation/banned.json"])
    assert banned["users"]["mallory"]["blocked"] is False and not gh.blocks


def test_banned_user_content_removed():
    gh = FakeGitHub()
    gh.files["moderation/banned.json"] = json.dumps({"ids": {}, "users": {"mallory": {}}, "strikes": {}}).encode()
    add_pr(gh, 1, upload_files("aaaaaaaaaaaa"))
    run_pr(gh, 1)
    assert pull(gh, 1)["state"] == "closed"
    issue = gh.add_issue("x/y", user="mallory")
    automod.run("issues", {"issue": issue}, REPO, "tok", http=gh)
    assert issue["state"] == "closed"
    other = gh.add_issue("a/b")
    comment = gh.add_comment(other, "mallory", "hi")
    automod.run("issue_comment", {"action": "created", "issue": other, "comment": comment}, REPO, "tok", http=gh)
    assert comment not in other["comments"]


def test_comment_filter_and_owner_exempt():
    gh = FakeGitHub()
    gh.files["moderation/blocked_words.txt"] = b"# list\nbadword\n"
    issue = gh.add_issue("a/b")
    for body in ("go to https://scam.example", "you badword", "x" * 3000):
        comment = gh.add_comment(issue, "troll", body)
        automod.run("issue_comment", {"action": "created", "issue": issue, "comment": comment,
                                      "repository": {"owner": {"login": "noahp0582"}}}, REPO, "tok", http=gh)
        assert comment not in issue["comments"]
    owner = gh.add_comment(issue, "noahp0582", "see https://github.com")
    automod.run("issue_comment", {"action": "created", "issue": issue, "comment": owner,
                                  "repository": {"owner": {"login": "noahp0582"}}}, REPO, "tok", http=gh)
    assert owner in issue["comments"]


def test_three_distinct_reporters_hide_upload():
    gh = FakeGitHub()
    issue = gh.add_issue("aaaaaaaaaaaa/x")
    for user in ("u1", "u1", "u2", "u3"):
        comment = gh.add_comment(issue, user, "Report: spam")
        automod.run("issue_comment", {"action": "created", "issue": issue, "comment": comment}, REPO, "tok", http=gh)
        names = {label["name"] for label in issue["labels"]}
        if user == "u2":
            assert "hidden" not in names  # u1 twice counts once
    assert {"reported", "hidden"} <= {label["name"] for label in issue["labels"]}


def test_rules_change_thresholds():
    gh = FakeGitHub()
    gh.files["moderation/rules.json"] = json.dumps({"hide_after_reports": 1}).encode()
    issue = gh.add_issue("aaaaaaaaaaaa/x")
    comment = gh.add_comment(issue, "u1", "Report: broken")
    automod.run("issue_comment", {"action": "created", "issue": issue, "comment": comment}, REPO, "tok", http=gh)
    assert "hidden" in {label["name"] for label in issue["labels"]}


def test_pr_touching_workflows_is_danger():
    gh = FakeGitHub()
    add_pr(gh, 1, {**upload_files("aaaaaaaaaaaa"), ".github/workflows/scan.yml": b"evil"})
    run_pr(gh, 1)
    assert pull(gh, 1)["state"] == "closed"


def test_check_pr_script(tmp_path):
    pytest.importorskip("PIL")
    for rel, data in upload_files("aaaaaaaaaaaa").items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    changes = tmp_path / "changes.txt"
    changes.write_text("\n".join(f"A\t{rel}" for rel in upload_files("aaaaaaaaaaaa")))
    banned = tmp_path / "banned.json"
    banned.write_text('{"ids": {}}')
    script = ROOT / "community_repo/scanner/check_pr.py"
    ok = subprocess.run([sys.executable, str(script), str(tmp_path), str(changes), str(banned)], capture_output=True)
    assert ok.returncode == 0, ok.stdout
    banned.write_text('{"ids": {"aaaaaaaaaaaa": {}}}')
    assert subprocess.run([sys.executable, str(script), str(tmp_path), str(changes), str(banned)]).returncode == 1
    changes.write_text("A\t.github/workflows/scan.yml")
    assert subprocess.run([sys.executable, str(script), str(tmp_path), str(changes), str(tmp_path / "none.json")]).returncode == 1


# ---------------------------------------------------------------- delete my uploads

UID = "abcdef123456"


def delete_setup(requester="alice", authors=("alice",)):
    gh = FakeGitHub()
    gh.files.update(upload_files(UID))
    gh.files[f"debug/{UID}/session.zip"] = b"zip"
    gh.files["community/999999999999/y/y.strat"] = STRAT  # someone else's upload stays
    gh.authors = {f"community/{UID}": list(authors), f"debug/{UID}": list(authors)}
    issue = gh.add_issue(f"Delete my uploads {UID}", labels=(), user=requester)
    return gh, issue


def run_issue(gh, issue):
    automod.run("issues", {"issue": issue, "repository": {"owner": {"login": "noahp0582"}}}, REPO, "tok", http=gh)


def test_owner_deletes_all_their_uploads():
    gh, issue = delete_setup()
    run_issue(gh, issue)
    assert not any(UID in path for path in gh.files)
    assert "community/999999999999/y/y.strat" in gh.files
    assert issue["state"] == "closed" and "Removed 3 files" in issue["comments"][0]["body"]
    assert "delete uploads" in gh.files["moderation/log.md"].decode()


def test_stranger_cannot_delete_and_is_held():
    gh, issue = delete_setup(requester="mallory")
    run_issue(gh, issue)
    assert f"debug/{UID}/session.zip" in gh.files and issue["state"] == "open"
    assert "Waiting for a moderator" in issue["comments"][0]["body"]


def test_unknown_or_mixed_authors_are_held():
    gh, issue = delete_setup(authors=("alice", None))
    run_issue(gh, issue)
    assert f"debug/{UID}/session.zip" in gh.files and issue["state"] == "open"


def test_bad_uploader_id_refused():
    gh = FakeGitHub()
    issue = gh.add_issue("Delete my uploads ../moderation", labels=(), user="alice")
    run_issue(gh, issue)
    assert "12 characters" in issue["comments"][0]["body"]


def test_banned_owner_can_still_delete():
    gh, issue = delete_setup()
    gh.files["moderation/banned.json"] = json.dumps({"ids": {UID: {}}, "users": {"alice": {}}, "strikes": {}}).encode()
    run_issue(gh, issue)
    assert not any(UID in path for path in gh.files) and issue["state"] == "closed"
