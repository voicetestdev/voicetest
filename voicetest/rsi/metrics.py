"""Metric identity: each metric result's kind, stable key and the criterion to re-judge it."""

from enum import StrEnum
import hashlib
import json

from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import MetricResult


class MetricKind(StrEnum):
    """Where a metric comes from."""

    LLM = "llm"
    GLOBAL = "global"
    RULE = "rule"
    EXTERNAL = "external"


RULE_PREFIXES = ("includes: ", "excludes: ", "pattern: ")


def llm_key(criterion: str) -> str:
    """Stable key of an LLM test metric: a hash of its criterion."""
    return "llm:" + hashlib.sha256(criterion.encode()).hexdigest()[:16]


def global_key(name: str) -> str:
    """Stable key of an agent's global metric."""
    return f"global:{name}"


def global_display_name(name: str) -> str:
    """The metric name a global metric's results are reported under."""
    return f"[{name}]"


def tag_llm(result: MetricResult, criterion: str) -> MetricResult:
    """Mark a result as an LLM test metric judged on criterion."""
    return result.model_copy(
        update={"kind": MetricKind.LLM.value, "key": llm_key(criterion), "criterion": criterion}
    )


def tag_global(result: MetricResult, metric: GlobalMetric) -> MetricResult:
    """Mark a result as the agent's global metric."""
    return result.model_copy(
        update={
            "metric": global_display_name(metric.name),
            "kind": MetricKind.GLOBAL.value,
            "key": global_key(metric.name),
            "criterion": metric.criteria,
        }
    )


def tag_rule(result: MetricResult) -> MetricResult:
    """Mark a result as a deterministic rule, keyed by its rule text."""
    return result.model_copy(update={"kind": MetricKind.RULE.value, "key": result.metric})


def tag_external(result: MetricResult, name: str, criterion: str | None) -> MetricResult:
    """Mark a result as judged outside a test run, keyed by its given name."""
    return result.model_copy(
        update={"kind": MetricKind.EXTERNAL.value, "key": name, "criterion": criterion}
    )


def with_identity(result: MetricResult) -> MetricResult:
    """Fill a result's kind, key and criterion, inferring them from its name when absent."""
    if result.kind and result.key:
        return result
    kind = MetricKind(result.kind) if result.kind else _infer_kind(result.metric)
    match kind:
        case MetricKind.GLOBAL:
            name = result.metric[1:-1] if _is_global_name(result.metric) else result.metric
            return result.model_copy(
                update={"kind": kind.value, "key": result.key or global_key(name)}
            )
        case MetricKind.RULE | MetricKind.EXTERNAL:
            key = result.key or result.metric
            return result.model_copy(update={"kind": kind.value, "key": key})
        case MetricKind.LLM:
            criterion = result.criterion or result.metric
            return result.model_copy(
                update={
                    "kind": kind.value,
                    "key": result.key or llm_key(criterion),
                    "criterion": criterion,
                }
            )


def _is_global_name(metric: str) -> bool:
    return len(metric) > 2 and metric.startswith("[") and metric.endswith("]")


def _infer_kind(metric: str) -> MetricKind:
    if _is_global_name(metric):
        return MetricKind.GLOBAL
    if metric.startswith(RULE_PREFIXES):
        return MetricKind.RULE
    return MetricKind.LLM


def rejudge_criterion(result: MetricResult, snapshot: MetricsConfig | None = None) -> str | None:
    """The criterion a result can be re-judged with, or None if it can't be re-judged.

    A global metric's criterion is taken from the metrics snapshot when one is given."""
    identified = with_identity(result)
    match MetricKind(identified.kind):
        case MetricKind.LLM:
            return identified.criterion
        case MetricKind.GLOBAL:
            if snapshot is not None:
                name = identified.key.removeprefix("global:")
                metric = next((m for m in snapshot.global_metrics if m.name == name), None)
                return metric.criteria if metric else None
            return identified.criterion
        case MetricKind.EXTERNAL:
            return identified.criterion
        case MetricKind.RULE:
            return None


def is_rejudgeable(result: MetricResult, snapshot: MetricsConfig | None = None) -> bool:
    """Whether a result can be judged again on a new transcript."""
    return bool(rejudge_criterion(result, snapshot))


def metrics_config_hash(config: MetricsConfig) -> str:
    """Stable hash of an agent's metrics configuration, recorded on each run."""
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def dynamic_variables_hash(values: dict | None) -> str | None:
    """Stable hash of a result's dynamic variable values, or None when it has none."""
    if not values:
        return None
    canonical = json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def external_metric(data: dict) -> MetricResult:
    """Build an externally judged metric result from raw input.

    Needs `metric`, and `passed` or a `score` with a `threshold`. The key defaults to
    the metric name and the criterion to the metric text."""
    if not isinstance(data, dict) or not data.get("metric"):
        raise ValueError("Each metric needs a 'metric' name")
    passed = data.get("passed")
    score = data.get("score")
    threshold = data.get("threshold")
    if passed is not None and not isinstance(passed, bool):
        raise ValueError(f"Metric {data['metric']!r}: 'passed' must be true or false")
    for field in ("score", "threshold", "confidence"):
        value = data.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            raise ValueError(f"Metric {data['metric']!r}: {field!r} must be a number")
    if passed is None:
        if score is None or threshold is None:
            raise ValueError(
                f"Metric {data['metric']!r} needs 'passed', or 'score' and 'threshold'"
            )
        passed = score >= threshold
    result = MetricResult(
        metric=data["metric"],
        passed=passed,
        reasoning=data.get("reasoning") or "",
        score=score,
        threshold=threshold,
        confidence=data.get("confidence"),
    )
    return tag_external(
        result, data.get("key") or data["metric"], data.get("criterion") or data["metric"]
    )


def judged_status(metrics: list[MetricResult]) -> str:
    """`pass` when every metric passed, else `fail`."""
    return "pass" if all(m.passed for m in metrics) else "fail"


def external_metrics_by_call(data: dict) -> dict[str, list[MetricResult]]:
    """Parse `{call_id: [metric, ...]}` into externally judged metric results."""
    if not isinstance(data, dict):
        raise ValueError("Metrics must be an object keyed by call ID")
    parsed = {}
    for call_id, metrics in data.items():
        if not isinstance(metrics, list):
            raise ValueError(f"Metrics for call {call_id!r} must be a list")
        parsed[call_id] = [external_metric(m) for m in metrics]
    return parsed
