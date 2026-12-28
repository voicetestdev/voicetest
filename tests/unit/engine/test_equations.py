"""Tests for voicetest.engine.equations module."""

from voicetest.engine.equations import evaluate_equation
from voicetest.models.agent import EquationClause


class TestEvaluateEquationEquals:
    """Tests for == operator."""

    def test_string_match(self):
        clause = EquationClause(left="account_type", operator="==", right="premium")
        assert evaluate_equation(clause, {"account_type": "premium"}) is True

    def test_string_mismatch(self):
        clause = EquationClause(left="account_type", operator="==", right="premium")
        assert evaluate_equation(clause, {"account_type": "standard"}) is False

    def test_numeric_match(self):
        clause = EquationClause(left="age", operator="==", right="25")
        assert evaluate_equation(clause, {"age": "25"}) is True

    def test_case_sensitive(self):
        clause = EquationClause(left="status", operator="==", right="Active")
        assert evaluate_equation(clause, {"status": "active"}) is False


class TestEvaluateEquationNotEquals:
    """Tests for != operator."""

    def test_not_equal_true(self):
        clause = EquationClause(left="account_type", operator="!=", right="premium")
        assert evaluate_equation(clause, {"account_type": "standard"}) is True

    def test_not_equal_false(self):
        clause = EquationClause(left="account_type", operator="!=", right="premium")
        assert evaluate_equation(clause, {"account_type": "premium"}) is False


class TestEvaluateEquationComparisons:
    """Tests for >, >=, <, <= operators with numeric values."""

    def test_greater_than_true(self):
        clause = EquationClause(left="age", operator=">", right="18")
        assert evaluate_equation(clause, {"age": "25"}) is True

    def test_greater_than_false(self):
        clause = EquationClause(left="age", operator=">", right="18")
        assert evaluate_equation(clause, {"age": "10"}) is False

    def test_greater_than_equal(self):
        clause = EquationClause(left="age", operator=">", right="18")
        assert evaluate_equation(clause, {"age": "18"}) is False

    def test_greater_equal_true(self):
        clause = EquationClause(left="score", operator=">=", right="90")
        assert evaluate_equation(clause, {"score": "90"}) is True

    def test_greater_equal_above(self):
        clause = EquationClause(left="score", operator=">=", right="90")
        assert evaluate_equation(clause, {"score": "95"}) is True

    def test_greater_equal_below(self):
        clause = EquationClause(left="score", operator=">=", right="90")
        assert evaluate_equation(clause, {"score": "89"}) is False

    def test_less_than_true(self):
        clause = EquationClause(left="age", operator="<", right="18")
        assert evaluate_equation(clause, {"age": "10"}) is True

    def test_less_than_false(self):
        clause = EquationClause(left="age", operator="<", right="18")
        assert evaluate_equation(clause, {"age": "25"}) is False

    def test_less_equal_true(self):
        clause = EquationClause(left="count", operator="<=", right="5")
        assert evaluate_equation(clause, {"count": "5"}) is True

    def test_less_equal_below(self):
        clause = EquationClause(left="count", operator="<=", right="5")
        assert evaluate_equation(clause, {"count": "3"}) is True

    def test_less_equal_above(self):
        clause = EquationClause(left="count", operator="<=", right="5")
        assert evaluate_equation(clause, {"count": "6"}) is False

    def test_non_numeric_comparison_returns_false(self):
        clause = EquationClause(left="name", operator=">", right="18")
        assert evaluate_equation(clause, {"name": "alice"}) is False


class TestEvaluateEquationContains:
    """Tests for contains and not_contains operators."""

    def test_contains_true(self):
        clause = EquationClause(left="greeting", operator="contains", right="hello")
        assert evaluate_equation(clause, {"greeting": "hello world"}) is True

    def test_contains_false(self):
        clause = EquationClause(left="greeting", operator="contains", right="goodbye")
        assert evaluate_equation(clause, {"greeting": "hello world"}) is False

    def test_not_contains_true(self):
        clause = EquationClause(left="greeting", operator="not_contains", right="goodbye")
        assert evaluate_equation(clause, {"greeting": "hello world"}) is True

    def test_not_contains_false(self):
        clause = EquationClause(left="greeting", operator="not_contains", right="hello")
        assert evaluate_equation(clause, {"greeting": "hello world"}) is False


class TestEvaluateEquationExists:
    """Tests for exists and not_exist operators."""

    def test_exists_true(self):
        clause = EquationClause(left="account_type", operator="exists")
        assert evaluate_equation(clause, {"account_type": "premium"}) is True

    def test_exists_false(self):
        clause = EquationClause(left="account_type", operator="exists")
        assert evaluate_equation(clause, {"other_var": "value"}) is False

    def test_exists_empty_string(self):
        clause = EquationClause(left="account_type", operator="exists")
        assert evaluate_equation(clause, {"account_type": ""}) is True

    def test_not_exist_true(self):
        clause = EquationClause(left="account_type", operator="not_exist")
        assert evaluate_equation(clause, {"other_var": "value"}) is True

    def test_not_exist_false(self):
        clause = EquationClause(left="account_type", operator="not_exist")
        assert evaluate_equation(clause, {"account_type": "premium"}) is False


class TestEvaluateEquationMissingVariable:
    """Tests for missing variable behavior."""

    def test_missing_variable_equals_returns_false(self):
        clause = EquationClause(left="missing_var", operator="==", right="value")
        assert evaluate_equation(clause, {}) is False

    def test_missing_variable_not_equals_returns_false(self):
        clause = EquationClause(left="missing_var", operator="!=", right="value")
        assert evaluate_equation(clause, {}) is False

    def test_missing_variable_contains_returns_false(self):
        clause = EquationClause(left="missing_var", operator="contains", right="value")
        assert evaluate_equation(clause, {}) is False

    def test_missing_variable_comparison_returns_false(self):
        clause = EquationClause(left="missing_var", operator=">", right="5")
        assert evaluate_equation(clause, {}) is False


class TestEvaluateEquationVariableRight:
    """Tests for variable references on the right side of equations."""

    def test_right_variable_resolved(self):
        """Right side variable name is resolved from dynamic variables."""
        clause = EquationClause(left="dob_input_month", operator="==", right="patient_dob_month")
        variables = {"dob_input_month": "3", "patient_dob_month": "3"}
        assert evaluate_equation(clause, variables) is True

    def test_right_variable_mismatch(self):
        clause = EquationClause(left="dob_input_month", operator="==", right="patient_dob_month")
        variables = {"dob_input_month": "3", "patient_dob_month": "5"}
        assert evaluate_equation(clause, variables) is False

    def test_right_literal_still_works(self):
        """When right side is not a variable name, treat as literal."""
        clause = EquationClause(left="status", operator="==", right="active")
        variables = {"status": "active"}
        assert evaluate_equation(clause, variables) is True

    def test_right_variable_numeric_comparison(self):
        clause = EquationClause(left="score", operator=">", right="threshold")
        variables = {"score": "90", "threshold": "80"}
        assert evaluate_equation(clause, variables) is True

    def test_right_variable_contains(self):
        clause = EquationClause(left="greeting", operator="contains", right="keyword")
        variables = {"greeting": "hello world", "keyword": "hello"}
        assert evaluate_equation(clause, variables) is True

    def test_right_variable_not_equals(self):
        clause = EquationClause(left="a", operator="!=", right="b")
        variables = {"a": "x", "b": "y"}
        assert evaluate_equation(clause, variables) is True


class TestEvaluateEquationVariableReference:
    def test_braced_right_side_reads_the_variable(self):
        clause = EquationClause(left="stated_dob", operator="==", right="{{patient_dob}}")
        variables = {"stated_dob": "1990-01-02", "patient_dob": "1990-01-02"}
        assert evaluate_equation(clause, variables) is True

    def test_braced_right_side_is_not_compared_as_text(self):
        clause = EquationClause(left="a", operator="==", right="{{b}}")
        assert evaluate_equation(clause, {"a": "{{b}}"}) is False

    def test_unset_reference_matches_only_negations(self):
        variables = {"a": "x"}
        assert (
            evaluate_equation(EquationClause(left="a", operator="==", right="{{b}}"), variables)
            is False
        )
        assert (
            evaluate_equation(EquationClause(left="a", operator="!=", right="{{b}}"), variables)
            is True
        )
