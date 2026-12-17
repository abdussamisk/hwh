"""AI Triage Gate primitives: token bucket, circuit breaker, metrics, cache keys."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .utils import sha256_hex


def make_cache_key(primary_service_id: str, fingerprint: str, top_change_type: str) -> str:
    basis = f"{primary_service_id}|{fingerprint}|{top_change_type or 'none'}"
    return sha256_hex(basis)


class TokenBucket:
    """Deterministic token bucket (default 10 calls / minute)."""

    def __init__(self, max_calls: int = 10, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.capacity = float(max_calls)
        self.refill_rate = float(max_calls) / float(window_seconds)
        self._clock = clock
        self._tokens = float(max_calls)
        self._last = clock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_rate)
        self._last = now

    def available(self) -> float:
        self._refill()
        return self._tokens

    def try_consume(self, amount: float = 1.0) -> bool:
        self._refill()
        if self._tokens >= amount:
            self._tokens -= amount
            return True
        return False

    def reset(self) -> None:
        self._tokens = self.capacity
        self._last = self._clock()


class CircuitBreaker:
    """Opens after N consecutive failures; half-open probe after cooldown."""

    def __init__(
        self,
        threshold: int = 5,
        open_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.threshold = threshold
        self.open_seconds = open_seconds
        self._clock = clock
        self._state = "CLOSED"
        self._consecutive_failures = 0
        self._open_until = 0.0
        self._opened_at: float | None = None

    def state(self) -> str:
        now = self._clock()
        if self._state == "OPEN" and now >= self._open_until:
            self._state = "HALF_OPEN"
        return self._state

    def allow(self) -> bool:
        return self.state() != "OPEN"

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._state = "CLOSED"
        self._open_until = 0.0
        self._opened_at = None

    def record_failure(self) -> str:
        self._consecutive_failures += 1
        current = self.state()
        if current == "HALF_OPEN" or self._consecutive_failures >= self.threshold:
            if self._state != "OPEN":
                self._opened_at = self._clock()
            self._state = "OPEN"
            self._open_until = self._clock() + self.open_seconds
        return self._state

    def snapshot(self) -> dict[str, object]:
        now = self._clock()
        return {
            "state": self.state(),
            "consecutive_failures": self._consecutive_failures,
            "retry_after_seconds": round(max(0.0, self._open_until - now), 2)
            if self.state() == "OPEN"
            else 0.0,
            "threshold": self.threshold,
            "open_seconds": self.open_seconds,
        }

    def reset(self) -> None:
        self._state = "CLOSED"
        self._consecutive_failures = 0
        self._open_until = 0.0
        self._opened_at = None


@dataclass
class GateMetrics:
    gate_evaluations: int = 0
    gate_threshold_failed: int = 0
    gate_escalation_skipped: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    gate_blocked_breaker: int = 0
    gate_blocked_rate_limit: int = 0
    gate_enqueued: int = 0
    cache_writes: int = 0
    fallback_written: int = 0
    investigations_completed: int = 0
    investigations_failed: int = 0
    llm_calls: int = 0
    llm_successes: int = 0
    llm_failures: int = 0
    hot_path_ai_calls: int = 0
    ingestion_accepted: int = 0
    ingestion_deduplicated: int = 0
    ingestion_rejected: int = 0
    events_persisted: int = 0
    backpressure_rejections: int = 0
    batches_persisted: int = 0
    jobs_done: int = 0
    jobs_failed: int = 0
    jobs_dead_lettered: int = 0

    @property
    def cache_hit_rate(self) -> float:
        lookups = self.cache_hits + self.cache_misses
        if lookups == 0:
            return 0.0
        return round(self.cache_hits / lookups, 4)
