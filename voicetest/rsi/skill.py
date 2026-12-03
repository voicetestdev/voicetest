"""Improvement skill: an Agent Skills-format skill for analysing and fixing one agent.

The skill is only for the work of improving the agent; it is never given to the
agent. `SKILL.md` holds generic guidance and a short summary of the agent,
`references/guidelines.md` the agent's active guidelines, and `references/notes.md`
free text written by people."""

from collections.abc import Iterable
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.anchor import Anchor
from voicetest.models.guideline import GuidelineRecord
from voicetest.models.guideline import GuidelineScope
from voicetest.models.guideline import GuidelineStatus


SKILL_FILE = "SKILL.md"
GUIDELINES_FILE = "references/guidelines.md"
NOTES_FILE = "references/notes.md"
SKILL_FILES = (SKILL_FILE, GUIDELINES_FILE, NOTES_FILE)

NO_GUIDELINES = "None."

_MAX_NAME = 64

_SKILL_TEMPLATE = """---
name: {name}
description: {description}
---

# Improving {agent_name}

Use this skill when analysing why a conversation with the voice agent "{agent_name}"
failed a metric, and when deciding what to change in the agent to fix it. It is about
improving the agent. It is never part of the agent's own prompts.

## This agent

{summary}

## Reading a diagnosis

A diagnosis names a root cause, the anchors where the failure originates, and quotes
from the transcript turns that show it. Check each quote against its turn before
trusting it. Compare the failed metric's criterion with what the agent actually said:
a judge can misread a transcript, and some failures come from the caller's data
rather than the agent.

## Anchors

Every editable text in the agent graph has an anchor label:

- `general_prompt`: the prompt shared by every node.
- `node <node_id>`: a node's prompt.
- `edge <edge_id>`: the condition of an edge between two nodes.
- `global_entry <node_id>`: when a global node can be entered from anywhere.
- `go_back <go_back_id>`: when a global node returns to where it came from.
- `snippet <name>`: a shared text block included in other prompts.
- `missing_edge <node_id> -> <target_node_id>`: an edge that should exist but doesn't.
  Diagnose-only: a fix changes text, so it cannot add the edge.
- `dynamic_variable <name>`: a value supplied by the caller at runtime. Diagnose-only:
  the value comes from the caller's own systems, so report it there instead of
  compensating for it in a prompt.

## Making changes

- Change as little text as possible. Each change replaces `original_text`, copied
  verbatim from one anchor and long enough to occur there only once, with
  `proposed_text`.
- Never add or remove edges, and never edit text that comes from a dynamic variable.
- Every attempt is complete and relative to the same base version: a revision
  replaces the previous attempt's changes, it does not build on them.

## Verdicts

Each fix is checked by replaying recorded calls against the changed agent and
judging them again, call by call, against a baseline replay of the unchanged agent.
A metric regresses when it goes from pass to fail or its score drops by more than the
tolerance (default 0.1), and improves the other way round; otherwise it is unchanged.
In order of precedence:

- `regressed`: some metric regressed on a call whose replay had not diverged from its
  baseline before the turn the metric is about. Regressions on diverged calls are
  reported but do not decide the verdict.
- `fixed`: every target metric passes.
- `improved`: some metric improved.
- `no_change`: anything else.

## Using the guidelines

[references/guidelines.md](references/guidelines.md) holds rules learned from this
agent's past findings, grouped by scope: the whole agent, one metric, or one node or
edge. Apply a guideline when its cue matches the failure in front of you. Each lists
the findings it came from. Guidelines describe how to diagnose and fix this agent;
they never describe how the agent should behave.

## References

- [references/guidelines.md](references/guidelines.md): this agent's guidelines.
- [references/notes.md](references/notes.md): notes written by people.
"""


def skill_name(agent_name: str) -> str:
    """The skill's name: lowercase letters, digits and hyphens, at most 64 characters."""
    slug = re.sub(r"[^a-z0-9]+", "-", agent_name.lower()).strip("-")
    return f"improve-{slug or 'agent'}"[:_MAX_NAME].rstrip("-")


def agent_summary(graph: AgentGraph, metrics: MetricsConfig | None) -> str:
    """A short summary of the agent: platform, nodes, global nodes and metrics."""
    types: dict[str, int] = {}
    for node in graph.nodes.values():
        types[node.node_type.value] = types.get(node.node_type.value, 0) + 1
    breakdown = ", ".join(f"{count} {kind}" for kind, count in sorted(types.items()))
    global_nodes = sorted(n.id for n in graph.nodes.values() if n.global_node_setting)
    lines = [
        f"- Platform: {graph.source_type}",
        f"- Nodes: {len(graph.nodes)} ({breakdown})" if breakdown else "- Nodes: 0",
        f"- Entry node: `{graph.entry_node_id}`",
        "- Global nodes: " + (", ".join(f"`{n}`" for n in global_nodes) or "none"),
    ]
    if graph.snippets:
        lines.append("- Snippets: " + ", ".join(f"`{s}`" for s in sorted(graph.snippets)))
    enabled = [m for m in (metrics.global_metrics if metrics else []) if m.enabled]
    if enabled:
        lines.append("- Global metrics: " + ", ".join(m.name for m in enabled))
    if metrics is not None:
        lines.append(f"- Default metric threshold: {metrics.threshold}")
    return "\n".join(lines)


def _description(agent_name: str) -> str:
    text = (
        f'Diagnose failed conversations of the voice agent "{agent_name}" and decide '
        "minimal prompt and edge-condition changes to fix them. Use when analysing a "
        "failed metric or proposing a fix for this agent."
    )
    return json.dumps(text)


def _scope_order(scope: GuidelineScope) -> tuple[int, str]:
    rank = {"agent": 0, "metric": 1, "anchor": 2}[scope.type]
    return rank, scope.label


def _evidence_line(guideline: GuidelineRecord) -> str:
    links = []
    for row in guideline.live_evidence:
        link = f"finding `{row.finding_id}`"
        if row.fix_attempt_id:
            link += f" (attempt `{row.fix_attempt_id}`)"
        links.append(link)
    return "Evidence: " + (", ".join(links) or "none")


def render_guidelines(guidelines: Iterable[GuidelineRecord]) -> str:
    """`references/guidelines.md`: active guidelines grouped by scope."""
    active = [g for g in guidelines if g.status == GuidelineStatus.ACTIVE]
    lines = ["# Guidelines", ""]
    if not active:
        lines.append("No guidelines yet. They are proposed when findings close and")
        lines.append("added here once a person accepts them.")
        return "\n".join(lines) + "\n"
    groups: dict[tuple[int, str], list[GuidelineRecord]] = {}
    for guideline in active:
        groups.setdefault(_scope_order(guideline.scope), []).append(guideline)
    titles = {0: "Whole agent", 1: "Metric", 2: "Anchor"}
    for (rank, label), members in sorted(groups.items()):
        title = titles[rank] if rank == 0 else f"{titles[rank]}: {label}"
        lines.extend([f"## {title}", ""])
        for guideline in members:
            lines.append(f"### {guideline.kind.value} `{guideline.id}`")
            lines.append("")
            lines.append(f"- When: {guideline.cue}")
            lines.append(f"- Do: {guideline.action}")
            if guideline.metric_wording:
                lines.append(f"- Clearer metric wording: {guideline.metric_wording}")
            lines.append(f"- {_evidence_line(guideline)}")
            lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def render_notes(notes: str) -> str:
    """`references/notes.md`: notes written by people, as given."""
    body = notes.strip()
    return "# Notes\n\n" + (body + "\n" if body else "No notes yet.\n")


def render_skill(
    agent_name: str,
    graph: AgentGraph,
    metrics: MetricsConfig | None,
    guidelines: Iterable[GuidelineRecord],
    notes: str,
) -> dict[str, str]:
    """Render the skill's files, keyed by their path inside the skill directory."""
    return {
        SKILL_FILE: _SKILL_TEMPLATE.format(
            name=skill_name(agent_name),
            description=_description(agent_name),
            agent_name=agent_name,
            summary=agent_summary(graph, metrics),
        ),
        GUIDELINES_FILE: render_guidelines(guidelines),
        NOTES_FILE: render_notes(notes),
    }


def skill_hash(files: dict[str, str]) -> str:
    """Hash of the rendered files, to tell whether a rendering is a new revision."""
    canonical = json.dumps(files, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def skill_zip(name: str, files: dict[str, str]) -> bytes:
    """The skill as a zip holding one directory named after the skill."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.writestr(f"{name}/{path}", files[path])
    return buffer.getvalue()


def write_skill(directory: Path, files: dict[str, str]) -> None:
    """Write the skill's files under directory, replacing earlier renderings."""
    for path, content in files.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


def _same_place(scope_anchor: Anchor, anchor: Anchor) -> bool:
    if scope_anchor.label == anchor.label:
        return True
    return scope_anchor.node_id is not None and scope_anchor.node_id == anchor.node_id


def scope_matches(
    scope: GuidelineScope,
    *,
    metric_keys: Iterable[str] = (),
    node_ids: Iterable[str] = (),
    anchors: Iterable[Anchor] = (),
) -> bool:
    """Whether a guideline's scope matches a failure's metrics, visited nodes or anchors."""
    if scope.type == "agent":
        return True
    if scope.type == "metric":
        return scope.metric_key is not None and scope.metric_key in set(metric_keys)
    if scope.anchor is None:
        return False
    if any(_same_place(scope.anchor, anchor) for anchor in anchors):
        return True
    return scope.anchor.node_id is not None and scope.anchor.node_id in set(node_ids)


def format_guidelines(guidelines: Iterable[GuidelineRecord]) -> str:
    """Guidelines as text for a diagnosis or fix prompt."""
    lines = [
        f"- [{g.scope.label}] When: {g.cue} Do: {g.action}"
        for g in sorted(guidelines, key=lambda g: _scope_order(g.scope))
    ]
    return "\n".join(lines) or NO_GUIDELINES
