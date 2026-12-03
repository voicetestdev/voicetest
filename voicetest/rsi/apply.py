"""Apply proposed text changes to an agent graph, reporting what was applied and what wasn't."""

import re

from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import AppliedChange
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import SkippedChange
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.anchors import resolve
from voicetest.rsi.anchors import set_text
from voicetest.util.templating import extract_snippet_refs


SKIP_EMPTY = "empty"
SKIP_NOT_FOUND = "not_found"
SKIP_AMBIGUOUS = "ambiguous"
SKIP_INSIDE_SNIPPET = "inside_snippet"
SKIP_RENDERED_TEXT = "rendered_text"
SKIP_INSIDE_DYNAMIC_VARIABLE = "inside_dynamic_variable"
SKIP_MISSING_EDGE = "missing_edge"
SKIP_EXTERNAL = "external"
SKIP_STALE = "stale"
SKIP_UNKNOWN_TARGET = "unknown_target"

_PLACEHOLDER = re.compile(r"\{\{\s*\w+\s*\}\}|\{%\s*\w+\s*%\}")
_MAX_RENDERED_CONTEXT = 200


def _normalised_pattern(text: str) -> re.Pattern[str] | None:
    tokens = text.split()
    if not tokens:
        return None
    return re.compile(r"\s+".join(re.escape(token) for token in tokens))


def _find_spans(text: str, needle: str) -> tuple[list[tuple[int, int]], bool]:
    """Spans of needle in text: exact matches, else whitespace-normalised ones."""
    exact = []
    start = text.find(needle)
    while start != -1:
        exact.append((start, start + len(needle)))
        start = text.find(needle, start + len(needle))
    if exact:
        return exact, False
    pattern = _normalised_pattern(needle)
    if pattern is None:
        return [], False
    return [m.span() for m in pattern.finditer(text)], True


def _suffix_pattern(text: str) -> str:
    pattern = ""
    for char in text[-_MAX_RENDERED_CONTEXT:]:
        pattern = f"(?:{pattern}{re.escape(char)})?"
    return pattern


def _prefix_pattern(text: str) -> str:
    pattern = ""
    for char in reversed(text[:_MAX_RENDERED_CONTEXT]):
        pattern = f"(?:{re.escape(char)}{pattern})?"
    return pattern


def matches_rendered_text(text: str, needle: str) -> bool:
    """Whether needle could be text as rendered, with values in place of its placeholders.

    The needle must span at least one placeholder and contain some literal text
    around it."""
    chunks = _PLACEHOLDER.split(text)
    if len(chunks) < 2:
        return False
    for first in range(len(chunks) - 1):
        for last in range(first + 1, len(chunks)):
            middle = chunks[first + 1 : last]
            parts = [f"(?P<head>{_suffix_pattern(chunks[first])})"]
            for chunk in middle:
                parts.extend([".+?", re.escape(chunk)])
            parts.extend([".+?", f"(?P<tail>{_prefix_pattern(chunks[last])})"])
            match = re.fullmatch("".join(parts), needle, re.DOTALL)
            if match is None:
                continue
            literal = match.group("head") + "".join(middle) + match.group("tail")
            if literal.strip():
                return True
    return False


def _snippet_containing(graph: AgentGraph, text: str, needle: str) -> str | None:
    for name in extract_snippet_refs(text):
        body = graph.snippets.get(name)
        if body is not None and _find_spans(body, needle)[0]:
            return name
    return None


def _variable_containing(dynamic_variables: dict[str, str] | None, needle: str) -> str | None:
    for name, value in (dynamic_variables or {}).items():
        if value is not None and _find_spans(str(value), needle)[0]:
            return name
    return None


def _skip(change: PromptChange, reason: str, detail: str | None = None) -> SkippedChange:
    return SkippedChange(change=change, reason=reason, detail=detail)


def _apply_one(
    graph: AgentGraph,
    anchor: Anchor,
    change: PromptChange,
    dynamic_variables: dict[str, str] | None,
) -> AppliedChange | SkippedChange:
    resolution = resolve(anchor, graph)
    if resolution.status == "stale":
        return _skip(change, SKIP_STALE, anchor.label)
    text = resolution.text or ""
    spans, normalised = _find_spans(text, change.original_text)
    if len(spans) > 1:
        return _skip(change, SKIP_AMBIGUOUS, f"{len(spans)} matches")
    if not spans:
        snippet = _snippet_containing(graph, text, change.original_text)
        if snippet is not None:
            return _skip(change, SKIP_INSIDE_SNIPPET, snippet)
        variable = _variable_containing(dynamic_variables, change.original_text)
        if variable is not None:
            return _skip(change, SKIP_INSIDE_DYNAMIC_VARIABLE, variable)
        if matches_rendered_text(text, change.original_text):
            return _skip(change, SKIP_RENDERED_TEXT)
        return _skip(change, SKIP_NOT_FOUND)
    start, end = spans[0]
    set_text(graph, anchor, text[:start] + change.proposed_text + text[end:])
    return AppliedChange(change=change, normalised=normalised)


def apply_changes(
    graph: AgentGraph,
    changes: list[PromptChange],
    dynamic_variables: dict[str, str] | None = None,
) -> tuple[AgentGraph, list[AppliedChange], list[SkippedChange]]:
    """Apply changes in order to a copy of the graph by replacing each original_text.

    A change applies when its original_text occurs exactly once in the anchored
    text, or, failing that, exactly once after normalising whitespace. Anything
    else is skipped with a reason. Changes anchored to a dynamic variable are always
    skipped as external, and a change whose original_text is found only inside one
    of dynamic_variables' values (the values of the calls it concerns) is skipped
    with that variable's name. The input graph is not modified."""
    modified = graph.model_copy(deep=True)
    applied: list[AppliedChange] = []
    skipped: list[SkippedChange] = []
    for change in changes:
        if change.anchor.kind == AnchorKind.DYNAMIC_VARIABLE:
            skipped.append(_skip(change, SKIP_EXTERNAL, change.anchor.variable_name))
            continue
        if not change.original_text.strip():
            skipped.append(_skip(change, SKIP_EMPTY))
            continue
        anchor = complete_anchor(change.anchor, modified)
        if anchor is None:
            skipped.append(_skip(change, SKIP_UNKNOWN_TARGET, change.anchor.kind.value))
            continue
        if anchor.kind == AnchorKind.MISSING_EDGE:
            skipped.append(_skip(change, SKIP_MISSING_EDGE))
            continue
        outcome = _apply_one(modified, anchor, change, dynamic_variables)
        if isinstance(outcome, AppliedChange):
            applied.append(outcome)
        else:
            skipped.append(outcome)
    return modified, applied, skipped
