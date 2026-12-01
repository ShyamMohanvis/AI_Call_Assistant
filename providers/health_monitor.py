"""Store bounded, content-free health and transition telemetry."""
from dataclasses import dataclass, field
from datetime import datetime
from statistics import mean

from journey import now


@dataclass
class Health:
    last_success: datetime | None = None
    last_error: str | None = None
    timings: list[float] = field(default_factory=list)
    availability: str = "Untested"

    def success(self, elapsed, proof):
        self.last_success = now()
        if proof == "Live request succeeded":
            self.timings = (self.timings + [elapsed])[-50:]
        self.availability = proof

    def failure(self, category):
        self.last_error = category
        if category not in {"Invalid input", "Safety refusal"}:
            self.availability = "Check failed"

    @property
    def average(self):
        return mean(self.timings) if self.timings else None
