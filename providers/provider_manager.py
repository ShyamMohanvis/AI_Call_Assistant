"""Sequential capability routing, sticky calls and consent-aware failure recovery."""
from time import perf_counter
import wave

import cloud
from journey import ProviderTransition, now
from .base import GEMINI, GROQ, OFFLINE, PRIORITY, Provider, TurnInput, TurnResult, key_for, number
from .circuit_breaker import CircuitBreaker
from .error_classifier import RETRYABLE, STOP, ProviderError, classify
from .gemini_provider import GeminiProvider
from .groq_provider import GroqProvider
from .health_monitor import Health
from .offline_provider import OfflineProvider, plan

SIMULATIONS = {
    "No injected failure": {},
    "Gemini timeout": {GEMINI: "Timeout"},
    "Gemini quota exhaustion": {GEMINI: "Quota exhausted"},
    "Gemini service failure": {GEMINI: "Service unavailable"},
    "Both providers unavailable": {GEMINI: "Service unavailable", GROQ: "Service unavailable"},
}


class SimulatedProvider(Provider):
    def __init__(self, name):
        self.name = name

    def respond(self, call, supplied, voice=None):
        if not supplied.text:
            raise ProviderError("Invalid input")
        return TurnResult(supplied.text, plan(call, supplied.text)[3])

    def extract(self, call):
        return OfflineProvider().extract(call)

    def probe(self):
        return {"Simulated provider": True}


class ProviderManager:
    def __init__(self, providers=None, *, simulated=False, clock=None):
        if providers is None:
            providers = {}
            for name, provider_type in ((GEMINI, GeminiProvider), (GROQ, GroqProvider)):
                key = key_for(name)
                if key:
                    providers[name] = provider_type(key)
        self.providers = {**providers, OFFLINE: OfflineProvider()}
        self.breakers = {name: CircuitBreaker(**({"clock": clock} if clock else {})) for name in PRIORITY}
        self.extraction_breakers = {name: CircuitBreaker(**({"clock": clock} if clock else {})) for name in PRIORITY}
        self.health = {name: Health() for name in PRIORITY}
        self.extraction_health = {name: Health() for name in PRIORITY}
        self.events = []
        self.switches = 0
        self.simulated = simulated
        self.injection = {}
        self.retries = int(number("AI_ADDITIONAL_RETRIES", 1, 0, 1))

    @classmethod
    def simulation(cls):
        return cls({name: SimulatedProvider(name) for name in PRIORITY}, simulated=True)

    def configured(self, name):
        return name in self.providers

    def inject(self, scenario):
        if self.simulated:
            self.injection = SIMULATIONS[scenario]

    def recover_simulation(self):
        if not self.simulated:
            return
        self.injection = {}
        for bank in (self.breakers, self.extraction_breakers):
            for name, breaker in bank.items():
                breaker.open_until = breaker.clock()
                self._probe(name, recovery=True, bank=bank)

    def _injected(self, name):
        if name in self.injection:
            raise ProviderError(self.injection[name])

    def _available(self, name, bank=None):
        bank = self.breakers if bank is None else bank
        if name not in self.providers:
            return False
        state = bank[name].state
        if state == "OPEN":
            return False
        return state == "CLOSED" or self._probe(name, recovery=True, bank=bank)

    def choose(self, mode="Automatic"):
        if mode == OFFLINE:
            return OFFLINE
        return next((name for name in PRIORITY if self._available(name)), OFFLINE)

    def preflight(self):
        results = {}
        for name in PRIORITY:
            if not self.configured(name) or self.breakers[name].state == "OPEN":
                results[name] = False
                continue
            results[name] = self._probe(name, recovery=self.breakers[name].state == "HALF_OPEN")
            bank = self.extraction_breakers
            if (hasattr(self.providers[name], "probe_extraction") and
                    bank[name].state != "OPEN" and self.health[name].last_error != "Authentication"):
                self._probe(name, recovery=bank[name].state == "HALF_OPEN", bank=bank)
        return results

    def _probe(self, name, recovery=False, bank=None):
        bank = self.breakers if bank is None else bank
        health = self.health if bank is self.breakers else self.extraction_health
        start = perf_counter()
        try:
            self._injected(name)
            provider = self.providers[name]
            if recovery and bank is self.breakers and hasattr(provider, "recovery_probe"):
                probe = provider.recovery_probe
            elif bank is self.breakers:
                probe = getattr(provider, "probe_voice", provider.probe)
            else:
                probe = getattr(provider, "probe_extraction", provider.probe)
            results = probe()
            required = [ok for model, ok in results.items() if model != getattr(provider, "tts", None)]
            if not required or not all(required):
                raise ProviderError("Unsupported model")
            bank[name].success()
            proof = "Simulated check" if self.simulated else ("Recovery check passed" if recovery else "Models listed")
            health[name].success(perf_counter() - start, proof)
            return True
        except Exception as exc:
            error = classify(exc)
            bank[name].failure(error)
            health[name].failure(error.category)
            return False

    def switch(self, call, target, category, operation):
        if target == call["provider"]:
            return
        event = ProviderTransition(previous=call["provider"], active=target, category=category, operation=operation,
                                   simulated=self.simulated, timestamp=now())
        call["transitions"].append(event)
        call.update(previous_provider=call["provider"], provider=target, audio=None, audio_provider=None)
        self.events = (self.events + [event])[-100:]
        self.switches += 1

    def _route(self, call, operation, invoke):
        if not call.get("consent"):
            raise ProviderError("Invalid input")
        current = call["provider"]
        if current == OFFLINE:
            return invoke(self.providers[OFFLINE])
        order = PRIORITY[PRIORITY.index(current):]
        bank = self.extraction_breakers if operation == "Message extraction" else self.breakers
        health = self.health if bank is self.breakers else self.extraction_health
        error = ProviderError("Service unavailable")
        for index, name in enumerate(order):
            # The provider selected for this call stays sticky while it remains available.
            if not self._available(name, bank):
                continue
            self.switch(call, name, error.category, operation)
            later_cloud = any(self.configured(other) and bank[other].state != "OPEN"
                              for other in order[index + 1:])
            for attempt in range(1 + self.retries):
                start = perf_counter()
                try:
                    self._injected(name)
                    result = invoke(self.providers[name])
                    bank[name].success()
                    if not self.simulated:
                        health[name].success(perf_counter() - start, "Live request succeeded")
                    return result
                except Exception as exc:
                    error = classify(exc)
                    health[name].failure(error.category)
                    if error.category in STOP:
                        raise error from None
                    call["errors"] += 1
                    bank[name].failure(error)
                    if error.category == "Authentication":
                        other_bank = self.extraction_breakers if bank is self.breakers else self.breakers
                        other_bank[name].failure(error)
                    if (later_cloud or error.category not in RETRYABLE or
                            bank[name].state != "CLOSED" or self.simulated):
                        break
        self.switch(call, OFFLINE, error.category, operation)
        return invoke(self.providers[OFFLINE])

    def respond(self, call, text=None, audio=None, voice=None):
        if bool(audio) == bool(text) or (text and not 0 < len(text.strip()) <= 2000):
            raise ProviderError("Invalid input")
        if audio:
            try:
                cloud.pcm_from_wav(audio)
            except (ValueError, EOFError, wave.Error):
                raise ProviderError("Invalid input") from None
        supplied = TurnInput(text.strip() if text else None, audio)
        started = perf_counter()
        result = self._route(call, "Conversation", lambda provider: provider.respond(call, supplied, voice))
        if result.latency:
            result.latency = result.latency.model_copy(update={"total_s": perf_counter() - started})
        if call["provider"] == OFFLINE and not result.caller:
            result.notice = "Continue offline by typing the last reply. Earlier answers are still available."
        return result

    def extract(self, call):
        return self._route(call, "Message extraction", lambda provider: provider.extract(call))
