"""Developer mode video: record the Roblox window, one file per match or lobby visit.

Each frame is stamped with the session time, phase and strat line so a clip lines up with
events.jsonl. A size budget keeps the session under video_budget_mb: the oldest lobby clips
go first, then the oldest matches.
"""

import threading
import time
from pathlib import Path

WIDTH = 960


class VideoRecorder:
    def __init__(self, ctx, grab=None):
        self.ctx = ctx
        dev = ctx.dev
        self.enabled = dev.capture and ctx.cfg["dev"].get("record_video", False)
        self.fps = max(1, int(ctx.cfg["dev"].get("video_fps", 5)))
        self.budget = int(ctx.cfg["dev"].get("video_budget_mb", 600)) * 1024 * 1024
        self.grab = grab
        self.thread = None
        self.done = threading.Event()
        self.counts = {}
        if self.enabled:
            self.dir = Path(dev.dir) / "video"
            self.dir.mkdir(exist_ok=True)

    def _frame(self, client):
        import numpy as np

        if self.grab:
            return self.grab(client)
        from . import vision

        return np.array(vision.grab(client).convert("RGB"))[:, :, ::-1]  # RGB -> BGR for OpenCV

    def start(self, label):
        """Begin a new clip (stops the current one)."""
        if not self.enabled:
            return
        self.stop()
        number = self.counts[label] = self.counts.get(label, 0) + 1
        path = self.dir / f"{label}-{number:03d}.mp4"
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._record, args=(path,), daemon=True, name=f"video-{label}")
        self.thread.start()
        self.ctx.dev.event("video_start", file=f"video/{path.name}")

    def _record(self, path):
        import cv2

        writer = None
        interval = 1 / self.fps
        try:
            while not self.done.is_set():
                started = time.time()
                try:
                    client = self.ctx.client()
                    frame = self._frame(client)
                except Exception:
                    if self.done.wait(interval):
                        break
                    continue
                height = round(frame.shape[0] * WIDTH / frame.shape[1]) // 2 * 2
                frame = cv2.resize(frame, (WIDTH, height))
                if writer is None:
                    size = (WIDTH, height)
                    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), self.fps, size)
                elif (frame.shape[1], frame.shape[0]) != size:
                    frame = cv2.resize(frame, size)
                dev = self.ctx.dev
                stamp = f"{dev.ms() / 1000:8.1f}s  {self.ctx.phase_name}  line {dev.line}"
                cv2.putText(frame, stamp, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4)
                cv2.putText(frame, stamp, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
                writer.write(frame)
                self.done.wait(max(0, interval - (time.time() - started)))
        except Exception:
            self.ctx.dev.error("video")
        finally:
            if writer is not None:
                writer.release()

    def stop(self):
        if self.thread is None:
            return
        self.done.set()
        self.thread.join(timeout=5)
        self.thread = None
        self.enforce_budget()

    def enforce_budget(self):
        clips = sorted(self.dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in clips)
        for prefix in ("lobby", "match"):
            for clip in [c for c in clips if c.name.startswith(prefix)]:
                if total <= self.budget:
                    return
                total -= clip.stat().st_size
                clip.unlink()
                self.ctx.dev.event("video_dropped", file=f"video/{clip.name}", reason="over budget")
