# TDS community strats

Strats shared by players of the TDS Macro. Download and upload them from the macro's **Community** tab.

## Rules
- Text `.strat` files only, plus optional template PNGs (`templates/maps/`, `templates/modes/`, `templates/dj/`).
- No links, no scripts, no keys that leave the game (Windows key, Alt, Ctrl, Tab, Delete, `/` chat).
- Clicks must stay inside the game window.
- Be kind in comments. Links in comments are removed automatically.
- Moderators and auto-mod can remove uploads, comments, ratings and reports, and ban uploader IDs and GitHub accounts, without notice.

## Terms and license
- Uploading, rating, commenting, reporting or sharing debug logs means agreeing to [TERMS.md](TERMS.md). The macro shows them once before your first post.
- Strats and templates in `community/` are CC0 1.0: anyone may use them for anything. Details in [LICENSE](LICENSE).
- **Delete my uploads** in the macro's Community tab opens an issue titled `Delete my uploads <uploader id>`. Auto-mod removes `community/<id>/` and `debug/<id>/` when the issue author's GitHub account made those uploads; otherwise a moderator decides.

## How uploads are checked
1. The macro scans every file on the uploader's PC before upload and again on the downloader's PC before saving.
2. Every pull request runs the **scan** check with the scanner from `main` (never the uploader's copy). Anything dangerous fails the check.
3. **automod** closes dangerous pull requests, enforces a daily upload limit, hides uploads reported by several people, bans uploaders whose uploads keep failing, and removes comments with links or blocked words. Settings: `moderation/rules.json`. Every action is in `moderation/log.md`.
4. A moderator reviews anything automod did not merge.

## Comment filter
- `moderation/blocked_words.txt`: scam, account-theft and spam phrases (edit freely, whole words only).
- Profanity comes from the maintained [LDNOOBW list](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words) (English, CC BY 4.0), downloaded on each run.
- `moderation/blocked_words_learned.txt`: phrases auto-mod learned from removed comments (5+ removed comments from 3+ users, none kept; max 10 a day).
- `moderation/allowed_words.txt`: never blocked. Tower, map and mode names are always allowed.
- `moderation/learning.json`: phrase counts only, no comment text.

## Layout
- `community/<uploader id>/<name>/`: the strat, `meta.json` (with a SHA-256 of every file), optional `templates/`
- `debug/<uploader id>/`: dev logs people chose to share publicly so the developer can fix problems
- `moderation/`: `rules.json`, `banned.json`, `blocked_words.txt`, `log.md`

## For the owner: real account blocks
Auto-mod can block banned GitHub accounts for real. Create a fine-grained token: GitHub, Settings, Developer settings, Fine-grained tokens, **Repository access: Public repositories (read-only)**, **Account permissions: Block another user: Read and write**, nothing else. Add it to this repo as an Actions secret named `BLOCK_TOKEN` (Settings, Secrets and variables, Actions). Without it, banned users are still auto-removed from everything they post.
