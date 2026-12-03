"""Diagnosis judge for post-run failure analysis and fix suggestion."""

import ast
import json
import logging
import re

import dspy
from pydantic import BaseModel
from pydantic import ValidationError

from voicetest.llm import call_llm
from voicetest.models.agent import AgentGraph
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixAttemptResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import GroupedFailure
from voicetest.models.diagnosis import GroupedFinding
from voicetest.models.diagnosis import MetricOutcome
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import ProposedGuideline
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.anchors import parse_label
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import format_graph_for_diagnosis
from voicetest.rsi.skill import NO_GUIDELINES
from voicetest.util.retry import OnErrorCallback


logger = logging.getLogger(__name__)


ANCHOR_DESC = (
    "anchor (a label copied from the graph without its square brackets, e.g. "
    '"general_prompt", "node <node_id>", "edge <edge_id>", "global_entry <node_id>", '
    '"go_back <go_back_id>", "snippet <name>"'
)

CHANGES_DESC = (
    "JSON array of changes. Each object has: "
    + ANCHOR_DESC
    + "), original_text (text copied verbatim from that anchor as shown in the graph, "
    "long enough to occur there only once), proposed_text (the replacement for "
    "original_text only), rationale"
)


class DiagnoseFailureSignature(dspy.Signature):
    """Diagnose why a voice agent conversation failed from its graph, transcript, and metrics.

    Identify WHERE in the multi-prompt system (general prompt, snippets, node prompts,
    edge conditions, global node entry and go-back conditions) the failure originates,
    and WHY, citing specific prompt text and graph structure. Refer to places in the
    graph by the anchor labels shown in square brackets."""

    graph_structure: str = dspy.InputField(
        desc="Agent graph text with an anchor label in square brackets on each editable text"
    )
    transcript: str = dspy.InputField(
        desc="Conversation transcript; each line starts with its turn index, then its node_id"
    )
    nodes_visited: list[str] = dspy.InputField(desc="Sequence of node IDs the agent traversed")
    failed_metrics: str = dspy.InputField(
        desc="Failed metric evaluations with scores, thresholds, and reasoning"
    )
    test_scenario: str = dspy.InputField(
        desc="The user prompt / test scenario that was being tested"
    )
    guidelines: str = dspy.InputField(
        desc=(
            "Guidelines learned from this agent's past findings on how to diagnose and fix "
            "it; apply those whose cue matches. They guide this analysis only, never the agent"
        )
    )

    root_cause: str = dspy.OutputField(desc="Root cause of the failure in 1-2 sentences")
    fault_locations: str = dspy.OutputField(
        desc=(
            "JSON array of fault locations. Each object has: "
            + ANCHOR_DESC
            + ', "missing_edge <node_id> -> <target_node_id>" for an edge that should '
            'exist but doesn\'t, or "dynamic_variable <name>" when a value supplied by the '
            "caller at runtime caused the failure), relevant_text (exact text at that anchor "
            "as shown in the graph), explanation"
        )
    )
    transcript_evidence: str = dspy.OutputField(
        desc=(
            "JSON array of objects with turn_index (the transcript line's turn index) and "
            "quote (text copied verbatim from that turn) that demonstrate the failure"
        )
    )


class SuggestFixSignature(dspy.Signature):
    """Suggest concrete text changes to fix a diagnosed failure.

    Given the diagnosis, propose minimal text changes that would resolve the issue.
    Each change replaces original_text, quoted exactly from one anchor, with
    proposed_text. Only suggest changes to text: edges cannot be added or removed, and
    dynamic variable values are supplied by the caller and cannot be changed."""

    graph_structure: str = dspy.InputField(
        desc="Agent graph text with an anchor label in square brackets on each editable text"
    )
    diagnosis_summary: str = dspy.InputField(
        desc="Root cause analysis and fault locations from diagnosis"
    )
    failed_metrics: str = dspy.InputField(
        desc="Failed metric evaluations with scores, thresholds, and reasoning"
    )
    guidelines: str = dspy.InputField(
        desc=(
            "Guidelines learned from this agent's past findings on how to diagnose and fix "
            "it; apply those whose cue matches. They guide this analysis only, never the agent"
        )
    )

    changes: str = dspy.OutputField(desc=CHANGES_DESC)
    summary: str = dspy.OutputField(desc="Brief summary of all proposed changes")
    confidence: float = dspy.OutputField(desc="Confidence that changes will fix the issue, 0.0-1.0")


class ReviseFixSignature(dspy.Signature):
    """Revise previous fix attempts based on how they performed.

    Every previous attempt was applied to the same base graph shown here, not on top
    of each other. Propose a complete set of changes relative to this base graph: it
    replaces the previous attempts' changes entirely. Analyze what improved, what
    regressed, which changes were skipped and why, and propose revised changes."""

    graph_structure: str = dspy.InputField(
        desc="Base agent graph that every attempt's changes are applied to, with anchor labels"
    )
    original_diagnosis: str = dspy.InputField(desc="Original root cause analysis")
    fault_locations: str = dspy.InputField(desc="Fault locations from the diagnosis")
    previous_attempts: str = dspy.InputField(
        desc=(
            "Every previous attempt in order: changes applied, changes skipped with reasons, "
            "and per-metric outcomes"
        )
    )
    guidelines: str = dspy.InputField(
        desc=(
            "Guidelines learned from this agent's past findings on how to diagnose and fix "
            "it; apply those whose cue matches. They guide this analysis only, never the agent"
        )
    )

    changes: str = dspy.OutputField(desc=CHANGES_DESC)
    summary: str = dspy.OutputField(desc="Brief summary of revised changes")
    confidence: float = dspy.OutputField(
        desc="Confidence that revised changes will fix the issue, 0.0-1.0"
    )


class GroupFailuresSignature(dspy.Signature):
    """Group diagnosed failures at one place in a voice agent graph by root cause.

    Failures belong together only when one change to the agent would fix them all.
    Match each group against the open findings at the same place: name a finding only
    when it describes the same problem as the group."""

    place: str = dspy.InputField(desc="The node or anchor kind every failure points at")
    failures: str = dspy.InputField(
        desc="Numbered failures, each with its root cause, anchors and failed metrics"
    )
    open_findings: str = dspy.InputField(
        desc="Labelled open findings at the same place, each with its root cause and anchors"
    )

    groups: str = dspy.OutputField(
        desc=(
            "JSON array of groups. Each object has failures (array of failure numbers), "
            "finding (the label of the open finding describing the same problem, or null) "
            "and root_cause (the shared root cause in 1-2 sentences). Every failure "
            "number appears in exactly one group"
        )
    )


class ProposeGuidelineSignature(dspy.Signature):
    """Write a guideline for the people and LLMs who diagnose and fix a voice agent.

    The guideline is learned from a closed finding. Its cue says when it applies, in
    terms of metrics, anchors and situations; its action says how to diagnose or fix
    the agent in that case. Never describe how the agent should behave, and never quote
    a transcript or a caller."""

    kind: str = dspy.InputField(desc="The kind of guideline and what it records, in outline")
    finding: str = dspy.InputField(desc="The finding's status and root cause")
    anchors: str = dspy.InputField(desc="Anchor labels the finding or its fix points at")
    evidence: str = dspy.InputField(desc="Failed metrics in the finding's evidence, with counts")
    attempts: str = dspy.InputField(desc="The finding's fix attempts, their changes and verdicts")

    cue: str = dspy.OutputField(desc="When the guideline applies, in one sentence")
    action: str = dspy.OutputField(
        desc="What to check or change when diagnosing or fixing the agent, in 1-2 sentences"
    )
    metric_wording: str = dspy.OutputField(
        desc="For judge_caution only: clearer wording for the metric's criterion; else empty"
    )


class DiagnosisJudge:
    """Diagnose test failures and suggest prompt and edge condition fixes."""

    def __init__(self, model: str):
        self.model = model

        self._mock_mode = False
        self._mock_diagnosis: Diagnosis | None = None
        self._mock_fix: FixSuggestion | None = None

    async def diagnose(
        self,
        graph: AgentGraph,
        transcript: list[Message],
        nodes_visited: list[str],
        failed_metrics: list[MetricResult],
        test_scenario: str,
        on_error: OnErrorCallback | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> Diagnosis:
        """Diagnose where and why a test failed.

        dynamic_variables are the call's runtime variable values, shown to the judge
        so it can attribute a failure to them; guidelines are the agent's matching
        improvement guidelines."""
        if self._mock_mode and self._mock_diagnosis:
            return self._mock_diagnosis

        result = await call_llm(
            self.model,
            DiagnoseFailureSignature,
            on_error=on_error,
            predictor_class=dspy.ChainOfThought,
            graph_structure=format_graph_for_diagnosis(graph, dynamic_variables),
            transcript=self._format_transcript_with_nodes(transcript),
            nodes_visited=nodes_visited,
            failed_metrics=self._format_failed_metrics(failed_metrics),
            test_scenario=test_scenario,
            guidelines=guidelines or NO_GUIDELINES,
        )

        return Diagnosis(
            fault_locations=self._parse_fault_locations(result.fault_locations, graph),
            root_cause=result.root_cause,
            transcript_evidence=_parse_evidence(result.transcript_evidence),
        )

    async def suggest_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        failed_metrics: list[MetricResult],
        on_error: OnErrorCallback | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Suggest concrete text changes to fix a diagnosed issue."""
        if self._mock_mode and self._mock_fix:
            return self._mock_fix

        diagnosis_summary = (
            f"Root cause: {diagnosis.root_cause}\nFault locations:\n"
            + self._format_fault_locations(diagnosis, graph)
        )

        result = await call_llm(
            self.model,
            SuggestFixSignature,
            on_error=on_error,
            predictor_class=dspy.ChainOfThought,
            graph_structure=format_graph_for_diagnosis(graph, dynamic_variables),
            diagnosis_summary=diagnosis_summary,
            failed_metrics=self._format_failed_metrics(failed_metrics),
            guidelines=guidelines or NO_GUIDELINES,
        )

        return FixSuggestion(
            changes=self._parse_changes(result.changes, graph),
            summary=result.summary,
            confidence=float(result.confidence),
        )

    async def revise_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        attempts: list[FixAttemptResult],
        on_error: OnErrorCallback | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Revise a fix given every previous attempt, each applied to the same base graph."""
        if self._mock_mode and self._mock_fix:
            return self._mock_fix

        result = await call_llm(
            self.model,
            ReviseFixSignature,
            on_error=on_error,
            predictor_class=dspy.ChainOfThought,
            graph_structure=format_graph_for_diagnosis(graph, dynamic_variables),
            original_diagnosis=diagnosis.root_cause,
            fault_locations=self._format_fault_locations(diagnosis, graph),
            previous_attempts=self._format_attempts(attempts, graph),
            guidelines=guidelines or NO_GUIDELINES,
        )

        return FixSuggestion(
            changes=self._parse_changes(result.changes, graph),
            summary=result.summary,
            confidence=float(result.confidence),
        )

    async def group_failures(
        self,
        place: str,
        failures: list[GroupedFailure],
        open_findings: list[GroupedFinding],
        on_error: OnErrorCallback | None = None,
    ) -> list[FailureGroup]:
        """Partition failures at one place by root cause and match each part to an open finding.

        Failures the model leaves out or names twice end up in a group of their own."""
        result = await call_llm(
            self.model,
            GroupFailuresSignature,
            on_error=on_error,
            predictor_class=dspy.ChainOfThought,
            place=place,
            failures="\n".join(
                f"{i}. Root cause: {f.root_cause}\n   Anchors: {', '.join(f.anchors) or 'none'}"
                f"\n   Failed metrics: {', '.join(f.metrics) or 'none'}"
                for i, f in enumerate(failures, 1)
            ),
            open_findings="\n".join(
                f"{f.label}: {f.root_cause}\n   Anchors: {', '.join(f.anchors) or 'none'}"
                for f in open_findings
            )
            or "None",
        )
        labels = {f.label for f in open_findings}
        return _partition(result.groups, len(failures), labels, failures)

    async def propose_guideline(
        self,
        kind: str,
        finding: str,
        anchors: list[str],
        evidence: str,
        attempts: str,
        on_error: OnErrorCallback | None = None,
    ) -> ProposedGuideline:
        """Write a guideline's cue, action and, for judge_caution, clearer metric wording."""
        result = await call_llm(
            self.model,
            ProposeGuidelineSignature,
            on_error=on_error,
            predictor_class=dspy.ChainOfThought,
            kind=kind,
            finding=finding,
            anchors=", ".join(anchors) or "none",
            evidence=evidence or "none",
            attempts=attempts or "none",
        )
        return ProposedGuideline(
            cue=str(result.cue).strip(),
            action=str(result.action).strip(),
            metric_wording=str(result.metric_wording or "").strip() or None,
        )

    def _format_transcript_with_nodes(self, transcript: list[Message]) -> str:
        """Format transcript lines as `turn_index [node_id] ROLE: content`."""
        lines = []
        for index, msg in enumerate(transcript):
            node_id = msg.metadata.get("node_id")
            node = f"[{node_id}] " if node_id else ""
            lines.append(f"{index} {node}{msg.role.upper()}: {msg.content}")
        return "\n".join(lines)

    def _format_fault_locations(self, diagnosis: Diagnosis, graph: AgentGraph) -> str:
        """Format fault locations by anchor label, with their text and explanation."""
        lines = []
        for loc in diagnosis.fault_locations:
            lines.append(f"  - [{_location_label(loc, graph)}] {loc.explanation}")
            if loc.relevant_text:
                lines.append(f"    text: {loc.relevant_text}")
        return "\n".join(lines)

    def _format_attempts(self, attempts: list[FixAttemptResult], graph: AgentGraph) -> str:
        """Format previous attempts: applied and skipped changes, and metric outcomes."""
        blocks = []
        for attempt in attempts:
            verdict = f" (verdict: {attempt.verdict.value})" if attempt.verdict else ""
            lines = [f"Attempt {attempt.iteration}{verdict}"]
            lines.append("Changes applied:" if attempt.changes_applied else "No changes applied.")
            for change in attempt.changes_applied:
                lines.extend(_format_change(change, graph))
            if attempt.changes_skipped:
                lines.append("Changes skipped:")
                for skipped in attempt.changes_skipped:
                    reason = (
                        f"{skipped.reason} {skipped.detail}" if skipped.detail else skipped.reason
                    )
                    lines.extend(_format_change(skipped.change, graph))
                    lines.append(f"    skipped: {reason}")
            if attempt.outcomes:
                lines.append("Metric outcomes:")
                lines.extend(_format_outcome(o) for o in attempt.outcomes)
            elif attempt.metric_results:
                lines.append("Metric results:")
                metrics = [MetricResult.model_validate(m) for m in attempt.metric_results]
                lines.append(self._format_all_metrics(metrics))
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def _format_failed_metrics(self, metrics: list[MetricResult]) -> str:
        """Format only the failed metrics with score, threshold, and reasoning."""
        failed = [m for m in metrics if not m.passed]
        if not failed:
            return ""

        lines = []
        for m in failed:
            lines.append(
                f"FAILED: {m.metric}\n"
                f"  Score: {m.score} (threshold: {m.threshold})\n"
                f"  Reasoning: {m.reasoning}"
            )

        return "\n".join(lines)

    def _format_all_metrics(self, metrics: list[MetricResult]) -> str:
        """Format all metrics (for revision context)."""
        lines = []
        for m in metrics:
            status = "PASSED" if m.passed else "FAILED"
            lines.append(
                f"{status}: {m.metric}\n"
                f"  Score: {m.score} (threshold: {m.threshold})\n"
                f"  Reasoning: {m.reasoning}"
            )
        return "\n".join(lines)

    def _parse_fault_locations(
        self, raw: str, graph: AgentGraph | None = None
    ) -> list[FaultLocation]:
        """Parse fault locations from LLM JSON output, resolving anchor labels."""
        return _parse_items(raw, FaultLocation, "fault locations", graph)

    def _parse_changes(self, raw: str, graph: AgentGraph | None = None) -> list[PromptChange]:
        """Parse prompt changes from LLM JSON output, resolving anchor labels."""
        return _parse_items(raw, PromptChange, "changes", graph)


def _partition(
    raw: str, count: int, labels: set[str], failures: list[GroupedFailure]
) -> list[FailureGroup]:
    try:
        data = _load_list(raw)
    except (ValueError, SyntaxError):
        logger.warning("Failed to parse failure groups: %s", raw[:200])
        data = []
    seen: set[int] = set()
    groups = []
    for item in data:
        if not isinstance(item, dict):
            continue
        members = []
        for number in item.get("failures") or []:
            index = int(number) - 1 if str(number).strip().lstrip("-").isdigit() else -1
            if 0 <= index < count and index not in seen:
                seen.add(index)
                members.append(index)
        if not members:
            continue
        finding = item.get("finding")
        groups.append(
            FailureGroup(
                failures=members,
                finding=finding if finding in labels else None,
                root_cause=str(item.get("root_cause") or "").strip()
                or failures[members[0]].root_cause,
            )
        )
    for index in range(count):
        if index not in seen:
            groups.append(FailureGroup(failures=[index], root_cause=failures[index].root_cause))
    return groups


def _location_label(location: FaultLocation | PromptChange, graph: AgentGraph) -> str:
    return (complete_anchor(location.anchor, graph) or location.anchor).label


def _format_change(change: PromptChange, graph: AgentGraph) -> list[str]:
    return [
        f"  - [{_location_label(change, graph)}]",
        f"    original_text: {change.original_text}",
        f"    proposed_text: {change.proposed_text}",
    ]


def _format_outcome(outcome: MetricOutcome) -> str:
    def score(passed: bool | None, value: float | None) -> str:
        if passed is None:
            return "n/a"
        status = "pass" if passed else "fail"
        return f"{status} {value}" if value is not None else status

    notes = []
    if outcome.target:
        notes.append("target")
    if outcome.diverged:
        notes.append("call diverged from its baseline before this metric's turn")
    call = f" call {outcome.source_result_id}" if outcome.source_result_id else ""
    suffix = f" ({'; '.join(notes)})" if notes else ""
    return (
        f"  - {outcome.outcome.value}:{call} {outcome.metric}: "
        f"{score(outcome.baseline_passed, outcome.baseline_score)} -> "
        f"{score(outcome.new_passed, outcome.new_score)}{suffix}"
    )


def _parse_evidence(raw: str) -> list[EvidenceQuote]:
    """Parse transcript evidence quotes, keeping unparseable output as one quote."""
    try:
        data = _load_list(raw)
    except (ValueError, SyntaxError):
        return [EvidenceQuote(quote=raw.strip())] if raw.strip() else []
    quotes = []
    for item in data:
        if isinstance(item, str):
            quotes.append(EvidenceQuote(quote=item))
            continue
        try:
            quotes.append(EvidenceQuote.model_validate(item))
        except ValidationError:
            logger.warning("Skipping invalid evidence entry: %s", str(item)[:200])
    return quotes


def _with_anchor(item: object, graph: AgentGraph | None) -> object:
    """Replace an item's anchor label with the anchor it names."""
    if graph is None or not isinstance(item, dict) or not isinstance(item.get("anchor"), str):
        return item
    fields = dict(item)
    anchor = parse_label(fields.pop("anchor"), graph)
    if anchor is not None:
        fields["anchor"] = anchor
    return fields


def _load_list(raw: str) -> list:
    """Load a JSON array from LLM output, tolerating code fences and Python literals.

    Small models often answer with a Python repr (single quotes, None) instead
    of JSON."""
    text = raw.strip()
    fence = re.match(r"^```[\w-]*\n(.*?)\n?```$", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = ast.literal_eval(text)
    return data if isinstance(data, list) else [data]


def _parse_items[T: BaseModel](
    raw: str, model: type[T], label: str, graph: AgentGraph | None = None
) -> list[T]:
    """Parse a list of `model` from LLM output, skipping items that don't validate."""
    try:
        data = _load_list(raw)
    except (ValueError, SyntaxError):
        logger.warning("Failed to parse %s: %s", label, raw[:200])
        return []
    items = []
    for item in data:
        try:
            items.append(model.model_validate(_with_anchor(item, graph)))
        except ValidationError:
            logger.warning("Skipping invalid %s entry: %s", label, str(item)[:200])
    return items
