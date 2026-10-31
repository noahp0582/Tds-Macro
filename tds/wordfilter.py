"""Comment word filter and auto-learning, shared by the macro (moderation) and the community
repo's auto-mod (copied there as scanner/wordfilter.py).

Matching is whole-word: "ass" blocks "you ass" but not "class" or "Assassin".
Learning keeps counts only (no comment text): for each 1-3 word phrase, how many removed
("bad") and kept ("good") comments contain it, and which users wrote the bad ones.
"""

import re

LDNOOBW_URL = "https://raw.githubusercontent.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words/master/en"
STOPWORDS = {
    "about", "after", "again", "also", "been", "before", "being", "best", "both", "came", "come", "could", "does",
    "doing", "done", "each", "even", "from", "gets", "give", "good", "great", "have", "here", "into", "just",
    "keep", "know", "like", "made", "make", "many", "more", "most", "much", "must", "need", "nice", "only",
    "other", "over", "really", "same", "should", "some", "such", "sure", "take", "than", "thank", "thanks",
    "that", "their", "them", "then", "there", "these", "they", "thing", "this", "those", "time", "very", "want",
    "well", "were", "what", "when", "where", "which", "while", "will", "with", "work", "works", "would", "your",
    "yours", "yeah", "please", "strat", "strats", "macro", "wave", "waves", "game", "games", "play", "played",
    "playing", "upload", "rating", "report", "still", "first", "last", "every", "never", "always", "because",
}
# Tower, map and mode names (and common TDS talk) are never learned as bad words.
TDS_TERMS = {
    "scout", "sniper", "paintballer", "demoman", "soldier", "freezer", "hunter", "medic", "pyromancer", "ace",
    "pilot", "militant", "shotgunner", "rocketeer", "military", "base", "farm", "minigunner", "ranger", "commander",
    "electroshocker", "crook", "boss", "turret", "mortar", "golden", "dj", "booth", "warden", "cowboy", "accelerator",
    "engineer", "brawler", "necromancer", "gladiator", "harvester", "toxic", "gunner", "lifestealer", "trapper",
    "elf", "camp", "hacker", "enforcer", "swarmer", "mecha", "executioner", "frost", "blaster", "jester",
    "biologist", "cryomancer", "commando", "slasher", "spotlight", "tech", "archer", "hologram", "caravan",
    "easy", "casual", "intermediate", "molten", "fallen", "hardcore", "voidcore", "frost", "badlands",
    "crossroads", "polluted", "wasteland", "retro", "stained", "temple", "wretched", "front", "dead", "ahead",
    "grass", "isle", "crystal", "cave", "pizza", "party", "rocket", "arena", "simplicity", "cataclysm",
    "summer", "castle", "nether", "night", "solar", "tower", "towers", "upgrade", "upgrades", "place", "placement",
    "money", "cash", "coins", "gems", "exp", "farm", "farming", "skip", "path", "target", "ability", "abilities",
}
WORD = re.compile(r"[a-z][a-z']*")


def parse_list(text):
    """Word-list file -> lowercase entries, without blanks, comments and duplicates (order kept)."""
    seen, out = set(), []
    for line in (text or "").splitlines():
        entry = line.strip().lower()
        if entry and not entry.startswith("#") and entry not in seen:
            seen.add(entry)
            out.append(entry)
    return out


def compile_filter(words, allowed=()):
    """One case-insensitive regex for all entries, whole words or phrases only. None when empty.
    TDS terms are always allowed (the profanity list includes "hardcore", a TDS mode)."""
    allowed = set(allowed) | TDS_TERMS
    parts = []
    for entry in sorted(set(words) - allowed, key=len, reverse=True):
        start = r"(?<!\w)" if entry[0].isalnum() else ""
        end = r"(?!\w)" if entry[-1].isalnum() else ""
        parts.append(start + re.escape(entry).replace(r"\ ", r"\s+") + end)
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


def phrases(text, ignore=()):
    """Candidate 1-3 word phrases in a comment. Every word must be 4+ letters (letters only),
    not a common word, not a TDS term and not in ignore."""
    skip = STOPWORDS | TDS_TERMS | set(ignore)
    words = WORD.findall((text or "").lower())
    found = set()
    for size in (1, 2, 3):
        for i in range(len(words) - size + 1):
            gram = words[i:i + size]
            if all(len(w) >= 4 and w.isalpha() and w not in skip for w in gram):
                found.add(" ".join(gram))
    return found


def record_bad(learning, text, user, blocked=None, allowed=()):
    """Count a removed comment. Phrases already blocked or allowed are not counted."""
    for phrase in phrases(text, allowed):
        if blocked is not None and blocked.search(phrase):
            continue
        entry = learning.setdefault(phrase, {"bad": 0, "good": 0, "users": []})
        entry["bad"] += 1
        if user and user not in entry["users"]:
            entry["users"].append(user)
    return learning


def recount_good(learning, kept_texts):
    """Set each known phrase's good count from the comments that are still up (recomputed, never added up)."""
    kept = [phrases(text) for text in kept_texts]
    for phrase, entry in learning.items():
        entry["good"] = sum(1 for found in kept if phrase in found)
    return learning


DEFAULT_RULES = {"learn": True, "learn_suggest_min": 3, "learn_suggest_users": 2,
                 "learn_block_min": 5, "learn_block_users": 3, "learn_max_per_day": 10}


def classify(learning, rules=None, already=()):
    """[(phrase, entry, 'block' | 'suggest')], strongest evidence first."""
    rules = {**DEFAULT_RULES, **(rules or {})}
    out = []
    for phrase, entry in learning.items():
        if phrase in already:
            continue
        users = len(entry["users"])
        if entry["bad"] >= rules["learn_block_min"] and users >= rules["learn_block_users"] and entry["good"] == 0:
            out.append((phrase, entry, "block"))
        elif entry["bad"] >= rules["learn_suggest_min"] and users >= rules["learn_suggest_users"] and entry["good"] <= 1:
            out.append((phrase, entry, "suggest"))
    return sorted(out, key=lambda item: (item[2] != "block", -item[1]["bad"], item[0]))


def forget(learning, phrase):
    learning.pop(phrase, None)
    return learning
