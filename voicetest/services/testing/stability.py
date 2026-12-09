from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from statistics import fmean
from statistics import pstdev
from typing import Any

from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.stability import MetricStability
from voicetest.models.stability import StabilityVerdict
from voicetest.models.stability import TestStability


_PENDING = {"running", "pending"}


@dataclass(frozen=True)
class StabilitySample:
    key: str
    name: str
    status: str | None
    metrics: list[MetricResult]


def summarize_stability(samples: Iterable[StabilitySample]) -> list[TestStability]:
    by_test: dict[str, list[StabilitySample]] = {}
    for sample in samples:
        by_test.setdefault(sample.key, []).append(sample)
    return [_summarize_test(group) for group in by_test.values()]


def stability_from_rows(rows: Iterable[Mapping[str, Any]]) -> list[TestStability]:
    return summarize_stability(
        StabilitySample(
            key=row["test_case_id"] or row["test_name"] or "",
            name=row["test_name"] or "",
            status=row["status"],
            metrics=_metrics(row["metrics_json"]),
        )
        for row in rows
        if row.get("repeat_index") is not None
    )


def stability_from_results(results: Iterable[TestResult]) -> list[TestStability]:
    return summarize_stability(
        StabilitySample(
            key=result.test_name,
            name=result.test_name,
            status=result.status,
            metrics=result.metric_results,
        )
        for result in results
    )


def _metrics(raw: list[Any] | None) -> list[MetricResult]:
    return [MetricResult.model_validate(m) for m in raw or []]


def _summarize_test(samples: list[StabilitySample]) -> TestStability:
    statuses = [s.status for s in samples]
    passed = statuses.count("pass")
    failed = statuses.count("fail")
    pending = sum(1 for s in statuses if s in _PENDING)
    completed = passed + failed
    return TestStability(
        key=samples[0].key,
        name=samples[0].name,
        runs=len(samples),
        passed=passed,
        failed=failed,
        errored=len(samples) - completed - pending,
        pending=pending,
        pass_rate=passed / completed if completed else None,
        verdict=_verdict(passed, failed, pending),
        metrics=_metric_stability([m for s in samples for m in s.metrics]),
    )


def _verdict(passed: int, failed: int, pending: int) -> StabilityVerdict:
    if passed and failed:
        return StabilityVerdict.FLAKY
    if passed:
        return StabilityVerdict.STABLE_PASS
    if failed:
        return StabilityVerdict.STABLE_FAIL
    return StabilityVerdict.PENDING if pending else StabilityVerdict.ERROR


def _metric_stability(metrics: list[MetricResult]) -> list[MetricStability]:
    by_key: dict[str, list[MetricResult]] = {}
    for metric in metrics:
        by_key.setdefault(metric.key or metric.metric, []).append(metric)
    return [_summarize_metric(key, group) for key, group in by_key.items()]


def _summarize_metric(key: str, metrics: list[MetricResult]) -> MetricStability:
    scores = [m.score for m in metrics if m.score is not None]
    spread = (
        {"mean": fmean(scores), "min": min(scores), "max": max(scores), "stddev": pstdev(scores)}
        if scores
        else {}
    )
    return MetricStability(
        key=key,
        metric=metrics[0].metric,
        runs=len(metrics),
        passed=sum(1 for m in metrics if m.passed),
        **spread,
    )
