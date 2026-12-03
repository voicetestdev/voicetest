"""Tests for voicetest.rsi.metrics."""

from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import MetricResult
from voicetest.rsi.metrics import global_key
from voicetest.rsi.metrics import is_rejudgeable
from voicetest.rsi.metrics import llm_key
from voicetest.rsi.metrics import rejudge_criterion
from voicetest.rsi.metrics import tag_external
from voicetest.rsi.metrics import with_identity


def _result(metric: str, **fields) -> MetricResult:
    return MetricResult(metric=metric, passed=False, reasoning="r", **fields)


class TestWithIdentity:
    def test_infers_llm_from_criterion(self):
        result = with_identity(_result("Greets the caller"))
        assert (result.kind, result.key, result.criterion) == (
            "llm",
            llm_key("Greets the caller"),
            "Greets the caller",
        )

    def test_infers_global_from_bracketed_name(self):
        result = with_identity(_result("[Politeness]"))
        assert (result.kind, result.key) == ("global", global_key("Politeness"))

    def test_infers_rule_from_prefix(self):
        for metric in ("includes: hello", "excludes: bye", "pattern: *help*"):
            result = with_identity(_result(metric))
            assert (result.kind, result.key) == ("rule", metric)

    def test_keeps_stored_identity(self):
        stored = _result("Custom", kind="external", key="tone", criterion="Polite tone")
        assert with_identity(stored) == stored

    def test_stored_result_without_identity_still_loads(self):
        stored = MetricResult.model_validate({"metric": "x", "passed": True, "reasoning": "r"})
        assert stored.kind is None and stored.key is None


class TestRejudgeable:
    def test_llm_and_global_are_rejudgeable(self):
        assert is_rejudgeable(_result("Greets the caller"))
        snapshot = MetricsConfig(
            global_metrics=[GlobalMetric(name="Politeness", criteria="Be polite")]
        )
        assert rejudge_criterion(_result("[Politeness]"), snapshot) == "Be polite"

    def test_global_missing_from_snapshot_is_not(self):
        assert not is_rejudgeable(_result("[Politeness]"), MetricsConfig())

    def test_rule_is_not(self):
        assert not is_rejudgeable(_result("includes: hello"))

    def test_external_needs_criterion(self):
        assert is_rejudgeable(tag_external(_result("tone"), "tone", "Polite tone"))
        assert not is_rejudgeable(tag_external(_result("tone"), "tone", None))
