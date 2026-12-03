"""Compare metrics between a baseline run and a patched run, and decide an attempt's verdict."""

from collections.abc import Collection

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
    """Compare one metric: regressed, improved or unchanged.

    Crossing the threshold in either direction counts by any amount; otherwise
    a score change counts only when it exceeds the tolerance. A metric with no
    score compares pass/fail only."""
    scored = baseline.score is not None and patched.score is not None
    delta = patched.score - baseline.score if scored else 0.0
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
        key=baseline.key,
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
    """Compare every baseline metric on one call with the patched run's result for it.

    patched is None when the patched run failed. diverged_keys are the metrics
    whose call diverged from its baseline before the turn the metric is about."""
    patched_by_key = (
        {m.key: m for m in (with_identity(r) for r in patched)} if patched is not None else None
    )
    outcomes = []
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
    """Keys of the failed metrics in a result: the targets a fix must make pass."""
    return {with_identity(m).key for m in metrics if not m.passed}


def attempt_verdict(outcomes: list[MetricOutcome]) -> AttemptVerdict:
    """Decide an attempt's verdict from its outcomes, in order of precedence.

    Any regression on a call that had not diverged before the metric's turn
    rejects the attempt. Otherwise it is fixed when every target passes now,
    improved when anything improved, and no_change otherwise."""
    if any(o.outcome == MetricOutcomeKind.REGRESSED and not o.diverged for o in outcomes):
        return AttemptVerdict.REGRESSED
    targets = [o for o in outcomes if o.target]
    if targets and all(o.new_passed for o in targets):
        return AttemptVerdict.FIXED
    if any(o.outcome == MetricOutcomeKind.IMPROVED for o in outcomes):
        return AttemptVerdict.IMPROVED
    return AttemptVerdict.NO_CHANGE
