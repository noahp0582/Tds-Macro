"""Background loop during a match: auto skip, Commander chain, caravan, DJ beat.

Strat settings: autoSkip, autoChain, autoCaravan, autoDropTheBeat, abilitySpam (turns on
chain, caravan and beat together), chainInterval, caravanInterval.
Templates: skip.png (the skip wave button).
"""

import threading
import time

from .context import NeedRecovery, Stopped

BEAT_INTERVAL_S = 10
SKIP_EVERY_S = 2  # without a skip screenshot each check reads the screen; a wave skipped 2 s later is fine


class AbilityLoop:
    def __init__(self, ctx, state):
        self.ctx = ctx
        self.state = state
        strat = state.strat
        spam = strat.flag("abilitySpam")
        self.chain = strat.flag("autoChain") or spam
        self.caravan = strat.flag("autoCaravan") or spam
        self.beat = strat.flag("autoDropTheBeat") or spam
        self.chain_every = strat.number("chainInterval", 10)
        self.caravan_every = strat.number("caravanInterval", 20)
        self.done = threading.Event()
        self.last = {"chain": 0.0, "caravan": 0.0, "beat": 0.0, "skip": 0.0}
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.done.set()
        self.thread.join(timeout=2)

    def due(self, name, every):
        now = time.time()
        if now - self.last[name] >= every:
            self.last[name] = now
            return True
        return False

    def _press(self, key_name):
        # Take the input lock only when free, so a long step is never interrupted mid-click.
        if self.ctx.lock.acquire(timeout=0.5):
            try:
                self.ctx.dev.event("ability", name=key_name)
                self.ctx.press(self.ctx.key(key_name))
            finally:
                self.ctx.lock.release()

    def _run(self):
        ctx, state = self.ctx, self.state
        while not self.done.wait(0.5):
            try:
                if state.autoskip and not ctx.dry_run and self.due("skip", SKIP_EVERY_S):
                    skip = ctx.find("skip.png")
                    if skip and ctx.lock.acquire(timeout=0.5):
                        try:
                            ctx.dev.event("ability", name="autoskip", score=round(skip.score, 3))
                            ctx.click_match(skip)
                        finally:
                            ctx.lock.release()
                if self.chain and state.commander and self.due("chain", self.chain_every):
                    self._press("chain")
                if self.caravan and self.due("caravan", self.caravan_every):
                    self._press("caravan")
                if self.beat and "DJ" in state.towers and self.due("beat", BEAT_INTERVAL_S):
                    self._press("beat")
            except (Stopped, NeedRecovery):
                return
            except Exception as err:  # a screen read failing must not kill the match
                ctx.dev.error("ability loop")
                ctx.log(f"Ability loop error: {err}")
