"""Tests for voicetest.rsi.compare."""

from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import MetricOutcome
from voicetest.models.diagnosis import MetricOutcomeKind
from voicetest.models.results import MetricResult
from voicetest.rsi.compare import attempt_verdict
from voicetest.rsi.compare import compare_call
from voicetest.rsi.compare import compare_metric
from voicetest.rsi.compare import failed_keys
from voicetest.rsi.metrics import llm_key


def _metric(score: float | None, passed: bool | None = None, threshold: float = 0.7, name="m"):
    if passed is None:
        passed = score >= threshold
    return MetricResult(metric=name, passed=passed, reasoning="r", score=score, threshold=threshold)


def _outcome(kind: MetricOutcomeKind, *, target=False, new_passed=None, diverged=False):
    return MetricOutcome(
        key="k", metric="m", outcome=kind, target=target, new_passed=new_passed, diverged=diverged
    )


class TestCompareMetric:
    def test_fall_within_tolerance_crossing_threshold_regressed(self):
        assert compare_metric(_metric(0.70), _metric(0.65), 0.1) == MetricOutcomeKind.REGRESSED

    def test_fall_within_tolerance_not_crossing_unchanged(self):
        assert compare_metric(_metric(0.80), _metric(0.72), 0.1) == MetricOutcomeKind.UNCHANGED

    def test_fall_beyond_tolerance_regressed(self):
        assert compare_metric(_metric(0.95), _metric(0.80), 0.1) == MetricOutcomeKind.REGRESSED

    def test_fall_of_exactly_tolerance_unchanged(self):
        assert compare_metric(_metric(0.9), _metric(0.8), 0.1) == MetricOutcomeKind.UNCHANGED

    def test_crossing_upwards_improved(self):
        assert compare_metric(_metric(0.65), _metric(0.70), 0.1) == MetricOutcomeKind.IMPROVED

    def test_rise_beyond_tolerance_improved(self):
        assert compare_metric(_metric(0.2), _metric(0.4), 0.1) == MetricOutcomeKind.IMPROVED

    def test_unscored_compares_pass_fail(self):
        passed, failed = _metric(None, passed=True), _metric(None, passed=False)
        assert compare_metric(passed, failed) == MetricOutcomeKind.REGRESSED
        assert compare_metric(failed, passed) == MetricOutcomeKind.IMPROVED
        assert compare_metric(passed, passed) == MetricOutcomeKind.UNCHANGED


class TestCompareCall:
    def test_matches_metrics_by_key_and_marks_targets(self):
        baseline = [_metric(0.3, name="Greets"), _metric(0.9, name="Polite")]
        patched = [
            _metric(0.9, name="Polite").model_copy(
                update={"kind": "llm", "key": llm_key("Polite")}
            ),
            _metric(0.8, name="Greets"),
        ]
        outcomes = compare_call(
            baseline, patched, source_result_id="r1", target_keys=failed_keys(baseline)
        )
        by_metric = {o.metric: o for o in outcomes}
        assert by_metric["Greets"].outcome == MetricOutcomeKind.IMPROVED
        assert by_metric["Greets"].target
        assert by_metric["Polite"].outcome == MetricOutcomeKind.UNCHANGED
        assert not by_metric["Polite"].target
        assert {o.source_result_id for o in outcomes} == {"r1"}

    def test_failed_patched_run_gives_errors(self):
        outcomes = compare_call([_metric(0.3)], None)
        assert [o.outcome for o in outcomes] == [MetricOutcomeKind.ERROR]

    def test_rule_without_patched_result_not_rejudgeable(self):
        rule = MetricResult(metric="includes: hello", passed=False, reasoning="r")
        outcomes = compare_call([rule], [])
        assert [o.outcome for o in outcomes] == [MetricOutcomeKind.NOT_REJUDGEABLE]

    def test_diverged_keys_marked(self):
        baseline = [_metric(0.9)]
        outcomes = compare_call(baseline, [_metric(0.3)], diverged_keys={llm_key("m")})
        assert outcomes[0].diverged
        assert outcomes[0].outcome == MetricOutcomeKind.REGRESSED


class TestAttemptVerdict:
    def test_non_target_improvement_while_target_fails_is_improved(self):
        outcomes = [
            _outcome(MetricOutcomeKind.UNCHANGED, target=True, new_passed=False),
            _outcome(MetricOutcomeKind.IMPROVED, new_passed=True),
        ]
        assert attempt_verdict(outcomes) == AttemptVerdict.IMPROVED

    def test_target_fixed_with_regression_is_regressed(self):
        outcomes = [
            _outcome(MetricOutcomeKind.IMPROVED, target=True, new_passed=True),
            _outcome(MetricOutcomeKind.REGRESSED, new_passed=False),
        ]
        assert attempt_verdict(outcomes) == AttemptVerdict.REGRESSED

    def test_diverged_regression_reported_but_not_decisive(self):
        outcomes = [
            _outcome(MetricOutcomeKind.IMPROVED, target=True, new_passed=True),
            _outcome(MetricOutcomeKind.REGRESSED, new_passed=False, diverged=True),
        ]
        assert attempt_verdict(outcomes) == AttemptVerdict.FIXED

    def test_errors_do_not_decide(self):
        outcomes = [
            _outcome(MetricOutcomeKind.IMPROVED, target=True, new_passed=True),
            _outcome(MetricOutcomeKind.ERROR),
        ]
        assert attempt_verdict(outcomes) == AttemptVerdict.FIXED

    def test_nothing_improved_is_no_change(self):
        outcomes = [_outcome(MetricOutcomeKind.UNCHANGED, target=True, new_passed=False)]
        assert attempt_verdict(outcomes) == AttemptVerdict.NO_CHANGE

    def test_no_targets_is_not_fixed(self):
        assert attempt_verdict([]) == AttemptVerdict.NO_CHANGE
