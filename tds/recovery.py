"""Watchdog and relaunch.

The watchdog thread flags a recovery when the current phase runs past its timeout or the
disconnect screen shows. The main loop catches NeedRecovery, kills Roblox and relaunches
TDS (or your VIP server), then rejoins from the main lobby.

Templates: disconnected.png (Roblox disconnect dialog).
"""

import re
import threading
import time
from urllib.parse import parse_qs, urlparse

from . import window
from .config import TDS_PLACE_ID
from .context import NeedRecovery

SHARE_RE = re.compile(r"^[A-Za-z0-9]+$")


def launch_link(vip_link=""):
    """Turn a VIP server link into a roblox:// deep link. Empty -> public TDS.

    Accepts the two link styles Roblox gives out:
      https://www.roblox.com/share?code=ABC123&type=Server
      https://www.roblox.com/games/3260590327/...?privateServerLinkCode=12345
    Anything else is rejected, so a pasted link can never launch an arbitrary command.
    """
    link = (vip_link or "").strip()
    if not link:
        return f"roblox://placeID={TDS_PLACE_ID}"
    parsed = urlparse(link)
    if parsed.scheme != "https" or not parsed.netloc.lower().endswith("roblox.com"):
        raise ValueError("VIP link must be an https://www.roblox.com link")
    query = parse_qs(parsed.query)
    if parsed.path.rstrip("/") == "/share" and query.get("type", [""])[0] == "Server":
        code = query.get("code", [""])[0]
        if SHARE_RE.match(code):
            return f"roblox://navigation/share_links?code={code}&type=Server"
    private = query.get("privateServerLinkCode", [""])[0]
    if private.isdigit():
        return f"roblox://placeID={TDS_PLACE_ID}&linkCode={private}"
    raise ValueError("VIP link not recognized. Copy it from the server's Share button")


DISCONNECT_EVERY_S = 10
DISCONNECT_AREA = [0.2, 0.2, 0.6, 0.6]  # Roblox shows its disconnect dialog in the middle


class Watchdog:
    def __init__(self, ctx, interval_s=2):
        self.ctx = ctx
        self.interval_s = interval_s
        self.done = threading.Event()
        self.last_rect = None
        self.last_disconnect_check = 0.0
        self.thread = threading.Thread(target=self._run, daemon=True, name="watchdog")

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.done.set()

    def _run(self):
        last = time.time()
        while not self.done.wait(self.interval_s):
            now = time.time()
            self.tick(now - last)
            last = now

    def tick(self, elapsed):
        """One watchdog check. elapsed = seconds since the previous tick."""
        ctx = self.ctx
        if ctx.pause_event.is_set():
            ctx.extend_deadline(elapsed)  # paused time does not count toward the timeout
        if ctx.dry_run or ctx.pause_event.is_set() or ctx.recovery_reason:
            return
        try:
            if ctx.phase_expired():
                ctx.request_recovery(f"Phase '{ctx.phase_name}' timed out")
            elif time.time() - self.last_disconnect_check >= DISCONNECT_EVERY_S:
                self.last_disconnect_check = time.time()
                if ctx.find("disconnected.png", DISCONNECT_AREA):
                    ctx.request_recovery("Disconnected")
            if ctx.dev.enabled:
                rect = ctx.client()
                if rect != self.last_rect:
                    ctx.dev.event("window", rect=rect, previous=self.last_rect)
                    self.last_rect = rect
                ctx.dev.heartbeat(rect)
        except NeedRecovery as err:
            ctx.request_recovery(str(err))
        except Exception as err:
            ctx.dev.error("watchdog")
            ctx.log(f"Watchdog error: {err}")


def relaunch(ctx):
    """Kill Roblox, open TDS, wait for the window. The caller then joins from the main lobby."""
    ctx.phase("launch")
    link = launch_link(ctx.cfg["roblox"]["vip_link"])
    ctx.log("Relaunching Roblox")
    if ctx.dry_run:
        ctx.log(f"  [dry] open {link}")
        return
    window.kill()
    time.sleep(3)
    window.open_link(link)
    deadline = time.time() + ctx.cfg["timeouts"]["launch"]
    while not window.is_running():
        if time.time() > deadline:
            raise NeedRecovery("Roblox did not open")
        ctx.sleep(1000)
    ctx.sleep(ctx.cfg["roblox"]["launch_wait_s"] * 1000)
    ctx.focus()
