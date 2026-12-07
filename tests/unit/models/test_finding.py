import pytest

from voicetest.exceptions import InvalidTransitionError
from voicetest.models.finding import FindingStatus
from voicetest.models.finding import check_transition


ALL = [s.value for s in FindingStatus]


@pytest.mark.parametrize("current", ALL)
@pytest.mark.parametrize("target", ["open", "false_positive", "wont_fix"])
def test_person_can_reopen_or_close_any_finding(current, target):
    assert check_transition(current, target, "person") == target


@pytest.mark.parametrize("current", ALL)
@pytest.mark.parametrize("target", ["fix_proposed", "fixed", "not_reproduced"])
def test_person_cannot_set_fix_loop_statuses(current, target):
    with pytest.raises(InvalidTransitionError):
        check_transition(current, target, "person")


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("open", "fix_proposed"),
        ("fix_proposed", "fix_proposed"),
        ("not_reproduced", "fix_proposed"),
        ("open", "fixed"),
        ("fix_proposed", "fixed"),
        ("open", "not_reproduced"),
        ("fix_proposed", "not_reproduced"),
    ],
)
def test_fix_loop_transitions(current, target):
    assert check_transition(current, target, "system") == target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("false_positive", "fix_proposed"),
        ("wont_fix", "fixed"),
        ("fixed", "not_reproduced"),
        ("fixed", "fix_proposed"),
        ("open", "open"),
        ("open", "wont_fix"),
    ],
)
def test_fix_loop_never_overrides_a_person_or_a_fix(current, target):
    with pytest.raises(InvalidTransitionError):
        check_transition(current, target, "system")


def test_unknown_status_is_rejected():
    with pytest.raises(InvalidTransitionError, match="Unknown"):
        check_transition("open", "resolved", "person")
