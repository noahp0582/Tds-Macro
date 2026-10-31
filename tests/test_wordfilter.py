import json
from pathlib import Path

import pytest

from tds import moderation, wordfilter
from tds.community import Api

from .fake_github import REPO, FakeGitHub
from .test_automod import automod

ROOT = Path(__file__).resolve().parent.parent
WORDS = ROOT / "community_repo/moderation/blocked_words.txt"


def comment_event(gh, issue, user, body):
    comment = gh.add_comment(issue, user, body)
    automod.run("issue_comment", {"action": "created", "issue": issue, "comment": comment,
                                  "repository": {"owner": {"login": "noahp0582"}}}, REPO, "tok", http=gh)
    return comment


def repo_with_words(words="", allowed=""):
    gh = FakeGitHub()
    gh.files["moderation/blocked_words.txt"] = words.encode()
    gh.files["moderation/allowed_words.txt"] = allowed.encode()
    return gh


# ---------------------------------------------------------------- generated list

def test_generated_list_is_clean():
    lines = [line.strip() for line in WORDS.read_text().splitlines() if line.strip() and not line.startswith("#")]
    assert len(lines) == len(set(lines)) >= 60
    assert all(line == line.lower() for line in lines)
    assert wordfilter.parse_list(WORDS.read_text()) == lines


def test_generated_list_blocks_scams_not_tds_talk():
    pattern = wordfilter.compile_filter(wordfilter.parse_list(WORDS.read_text()))
    for scam in ("get FREE ROBUX here", "send me your cookie pls", "paste this in console", "dm me on   discord"):
        assert pattern.search(scam), scam
    for normal in ("molten with minigunner and commander", "trade the scout for a ranger", "nice farm strat",
                   "the cookie map is fun", "I beam my towers at wave 30? no wait"):
        assert not pattern.search(normal), normal


# ---------------------------------------------------------------- matching

def test_whole_word_matching():
    gh = repo_with_words("ass\n")
    issue = gh.add_issue("a/b")
    bad = comment_event(gh, issue, "troll", "you ass")
    good = comment_event(gh, issue, "kid", "this class of Assassin tower is good")
    assert bad not in issue["comments"] and good in issue["comments"]


def test_remote_list_used_and_optional():
    gh = repo_with_words()
    gh.remote_words = "nastyword\n"
    issue = gh.add_issue("a/b")
    assert comment_event(gh, issue, "troll", "a nastyword here") not in issue["comments"]
    gh.remote_words = None  # download fails: local list still works
    gh.files["moderation/blocked_words.txt"] = b"free robux\n"
    assert comment_event(gh, issue, "troll", "free robux now") not in issue["comments"]


def test_allowed_overrides_blocked():
    gh = repo_with_words("noob\n", allowed="noob\n")
    issue = gh.add_issue("a/b")
    assert comment_event(gh, issue, "kid", "noob strat lol") in issue["comments"]


# ---------------------------------------------------------------- learning (pure)

def test_phrases_skip_short_common_numbers_and_tds_terms():
    found = wordfilter.phrases("Get the best molten minigunner 2024 robux cheapgems deal at site")
    assert "cheapgems" in found and "cheapgems deal" in found
    assert not {"the", "best", "molten", "minigunner", "2024", "get", "at"} & found


def test_classify_levels():
    learning = {}
    for i, user in enumerate(["a", "b", "c", "a", "b"]):
        wordfilter.record_bad(learning, "visit cheapgems shop", user)
    assert ("cheapgems", learning["cheapgems"], "block") in wordfilter.classify(learning)
    learning["cheapgems"]["good"] = 1
    levels = {phrase: level for phrase, _, level in wordfilter.classify(learning)}
    assert levels["cheapgems"] == "suggest"
    single = {}
    for _ in range(6):
        wordfilter.record_bad(single, "spamword", "onlyme")
    assert wordfilter.classify(single) == []  # one user is not enough


def test_record_skips_blocked_and_allowed():
    learning = {}
    wordfilter.record_bad(learning, "scammy thing freebies", "a", wordfilter.compile_filter(["scammy"]), {"freebies"})
    assert "scammy" not in learning and "freebies" not in learning


# ---------------------------------------------------------------- learning (auto-mod)

def test_auto_learn_blocks_after_evidence_and_logs():
    gh = repo_with_words()
    gh.files["moderation/banned.json"] = json.dumps({"ids": {}, "users": {u: {} for u in "abc"}, "strikes": {}}).encode()
    issue = gh.add_issue("x/y")
    for user in ["a", "b", "c", "a", "b"]:
        comment_event(gh, issue, user, "cheapgems giveaway")
    learned = gh.files["moderation/blocked_words_learned.txt"].decode()
    assert "cheapgems" in learned and "cheapgems giveaway" in learned
    assert "learn" in gh.files["moderation/log.md"].decode()
    stored = json.loads(gh.files["moderation/learning.json"])
    for phrase, entry in stored["phrases"].items():  # counts only, never comment text
        assert len(phrase.split()) <= 3 and set(entry) == {"bad", "good", "users"}
    fresh = gh.add_issue("z/w")
    assert comment_event(gh, fresh, "newbie", "anyone got cheapgems?") not in fresh["comments"]


def test_kept_comments_turn_block_into_suggestion():
    gh = repo_with_words()
    issue = gh.add_issue("x/y")
    gh.add_comment(issue, "honest", "cheapgems is a funny name")  # old and still up = good example
    learning = {"phrases": {"cheapgems": {"bad": 6, "good": 0, "users": ["a", "b", "c"]}}, "daily": {}}
    gh.files["moderation/learning.json"] = json.dumps(learning).encode()
    automod.run("schedule", {}, REPO, "tok", http=gh)
    assert "cheapgems" not in gh.files.get("moderation/blocked_words_learned.txt", b"").decode()
    level = wordfilter.classify(json.loads(gh.files["moderation/learning.json"])["phrases"])
    assert level and level[0][2] == "suggest"


def test_daily_learning_cap():
    gh = repo_with_words()
    gh.files["moderation/rules.json"] = json.dumps({"learn_max_per_day": 2}).encode()
    phrases = {f"spamword{c}": {"bad": 9, "good": 0, "users": ["a", "b", "c"]} for c in "abcd"}
    gh.files["moderation/learning.json"] = json.dumps({"phrases": phrases, "daily": {}}).encode()
    automod.run("schedule", {}, REPO, "tok", http=gh)
    learned = wordfilter.parse_list(gh.files["moderation/blocked_words_learned.txt"].decode())
    assert len(learned) == 2


def test_learning_can_be_turned_off():
    gh = repo_with_words()
    gh.files["moderation/rules.json"] = json.dumps({"learn": False}).encode()
    gh.files["moderation/banned.json"] = json.dumps({"ids": {}, "users": {"a": {}}, "strikes": {}}).encode()
    issue = gh.add_issue("x/y")
    comment_event(gh, issue, "a", "cheapgems giveaway")
    assert "moderation/learning.json" not in gh.files


# ---------------------------------------------------------------- moderation tab functions

def test_moderation_learned_words_accept_reject():
    gh = repo_with_words()
    phrases = {"cheapgems": {"bad": 4, "good": 0, "users": ["a", "b"]},
               "spamword": {"bad": 4, "good": 0, "users": ["a", "b"]}}
    gh.files["moderation/learning.json"] = json.dumps({"phrases": phrases, "daily": {}}).encode()
    gh.files["moderation/blocked_words_learned.txt"] = b"# learned\nbadlearn\n"
    api = Api(REPO, "tok", http=gh)
    words = moderation.learned_words(api)
    assert {p for p, _, _ in words["suggested"]} == {"cheapgems", "spamword"}
    assert [p for p, _ in words["blocked"]] == ["badlearn"]
    moderation.accept_word(api, "cheapgems", "me")
    assert "cheapgems" in gh.files["moderation/blocked_words.txt"].decode()
    moderation.reject_word(api, "spamword", "me")
    moderation.undo_learned(api, "badlearn", "me")
    allowed = wordfilter.parse_list(gh.files["moderation/allowed_words.txt"].decode())
    assert {"spamword", "badlearn"} <= set(allowed)
    assert "badlearn" not in gh.files["moderation/blocked_words_learned.txt"].decode()
    assert moderation.learned_words(api) == {"suggested": [], "blocked": []}


def test_moderator_delete_counts_as_bad_example():
    gh = repo_with_words()
    issue = gh.add_issue("x/y")
    c = gh.add_comment(issue, "scammer", "cheapgems giveaway")
    moderation.delete_comment(Api(REPO, "tok", http=gh), {"id": c["id"], "body": c["body"], "user": "scammer"}, "me")
    assert c not in issue["comments"]
    phrases = json.loads(gh.files["moderation/learning.json"])["phrases"]
    assert phrases["cheapgems"]["users"] == ["scammer"]


def test_copy_matches():
    assert (ROOT / "community_repo/scanner/wordfilter.py").read_text() == (ROOT / "tds/wordfilter.py").read_text()


@pytest.mark.parametrize("word", ["molten", "minigunner", "crossroads"])
def test_tds_terms_never_learned(word):
    learning = {}
    for user in "abcdef":
        wordfilter.record_bad(learning, f"{word} {word}", user)
    assert word not in learning


def test_tds_terms_never_blocked_even_if_listed():
    pattern = wordfilter.compile_filter(["hardcore", "badword"])
    assert not pattern.search("molten then hardcore")
    assert pattern.search("badword")
