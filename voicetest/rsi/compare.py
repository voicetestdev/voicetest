from collections.abc import Collection
from typing import cast

from voicetest.models.agent import MetricsConfig
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import MetricOutcome
from voicetest.models.diagnosis import MetricOutcomeKind
from voicetest.models.results import MetricResult
from voicetest.rsi.metrics import is_rejudgeable
from voicetest.rsi.metrics import with_identity


DEFAULT_SCORE_TOLERANCE = 0.1
_EPSILON = 1e-9


def compare_metric(
    baseline: MetricResult, patched: MetricResult, tolerance: float = DEFAULT_SCORE_TOLERANCE
) -> MetricOutcomeKind:
    scored = baseline.score is not None and patched.score is not None
    delta = cast(float, patched.score) - cast(float, baseline.score) if scored else 0.0
    if (baseline.passed and not patched.passed) or delta < -tolerance - _EPSILON:
        return MetricOutcomeKind.REGRESSED
    if (not baseline.passed and patched.passed) or delta > tolerance + _EPSILON:
        return MetricOutcomeKind.IMPROVED
    return MetricOutcomeKind.UNCHANGED


def _outcome(
    source_result_id: str | None,
    baseline: MetricResult,
    kind: MetricOutcomeKind,
    patched: MetricResult | None,
    target: bool,
    diverged: bool,
) -> MetricOutcome:
    return MetricOutcome(
        source_result_id=source_result_id,
        key=cast(str, baseline.key),
        metric=baseline.metric,
        target=target,
        outcome=kind,
        baseline_passed=baseline.passed,
        baseline_score=baseline.score,
        new_passed=patched.passed if patched else None,
        new_score=patched.score if patched else None,
        threshold=patched.threshold
        if patched and patched.threshold is not None
        else baseline.threshold,
        diverged=diverged,
    )


def compare_call(
    baseline: list[MetricResult],
    patched: list[MetricResult] | None,
    *,
    source_result_id: str | None = None,
    target_keys: Collection[str] = (),
    diverged_keys: Collection[str] = (),
    tolerance: float = DEFAULT_SCORE_TOLERANCE,
    snapshot: MetricsConfig | None = None,
) -> list[MetricOutcome]:
    patched_by_key = (
        {m.key: m for m in (with_identity(r) for r in patched)} if patched is not None else None
    )
    outcomes: list[MetricOutcome] = []
    for raw in baseline:
        metric = with_identity(raw)
        target = metric.key in target_keys
        diverged = metric.key in diverged_keys
        if not is_rejudgeable(metric, snapshot):
            kind, new = MetricOutcomeKind.NOT_REJUDGEABLE, None
            if patched_by_key is not None and metric.key in patched_by_key:
                new = patched_by_key[metric.key]
                kind = compare_metric(metric, new, tolerance)
        elif patched_by_key is None or metric.key not in patched_by_key:
            kind, new = MetricOutcomeKind.ERROR, None
        else:
            new = patched_by_key[metric.key]
            kind = compare_metric(metric, new, tolerance)
        outcomes.append(_outcome(source_result_id, metric, kind, new, target, diverged))
    return outcomes


def failed_keys(metrics: list[MetricResult]) -> set[str]:
    return {cast(str, with_identity(m).key) for m in metrics if not m.passed}


def attempt_verdict(outcomes: list[MetricOutcome]) -> AttemptVerdict:
    if any(o.outcome == MetricOutcomeKind.REGRESSED and not o.diverged for o in outcomes):
        return AttemptVerdict.REGRESSED
    targets = [o for o in outcomes if o.target]
    if targets and all(o.new_passed for o in targets):
        return AttemptVerdict.FIXED
    if any(o.outcome == MetricOutcomeKind.IMPROVED for o in outcomes):
        return AttemptVerdict.IMPROVED
    return AttemptVerdict.NO_CHANGE
