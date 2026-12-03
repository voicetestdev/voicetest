"""LLM usage metering by phase (diagnose, revise, replay, judge).

Each LLM call made through `call_llm` while a meter phase is active is counted from
the LM's history: cache hits count as cached calls with no tokens, and LMs that keep
no history (Claude Code) count as calls with unknown usage."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pydantic import BaseModel


PHASE_DIAGNOSE = "diagnose"
PHASE_REVISE = "revise"
PHASE_REPLAY = "replay"
PHASE_JUDGE = "judge"


class PhaseUsage(BaseModel):
    """LLM calls and billed tokens for one phase."""

    calls: int = 0
    cached_calls: int = 0
    unknown_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: "PhaseUsage") -> "PhaseUsage":
        """Return the sum of this usage and another."""
        return PhaseUsage(
            **{k: getattr(self, k) + getattr(other, k) for k in PhaseUsage.model_fields}
        )


class UsageReport(BaseModel):
    """Usage per phase and in total."""

    phases: dict[str, PhaseUsage]
    total: PhaseUsage


_ACTIVE: ContextVar[tuple["UsageMeter", str] | None] = ContextVar("usage_phase", default=None)


def _token_count(usage: dict[str, Any], key: str) -> int:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class UsageMeter:
    """Collects LLM usage per phase across the calls made inside `phase` blocks.

    The active phase is held in a context variable, so tasks and threads started
    inside a phase are counted in it."""

    def __init__(self) -> None:
        self._phases: dict[str, PhaseUsage] = {}

    @contextmanager
    def phase(self, name: str) -> Generator["UsageMeter", None, None]:
        """Count the LLM calls made inside this block under the phase name."""
        self._phases.setdefault(name, PhaseUsage())
        token = _ACTIVE.set((self, name))
        try:
            yield self
        finally:
            _ACTIVE.reset(token)

    def record(self, phase: str, entries: list[dict[str, Any]] | None) -> None:
        """Record one LM's history entries for a call; None means usage is unknown."""
        current = self._phases.setdefault(phase, PhaseUsage())
        if entries is None:
            current.calls += 1
            current.unknown_calls += 1
            return
        for entry in entries:
            current.calls += 1
            if getattr(entry.get("response"), "cache_hit", False):
                current.cached_calls += 1
                continue
            usage = entry.get("usage") or {}
            prompt = _token_count(usage, "prompt_tokens")
            completion = _token_count(usage, "completion_tokens")
            current.prompt_tokens += prompt
            current.completion_tokens += completion
            current.total_tokens += _token_count(usage, "total_tokens") or prompt + completion

    def report(self) -> UsageReport:
        """Usage so far, per phase and in total."""
        total = PhaseUsage()
        for usage in self._phases.values():
            total = total.add(usage)
        return UsageReport(
            phases={name: usage.model_copy() for name, usage in self._phases.items()},
            total=total,
        )


def history_mark(lm: Any) -> set[str] | None:
    """The IDs of the entries already in an LM's history, or None if it keeps none."""
    if _ACTIVE.get() is None:
        return None
    history = getattr(lm, "history", None)
    if not isinstance(history, list):
        return None
    return {entry.get("uuid") for entry in history}


def record_lm_call(lm: Any, mark: set[str] | None) -> None:
    """Record the history entries an LM gained since `mark` in the active phase, if any."""
    active = _ACTIVE.get()
    if active is None:
        return
    meter, phase = active
    history = getattr(lm, "history", None)
    if mark is None or not isinstance(history, list):
        meter.record(phase, None)
        return
    new_entries = [entry for entry in history if entry.get("uuid") not in mark]
    meter.record(phase, new_entries or None)
