"""Read and write .strat files.

A .strat file is INI-style text:

    [Info]          title, author, desc, income, time
    [Settings]      map, difficulty, requiredTowers, modifiers, autoSkip, ...
    [DO NOT EDIT]   width, height  (client size the strat was recorded at)
    [Steps]         one command per line, ";" starts a comment

Steps keep the screen coordinates they were recorded with. The runner
scales them to the current Roblox window with scale_point().
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

TARGETS = ["First Enemy", "Last Enemy", "Strongest", "Weakest", "Closest", "Farthest", "Random"]
SECTION_ORDER = ["Info", "Settings", "DO NOT EDIT"]
MAX_BYTES = 5 * 1024 * 1024
DEFAULT_SIZE = (1920, 1080)

STEP_RE = re.compile(r"^(\w+)\s*\((.*)\)$")
COMMANDER_RE = re.compile(r"^Commander\s*:=\s*true$", re.IGNORECASE)
SEND_RE = re.compile(r'^Send\s*\(\s*"([^"]+)"\s*,\s*hold\s*:=\s*(\d+)\s*\)$', re.IGNORECASE)


class StratError(ValueError):
    pass


@dataclass
class Step:
    line: int          # line number in the file, for error messages
    name: str          # canonical command name, e.g. "SpawnTower"
    args: tuple        # parsed arguments
    raw: str           # original text without the comment


@dataclass
class Strat:
    info: dict = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    size: tuple = DEFAULT_SIZE
    steps: list = field(default_factory=list)
    path: str = ""

    @property
    def title(self):
        return self.info.get("title") or Path(self.path).stem or "Untitled"

    @property
    def map(self):
        return self.settings.get("map", "")

    @property
    def difficulty(self):
        return self.settings.get("difficulty", "")

    @property
    def required_towers(self):
        return [t.strip() for t in self.settings.get("requiredTowers", "").split(",") if t.strip()]

    @property
    def modifiers(self):
        return [m.strip() for m in self.settings.get("modifiers", "").split(",") if m.strip()]

    def flag(self, key, default="OFF"):
        """Settings like autoSkip=ON. Also accepts 1/true."""
        return str(self.settings.get(key, default)).strip().upper() in ("ON", "1", "TRUE")

    def number(self, key, default):
        try:
            return float(self.settings.get(key, default))
        except ValueError:
            return float(default)


# ---------------------------------------------------------------- steps

def _int(text, what):
    text = text.strip()
    if not re.fullmatch(r"-?\d+", text):
        raise ValueError(f"{what} must be a whole number, got {text!r}")
    return int(text)


def _id(text):
    text = text.strip().strip('"')
    if not text:
        raise ValueError("tower id is empty")
    return text


def _target(text):
    text = text.strip().strip('"')
    for target in TARGETS:
        if target.lower() == text.lower():
            return target
    raise ValueError(f"target must be one of {', '.join(TARGETS)}")


def _optional_wait(args):
    if len(args) > 1:
        raise ValueError("takes at most 1 argument")
    return (_int(args[0], "wait"),) if args and args[0].strip() else (0,)


def _parse_upgrade(args):
    if not args:
        raise ValueError("needs a tower id")
    tower = _id(args[0])
    rest = [a.strip() for a in args[1:]]
    skip_open = False
    if rest and rest[0].lower() in ("true", "false"):
        skip_open = rest.pop(0).lower() == "true"
    if len(rest) > 3:
        raise ValueError("too many arguments")
    numbers = [_int(value, "upgrade number") for value in rest]
    count, path, path_level = numbers + [1, 0, 0][len(numbers):]
    if count < 1:
        raise ValueError("upgrade count must be 1 or more")
    if path not in (0, 1, 2):
        raise ValueError("path must be 0, 1 or 2")
    return (tower, skip_open, count, path, path_level)


def _fixed(*kinds):
    """Parser for commands with a fixed argument list: 'i' int, 'id' tower id, 't' target."""
    convert = {"i": lambda v: _int(v, "coordinate"), "id": _id, "t": _target}

    def parse(args):
        if len(args) != len(kinds):
            raise ValueError(f"needs {len(kinds)} arguments, got {len(args)}")
        return tuple(convert[kind](value) for kind, value in zip(kinds, args))

    return parse


def _parse_clone(args):
    if len(args) not in (3, 4):
        raise ValueError("needs id, x, y and an optional wait")
    wait = _int(args[3], "wait") if len(args) == 4 else 0
    return (_id(args[0]), _int(args[1], "x"), _int(args[2], "y"), wait)


def _parse_spawn(args):
    tower = _fixed("i", "i", "i", "id")(args)
    if not 1 <= tower[2] <= 6:
        raise ValueError("hotbar slot must be 1 to 6")
    return tower


def _parse_click(args):
    if len(args) not in (2, 3):
        raise ValueError("needs x, y and an optional button")
    button = "right" if len(args) == 3 and "right" in args[2].lower() else "left"
    return (_int(args[0], "x"), _int(args[1], "y"), button)


def _parse_dj(args):
    track = ",".join(args).strip().strip("\"'")
    if not track:
        raise ValueError("needs a track name")
    return (track,)


def _parse_none(args):
    if any(a.strip() for a in args):
        raise ValueError("takes no arguments")
    return ()


PARSERS = {
    "spawntower": ("SpawnTower", _parse_spawn),
    "upgradetower": ("UpgradeTower", _parse_upgrade),
    "selltower": ("SellTower", _fixed("id")),
    "changetargets": ("ChangeTargets", _fixed("id", "t")),
    "clonetower": ("CloneTower", _parse_clone),
    "brawlerreposition": ("BrawlerReposition", _fixed("id", "i", "i")),
    "enforcerreposition": ("EnforcerReposition", _fixed("id", "id", "i", "i")),
    "activateraisethedead": ("ActivateRaiseTheDead", _optional_wait),
    "activateenforcervan": ("ActivateEnforcerVan", _optional_wait),
    "setdjtrack": ("SetDJTrack", _parse_dj),
    "toggleautoskip": ("ToggleAutoskip", _parse_none),
    "click": ("Click", _parse_click),
    "sleep": ("Sleep", lambda a: (_int(a[0], "milliseconds"),) if len(a) == 1 else _parse_none(["x"])),
}


def parse_step(text, line=0):
    """Parse one [Steps] line. Returns a Step, or None for blank/comment lines."""
    raw = text.split(";", 1)[0].strip()
    if not raw:
        return None
    try:
        if COMMANDER_RE.match(raw):
            return Step(line, "Commander", (), raw)
        send = SEND_RE.match(raw)
        if send:
            return Step(line, "Send", (send.group(1), int(send.group(2))), raw)
        match = STEP_RE.match(raw)
        if not match:
            raise ValueError("not a command")
        name = match.group(1).lower()
        if name not in PARSERS:
            raise ValueError(f"unknown command {match.group(1)!r}")
        canonical, parser = PARSERS[name]
        body = match.group(2).strip()
        args = [a for a in body.split(",")] if body else []
        return Step(line, canonical, parser(args), raw)
    except ValueError as err:
        raise StratError(f"Line {line}: {raw}: {err}") from None


def format_step(step):
    """Step -> .strat text. Inverse of parse_step for every command."""
    name, args = step.name, step.args
    if name == "Commander":
        return "Commander := true"
    if name == "Send":
        return f'Send("{args[0]}", hold:={args[1]})'
    if name == "UpgradeTower":
        tower, skip_open, count, path, path_level = args
        parts = [tower]
        if skip_open:
            parts.append("true")
        if (count, path, path_level) != (1, 0, 0):
            parts.append(str(count))
            if (path, path_level) != (0, 0):
                parts += [str(path), str(path_level)]
        return f"UpgradeTower({', '.join(parts)})"
    if name == "Click":
        x, y, button = args
        return f"Click({x}, {y}, Right)" if button == "right" else f"Click({x}, {y})"
    if name in ("ActivateRaiseTheDead", "ActivateEnforcerVan"):
        return f"{name}({args[0]})" if args and args[0] else f"{name}()"
    if name == "CloneTower" and args[3] == 0:
        args = args[:3]
    return f"{name}({', '.join(str(a) for a in args)})"


# ---------------------------------------------------------------- files

def _decode(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\x00" in raw[:200]:
        return raw.decode("utf-16-le")
    return raw.decode("utf-8-sig", errors="replace")


def parse(text, path=""):
    strat = Strat(path=str(path))
    sections = {"Info": strat.info, "Settings": strat.settings}
    size = {}
    current = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        header = re.fullmatch(r"\[(.+)\]", stripped)
        if header:
            current = header.group(1).strip()
            continue
        if not stripped or stripped.startswith(";"):
            continue
        if current == "Steps":
            step = parse_step(stripped, number)
            if step:
                strat.steps.append(step)
        elif "=" in stripped and current in sections:
            key, value = stripped.split("=", 1)
            sections[current][key.strip()] = value.strip()
        elif "=" in stripped and current == "DO NOT EDIT":
            key, value = stripped.split("=", 1)
            size[key.strip().lower()] = value.strip()

    try:
        width, height = int(size.get("width", 0)), int(size.get("height", 0))
    except ValueError:
        raise StratError("[DO NOT EDIT] width and height must be whole numbers") from None
    strat.size = (width, height) if width > 0 and height > 0 else DEFAULT_SIZE
    if not strat.steps:
        raise StratError("No [Steps] found")
    return strat


def load(path):
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise StratError(f"{path.name} is over 5 MB")
    return parse(_decode(raw), path)


def dumps(strat):
    lines = []
    if strat.info:
        lines.append("[Info]")
        lines += [f"{k}={v}" for k, v in strat.info.items()]
        lines.append("")
    lines.append("[Settings]")
    lines += [f"{k}={v}" for k, v in strat.settings.items()]
    lines += ["", "[DO NOT EDIT]", f"width={strat.size[0]}", f"height={strat.size[1]}", "", "[Steps]"]
    lines += [format_step(step) for step in strat.steps]
    return "\n".join(lines) + "\n"


def save(strat, path):
    Path(path).write_text(dumps(strat), encoding="utf-8")
    strat.path = str(path)


def unknown_tower_refs(strat):
    """Tower ids used before any SpawnTower placed them. Shown as warnings."""
    placed, problems = set(), []
    for step in strat.steps:
        if step.name == "SpawnTower":
            placed.add(step.args[3])
        elif step.name in ("UpgradeTower", "SellTower", "ChangeTargets", "CloneTower", "BrawlerReposition"):
            if step.args[0] not in placed:
                problems.append(f"Line {step.line}: tower {step.args[0]} is not placed yet")
            if step.name == "SellTower":
                placed.discard(step.args[0])
        elif step.name == "EnforcerReposition":
            problems += [f"Line {step.line}: tower {t} is not placed yet" for t in step.args[:2] if t not in placed]
    return problems


def scale_point(x, y, strat_size, client):
    """Strat pixel -> screen pixel. client is (left, top, width, height)."""
    left, top, width, height = client
    return round(left + x * width / strat_size[0]), round(top + y * height / strat_size[1])


def unscale_point(x, y, client):
    """Screen pixel -> client pixel, for recording."""
    left, top, _, _ = client
    return x - left, y - top
