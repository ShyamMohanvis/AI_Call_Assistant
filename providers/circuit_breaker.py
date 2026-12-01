"""Session-local breaker. Monotonic time keeps cooldowns stable."""
from time import monotonic

from .base import number
from .error_classifier import IMMEDIATE_OPEN, STOP


class CircuitBreaker:
    def __init__(self, threshold=None, initial=None, maximum=None, clock=monotonic):
        self.threshold = int(threshold if threshold is not None else number("AI_BREAKER_FAILURES", 2, 1, 10))
        self.initial = initial if initial is not None else number("AI_COOLDOWN_SECONDS", 60, 1, 3600)
        self.maximum = max(self.initial, maximum if maximum is not None else number("AI_MAX_COOLDOWN_SECONDS", 300, 1, 86400))
        self.clock = clock
        self.failures = 0
        self.open_until = None
        self.open_count = 0

    @property
    def state(self):
        if self.open_until is None:
            return "CLOSED"
        return "HALF_OPEN" if self.clock() >= self.open_until else "OPEN"

    def success(self):
        self.open_until = None
        self.failures = 0
        self.open_count = 0

    def failure(self, error):
        if error.category in STOP:
            return
        half_open = self.state == "HALF_OPEN"
        self.failures += 1
        if (not half_open and self.failures < self.threshold and
                error.category not in IMMEDIATE_OPEN and error.retry_after is None):
            return
        base = min(self.maximum, self.initial * 2 ** min(self.open_count, 16))
        if error.category in {"Authentication", "Quota exhausted"}:
            base = self.maximum
        self.open_count += 1
        self.open_until = self.clock() + max(base, error.retry_after or 0)
