"""Guideline service: guidelines learned from closed findings, and the improvement skill.

Guidelines and the skill are only for improving the agent (diagnosis and fix
prompts, and outside agents doing the same work). They are never given to the agent."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
import logging
import os
from pathlib import Path

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import ProposedGuideline
from voicetest.models.finding import FindingStatus
from voicetest.models.guideline import GuidelineDecision
from voicetest.models.guideline import GuidelineKind
from voicetest.models.guideline import GuidelineRecord
from voicetest.models.guideline import GuidelineScope
from voicetest.models.guideline import GuidelineStats
from voicetest.models.guideline import GuidelineStatus
from voicetest.models.guideline import GuidelineUseMode
from voicetest.models.guideline import OutcomeStats
from voicetest.models.guideline import SkillRecord
from voicetest.models.results import MetricResult
from voicetest.rsi.evidence import normalise
from voicetest.rsi.metrics import with_identity
from voicetest.rsi.skill import format_guidelines
from voicetest.rsi.skill import render_skill
from voicetest.rsi.skill import scope_matches
from voicetest.rsi.skill import skill_hash
from voicetest.rsi.skill import skill_name
from voicetest.rsi.skill import skill_zip
from voicetest.rsi.skill import write_skill
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.settings import SettingsService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import GuidelineRepository
from voicetest.storage.repositories import RunRepository
from voicetest.storage.repositories import SkillRevisionRepository
from voicetest.util.pathutil import resolve_path


_logger = logging.getLogger(__name__)

SKILL_DIR_SUFFIX = ".improve"

CLOSED_STATUSES = frozenset(
    {
        FindingStatus.FIXED,
        FindingStatus.NOT_REPRODUCED,
        FindingStatus.FALSE_POSITIVE,
        FindingStatus.WONT_FIX,
    }
)

_LIVE = [GuidelineStatus.PROPOSED.value, GuidelineStatus.ACTIVE.value]

_MIN_QUOTE = 12

_KIND_OUTLINES = {
    GuidelineKind.JUDGE_CAUTION: (
        "judge_caution: a person marked this finding a false positive, so the judge "
        "misread this metric in this situation. The action says to check the transcript "
        "before diagnosing a failure of this kind. Also propose clearer wording for the "
        "metric's criterion, since the lasting fix belongs in the metric."
    ),
    GuidelineKind.FIX_PATTERN: (
        "fix_pattern: a saved fix attempt fixed this finding. The action says what kind "
        "of change at what kind of anchor fixed this kind of failure."
    ),
    GuidelineKind.REPLAY_GAP: (
        "replay_gap: voicetest's replay did not reproduce this failure. The action says "
        "not to spend fix iterations on failures like it."
    ),
    GuidelineKind.AVOID: (
        "avoid: changes of this kind at this anchor broke other calls. The action says "
        "what to avoid or check first when fixing failures at this anchor."
    ),
}

_DECISIONS = {
    GuidelineDecision.ACCEPT: (GuidelineStatus.ACTIVE, {GuidelineStatus.PROPOSED}),
    GuidelineDecision.REJECT: (GuidelineStatus.RETIRED, {GuidelineStatus.PROPOSED}),
    GuidelineDecision.RETIRE: (
        GuidelineStatus.RETIRED,
        {GuidelineStatus.PROPOSED, GuidelineStatus.ACTIVE},
    ),
}


@dataclass
class GuidelineSelection:
    """The guidelines matching a diagnosis or fix: active ones are given to the prompt,
    proposed ones are only logged as shadow uses."""

    used: list[GuidelineRecord] = field(default_factory=list)
    shadow: list[GuidelineRecord] = field(default_factory=list)

    @property
    def text(self) -> str | None:
        """The used guidelines as prompt text, or None when there are none."""
        return format_guidelines(self.used) if self.used else None


@dataclass
class _Proposal:
    kind: GuidelineKind
    scope: GuidelineScope
    fix_attempt_id: str | None = None


def _anchor(data: dict | None) -> Anchor | None:
    if not data:
        return None
    try:
        return Anchor.model_validate({k: data.get(k) for k in Anchor.model_fields})
    except ValueError:
        return None


def _same_scope(a: GuidelineScope, b: GuidelineScope) -> bool:
    if a.type != b.type:
        return False
    if a.type == "metric":
        return a.metric_key == b.metric_key
    if a.type == "anchor":
        return a.anchor is not None and b.anchor is not None and a.anchor.label == b.anchor.label
    return True


def _outcomes(uses: list[dict]) -> OutcomeStats:
    attempts = {u["fix_attempt_id"]: u for u in uses if u.get("fix_attempt_id")}
    verdicts = Counter(u["verdict"] for u in attempts.values() if u.get("verdict"))
    fixed = [
        u["iteration"]
        for u in attempts.values()
        if u.get("verdict") == AttemptVerdict.FIXED.value and u.get("iteration") is not None
    ]
    return OutcomeStats(
        findings=len({u["finding_id"] for u in uses if u.get("finding_id")}),
        attempts=len(attempts),
        verdicts=dict(verdicts),
        regressions=verdicts.get(AttemptVerdict.REGRESSED.value, 0),
        mean_iterations_to_fixed=sum(fixed) / len(fixed) if fixed else None,
    )


class GuidelineService:
    """Proposes guidelines when findings close, selects them for prompts, and renders
    each agent's improvement skill from the active ones."""

    def __init__(
        self,
        guideline_repo: GuidelineRepository,
        skill_repo: SkillRevisionRepository,
        finding_repo: FindingRepository,
        attempt_repo: FixAttemptRepository,
        run_repo: RunRepository,
        agent_repo: AgentRepository,
        version_service: AgentVersionService,
        diagnosis_service: DiagnosisService,
        settings_service: SettingsService,
    ):
        self._guidelines = guideline_repo
        self._skills = skill_repo
        self._findings = finding_repo
        self._attempts = attempt_repo
        self._runs = run_repo
        self._agents = agent_repo
        self._versions = version_service
        self._diagnosis = diagnosis_service
        self._settings = settings_service

    def list_for_agent(
        self, agent_id: str, statuses: list[str] | None = None
    ) -> list[GuidelineRecord]:
        """An agent's guidelines, oldest first, with evidence and outcome stats."""
        return self._with_stats(self._guidelines.list_for_agent(agent_id, statuses))

    async def propose_for_findings(
        self, finding_ids: list[str], judge_model: str | None = None
    ) -> list[GuidelineRecord]:
        """Propose guidelines from closed findings; open ones propose nothing.

        A finding adds evidence to a live guideline of the same kind and scope instead
        of proposing a second one, and never adds evidence twice. Proposals stay
        `proposed` until a person accepts them."""
        proposed: list[GuidelineRecord] = []
        for finding_id in finding_ids:
            proposed.extend(await self._propose(finding_id, judge_model))
        return proposed

    def decide(
        self, guideline_ids: list[str], decision: str, agent_id: str | None = None
    ) -> list[GuidelineRecord]:
        """Accept or reject proposed guidelines, or retire proposed or active ones.

        Every guideline must exist, and belong to agent_id when given."""
        target, sources = _DECISIONS[GuidelineDecision(decision)]
        rows = self._require(guideline_ids, agent_id)
        for row in rows:
            if GuidelineStatus(row["status"]) not in sources:
                raise InvalidTransitionError(
                    f"Cannot {decision} guideline {row['id']}: it is {row['status']}"
                )
        updated = self._guidelines.update(guideline_ids, status=target.value)
        self._rerender({row["agent_id"] for row in rows})
        return self._with_stats(updated)

    def edit(
        self,
        guideline_id: str,
        *,
        cue: str | None = None,
        action: str | None = None,
        metric_wording: str | None = None,
    ) -> GuidelineRecord:
        """Change a proposed or active guideline's wording."""
        (row,) = self._require([guideline_id], None)
        if row["status"] == GuidelineStatus.RETIRED.value:
            raise InvalidTransitionError(f"Guideline {guideline_id} is retired")
        fields = {
            k: v.strip()
            for k, v in {"cue": cue, "action": action, "metric_wording": metric_wording}.items()
            if v is not None
        }
        if any(k in fields and not fields[k] for k in ("cue", "action")):
            raise ValueError("A guideline needs a cue and an action")
        if "metric_wording" in fields:
            fields["metric_wording"] = fields["metric_wording"] or None
        (updated,) = self._guidelines.update([guideline_id], **fields)
        if row["status"] == GuidelineStatus.ACTIVE.value:
            self._rerender({row["agent_id"]})
        return self._with_stats([updated])[0]

    def withdraw_for_findings(self, finding_ids: list[str]) -> list[GuidelineRecord]:
        """Withdraw the evidence these reopened findings gave, retiring guidelines left
        with none. Returns the guidelines retired."""
        affected = self._guidelines.withdraw_evidence(finding_ids)
        if not affected:
            return []
        records = [GuidelineRecord.model_validate(r) for r in self._guidelines.get_many(affected)]
        bare = [g for g in records if not g.live_evidence and g.status != GuidelineStatus.RETIRED]
        if not bare:
            return []
        retired = self._guidelines.update(
            [g.id for g in bare], status=GuidelineStatus.RETIRED.value
        )
        self._rerender({g.agent_id for g in bare if g.status == GuidelineStatus.ACTIVE})
        return self._with_stats(retired)

    def select(
        self,
        agent_id: str,
        *,
        metric_keys: Iterable[str] = (),
        node_ids: Iterable[str] = (),
        anchors: Iterable[Anchor] = (),
    ) -> GuidelineSelection:
        """The proposed and active guidelines whose scope matches, by scope only."""
        keys, nodes, places = list(metric_keys), list(node_ids), list(anchors)
        selection = GuidelineSelection()
        for row in self._guidelines.list_for_agent(agent_id, _LIVE):
            guideline = GuidelineRecord.model_validate(row)
            if not scope_matches(guideline.scope, metric_keys=keys, node_ids=nodes, anchors=places):
                continue
            if guideline.status == GuidelineStatus.ACTIVE:
                selection.used.append(guideline)
            else:
                selection.shadow.append(guideline)
        return selection

    def record_uses(
        self,
        selection: GuidelineSelection | None,
        *,
        finding_id: str | None = None,
        fix_attempt_id: str | None = None,
    ) -> None:
        """Log which guidelines a diagnosis or attempt used, and which only matched."""
        if selection is None:
            return
        uses = [
            {
                "guideline_id": g.id,
                "finding_id": finding_id,
                "fix_attempt_id": fix_attempt_id,
                "mode": mode.value,
            }
            for mode, members in (
                (GuidelineUseMode.USED, selection.used),
                (GuidelineUseMode.SHADOW, selection.shadow),
            )
            for g in members
        ]
        self._guidelines.add_uses(uses)

    def current_revision(self, agent_id: str, graph: AgentGraph | None = None) -> dict:
        """The skill revision matching the agent's current state, recorded if new."""
        agent = self._require_agent(agent_id)
        latest = self._skills.latest(agent_id)
        return self._revise(agent, graph, latest["notes"] if latest else "", latest)

    def get_skill(self, agent_id: str) -> SkillRecord:
        """The agent's rendered improvement skill and its current revision."""
        agent = self._require_agent(agent_id)
        revision = self.current_revision(agent_id)
        return self._skill_record(agent, revision)

    def export_skill(self, agent_id: str) -> tuple[str, bytes]:
        """The skill as a zip of one directory named after the skill; returns (name, zip)."""
        skill = self.get_skill(agent_id)
        return skill.name, skill_zip(skill.name, skill.files)

    def set_notes(self, agent_id: str, notes: str) -> SkillRecord:
        """Replace the skill's notes written by people; a change makes a new revision."""
        agent = self._require_agent(agent_id)
        revision = self._revise(agent, None, notes, self._skills.latest(agent_id))
        return self._skill_record(agent, revision)

    def _skill_record(self, agent: dict, revision: dict) -> SkillRecord:
        return SkillRecord(
            name=skill_name(agent["name"]),
            revision=revision,
            files=revision["files"],
            notes=revision["notes"],
        )

    def _revise(
        self, agent: dict, graph: AgentGraph | None, notes: str, latest: dict | None
    ) -> dict:
        if graph is None:
            _agent, graph, _version = self._versions.load(agent["id"])
        active = [
            GuidelineRecord.model_validate(r)
            for r in self._guidelines.list_for_agent(agent["id"], [GuidelineStatus.ACTIVE.value])
        ]
        files = render_skill(
            agent["name"], graph, self._agents.get_metrics_config(agent["id"]), active, notes
        )
        content_hash = skill_hash(files)
        if latest is not None and latest["content_hash"] == content_hash:
            return latest
        revision = self._skills.create(
            agent["id"], content_hash=content_hash, files=files, notes=notes
        )
        self._write_to_disk(agent, files)
        return revision

    def _write_to_disk(self, agent: dict, files: dict[str, str]) -> None:
        if not self._settings.get_settings().diagnosis.write_skill_to_disk:
            return
        source_path = agent.get("source_path")
        if not source_path:
            return
        path = Path(resolve_path(source_path))
        if not path.exists() or not os.access(path.parent, os.W_OK):
            _logger.info("Not writing the skill of agent %s: %s is not writable", agent["id"], path)
            return
        try:
            write_skill(path.parent / f"{path.stem}{SKILL_DIR_SUFFIX}", files)
        except OSError as e:
            _logger.warning("Could not write the skill of agent %s: %s", agent["id"], e)

    def _rerender(self, agent_ids: set[str]) -> None:
        for agent_id in agent_ids:
            try:
                self.current_revision(agent_id)
            except (FileNotFoundError, ValueError) as e:
                _logger.warning("Could not render the skill of agent %s: %s", agent_id, e)

    def _require_agent(self, agent_id: str) -> dict:
        agent = self._agents.get(agent_id)
        if agent is None:
            raise NotFoundError(f"Agent not found: {agent_id}")
        return agent

    def _require(self, guideline_ids: list[str], agent_id: str | None) -> list[dict]:
        rows = self._guidelines.get_many(guideline_ids)
        found = {r["id"] for r in rows if agent_id is None or r["agent_id"] == agent_id}
        missing = [i for i in guideline_ids if i not in found]
        if missing or not guideline_ids:
            raise NotFoundError(f"Guideline not found: {', '.join(missing) or '(none given)'}")
        return rows

    def _with_stats(self, rows: list[dict]) -> list[GuidelineRecord]:
        uses: dict[str, list[dict]] = {}
        for use in self._guidelines.list_uses([r["id"] for r in rows]):
            uses.setdefault(use["guideline_id"], []).append(use)
        records = []
        for row in rows:
            mine = uses.get(row["id"], [])
            stats = GuidelineStats(
                used=_outcomes([u for u in mine if u["mode"] == GuidelineUseMode.USED.value]),
                shadow=_outcomes([u for u in mine if u["mode"] == GuidelineUseMode.SHADOW.value]),
            )
            used_in = sorted(
                {
                    u["finding_id"]
                    for u in mine
                    if u["mode"] == GuidelineUseMode.USED.value and u["finding_id"]
                }
            )
            records.append(
                GuidelineRecord.model_validate({**row, "stats": stats, "used_in_findings": used_in})
            )
        return records

    async def _propose(self, finding_id: str, judge_model: str | None) -> list[GuidelineRecord]:
        finding = self._findings.get(finding_id)
        if finding is None:
            raise NotFoundError(f"Finding not found: {finding_id}")
        if FindingStatus(finding["status"]) not in CLOSED_STATUSES:
            return []
        attempts = self._attempts.list_for_finding(finding_id)
        existing = [
            GuidelineRecord.model_validate(r)
            for r in self._guidelines.list_for_agent(finding["agent_id"])
        ]
        results = []
        for proposal in self._proposals(finding, attempts):
            if any(
                g.kind == proposal.kind
                and _same_scope(g.scope, proposal.scope)
                and any(e.finding_id == finding_id for e in g.live_evidence)
                for g in existing
            ):
                continue
            evidence = [{"finding_id": finding_id, "fix_attempt_id": proposal.fix_attempt_id}]
            match = next(
                (
                    g
                    for g in existing
                    if g.kind == proposal.kind
                    and _same_scope(g.scope, proposal.scope)
                    and g.status != GuidelineStatus.RETIRED
                ),
                None,
            )
            if match is not None:
                row = self._guidelines.add_evidence(match.id, evidence)
            else:
                wording = await self._write(proposal, finding, attempts, judge_model)
                row = self._guidelines.create(
                    finding["agent_id"],
                    evidence=evidence,
                    kind=proposal.kind.value,
                    scope=proposal.scope.model_dump(mode="json"),
                    cue=wording.cue,
                    action=wording.action,
                    metric_wording=wording.metric_wording
                    if proposal.kind == GuidelineKind.JUDGE_CAUTION
                    else None,
                    status=GuidelineStatus.PROPOSED.value,
                )
            record = GuidelineRecord.model_validate(row)
            existing.append(record)
            results.append(record)
        return self._with_stats([r.model_dump(mode="json") for r in results])

    def _proposals(self, finding: dict, attempts: list[dict]) -> list[_Proposal]:
        status = FindingStatus(finding["status"])
        anchors = [a for a in (_anchor(x) for x in finding["anchors"]) if a is not None]
        metric = self._metric_scope(finding)
        proposals: list[_Proposal] = []
        if status == FindingStatus.FALSE_POSITIVE and metric is not None:
            proposals.append(_Proposal(GuidelineKind.JUDGE_CAUTION, metric))
        elif status == FindingStatus.FIXED:
            fixed = self._fixing_attempt(finding, attempts)
            if fixed is not None:
                place = next(iter(_change_anchors(fixed)), None) or next(iter(anchors), None)
                if place is not None:
                    proposals.append(
                        _Proposal(
                            GuidelineKind.FIX_PATTERN,
                            GuidelineScope(type="anchor", anchor=place),
                            fixed["id"],
                        )
                    )
        elif status == FindingStatus.NOT_REPRODUCED:
            proposals.append(
                _Proposal(GuidelineKind.REPLAY_GAP, metric or GuidelineScope(type="agent"))
            )
        seen: set[str] = set()
        for attempt in attempts:
            if attempt.get("verdict") != AttemptVerdict.REGRESSED.value:
                continue
            for place in _change_anchors(attempt):
                if place.label in seen:
                    continue
                seen.add(place.label)
                proposals.append(
                    _Proposal(
                        GuidelineKind.AVOID,
                        GuidelineScope(type="anchor", anchor=place),
                        attempt["id"],
                    )
                )
        return proposals

    def _fixing_attempt(self, finding: dict, attempts: list[dict]) -> dict | None:
        saved = [
            a
            for a in attempts
            if a.get("verdict") == AttemptVerdict.FIXED.value and a.get("saved_version_id")
        ]
        by_version = [a for a in saved if a["saved_version_id"] == finding["fixed_by_version_id"]]
        return (by_version or saved or [None])[-1]

    def _metric_scope(self, finding: dict) -> GuidelineScope | None:
        live = [e for e in finding["evidence"] if not e.get("withdrawn_at") and e.get("metric_key")]
        if not live:
            return None
        key, _count = Counter(e["metric_key"] for e in live).most_common(1)[0]
        return GuidelineScope(type="metric", metric_key=key, metric=self._metric_name(live, key))

    def _metric_name(self, evidence: list[dict], key: str) -> str | None:
        for row in evidence:
            if row["metric_key"] != key or not row.get("result_id"):
                continue
            result = self._runs.get_result(row["result_id"]) or {}
            for raw in result.get("metrics_json") or []:
                metric = with_identity(MetricResult.model_validate(raw))
                if metric.key == key:
                    return metric.metric
        return None

    async def _write(
        self,
        proposal: _Proposal,
        finding: dict,
        attempts: list[dict],
        judge_model: str | None,
    ) -> ProposedGuideline:
        anchors = [a.label for a in (_anchor(x) for x in finding["anchors"]) if a is not None]
        if proposal.scope.anchor is not None and proposal.scope.anchor.label not in anchors:
            anchors.insert(0, proposal.scope.anchor.label)
        try:
            wording = await self._diagnosis.propose_guideline(
                _KIND_OUTLINES[proposal.kind],
                f"Status: {finding['status']}\nRoot cause: {finding.get('root_cause') or ''}",
                anchors,
                self._evidence_summary(finding),
                _attempts_summary(attempts),
                judge_model=judge_model,
            )
        except Exception as e:
            _logger.warning("Writing a guideline for finding %s failed: %s", finding["id"], e)
            return _fallback(proposal, finding)
        if not wording.cue or not wording.action or _quotes_transcript(wording, finding):
            _logger.warning("Rejected the guideline written for finding %s", finding["id"])
            return _fallback(proposal, finding)
        return wording

    def _evidence_summary(self, finding: dict) -> str:
        counts = Counter(
            e["metric_key"]
            for e in finding["evidence"]
            if not e.get("withdrawn_at") and e.get("metric_key")
        )
        live = [e for e in finding["evidence"] if not e.get("withdrawn_at")]
        lines = []
        for key, count in counts.most_common():
            name = self._metric_name(live, key) or key
            lines.append(f"{name}: failed on {count} call(s)")
        return "\n".join(lines)


def _change_anchors(attempt: dict) -> list[Anchor]:
    anchors = []
    for applied in attempt.get("changes_applied") or []:
        change = applied.get("change") if isinstance(applied, dict) else None
        anchor = _anchor((change or {}).get("anchor"))
        if anchor is not None and anchor not in anchors:
            anchors.append(anchor)
    return anchors


def _attempts_summary(attempts: list[dict]) -> str:
    lines = []
    for attempt in attempts:
        places = ", ".join(a.label for a in _change_anchors(attempt)) or "no changes applied"
        lines.append(
            f"Attempt {attempt.get('iteration')}: verdict {attempt.get('verdict') or 'none'}; "
            f"changed {places}; {attempt.get('summary') or ''}".rstrip("; ")
        )
    return "\n".join(lines)


def _quotes_transcript(wording: ProposedGuideline, finding: dict) -> bool:
    text = normalise(" ".join(filter(None, [wording.cue, wording.action]))).lower()
    for row in finding["evidence"]:
        for quote in row.get("quotes") or []:
            fragment = normalise(quote.get("quote") or "").lower()
            if len(fragment) >= _MIN_QUOTE and fragment in text:
                return True
    return False


def _fallback(proposal: _Proposal, finding: dict) -> ProposedGuideline:
    place = proposal.scope.label
    match proposal.kind:
        case GuidelineKind.JUDGE_CAUTION:
            return ProposedGuideline(
                cue=f"{place} fails on a call like finding {finding['id']}",
                action=(
                    "Check the transcript against the metric's criterion before diagnosing: "
                    "the judge has misread this metric in this situation before."
                ),
            )
        case GuidelineKind.FIX_PATTERN:
            return ProposedGuideline(
                cue=f"A failure like finding {finding['id']} originates at {place}",
                action=f"Try a minimal change at {place} like the one that fixed it before.",
            )
        case GuidelineKind.REPLAY_GAP:
            return ProposedGuideline(
                cue=f"{place} fails on a call like finding {finding['id']}",
                action=(
                    "voicetest's replay did not reproduce this failure before; check the "
                    "recorded call instead of spending fix iterations on it."
                ),
            )
        case GuidelineKind.AVOID:
            return ProposedGuideline(
                cue=f"A fix for a failure at {place} is being considered",
                action=(
                    f"Changes at {place} broke other calls before; check the other calls "
                    "through this anchor, or prefer a change elsewhere."
                ),
            )
