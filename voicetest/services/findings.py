"""Finding service: diagnose failures into stored findings with anchors and evidence."""

from dataclasses import dataclass
import logging

from pydantic import BaseModel

from voicetest.exceptions import NotFoundError
from voicetest.exceptions import NothingToDiagnoseError
from voicetest.llm.usage import PHASE_DIAGNOSE
from voicetest.llm.usage import UsageMeter
from voicetest.llm.usage import UsageReport
from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import GroupedFailure
from voicetest.models.diagnosis import GroupedFinding
from voicetest.models.finding import FindingMerge
from voicetest.models.finding import FindingRecord
from voicetest.models.finding import FindingSplit
from voicetest.models.finding import FindingStatus
from voicetest.models.finding import RunDiagnosis
from voicetest.models.finding import RunDiagnosisError
from voicetest.models.finding import check_transition
from voicetest.models.plot import AgentCoverage
from voicetest.models.plot import ElementCoverage
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.anchors import resolve
from voicetest.rsi.coverage import Visit
from voicetest.rsi.coverage import place
from voicetest.rsi.coverage import visit_coverage
from voicetest.rsi.evidence import verify_evidence
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.rsi.metrics import judged_status
from voicetest.rsi.metrics import with_identity
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.guidelines import GuidelineSelection
from voicetest.services.guidelines import GuidelineService
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.services.testing.cases import TestCaseService
from voicetest.services.testing.execution import resolve_run_options
from voicetest.services.versions import AgentVersionService
from voicetest.settings import resolve_model
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import RunRepository
from voicetest.util.concurrency import run_bounded


_logger = logging.getLogger(__name__)

INLINE_RESULT_NAME = "Diagnosed transcript"

_ANCHOR_FIELDS = tuple(Anchor.model_fields)


class DiagnoseOutcome(BaseModel):
    """A stored finding, with the diagnosis and suggested fix it came from."""

    finding: dict
    diagnosis: Diagnosis
    fix: FixSuggestion
    result_id: str
    run_id: str
    usage: UsageReport


def finding_anchors(finding: dict) -> list[Anchor]:
    """The anchors of a stored finding, as Anchor models."""
    return [
        Anchor.model_validate({field: anchor.get(field) for field in _ANCHOR_FIELDS})
        for anchor in finding.get("anchors", [])
    ]


def failed_metrics(metrics: list[MetricResult]) -> list[MetricResult]:
    """The failed metrics, with their kind and key filled in."""
    return [with_identity(m) for m in metrics if not m.passed]


@dataclass
class _RunContext:
    agent_id: str
    graph: AgentGraph
    version_id: str | None
    revision_id: str | None
    judge_model: str | None
    run_calls: list[dict[str, str]]


@dataclass
class _Diagnosed:
    result: dict
    failed: list[MetricResult]
    diagnosis: Diagnosis
    anchors: list[Anchor]
    quotes: list[dict]
    selection: GuidelineSelection


def _metrics(result: dict) -> list[MetricResult]:
    return [MetricResult.model_validate(m) for m in result.get("metrics_json") or []]


def _verified_quotes(result: dict, diagnosis: Diagnosis) -> list[dict]:
    transcript = [Message.model_validate(m) for m in result.get("transcript_json") or []]
    evidence = verify_evidence(transcript, diagnosis.transcript_evidence)
    for quote in evidence.dropped:
        _logger.warning(
            "Dropping evidence quote not found in turn %s of result %s: %r",
            quote.turn_index,
            result["id"],
            quote.quote[:200],
        )
    return [q.model_dump() for q in evidence.verified]


def _evidence_rows(result: dict, failed: list[MetricResult], quotes: list[dict]) -> list[dict]:
    return [{"result_id": result["id"], "metric_key": m.key, "quotes": quotes} for m in failed]


def _place(anchors: list[Anchor]) -> tuple[str, str]:
    """Where a failure is grouped: the first anchored node, else the first anchor's kind."""
    for anchor in anchors:
        if anchor.node_id:
            return "node", anchor.node_id
    return "kind", anchors[0].kind.value if anchors else ""


class FindingService:
    """Stores diagnoses as findings and moves them through their statuses."""

    def __init__(
        self,
        finding_repo: FindingRepository,
        run_repo: RunRepository,
        run_service: RunService,
        version_service: AgentVersionService,
        diagnosis_service: DiagnosisService,
        test_case_service: TestCaseService,
        settings_service: SettingsService,
        guideline_service: GuidelineService,
    ):
        self._findings = finding_repo
        self._runs = run_repo
        self._run_service = run_service
        self._versions = version_service
        self._diagnosis = diagnosis_service
        self._tests = test_case_service
        self._settings = settings_service
        self._guidelines = guideline_service

    async def diagnose(
        self,
        agent_id: str,
        *,
        result_id: str | None = None,
        transcript: list[Message] | None = None,
        metric_results: list[MetricResult] | None = None,
        nodes_visited: list[str] | None = None,
        scenario: str | None = None,
        dynamic_variables: dict | None = None,
        judge_model: str | None = None,
    ) -> DiagnoseOutcome:
        """Diagnose a stored result, or an inline transcript with its judged metrics.

        An inline transcript is first stored as an imported result in a new import
        run. Only failed metrics are diagnosed; NothingToDiagnoseError when there
        are none. The diagnosis is stored as an open finding."""
        if result_id is not None:
            result = self._require_result(agent_id, result_id)
        else:
            result = self._import_inline(
                agent_id,
                transcript or [],
                metric_results or [],
                nodes_visited or [],
                dynamic_variables or {},
            )
        metrics = [MetricResult.model_validate(m) for m in result.get("metrics_json") or []]
        failed = failed_metrics(metrics)
        if not failed:
            raise NothingToDiagnoseError("No failed metrics to diagnose")

        test_case = self._test_case(result.get("test_case_id"))
        values = variable_values(
            result.get("dynamic_variables") or (test_case.dynamic_variables if test_case else {})
        )
        context = self._dynamic_variable_context(result["run_id"], values)
        if scenario is None:
            scenario = test_case.user_prompt if test_case else ""

        _agent, graph, version = self._versions.load(agent_id)
        revision = self._guidelines.current_revision(agent_id, graph)
        selection = self._guidelines.select(
            agent_id,
            metric_keys=[m.key for m in failed],
            node_ids=result.get("nodes_visited") or [],
        )
        meter = UsageMeter()
        with meter.phase(PHASE_DIAGNOSE):
            diagnosis_result = await self._diagnosis.diagnose_failure(
                graph=graph,
                transcript=[Message.model_validate(m) for m in result.get("transcript_json") or []],
                nodes_visited=result.get("nodes_visited") or [],
                failed_metrics=failed,
                test_scenario=scenario,
                judge_model=judge_model,
                dynamic_variables=context,
                guidelines=selection.text,
            )
        finding = self.create_from_diagnosis(
            agent_id,
            diagnosis_result.diagnosis,
            graph=graph,
            agent_version_id=version["id"] if version else None,
            result=result,
            failed=failed,
            judge_model=judge_model,
            dynamic_variables=context,
            skill_revision_id=revision["id"],
        )
        self._guidelines.record_uses(selection, finding_id=finding["id"])
        return DiagnoseOutcome(
            finding=finding,
            diagnosis=diagnosis_result.diagnosis,
            fix=diagnosis_result.fix,
            result_id=result["id"],
            run_id=result["run_id"],
            usage=meter.report(),
        )

    def create_from_diagnosis(
        self,
        agent_id: str,
        diagnosis: Diagnosis,
        *,
        graph: AgentGraph,
        agent_version_id: str | None,
        result: dict,
        failed: list[MetricResult],
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        skill_revision_id: str | None = None,
    ) -> dict:
        """Store a diagnosis of one result as an open finding.

        Fault locations become anchors completed against graph; incomplete anchors
        and anchors to things graph lacks are dropped. Evidence quotes are kept only
        where they appear in their turn of the result's transcript; one evidence row
        is stored per failed metric."""
        return self._findings.create(
            agent_id,
            status=FindingStatus.OPEN.value,
            root_cause=diagnosis.root_cause,
            anchors=[
                a.model_dump()
                for a in self._anchors(diagnosis, graph, result["id"], dynamic_variables)
            ],
            evidence=_evidence_rows(result, failed, _verified_quotes(result, diagnosis)),
            agent_version_id=agent_version_id,
            judge_model=self._judge_model(judge_model),
            skill_revision_id=skill_revision_id,
        )

    async def diagnose_run(
        self, run_id: str, *, judge_model: str | None = None, max_calls: int | None = None
    ) -> RunDiagnosis:
        """Diagnose every failing result of a run into findings, without suggesting fixes.

        At most max_calls (default `[diagnosis] max_calls`) failing results are
        diagnosed, with bounded concurrency. Failures are grouped by the node they
        point at (else the anchor kind); one judge call per group partitions its
        failures by root cause and matches each part against the agent's open
        findings at that place. A matched part is merged into that finding as
        evidence rows; any other part becomes a new open finding. Fixes are suggested
        when a fix loop starts."""
        run = self._runs.get_with_results(run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")
        agent_id = run["agent_id"]
        failing = [
            r for r in run["results"] if r["status"] == "fail" and failed_metrics(_metrics(r))
        ]
        if not failing:
            raise NothingToDiagnoseError(f"Run {run_id} has no failing results to diagnose")
        cap = max_calls or self._settings.get_settings().diagnosis.max_calls
        chosen, skipped = failing[:cap], failing[cap:]

        _agent, graph, version = self._versions.load(agent_id)
        context = _RunContext(
            agent_id=agent_id,
            graph=graph,
            version_id=version["id"] if version else None,
            revision_id=self._guidelines.current_revision(agent_id, graph)["id"],
            judge_model=judge_model,
            run_calls=[variable_values(v) for v in self._runs.list_dynamic_variables(run_id)],
        )
        outcome = RunDiagnosis(run_id=run_id, agent_id=agent_id, usage=UsageMeter().report())
        outcome.skipped_result_ids = [r["id"] for r in skipped]
        meter = UsageMeter()
        with meter.phase(PHASE_DIAGNOSE):
            diagnosed: list[_Diagnosed] = []
            limit = resolve_run_options(None, self._settings).concurrency
            async for result, item in run_bounded(
                chosen, lambda r: self._diagnose_one(r, context), limit, ordered=True
            ):
                if isinstance(item, _Diagnosed):
                    diagnosed.append(item)
                    outcome.diagnosed_result_ids.append(result["id"])
                else:
                    outcome.errors.append(RunDiagnosisError(result_id=result["id"], error=item))
            groups: dict[tuple[str, str], list[_Diagnosed]] = {}
            for item in diagnosed:
                groups.setdefault(_place(item.anchors), []).append(item)
            for place, members in groups.items():
                outcome.merges.extend(await self._merge_group(place, members, context))
        outcome.usage = meter.report()
        finding_ids = list(dict.fromkeys(m.finding_id for m in outcome.merges))
        version_row, current = self._graph(agent_id, None)
        outcome.findings = [
            FindingRecord.model_validate(self._with_resolutions(f, version_row, current))
            for f in self._findings.get_many(finding_ids)
        ]
        return outcome

    def split(
        self, finding_id: str, evidence_ids: list[str], root_cause: str | None = None
    ) -> FindingSplit:
        """Move some of a finding's evidence rows to a new open finding with the same anchors.

        At least one evidence row must stay behind."""
        (finding,) = self._require_findings([finding_id], None)
        own = {e["id"] for e in finding["evidence"]}
        unknown = [i for i in evidence_ids if i not in own]
        if unknown:
            raise NotFoundError(f"Evidence not on finding {finding_id}: {', '.join(unknown)}")
        if not evidence_ids or own <= set(evidence_ids):
            raise ValueError("Split off some of the finding's evidence, leaving at least one row")
        created = self._findings.split(finding_id, list(dict.fromkeys(evidence_ids)), root_cause)
        return FindingSplit(source=self.get(finding_id), finding=self.get(created["id"]))

    def get(self, finding_id: str, version_id: str | None = None) -> dict:
        """Get a finding, its anchors resolved against version_id or the current version."""
        finding = self._findings.get(finding_id)
        if finding is None:
            raise NotFoundError(f"Finding not found: {finding_id}")
        version, graph = self._graph(finding["agent_id"], version_id)
        return self._with_resolutions(finding, version, graph)

    def list_for_agent(
        self,
        agent_id: str,
        *,
        statuses: list[str] | None = None,
        node_id: str | None = None,
        run_id: str | None = None,
        source_kind: str | None = None,
        anchor_kind: str | None = None,
    ) -> list[dict]:
        """List an agent's findings, newest first, anchors resolved against its current version."""
        findings = self._findings.list_for_agent(
            agent_id,
            statuses=statuses,
            node_id=node_id,
            run_id=run_id,
            source_kind=source_kind,
            anchor_kind=anchor_kind,
        )
        if not findings:
            return []
        version, graph = self._graph(agent_id, None)
        return [self._with_resolutions(f, version, graph) for f in findings]

    def plot_coverage(self, agent_id: str, version_id: str | None = None) -> AgentCoverage:
        """Node and edge visits from an agent version's runs, with open findings placed on them.

        version_id defaults to the current version. Open findings are those open
        or with a fix proposed; anchors that no longer resolve count as stale."""
        try:
            version, graph = self._versions.graph_at(agent_id, version_id)
        except ValueError as e:
            raise NotFoundError(str(e)) from None
        resolved_version_id = version["id"] if version else None
        run_count, rows = (
            self._runs.list_node_visits(agent_id, resolved_version_id)
            if resolved_version_id
            else (0, [])
        )
        visits = [
            Visit(
                nodes_visited=row["nodes_visited"],
                is_test=bool(row["test_case_id"]),
            )
            for row in rows
        ]
        nodes, edges = visit_coverage(graph, visits)
        coverage = AgentCoverage(
            agent_id=agent_id,
            version_id=resolved_version_id,
            runs=run_count,
            results=len(visits),
            nodes=nodes,
            edges=edges,
        )
        open_findings = self._findings.list_for_agent(
            agent_id, statuses=[FindingStatus.OPEN.value, FindingStatus.FIX_PROPOSED.value]
        )
        for finding in open_findings:
            self._place_finding(coverage, graph, finding_anchors(finding))
        return coverage

    def _place_finding(
        self, coverage: AgentCoverage, graph: AgentGraph, anchors: list[Anchor]
    ) -> None:
        placements = {
            (p.node_id, p.edge_id): p for p in (place(anchor, graph) for anchor in anchors)
        }
        placed = False
        for placement in placements.values():
            if placement.edge_id:
                entry = coverage.edges.setdefault(placement.edge_id, ElementCoverage())
            elif placement.node_id:
                entry = coverage.nodes.setdefault(placement.node_id, ElementCoverage())
            else:
                continue
            placed = True
            if placement.stale:
                entry.stale_findings += 1
            else:
                entry.open_findings += 1
        if not placed:
            coverage.unplaced_findings += 1

    def set_status(
        self, finding_ids: list[str], status: str, agent_id: str | None = None
    ) -> list[dict]:
        """Set findings' status as a person: reopen, false_positive or wont_fix.

        Every finding must exist, and belong to agent_id when given. Reopening
        clears the version recorded as having fixed it."""
        target = None
        for finding in self._require_findings(finding_ids, agent_id):
            target = check_transition(finding["status"], status, "person")
        if target == FindingStatus.OPEN:
            updated = self._findings.set_status(finding_ids, target.value, fixed_by_version_id=None)
            self._guidelines.withdraw_for_findings(finding_ids)
            return updated
        return self._findings.set_status(finding_ids, target.value)

    def advance(self, finding_id: str, status: str, fixed_by_version_id: str | None = None) -> dict:
        """Move a finding as the fix loop: fix_proposed, fixed (with its version) or
        not_reproduced. Raises InvalidTransitionError from a person's decision or a fix."""
        (finding,) = self._require_findings([finding_id], None)
        target = check_transition(finding["status"], status, "system")
        if target == FindingStatus.FIXED:
            (updated,) = self._findings.set_status(
                [finding_id], target.value, fixed_by_version_id=fixed_by_version_id
            )
        else:
            (updated,) = self._findings.set_status([finding_id], target.value)
        return updated

    async def _diagnose_one(self, result: dict, context: "_RunContext") -> "_Diagnosed | str":
        try:
            failed = failed_metrics(_metrics(result))
            test_case = self._test_case(result.get("test_case_id"))
            values = variable_values(
                result.get("dynamic_variables")
                or (test_case.dynamic_variables if test_case else {})
            )
            variables = (
                DynamicVariableContext.for_call(values, context.run_calls or [values])
                if values
                else None
            )
            nodes = result.get("nodes_visited") or []
            selection = self._guidelines.select(
                context.agent_id, metric_keys=[m.key for m in failed], node_ids=nodes
            )
            diagnosis = await self._diagnosis.diagnose(
                graph=context.graph,
                transcript=[Message.model_validate(m) for m in result.get("transcript_json") or []],
                nodes_visited=nodes,
                failed_metrics=failed,
                test_scenario=test_case.user_prompt if test_case else "",
                judge_model=context.judge_model,
                dynamic_variables=variables,
                guidelines=selection.text,
            )
            return _Diagnosed(
                result=result,
                failed=failed,
                diagnosis=diagnosis,
                anchors=self._anchors(diagnosis, context.graph, result["id"], variables),
                quotes=_verified_quotes(result, diagnosis),
                selection=selection,
            )
        except Exception as e:
            _logger.exception("Diagnosing result %s failed", result["id"])
            return str(e) or type(e).__name__

    async def _merge_group(
        self, place: tuple[str, str], members: list["_Diagnosed"], context: "_RunContext"
    ) -> list[FindingMerge]:
        kind, value = place
        if kind == "node":
            candidates = self._findings.list_for_agent(
                context.agent_id, statuses=[FindingStatus.OPEN.value], node_id=value
            )
        elif value:
            candidates = self._findings.list_for_agent(
                context.agent_id, statuses=[FindingStatus.OPEN.value], anchor_kind=value
            )
        else:
            candidates = []
        labelled = {f"F{i}": f for i, f in enumerate(candidates, 1)}
        if len(members) == 1 and not candidates:
            parts = [FailureGroup(failures=[0], root_cause=members[0].diagnosis.root_cause)]
        else:
            parts = await self._diagnosis.group_failures(
                f"node {value}" if kind == "node" else (value or "no anchor"),
                [
                    GroupedFailure(
                        root_cause=m.diagnosis.root_cause,
                        anchors=[a.label for a in m.anchors],
                        metrics=[x.metric for x in m.failed],
                    )
                    for m in members
                ],
                [
                    GroupedFinding(
                        label=label,
                        root_cause=f.get("root_cause") or "",
                        anchors=[a.label for a in finding_anchors(f)],
                    )
                    for label, f in labelled.items()
                ],
                judge_model=context.judge_model,
            )
        merges = []
        for part in parts:
            items = [members[i] for i in part.failures]
            anchors: list[Anchor] = []
            for item in items:
                anchors.extend(a for a in item.anchors if a not in anchors)
            evidence = [
                row
                for item in items
                for row in _evidence_rows(item.result, item.failed, item.quotes)
            ]
            target = labelled.get(part.finding) if part.finding else None
            if target is not None:
                finding_id = target["id"]
                present = finding_anchors(target)
                fresh = [a.model_dump() for a in anchors if a not in present]
                if fresh:
                    self._findings.add_anchors(finding_id, fresh, context.version_id)
                known = {
                    (e["result_id"], e["metric_key"])
                    for e in target["evidence"]
                    if not e.get("withdrawn_at")
                }
                rows = [e for e in evidence if (e["result_id"], e["metric_key"]) not in known]
                if rows:
                    self._findings.add_evidence(finding_id, rows)
            else:
                finding_id = self._findings.create(
                    context.agent_id,
                    status=FindingStatus.OPEN.value,
                    root_cause=part.root_cause,
                    anchors=[a.model_dump() for a in anchors],
                    evidence=evidence,
                    agent_version_id=context.version_id,
                    judge_model=self._judge_model(context.judge_model),
                    skill_revision_id=context.revision_id,
                )["id"]
            for item in items:
                self._guidelines.record_uses(item.selection, finding_id=finding_id)
            _logger.info(
                "Run diagnosis %s %d result(s) into finding %s",
                "merged" if target is not None else "stored",
                len(items),
                finding_id,
            )
            merges.append(
                FindingMerge(
                    finding_id=finding_id,
                    created=target is None,
                    result_ids=[item.result["id"] for item in items],
                    root_cause=part.root_cause,
                )
            )
        return merges

    def _judge_model(self, judge_model: str | None) -> str:
        return judge_model or resolve_model(self._settings.get_settings().models.judge)

    def _require_findings(self, finding_ids: list[str], agent_id: str | None) -> list[dict]:
        findings = self._findings.get_many(finding_ids)
        found = {f["id"] for f in findings if agent_id is None or f["agent_id"] == agent_id}
        missing = [i for i in finding_ids if i not in found]
        if missing or not finding_ids:
            raise NotFoundError(f"Finding not found: {', '.join(missing) or '(none given)'}")
        return findings

    def _require_result(self, agent_id: str, result_id: str) -> dict:
        ref = self._runs.find_run_ref(result_id=result_id)
        result = self._runs.get_result(result_id) if ref and ref[0] == agent_id else None
        if result is None:
            raise NotFoundError(f"Result not found: {result_id}")
        return result

    def _import_inline(
        self,
        agent_id: str,
        transcript: list[Message],
        metrics: list[MetricResult],
        nodes_visited: list[str],
        dynamic_variables: dict,
    ) -> dict:
        if not transcript:
            raise ValueError("Give a result_id, or a transcript with its metric results")
        if not failed_metrics(metrics):
            raise NothingToDiagnoseError("No failed metrics to diagnose")
        imported = TestResult(
            test_name=INLINE_RESULT_NAME,
            status=judged_status(metrics),
            source_kind="imported",
            transcript=transcript,
            metric_results=[with_identity(m) for m in metrics],
            nodes_visited=nodes_visited,
            turn_count=len(transcript),
            dynamic_variables=dynamic_variables,
        )
        run = self._run_service.import_calls(agent_id, [imported])
        return run["results"][0]

    def _test_case(self, test_case_id: str | None):
        if not test_case_id:
            return None
        record = self._tests.get_test(test_case_id) or self._tests.find_linked_test(test_case_id)
        return self._tests.to_model(record) if record else None

    def _dynamic_variable_context(
        self, run_id: str, values: dict[str, str]
    ) -> DynamicVariableContext | None:
        if not values:
            return None
        run_calls = [variable_values(v) for v in self._runs.list_dynamic_variables(run_id)]
        return DynamicVariableContext.for_call(values, run_calls or [values])

    def _anchors(
        self,
        diagnosis: Diagnosis,
        graph: AgentGraph,
        result_id: str,
        dynamic_variables: DynamicVariableContext | None,
    ) -> list[Anchor]:
        values = variable_values(dynamic_variables.values) if dynamic_variables else {}
        origins = dynamic_variables.origins if dynamic_variables else {}
        anchors: list[Anchor] = []
        for location in diagnosis.fault_locations:
            anchor = complete_anchor(location.anchor, graph)
            if anchor is None or resolve(anchor, graph, values).status == "stale":
                _logger.warning(
                    "Dropping fault location %s for result %s: not in the agent graph",
                    location.anchor.label,
                    result_id,
                )
                continue
            if anchor.kind == AnchorKind.DYNAMIC_VARIABLE and anchor.variable_origin is None:
                anchor = anchor.model_copy(
                    update={"variable_origin": origins.get(anchor.variable_name or "")}
                )
            if anchor not in anchors:
                anchors.append(anchor)
        return anchors

    def _graph(
        self, agent_id: str, version_id: str | None
    ) -> tuple[dict | None, AgentGraph | None]:
        if version_id is not None:
            try:
                version = self._versions.get_version(version_id)
            except ValueError:
                raise NotFoundError(f"Version not found: {version_id}") from None
            if version["agent_id"] != agent_id:
                raise NotFoundError(f"Version not found: {version_id}")
            return version, AgentGraph.model_validate(version["graph"])
        try:
            _agent, graph, version = self._versions.load(agent_id)
        except (FileNotFoundError, ValueError) as e:
            _logger.warning("Cannot resolve anchors of agent %s: %s", agent_id, e)
            return None, None
        return version, graph

    def _with_resolutions(
        self, finding: dict, version: dict | None, graph: AgentGraph | None
    ) -> dict:
        if graph is None:
            return finding
        anchors = [
            {
                **stored,
                "resolution": {
                    "version_id": version["id"] if version else None,
                    **resolve(anchor, graph).model_dump(),
                },
            }
            for stored, anchor in zip(finding["anchors"], finding_anchors(finding), strict=True)
        ]
        return {**finding, "anchors": anchors}
