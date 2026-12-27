"""One combat decision and confirmation path, independent of host and dungeon UI."""
from collections import Counter
from math import ceil

from .defense import MAX_GAP_MS, DefenseOptions, DefensePolicy
from .solo import SoloOptions, SoloPolicy


class CombatController:
    """Keep one policy per encounter, including across guide interruptions."""

    def __init__(self, options):
        if isinstance(options, SoloOptions):
            self.policy = SoloPolicy(options)
        elif isinstance(options, DefenseOptions):
            self.policy = DefensePolicy(options)
        else:
            raise ValueError("Expected SoloOptions or DefenseOptions.")
        self.sent = Counter()
        self.decisions = Counter()
        self._last_at = self._resume = None

    @property
    def _defense(self):
        return self.policy.defense if isinstance(self.policy, SoloPolicy) else self.policy

    @property
    def stop_reason(self):
        return self.policy.stop_reason if isinstance(self.policy, SoloPolicy) else None

    @property
    def evading_area(self):
        return isinstance(self.policy, SoloPolicy) and self._defense.waiting_for_area

    def reset(self):
        # Clear warning/motion histories, but keep the original real-time cast budget.
        self._last_at = self._resume = None
        self.policy.reset()

    def discard_slow_read(self):
        # Do not decide on a stale sample, renew pursuit or carry a direction
        # through it. A second drop before a fresh decision erases the snapshot.
        at, snapshot = self._last_at, self._defense.warning_history()
        self.reset()
        if at is not None and snapshot is not None:
            self._resume = at, snapshot

    def decide(self, frame, at_ms):
        if self._resume is not None:
            then, snapshot = self._resume
            self._resume = None
            if 0 < at_ms - then <= MAX_GAP_MS:
                self._defense.resume_warnings(snapshot, frame)
        self._last_at = at_ms
        if isinstance(self.policy, SoloPolicy):
            intent = self.policy.step(frame, at_ms=at_ms)
        else:
            intent = self.policy.step(frame)
        if intent:
            self.decisions[intent.action] += 1
        return intent

    def keep_moving(self, intent):
        return (isinstance(self.policy, SoloPolicy) and self.policy.approaching
                and (intent is None or intent.action == "approach"))

    def confirmed(self, action, elapsed_s):
        self.sent[action] += 1
        if action in ("skill", "ultimate"):
            # The cooldown includes the time spent waiting for release.
            at_ms = ceil(elapsed_s * 1000)
            self.policy.mark_cast(at_ms)
            return at_ms
        return None
