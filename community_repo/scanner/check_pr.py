"""Pull request safety check (scan.yml). Runs the main branch's scanner on the PR's files.

Usage: python check_pr.py <pr checkout> <name-status file> <banned.json from main>
Exit code 1 when anything is danger, so the check fails and the PR cannot be merged by accident.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import scan  # noqa: E402


def main(checkout, changes_file, banned_file):
    checkout = Path(checkout)
    banned = json.loads(Path(banned_file).read_text()) if Path(banned_file).exists() else {}
    report = scan.Report("pull request")
    for line in Path(changes_file).read_text().splitlines():
        status, _, name = line.partition("\t")
        name = name.split("\t")[-1]
        if not name:
            continue
        if not name.startswith(("community/", "debug/")):
            report.add(scan.DANGER, f"{name}: uploads may only add files under community/ or debug/")
            continue
        if status.startswith("D"):
            report.add(scan.DANGER, f"{name}: uploads may not delete files")
            continue
        path = checkout / name
        if name.endswith("/meta.json"):
            try:
                upload_id = json.loads(path.read_text()).get("upload_id")
            except ValueError:
                report.add(scan.DANGER, f"{name}: not valid JSON")
                continue
            if upload_id in banned.get("ids", {}):
                report.add(scan.DANGER, f"uploader ID {upload_id} is banned")
            continue
        sub, _ = scan.scan_file(path, antivirus_scan=False)
        report.extend(sub, f"{name}: ")
    print(report.text())
    return 1 if report.level == scan.DANGER else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
