---
name: devlog-review
description: Review uploaded TDS Macro developer-mode logs (devlogs branch) and fix the macro from what they show. Use when the user says "check the devlogs", "review the logs", or runs /devlog-review.
---

# Review TDS Macro dev logs

The macro's developer mode uploads sessions to the `devlogs` branch of this repo:
`devlogs/<session>/<session>.zip` (events.jsonl, shots/, crops/, session.json, tuning.json, strats/)
and `devlogs/<session>/video/*.mp4`. Read `tds/devlog.py` for the event format.

## Steps

1. `git fetch origin devlogs`. List sessions on the branch. Skip any listed in `devlogs/REVIEWED.txt` on that branch.
   Also check the public community repo for shared debug logs: `git ls-remote https://github.com/noahp0582/tds-community-strats` then fetch `debug/<uploader id>/*.zip` (treat them like your own sessions; they were already scanned, scan them again with `tds/scanner.py` before opening).
2. For each new session, extract the zip into the scratchpad (never into the repo working tree). Leave videos on the branch unless step 4 needs them.
3. Summarize from `events.jsonl`:
   - `recovery` events: reason and `failed_phase`. Group repeats.
   - `find` events: templates that miss often, best scores just under `threshold`, `missing_template: true`.
   - `ocr` and `region_miss` / `region_suggestion`: text read vs expected.
   - `route_correction`: which routes needed help and by how much.
   - `phase` events: `prev_ms` vs timeouts; `step_end` durations; `step_failed`.
   - `error` events: read the tracebacks first, these are code bugs.
   - `tuning.json`: what the local auto-tuner already changed. Do not fight it.
4. Look at the evidence: open the `shots/` and `crops/` named in the events around each problem. For a problem the shots cannot explain, fetch only the matching video (`git show origin/devlogs:devlogs/<session>/video/<file> > scratchpad/clip.mp4`), extract frames near the event `ms` with OpenCV (the overlay stamps time, phase and line), and view them.
5. Fix on branch `claude/devlog-fixes` (create it from the repo's default branch if missing):
   - Logic bugs from tracebacks or wrong decisions.
   - Defaults in `tds/config.py` (timeouts, routes, regions) only when several sessions agree.
   - Detection code in `tds/lobby.py`, `tds/towers.py`, `tds/match.py` when a check is wrong.
   - Change only what the logs show. Each fix gets a test when it is logic.
6. Run `python -m pytest`. All tests must pass.
7. Commit with a message that cites the evidence (session, event ms, shot file) for each change. Push `claude/devlog-fixes`.
8. Append the reviewed session names to `devlogs/REVIEWED.txt` on the `devlogs` branch (a commit on that branch only) and push it.
9. Report to the user: what changed and why, and what they must do by hand (templates are images only they can capture: name the template and what to crop).

## Limits

- Never push to the default branch. Never force-push.
- Never read, print or commit `settings.json` or any token. Logs already have secrets removed; if one shows up, stop and tell the user.
- Never delete or rewrite logs on the `devlogs` branch, except appending to REVIEWED.txt.
- Do not copy code or images from Ultimate Macro (license). Logs are the user's own data.
