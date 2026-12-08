from collections.abc import Mapping
from enum import StrEnum
import hashlib
import json
from typing import Any
from typing import Literal
from typing import cast

from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import MetricResult


class MetricKind(StrEnum):
    LLM = "llm"
    GLOBAL = "global"
    RULE = "rule"
    EXTERNAL = "external"


RULE_PREFIXES = ("includes: ", "excludes: ", "pattern: ")


def llm_key(criterion: str) -> str:
    return "llm:" + hashlib.sha256(criterion.encode()).hexdigest()[:16]


def global_key(name: str) -> str:
    return f"global:{name}"


def global_display_name(name: str) -> str:
    return f"[{name}]"


def tag_llm(result: MetricResult, criterion: str) -> MetricResult:
    return result.model_copy(
        update={"kind": MetricKind.LLM.value, "key": llm_key(criterion), "criterion": criterion}
    )


def tag_global(result: MetricResult, metric: GlobalMetric) -> MetricResult:
    return result.model_copy(
        update={
            "metric": global_display_name(metric.name),
            "kind": MetricKind.GLOBAL.value,
            "key": global_key(metric.name),
            "criterion": metric.criteria,
        }
    )


def tag_rule(result: MetricResult) -> MetricResult:
    return result.model_copy(update={"kind": MetricKind.RULE.value, "key": result.metric})


def tag_external(result: MetricResult, name: str, criterion: str | None) -> MetricResult:
    return result.model_copy(
        update={"kind": MetricKind.EXTERNAL.value, "key": name, "criterion": criterion}
    )


def with_identity(result: MetricResult) -> MetricResult:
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
    identified = with_identity(result)
    match MetricKind(identified.kind):
        case MetricKind.LLM:
            return identified.criterion
        case MetricKind.GLOBAL:
            if snapshot is not None:
                name = cast(str, identified.key).removeprefix("global:")
                metric = next((m for m in snapshot.global_metrics if m.name == name), None)
                return metric.criteria if metric else None
            return identified.criterion
        case MetricKind.EXTERNAL:
            return identified.criterion
        case MetricKind.RULE:
            return None


def is_rejudgeable(result: MetricResult, snapshot: MetricsConfig | None = None) -> bool:
    return bool(rejudge_criterion(result, snapshot))


def metrics_config_hash(config: MetricsConfig) -> str:
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def dynamic_variables_hash(values: Mapping[str, Any] | None) -> str | None:
    if not values:
        return None
    canonical = json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def external_metric(data: Any) -> MetricResult:
    fields = cast(dict[str, Any], data)
    if not isinstance(data, dict) or not fields.get("metric"):
        raise ValueError("Each metric needs a 'metric' name")
    passed = fields.get("passed")
    score = fields.get("score")
    threshold = fields.get("threshold")
    if passed is not None and not isinstance(passed, bool):
        raise ValueError(f"Metric {fields['metric']!r}: 'passed' must be true or false")
    for field in ("score", "threshold", "confidence"):
        value = fields.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            raise ValueError(f"Metric {fields['metric']!r}: {field!r} must be a number")
    if passed is None:
        if score is None or threshold is None:
            raise ValueError(
                f"Metric {fields['metric']!r} needs 'passed', or 'score' and 'threshold'"
            )
        passed = score >= threshold
    result = MetricResult(
        metric=fields["metric"],
        passed=passed,
        reasoning=fields.get("reasoning") or "",
        score=score,
        threshold=threshold,
        confidence=fields.get("confidence"),
    )
    return tag_external(
        result, fields.get("key") or fields["metric"], fields.get("criterion") or fields["metric"]
    )


def judged_status(metrics: list[MetricResult]) -> Literal["pass", "fail"]:
    return "pass" if all(m.passed for m in metrics) else "fail"


def external_metrics_by_call(data: Any) -> dict[str, list[MetricResult]]:
    if not isinstance(data, dict):
        raise ValueError("Metrics must be an object keyed by call ID")
    parsed: dict[str, list[MetricResult]] = {}
    for call_id, metrics in cast(dict[str, Any], data).items():
        if not isinstance(metrics, list):
            raise ValueError(f"Metrics for call {call_id!r} must be a list")
        parsed[call_id] = [external_metric(m) for m in cast(list[Any], metrics)]
    return parsed
