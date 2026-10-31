"""Safety scanner for community uploads: strat files, images and debug zips.

Every finding is "danger" (blocked, quarantined) or "warning" (shown, the user decides).
The macro never runs strat text as code; it only parses known commands. The scanner still
blocks anything that does not look like a plain strat, because people open these files in
other tools too, and because a strat can press keys and click on screen.

This file is also copied into the community repo (scanner/scan.py) for its pull request check,
so it imports strat.py either as part of the tds package or as a plain module.
"""

import io
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

try:
    from .strat import StratError, parse, unknown_tower_refs
except ImportError:  # running as scanner/scan.py in the community repo
    from strat import StratError, parse, unknown_tower_refs

DANGER, WARNING, CLEAN = "danger", "warning", "clean"
STRAT_MAX = 5 * 1024 * 1024
STRAT_BIG = 1024 * 1024
IMAGE_MAX = 20 * 1024 * 1024
IMAGE_MAX_SIDE = 8000
ZIP_MAX_TOTAL = 200 * 1024 * 1024
ZIP_MAX_RATIO = 100
STRAT_EXTS = (".strat", ".txt")
IMAGE_EXTS = (".png", ".jpg", ".jpeg")

SIGNATURES = {
    b"MZ": "Windows program (EXE/DLL)",
    b"\x7fELF": "Linux program",
    b"PK\x03\x04": "ZIP archive",
    b"Rar!": "RAR archive",
    b"7z\xbc\xaf\x27\x1c": "7-Zip archive",
    b"%PDF": "PDF document",
    b"#!": "script (shebang)",
    b"\xca\xfe\xba\xbe": "Java or macOS program",
    b"\xd0\xcf\x11\xe0": "Office document",
}
PNG_SIG = b"\x89PNG\r\n\x1a\n"
JPEG_SIG = b"\xff\xd8\xff"
CODE_PATTERNS = [
    "powershell", "cmd.exe", "cmd /c", "wscript", "cscript", "mshta", "rundll32", "regsvr32", "certutil",
    "bitsadmin", "curl ", "wget ", "invoke-", "dllcall", "comobj", "runwait", "run(", "filedelete",
    "regwrite", "urldownloadtofile", "#include", "<script", "os.system", "subprocess", "exec(", "eval(",
    "__import__", "start-process", "schtasks", "reg add", "vbscript", "javascript:",
]
BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")
LINK = re.compile(r"https?://|www\.|discord\.gg|bit\.ly", re.IGNORECASE)
HIDDEN_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
DANGER_KEYS = {"lwin", "rwin", "win", "alt", "lalt", "ralt", "ctrl", "lctrl", "rctrl", "control", "delete",
               "del", "tab", "printscreen", "prtsc", "printscrn", "apps", "appskey", "/", "sleep", "browser_back"}
WARN_KEYS = {"enter", "return", "esc", "escape"}
COORD_ARGS = {"SpawnTower": (0, 1), "Click": (0, 1), "CloneTower": (1, 2),
              "BrawlerReposition": (1, 2), "EnforcerReposition": (2, 3)}
ZIP_ALLOWED = re.compile(r"^(events\.jsonl|session\.json|tuning\.json|strats/[^/]+\.(strat|txt)"
                         r"|(shots|crops)/[^/]+\.(png|jpe?g))$", re.IGNORECASE)
DEFENDER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"


@dataclass
class Finding:
    level: str
    message: str
    line: int = None

    def __str__(self):
        where = f"line {self.line}: " if self.line else ""
        return f"[{self.level.upper()}] {where}{self.message}"


@dataclass
class Report:
    name: str
    findings: list = field(default_factory=list)

    @property
    def level(self):
        levels = {f.level for f in self.findings}
        return DANGER if DANGER in levels else WARNING if WARNING in levels else CLEAN

    def add(self, level, message, line=None):
        self.findings.append(Finding(level, message, line))

    def extend(self, other, prefix=""):
        for f in other.findings:
            self.findings.append(Finding(f.level, f"{prefix}{f.message}", f.line))

    def text(self):
        lines = [f"Scan report for {self.name}: {self.level.upper()}"]
        lines += [str(f) for f in self.findings] or ["No problems found."]
        return "\n".join(lines)


# ---------------------------------------------------------------- antivirus

def antivirus(data, suffix, report, enabled=True):
    """Windows Defender scan of the bytes. Not available -> warning, never a silent pass."""
    if not enabled:
        return
    if sys.platform != "win32" or not DEFENDER.exists():
        report.add(WARNING, "antivirus scan not available on this computer")
        return
    folder = tempfile.mkdtemp(prefix="tds-scan-")
    path = Path(folder) / f"upload{suffix}"
    try:
        path.write_bytes(data)
        result = subprocess.run([str(DEFENDER), "-Scan", "-ScanType", "3", "-File", str(path),
                                 "-DisableRemediation"], capture_output=True, text=True, timeout=120)
        if result.returncode == 2:
            report.add(DANGER, "Windows Defender found a threat")
        elif result.returncode != 0:
            report.add(WARNING, f"Windows Defender scan did not finish (code {result.returncode})")
    except (OSError, subprocess.SubprocessError) as err:
        report.add(WARNING, f"Windows Defender scan failed: {err}")
    finally:
        path.unlink(missing_ok=True)
        os.rmdir(folder)


# ---------------------------------------------------------------- strats

def _signature(data):
    for magic, what in SIGNATURES.items():
        if data.startswith(magic):
            return what
    return None


def _decode(data, report):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif b"\x00" in data[:400] and data[1:400:2].count(0) > len(data[1:400:2]) * 0.8:
        encoding = "utf-16-le"
    else:
        encoding = "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        report.add(DANGER, "not a text file (cannot be read as UTF-8 or UTF-16)")
        return None
    if "\x00" in text:
        report.add(DANGER, "contains NUL bytes (binary data inside a text file)")
        return None
    control = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\r\n")
    if text and control / len(text) > 0.01:
        report.add(DANGER, f"{control} control characters (binary data inside a text file)")
        return None
    return text


def _check_steps(strat, report):
    width, height = strat.size
    if len(strat.steps) > 5000:
        report.add(WARNING, f"{len(strat.steps)} steps is unusually many")
    for step in strat.steps:
        if step.name == "Send":
            key, hold = step.args[0].lower().strip(), step.args[1]
            if key in DANGER_KEYS or re.match(r"^[#!^+]", key):
                report.add(DANGER, f"Send({key!r}) presses a key that can leave the game or act on your PC/account", step.line)
            elif key in WARN_KEYS:
                report.add(WARNING, f"Send({key!r}) is unusual in a strat", step.line)
            if hold > 60_000:
                report.add(WARNING, f"holds a key for {hold // 1000}s", step.line)
        elif step.name == "Sleep" and step.args[0] > 600_000:
            report.add(WARNING, f"sleeps for {step.args[0] // 60000} minutes", step.line)
        if step.name in COORD_ARGS:
            xi, yi = COORD_ARGS[step.name]
            x, y = step.args[xi], step.args[yi]
            if not (0 <= x <= width and 0 <= y <= height):
                report.add(DANGER, f"clicks at {x},{y}, outside the {width}x{height} game window (would hit other apps)", step.line)
    for problem in unknown_tower_refs(strat):
        report.add(WARNING, problem)


def scan_strat(data, name, antivirus_scan=True):
    report = Report(name)
    if not name.lower().endswith(STRAT_EXTS):
        report.add(DANGER, "not a .strat or .txt file")
    if len(data) > STRAT_MAX:
        report.add(DANGER, f"{len(data) // 1024} KB is far too big for a strat")
        return report
    if len(data) > STRAT_BIG:
        report.add(WARNING, f"{len(data) // 1024} KB is unusually big for a strat")
    signature = _signature(data)
    if signature:
        report.add(DANGER, f"this is a {signature}, not a strat")
        return report
    text = _decode(data, report)
    if text is None:
        return report

    lower = text.lower()
    for pattern in CODE_PATTERNS:
        if pattern in lower:
            line = lower[:lower.index(pattern)].count("\n") + 1
            report.add(DANGER, f"contains script or command text {pattern.strip()!r}", line)
    if BASE64_BLOB.search(text):
        report.add(DANGER, "contains a long encoded blob (hidden data)")
    for number, line in enumerate(text.splitlines(), start=1):
        if LINK.search(line):
            report.add(WARNING, "contains a link", number)
        if HIDDEN_CHARS.search(line):
            report.add(WARNING, "contains hidden or direction-changing characters", number)
        if len(line) > 500:
            report.add(WARNING, "very long line", number)

    try:
        strat = parse(text, name)
    except StratError as err:
        report.add(DANGER, f"not a valid strat: {err}")
    else:
        _check_steps(strat, report)
    antivirus(data, ".strat", report, antivirus_scan)
    return report


# ---------------------------------------------------------------- images

def _png_end(data):
    """Offset just after the IEND chunk, walking the chunk list. None if malformed."""
    offset = len(PNG_SIG)
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        offset += 12 + length
        if kind == b"IEND":
            return offset
    return None


def scan_image(data, name, trusted=False, antivirus_scan=True):
    """Returns (report, clean_bytes). clean_bytes is the image re-encoded with fresh pixels only
    (no metadata, nothing appended), or None when the image is blocked."""
    report = Report(name)
    ext = os.path.splitext(name.lower())[1]
    if ext not in IMAGE_EXTS:
        report.add(DANGER, "not a .png or .jpg file")
        return report, None
    if len(data) > IMAGE_MAX:
        report.add(DANGER, f"{len(data) // (1024 * 1024)} MB is too big for an image")
        return report, None
    is_png, is_jpeg = data.startswith(PNG_SIG), data.startswith(JPEG_SIG)
    if not trusted:
        if (ext == ".png" and not is_png) or (ext in (".jpg", ".jpeg") and not is_jpeg):
            real = "PNG" if is_png else "JPEG" if is_jpeg else (_signature(data) or "unknown data")
            report.add(DANGER, f"the name says {ext} but the file is really {real}")
            return report, None
        if is_png:
            end = _png_end(data)
            if end is None:
                report.add(DANGER, "broken PNG structure")
                return report, None
            if end < len(data):
                report.add(DANGER, f"{len(data) - end} bytes hidden after the end of the image")
                return report, None
        elif not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
            report.add(DANGER, "data hidden after the end of the JPEG")
            return report, None
    try:
        from PIL import Image

        Image.MAX_IMAGE_PIXELS = IMAGE_MAX_SIDE * IMAGE_MAX_SIDE
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            if max(image.size) > IMAGE_MAX_SIDE:
                report.add(DANGER, f"{image.size[0]}x{image.size[1]} px is too large")
                return report, None
            metadata = set(image.info) - {"dpi", "gamma", "srgb", "transparency", "jfif", "jfif_version",
                                          "jfif_unit", "jfif_density", "progressive", "progression", "aspect"}
            if metadata and not trusted:
                report.add(WARNING, f"has metadata ({', '.join(sorted(metadata))}); it will be removed")
            mode = image.mode if image.mode in ("RGB", "RGBA", "L") else "RGBA"
            fresh = Image.new(mode, image.size)
            fresh.paste(image.convert(mode))
            out = io.BytesIO()
            fresh.save(out, format="PNG" if ext == ".png" else "JPEG", quality=95)
    except Exception as err:  # Pillow raises many types for broken or hostile files
        report.add(DANGER, f"not a readable image: {err}")
        return report, None
    if not trusted:
        antivirus(data, ext, report, antivirus_scan)
    if report.level == DANGER:
        return report, None
    return report, out.getvalue()


# ---------------------------------------------------------------- debug zips

def scan_zip(data, name, trusted=False, antivirus_scan=True):
    """Debug-log zips: only expected file types and paths; images and strats inside are scanned too."""
    report = Report(name)
    if not data.startswith(b"PK\x03\x04"):
        report.add(DANGER, "not a ZIP file")
        return report
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as err:
        report.add(DANGER, f"broken ZIP: {err}")
        return report
    total = 0
    with archive:
        for info in archive.infolist():
            member = info.filename
            if info.is_dir():
                continue
            if member.startswith(("/", "\\")) or ".." in member.replace("\\", "/").split("/") or ":" in member:
                report.add(DANGER, f"unsafe path inside the ZIP: {member}")
                continue
            if not ZIP_ALLOWED.match(member):
                report.add(DANGER, f"unexpected file inside the ZIP: {member}")
                continue
            total += info.file_size
            if total > ZIP_MAX_TOTAL or (info.compress_size and info.file_size / info.compress_size > ZIP_MAX_RATIO):
                report.add(DANGER, "ZIP expands to far more than it should (zip bomb)")
                return report
            content = archive.read(info)
            if member.lower().endswith(IMAGE_EXTS):
                sub, _ = scan_image(content, member, trusted, antivirus_scan=False)
                report.extend(sub, f"{member}: ")
            elif member.lower().endswith(STRAT_EXTS):
                report.extend(scan_strat(content, member, antivirus_scan=False), f"{member}: ")
    antivirus(data, ".zip", report, antivirus_scan)
    return report


def scan_file(path, trusted=False, antivirus_scan=True):
    """Scan any upload by its extension. Returns (report, clean_bytes_or_None)."""
    path = Path(path)
    data = path.read_bytes()
    name = path.name.lower()
    if name.endswith(IMAGE_EXTS):
        return scan_image(data, path.name, trusted, antivirus_scan)
    if name.endswith(".zip"):
        report = scan_zip(data, path.name, trusted, antivirus_scan)
        return report, (data if report.level != DANGER else None)
    report = scan_strat(data, path.name, antivirus_scan)
    return report, (data if report.level != DANGER else None)


if __name__ == "__main__":  # used by the community repo's pull request check
    worst = CLEAN
    for target in sys.argv[1:]:
        result, _ = scan_file(target, antivirus_scan=False)
        print(result.text())
        if result.level == DANGER:
            worst = DANGER
    sys.exit(1 if worst == DANGER else 0)
