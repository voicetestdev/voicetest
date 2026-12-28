"""Deterministic equation evaluator for logic node transitions."""

import re
from typing import Any

from voicetest.models.agent import EquationClause


_REFERENCE = re.compile(r"^\{\{\s*(\w+)\s*\}\}$")


def evaluate_equation(clause: EquationClause, variables: dict[str, Any]) -> bool:
    """Evaluate a single equation clause against dynamic variables."""
    op = clause.operator

    if op == "exists":
        return clause.left in variables

    if op == "not_exist":
        return clause.left not in variables

    if clause.left not in variables:
        return False

    actual = str(variables[clause.left])
    reference = _REFERENCE.match(clause.right.strip())
    if reference:
        if reference.group(1) not in variables:
            return op in ("!=", "not_contains")
        expected = str(variables[reference.group(1)])
    else:
        expected = str(variables[clause.right]) if clause.right in variables else clause.right

    if op == "==":
        return actual == expected

    if op == "!=":
        return actual != expected

    if op == "contains":
        return expected in actual

    if op == "not_contains":
        return expected not in actual

    if op in (">", ">=", "<", "<="):
        try:
            left_num = float(actual)
            right_num = float(expected)
        except (ValueError, TypeError):
            return False

        if op == ">":
            return left_num > right_num
        if op == ">=":
            return left_num >= right_num
        if op == "<":
            return left_num < right_num
        if op == "<=":
            return left_num <= right_num

    return False
