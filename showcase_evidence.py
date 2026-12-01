"""Transcript-grounded evidence for the evolving structured draft."""
from dataclasses import dataclass, field

FIELDS = ("name", "intent", "summary", "urgent", "callback_requested", "callback_preference")


@dataclass
class Evidence:
    fields: dict = field(default_factory=dict)
    history: list = field(default_factory=list)
    pending: dict = field(default_factory=dict)

    def capture(self, draft, quote, turns):
        from voice_state import normalized

        values = draft.model_dump()
        for name in FIELDS:
            value = values[name]
            previous = self.fields.get(name)
            if previous and previous["value"] == value:
                continue
            if not previous and value is None:
                continue
            if previous:
                self.history.append({"field": name, "before": previous["value"], "after": value,
                                     "previousEvidence": previous["evidence"]})
                self.history = self.history[-24:]
            self.fields[name] = {"value": value, "evidence": None}
            phrase = quote.get(name) if isinstance(quote, dict) else quote
            probe = normalized((phrase or "")[:450]) if value is not None else ""
            if isinstance(value, str) and not probe:
                probe = normalized(value)
            self.pending[name] = probe
        self.reconcile(turns)

    def reconcile(self, turns):
        from voice_state import normalized

        for name, needle in list(self.pending.items()):
            if not needle:
                continue
            for i in range(len(turns) - 1, -1, -1):
                turn = turns[i]
                if turn.role == "caller" and f" {needle} " in f" {normalized(turn.text)} ":
                    self.fields[name]["evidence"] = {"turn": i + 1, "text": turn.text[:450]}
                    del self.pending[name]
                    break
