import io
import json
import platform

import pytest

from tds import community, moderation, scanner
from tds.community import Api

from .fake_github import REPO, FakeGitHub

Image = pytest.importorskip("PIL.Image")

STRAT = b"""[Info]
title=Fast farm
author=bob
[Settings]
map=Crossroads
difficulty=Easy
[DO NOT EDIT]
width=1920
height=1080
[Steps]
SpawnTower(881, 364, 1, 1)
UpgradeTower(1)
"""


def png(color=(9, 9, 9)):
    out = io.BytesIO()
    Image.new("RGB", (12, 8), color).save(out, format="PNG")
    return out.getvalue()


def add_upload(gh, uid="abc123abc123", name="fast", strat=STRAT, extra=None, user="bob"):
    files = {f"{name}.strat": strat, **(extra or {})}
    meta = {"upload_id": uid, "github_user": user, "title": name, "map": "Crossroads", "mode": "Easy",
            "files": {rel: community.sha256(data) for rel, data in files.items()}}
    for rel, data in files.items():
        gh.files[f"community/{uid}/{name}/{rel}"] = data
    gh.files[f"community/{uid}/{name}/meta.json"] = json.dumps(meta).encode()
    return f"{uid}/{name}"


# ---------------------------------------------------------------- upload id

def test_upload_id_is_stable_and_anonymous():
    first, second = community.upload_id(), community.upload_id()
    assert first == second and len(first) == 12 and int(first, 16) >= 0
    assert platform.node() not in first


# ---------------------------------------------------------------- list and download

def test_list_hides_banned_and_hidden():
    gh = FakeGitHub()
    add_upload(gh, "aaaaaaaaaaaa", "one")
    add_upload(gh, "bbbbbbbbbbbb", "two")
    add_upload(gh, "cccccccccccc", "three")
    gh.files["moderation/banned.json"] = json.dumps({"ids": {"bbbbbbbbbbbb": {}}, "users": {}}).encode()
    gh.add_issue("cccccccccccc/three", labels=("strat", "hidden"))
    names = [u["name"] for u in community.list_uploads(Api(REPO, http=gh))]
    assert names == ["one"]


def test_download_clean_saves_strat_and_template(tmp_path):
    gh = FakeGitHub()
    add_upload(gh, extra={"templates/maps/Crossroads.png": png()})
    upload = community.list_uploads(Api(REPO, http=gh))[0]
    status, report, _ = community.download(Api(REPO, http=gh), upload, tmp_path / "strats", tmp_path / "templates",
                                           antivirus_scan=False)
    assert status == "saved", report.text()
    assert (tmp_path / "strats" / "community" / "fast.strat").read_bytes() == STRAT
    assert (tmp_path / "templates" / "maps" / "Crossroads.png").exists()


def test_download_danger_is_quarantined(tmp_path):
    gh = FakeGitHub()
    add_upload(gh, strat=STRAT.replace(b"UpgradeTower(1)", b'Send("lwin", hold:=10)'))
    upload = community.list_uploads(Api(REPO, http=gh))[0]
    status, report, _ = community.download(Api(REPO, http=gh), upload, tmp_path, tmp_path / "t", antivirus_scan=False)
    assert status == "quarantined"
    assert list((tmp_path / "quarantine").glob("*.blocked")) and list((tmp_path / "quarantine").glob("*.report.txt"))
    assert not (tmp_path / "community").exists()


def test_download_tampered_file_is_danger(tmp_path):
    gh = FakeGitHub()
    key = add_upload(gh)
    gh.files[f"community/{key}/fast.strat"] = STRAT + b"Sleep(1)\n"
    upload = community.list_uploads(Api(REPO, http=gh))[0]
    status, report, _ = community.download(Api(REPO, http=gh), upload, tmp_path, tmp_path / "t", antivirus_scan=False)
    assert status == "quarantined" and "checksum" in report.text()


def test_download_warning_asks(tmp_path):
    gh = FakeGitHub()
    add_upload(gh, strat=STRAT.replace(b"author=bob", b"author=see https://x.example"))
    upload = community.list_uploads(Api(REPO, http=gh))[0]
    status, _, files = community.download(Api(REPO, http=gh), upload, tmp_path, tmp_path / "t", antivirus_scan=False)
    assert status == "ask" and not (tmp_path / "community").exists()
    community.save_upload(upload, files, tmp_path, tmp_path / "t")
    assert (tmp_path / "community" / "fast.strat").exists()


# ---------------------------------------------------------------- upload

def make_local(tmp_path, strat=STRAT):
    path = tmp_path / "Fast farm.strat"
    path.write_bytes(strat)
    templates = tmp_path / "templates"
    (templates / "maps").mkdir(parents=True)
    (templates / "maps" / "Crossroads.png").write_bytes(png())
    return path, templates


def test_upload_with_push_puts_files(tmp_path):
    path, templates = make_local(tmp_path)
    report, name, package = community.prepare_upload(path, [templates / "maps" / "Crossroads.png"], templates,
                                                     "abc123abc123", antivirus_scan=False)
    assert report.level == scanner.CLEAN and name == "Fast_farm"
    meta = json.loads(package["meta.json"])
    assert meta["map"] == "Crossroads" and set(meta["files"]) == {"Fast_farm.strat", "templates/maps/Crossroads.png"}
    gh = FakeGitHub(push=True)
    result = community.publish(Api(REPO, "tok", http=gh), "community/abc123abc123/Fast_farm", package, tmp_path / "stage")
    assert result[0] == "uploaded"
    assert "community/abc123abc123/Fast_farm/templates/maps/Crossroads.png" in gh.files


def test_upload_without_push_stages_and_opens_browser(tmp_path):
    path, templates = make_local(tmp_path)
    _, name, package = community.prepare_upload(path, [], templates, "abc123abc123", antivirus_scan=False)
    opened = []
    result = community.publish(Api(REPO, "", http=FakeGitHub(push=False)), f"community/abc123abc123/{name}",
                               package, tmp_path / "stage", open_browser=opened.append)
    assert result[0] == "browser" and opened == [result[1]]
    assert "/upload/main/community/abc123abc123/Fast_farm" in result[1]
    assert (result[2] / "meta.json").exists() and (result[2] / "Fast_farm.strat").exists()


def test_danger_upload_refused(tmp_path):
    path, templates = make_local(tmp_path, STRAT + b'Send("/", hold:=1)\n')
    report, _, _ = community.prepare_upload(path, [], templates, "abc123abc123", antivirus_scan=False)
    assert report.level == scanner.DANGER


def test_share_debug_publishes_zip(tmp_path):
    session = tmp_path / "20260101-000000"
    (session / "shots").mkdir(parents=True)
    (session / "events.jsonl").write_text("{}")
    (session / "shots" / "0001-a.png").write_bytes(png())
    gh = FakeGitHub(push=True)
    report, result = community.share_debug(Api(REPO, "tok", http=gh), session, "abc123abc123", tmp_path / "stage",
                                           antivirus_scan=False)
    assert report.level == scanner.CLEAN and result[0] == "uploaded"
    assert "debug/abc123abc123/20260101-000000.zip" in gh.files


# ---------------------------------------------------------------- feedback

def test_ratings_latest_per_user_and_guards():
    gh = FakeGitHub(users_age={"newbie": "2099-01-01T00:00:00Z"})
    issue = gh.add_issue("abc123abc123/fast")
    gh.add_comment(issue, "carol", "Rating: 2/5")
    gh.add_comment(issue, "carol", "Rating: 4/5 changed my mind")
    gh.add_comment(issue, "dave", "Rating: 5/5")
    gh.add_comment(issue, "bob", "Rating: 5/5")        # the uploader
    gh.add_comment(issue, "newbie", "Rating: 1/5")     # brand new account
    gh.add_comment(issue, "erin", "nice <b>strat</b>")
    feedback = community.get_feedback(Api(REPO, http=gh), issue, uploader="bob")
    assert feedback["average"] == 4.5 and feedback["ratings"] == 2
    assert feedback["comments"][-1]["body"] == "nice <b>strat</b>"  # shown as plain text by the GUI


def test_feedback_without_token_returns_browser_url():
    result = community.rate(Api(REPO, "", http=FakeGitHub()), "abc123abc123/fast", 4, "good")
    assert result[0] == "browser" and "issues/new" in result[1] and "Rating" in result[1]


def test_report_creates_issue_with_label():
    gh = FakeGitHub()
    status, issue = community.report_upload(Api(REPO, "tok", http=gh), "abc123abc123/fast", "spam")
    assert status == "posted"
    assert {"strat", "reported"} <= {l["name"] for l in gh.issues[0]["labels"]}


# ---------------------------------------------------------------- moderation

def pr(gh, number, files, user="mallory", ci="success"):
    gh.pulls.append({"number": number, "title": f"upload {number}", "user": user, "sha": f"sha{number}",
                     "files": files, "state": "open", "ci": ci})


def meta_for(uid, files):
    return json.dumps({"upload_id": uid, "files": {k: community.sha256(v) for k, v in files.items()}}).encode()


def test_review_queue_and_merge_rules():
    gh = FakeGitHub()
    good = {"community/aaaaaaaaaaaa/x/x.strat": STRAT}
    bad = {"community/bbbbbbbbbbbb/y/y.strat": STRAT + b'Send("lwin", hold:=1)\n'}
    pr(gh, 1, {**good, "community/aaaaaaaaaaaa/x/meta.json": meta_for("aaaaaaaaaaaa", {})})
    pr(gh, 2, {**bad, "community/bbbbbbbbbbbb/y/meta.json": meta_for("bbbbbbbbbbbb", {})})
    api = Api(REPO, "tok", http=gh)
    queue = {item["number"]: item for item in moderation.review_queue(api)}
    assert queue[1]["report"].level == scanner.CLEAN and queue[1]["upload_id"] == "aaaaaaaaaaaa"
    moderation.merge_pr(api, queue[1], "me")
    assert "community/aaaaaaaaaaaa/x/x.strat" in gh.files
    with pytest.raises(ValueError):
        moderation.merge_pr(api, queue[2], "me")
    moderation.close_pr(api, 2, "fishy keys", "me")
    assert gh.pulls[1]["state"] == "closed"
    log = gh.files["moderation/log.md"].decode()
    assert "merge" in log and "reject" in log and "fishy keys" in log


def test_remove_upload_deletes_every_file():
    gh = FakeGitHub()
    key = add_upload(gh, extra={"templates/a.png": png()})
    issue = gh.add_issue(key)
    removed = moderation.remove_upload(Api(REPO, "tok", http=gh), key, "stolen", "me", issue)
    assert removed == 3 and not any(p.startswith(f"community/{key}") for p in gh.files)
    assert issue["state"] == "closed"


def test_ban_hides_uploads_and_blocks_for_real(tmp_path):
    gh = FakeGitHub()
    add_upload(gh, "aaaaaaaaaaaa", "one", user="mallory")
    api = Api(REPO, "tok", http=gh)
    entry = moderation.ban(api, "users", "mallory", "malware", "me", block_token="blocktok")
    assert entry["blocked"] and "mallory" in gh.blocks
    assert community.list_uploads(api) == []
    assert moderation.unban(api, "users", "mallory", "me", block_token="blocktok")
    assert "mallory" not in gh.blocks
    moderation.ban(api, "ids", "aaaaaaaaaaaa", "spam", "me")
    assert community.list_uploads(api) == []


def test_pending_blocks_applied_by_app():
    gh = FakeGitHub()
    gh.files["moderation/banned.json"] = json.dumps({"ids": {}, "users": {"mallory": {"blocked": False}}}).encode()
    api = Api(REPO, "tok", http=gh)
    assert moderation.apply_pending_blocks(api, "") == []
    assert moderation.apply_pending_blocks(api, "blocktok") == ["mallory"]
    assert json.loads(gh.files["moderation/banned.json"])["users"]["mallory"]["blocked"] is True


def test_no_push_means_no_moderation():
    assert not moderation.can_moderate(Api(REPO, "tok", http=FakeGitHub(push=False)))
    assert not moderation.can_moderate(Api(REPO, "", http=FakeGitHub(push=True)))


def test_rules_round_trip():
    gh = FakeGitHub()
    api = Api(REPO, "tok", http=gh)
    assert moderation.get_rules(api)["hide_after_reports"] == 3
    moderation.save_rules(api, {"hide_after_reports": 5}, "me")
    assert moderation.get_rules(api)["hide_after_reports"] == 5


def test_terms_copy_matches_and_covers_the_basics():
    from pathlib import Path

    copy = Path(__file__).resolve().parent.parent / "community_repo" / "TERMS.md"
    assert copy.read_text() == community.TERMS
    for phrase in ("not affiliated with Roblox", "CC0 1.0", "Roblox username, chat", "Delete my uploads"):
        assert phrase in community.TERMS


def test_request_delete():
    gh = FakeGitHub()
    kind, issue = community.request_delete(Api(REPO, "tok", gh), "abcdef123456")
    assert kind == "posted" and issue["title"] == "Delete my uploads abcdef123456"
    kind, url = community.request_delete(Api(REPO, "", gh), "abcdef123456")
    assert kind == "browser" and "Delete+my+uploads+abcdef123456" in url
