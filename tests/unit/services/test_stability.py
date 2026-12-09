import pytest

from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.stability import StabilityVerdict
from voicetest.services.testing.stability import StabilitySample
from voicetest.services.testing.stability import stability_from_results
from voicetest.services.testing.stability import stability_from_rows
from voicetest.services.testing.stability import summarize_stability


def _metric(name: str, score: float | None, passed: bool = True) -> MetricResult:
    return MetricResult(metric=name, passed=passed, reasoning="", score=score)


def _sample(status: str, metrics: list[MetricResult] | None = None, key: str = "t1"):
    return StabilitySample(key=key, name=key.upper(), status=status, metrics=metrics or [])


class TestSummarizeStability:
    @pytest.mark.parametrize(
        ("statuses", "verdict"),
        [
            (["pass", "pass", "pass"], StabilityVerdict.STABLE_PASS),
            (["fail", "fail"], StabilityVerdict.STABLE_FAIL),
            (["pass", "fail", "pass"], StabilityVerdict.FLAKY),
            (["running", "running"], StabilityVerdict.PENDING),
            (["error", "cancelled"], StabilityVerdict.ERROR),
        ],
    )
    def test_verdict(self, statuses, verdict):
        [summary] = summarize_stability([_sample(s) for s in statuses])

        assert summary.verdict == verdict

    def test_counts_and_pass_rate_exclude_errors_and_pending(self):
        statuses = ["pass", "fail", "pass", "error", "running"]

        [summary] = summarize_stability([_sample(s) for s in statuses])

        assert (summary.runs, summary.passed, summary.failed) == (5, 2, 1)
        assert (summary.errored, summary.pending) == (1, 1)
        assert summary.pass_rate == pytest.approx(2 / 3)

    def test_pass_rate_is_none_without_completed_runs(self):
        [summary] = summarize_stability([_sample("error")])

        assert summary.pass_rate is None

    def test_groups_by_test_in_first_seen_order(self):
        samples = [_sample("pass", key="b"), _sample("fail", key="a"), _sample("pass", key="b")]

        summaries = summarize_stability(samples)

        assert [(s.key, s.name, s.runs) for s in summaries] == [("b", "B", 2), ("a", "A", 1)]

    def test_metric_spread_skips_missing_scores(self):
        samples = [
            _sample("pass", [_metric("polite", 0.9)]),
            _sample("fail", [_metric("polite", 0.5, passed=False)]),
            _sample("pass", [_metric("polite", None)]),
        ]

        [summary] = summarize_stability(samples)

        [metric] = summary.metrics
        assert (metric.metric, metric.runs, metric.passed) == ("polite", 3, 2)
        assert (metric.min, metric.max) == (0.5, 0.9)
        assert metric.mean == pytest.approx(0.7)
        assert metric.stddev == pytest.approx(0.2)

    def test_metric_without_scores_has_no_spread(self):
        [summary] = summarize_stability([_sample("pass", [_metric("rule", None)])])

        [metric] = summary.metrics
        assert (metric.mean, metric.min, metric.max, metric.stddev) == (None, None, None, None)

    def test_metrics_keyed_by_key_when_present(self):
        metric = MetricResult(metric="Be polite", key="polite", passed=True, reasoning="")
        renamed = MetricResult(metric="Be very polite", key="polite", passed=True, reasoning="")

        [summary] = summarize_stability([_sample("pass", [metric]), _sample("pass", [renamed])])

        assert [(m.key, m.runs) for m in summary.metrics] == [("polite", 2)]


class TestStabilityAdapters:
    def test_from_rows_uses_only_repeated_results(self):
        rows = [
            {
                "test_case_id": "tc1",
                "test_name": "One",
                "status": "pass",
                "metrics_json": [_metric("polite", 1.0).model_dump()],
                "repeat_index": 1,
            },
            {
                "test_case_id": "tc1",
                "test_name": "One",
                "status": "fail",
                "metrics_json": None,
                "repeat_index": 2,
            },
            {
                "test_case_id": "tc2",
                "test_name": "Two",
                "status": "pass",
                "metrics_json": [],
                "repeat_index": None,
            },
        ]

        [summary] = stability_from_rows(rows)

        assert (summary.key, summary.name, summary.runs) == ("tc1", "One", 2)
        assert summary.metrics[0].mean == 1.0

    def test_from_results_groups_by_test_name(self):
        results = [
            TestResult(test_id="a", test_name="Alpha", status="pass", transcript=[]),
            TestResult(test_id="a", test_name="Alpha", status="fail", transcript=[]),
        ]

        [summary] = stability_from_results(results)

        assert (summary.name, summary.verdict) == ("Alpha", StabilityVerdict.FLAKY)
