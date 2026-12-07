import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import ProposedGuideline
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.rsi.metrics import llm_key
from voicetest.rsi.skill import GUIDELINES_FILE
from voicetest.rsi.skill import NOTES_FILE
from voicetest.rsi.skill import SKILL_FILE
from voicetest.services.agents import AgentService
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.findings import FindingService
from voicetest.services.fix_loops import FixLoopService
from voicetest.services.guidelines import GuidelineSelection
from voicetest.services.guidelines import GuidelineService
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import FixLoopRepository
from voicetest.storage.repositories import GuidelineRepository
from voicetest.storage.repositories import SkillRevisionRepository
from voicetest.web.coordinator import RunCoordinator


_CONFIG = {
    "source_type": "custom",
    "entry_node_id": "main",
    "nodes": {
        "main": {
            "id": "main",
            "state_prompt": "Greet the caller.",
            "node_type": "conversation",
            "transitions": [
                {
                    "id": "to_end",
                    "target_node_id": "end",
                    "condition": {"type": "llm_prompt", "value": "Caller is done"},
                }
            ],
        },
        "end": {"id": "end", "state_prompt": "Say goodbye.", "node_type": "end"},
    },
}

REFUND = "Offers a refund"
REFUND_KEY = llm_key(REFUND)
QUOTE = "No refunds for anyone, goodbye now."

MAIN = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
END = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="end")
EDGE = Anchor(
    kind=AnchorKind.EDGE_CONDITION, node_id="main", edge_id="to_end", target_node_id="end"
)


@pytest.fixture
def services(tmp_path, monkeypatch, container):
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    return container


@pytest.fixture
def guidelines(services):
    return services.resolve(GuidelineService)


@pytest.fixture
def findings(services):
    return services.resolve(FindingService)


@pytest.fixture
def agent_id(services):
    return services.resolve(AgentService).create_agent(name="Clinic Bot", config=_CONFIG)["id"]


@pytest.fixture
def result(services, agent_id):
    run = services.resolve(RunService).import_calls(
        agent_id,
        [
            TestResult(
                test_name="call",
                status="fail",
                source_kind="imported",
                transcript=[
                    Message(role="user", content="Refund please"),
                    Message(role="assistant", content=QUOTE, metadata={"node_id": "main"}),
                ],
                metric_results=[MetricResult(metric=REFUND, passed=False, reasoning="no")],
                nodes_visited=["main"],
            )
        ],
    )
    return run["results"][0]


@pytest.fixture
def make_finding(services, agent_id, result):
    def _make(status: str = "open", anchors=(MAIN,), **fields) -> dict:
        return services.resolve(FindingRepository).create(
            agent_id,
            status=status,
            root_cause="Refunds are never mentioned",
            anchors=[a.model_dump() for a in anchors],
            evidence=[
                {
                    "result_id": result["id"],
                    "metric_key": REFUND_KEY,
                    "quotes": [{"turn_index": 1, "quote": QUOTE}],
                }
            ],
            **fields,
        )

    return _make


@pytest.fixture
def make_attempt(services, agent_id):
    def _make(finding: dict, verdict: str, anchor: Anchor = MAIN, iteration: int = 1, **fields):
        loops = services.resolve(FixLoopRepository)
        loop = loops.create(
            f"loop-{finding['id']}-{iteration}", agent_id, finding["id"], status="completed"
        )
        change = PromptChange(
            anchor=anchor, original_text="Greet", proposed_text="Greet kindly", rationale="r"
        )
        return services.resolve(FixAttemptRepository).save(
            f"attempt-{finding['id']}-{iteration}",
            loop["id"],
            finding_id=finding["id"],
            iteration=iteration,
            verdict=verdict,
            changes_applied=[{"change": change.model_dump(mode="json"), "normalised": False}],
            summary="Mention refunds in the greeting",
            **fields,
        )

    return _make


def _anchor_scope(anchor: Anchor) -> dict:
    return {"type": "anchor", "anchor": anchor.model_dump()}


def _close(services, finding: dict, status: str, **fields) -> None:
    services.resolve(FindingRepository).set_status([finding["id"]], status, **fields)


def _skill_guidelines(guidelines: GuidelineService, agent_id: str) -> str:
    return guidelines.get_skill(agent_id).files[GUIDELINES_FILE]


class TestProposals:
    async def test_false_positive_proposes_judge_caution_with_metric_wording(
        self, services, guidelines, make_finding, stub_guideline_writer
    ):
        finding = make_finding()
        _close(services, finding, "false_positive")

        (proposed,) = await guidelines.propose_for_findings([finding["id"]])

        assert proposed.kind == "judge_caution"
        assert proposed.status == "proposed"
        assert proposed.scope.type == "metric"
        assert proposed.scope.metric_key == REFUND_KEY
        assert proposed.scope.metric == REFUND
        assert proposed.metric_wording == "Stub metric wording"
        assert [(e.finding_id, e.fix_attempt_id) for e in proposed.evidence] == [
            (finding["id"], None)
        ]
        kind, about, anchors, evidence, attempts = stub_guideline_writer.call_args.args
        assert kind.startswith("judge_caution")
        assert "false_positive" in about
        assert anchors == ["node main"]
        assert evidence == f"{REFUND}: failed on 1 call(s)"
        assert QUOTE not in about + evidence + attempts

    async def test_fixed_by_a_saved_attempt_proposes_a_fix_pattern_at_its_anchor(
        self, services, guidelines, make_finding, make_attempt
    ):
        finding = make_finding()
        make_attempt(finding, "regressed", anchor=EDGE, iteration=1)
        fixed = make_attempt(finding, "fixed", anchor=MAIN, iteration=2, saved_version_id="v9")
        _close(services, finding, "fixed", fixed_by_version_id="v9")

        proposed = await guidelines.propose_for_findings([finding["id"]])

        by_kind = {g.kind.value: g for g in proposed}
        assert set(by_kind) == {"fix_pattern", "avoid"}
        pattern = by_kind["fix_pattern"]
        assert pattern.scope.anchor == MAIN
        assert pattern.metric_wording is None
        assert pattern.evidence[0].fix_attempt_id == fixed["id"]
        assert by_kind["avoid"].scope.anchor.label == "edge to_end"

    async def test_not_reproduced_proposes_a_replay_gap(self, services, guidelines, make_finding):
        finding = make_finding()
        _close(services, finding, "not_reproduced")

        (proposed,) = await guidelines.propose_for_findings([finding["id"]])

        assert proposed.kind == "replay_gap"
        assert proposed.scope.metric_key == REFUND_KEY

    async def test_regressed_attempts_propose_avoid_per_anchor(
        self, services, guidelines, make_finding, make_attempt
    ):
        finding = make_finding()
        make_attempt(finding, "regressed", anchor=END, iteration=1)
        make_attempt(finding, "regressed", anchor=END, iteration=2)
        _close(services, finding, "wont_fix")

        (proposed,) = await guidelines.propose_for_findings([finding["id"]])

        assert proposed.kind == "avoid"
        assert proposed.scope.anchor == END

    async def test_open_findings_propose_nothing(
        self, guidelines, make_finding, stub_guideline_writer
    ):
        finding = make_finding()

        assert await guidelines.propose_for_findings([finding["id"]]) == []
        stub_guideline_writer.assert_not_called()

    async def test_proposing_twice_or_from_a_similar_finding_adds_evidence_not_guidelines(
        self, services, guidelines, make_finding, stub_guideline_writer
    ):
        first, second = make_finding(), make_finding()
        _close(services, first, "false_positive")
        _close(services, second, "false_positive")

        await guidelines.propose_for_findings([first["id"]])
        again = await guidelines.propose_for_findings([first["id"]])
        (merged,) = await guidelines.propose_for_findings([second["id"]])

        assert again == []
        assert stub_guideline_writer.await_count == 1
        assert [e.finding_id for e in merged.evidence] == [first["id"], second["id"]]
        assert len(guidelines.list_for_agent(merged.agent_id)) == 1

    async def test_wording_that_quotes_the_transcript_is_replaced(
        self, services, guidelines, make_finding, stub_guideline_writer
    ):
        stub_guideline_writer.return_value = ProposedGuideline(
            cue="When the agent says 'No refunds for anyone, goodbye now.'",
            action="Fix the prompt",
        )
        finding = make_finding()
        _close(services, finding, "false_positive")

        (proposed,) = await guidelines.propose_for_findings([finding["id"]])

        assert QUOTE not in proposed.cue
        assert "judge has misread" in proposed.action

    async def test_a_failing_writer_falls_back_to_a_template(
        self, services, guidelines, make_finding, stub_guideline_writer
    ):
        stub_guideline_writer.side_effect = RuntimeError("model down")
        finding = make_finding()
        _close(services, finding, "not_reproduced")

        (proposed,) = await guidelines.propose_for_findings([finding["id"]])

        assert "replay did not reproduce" in proposed.action

    async def test_person_closing_a_finding_does_not_accept_anything(
        self, services, guidelines, findings, make_finding, agent_id
    ):
        finding = make_finding()
        findings.set_status([finding["id"]], "false_positive")

        await guidelines.propose_for_findings([finding["id"]])

        assert [g.status.value for g in guidelines.list_for_agent(agent_id)] == ["proposed"]


class TestDecisionsAndSkill:
    @pytest.fixture
    async def proposed(self, services, guidelines, make_finding):
        finding = make_finding()
        _close(services, finding, "false_positive")
        (guideline,) = await guidelines.propose_for_findings([finding["id"]])
        return guideline

    def test_proposed_guidelines_are_rendered_only_once_accepted(
        self, guidelines, agent_id, proposed
    ):
        before = guidelines.get_skill(agent_id)
        assert "Stub cue" not in before.files[GUIDELINES_FILE]

        guidelines.decide([proposed.id], "accept", agent_id)

        after = guidelines.get_skill(agent_id)
        assert "Stub cue" in after.files[GUIDELINES_FILE]
        assert after.revision.number == before.revision.number + 1
        assert guidelines.get_skill(agent_id).revision.id == after.revision.id

    def test_reject_and_retire(self, guidelines, agent_id, proposed):
        (rejected,) = guidelines.decide([proposed.id], "reject")

        assert rejected.status == "retired"
        with pytest.raises(InvalidTransitionError):
            guidelines.decide([proposed.id], "accept")

    def test_retiring_an_active_guideline_removes_it_from_the_skill(
        self, guidelines, agent_id, proposed
    ):
        guidelines.decide([proposed.id], "accept")
        guidelines.decide([proposed.id], "retire")

        assert "Stub cue" not in _skill_guidelines(guidelines, agent_id)

    def test_decisions_check_the_agent(self, services, guidelines, proposed):
        other = services.resolve(AgentService).create_agent(name="Other", config=_CONFIG)["id"]

        with pytest.raises(NotFoundError):
            guidelines.decide([proposed.id], "accept", other)

    def test_edit_rewords_and_rerenders_an_active_guideline(self, guidelines, agent_id, proposed):
        guidelines.decide([proposed.id], "accept")

        edited = guidelines.edit(proposed.id, action="Read the call first.", metric_wording="")

        assert edited.action == "Read the call first."
        assert edited.metric_wording is None
        assert "Read the call first." in _skill_guidelines(guidelines, agent_id)
        with pytest.raises(ValueError):
            guidelines.edit(proposed.id, cue="  ")

    def test_notes_make_a_new_revision(self, guidelines, agent_id):
        first = guidelines.get_skill(agent_id)

        noted = guidelines.set_notes(agent_id, "Ask Dana before changing the end node.")

        assert noted.revision.number == first.revision.number + 1
        assert "Ask Dana" in noted.files[NOTES_FILE]
        assert guidelines.get_skill(agent_id).notes == "Ask Dana before changing the end node."

    def test_concurrent_revisions_get_distinct_numbers(self, services, agent_id):
        skills = services.resolve(SkillRevisionRepository)
        errors: list[Exception] = []

        def revise(n: int) -> None:
            try:
                skills.create(agent_id, content_hash=f"h{n}", files={}, notes=str(n))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=revise, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert skills.latest(agent_id)["number"] == 8

    def test_same_content_reuses_the_latest_revision(self, services, agent_id):
        skills = services.resolve(SkillRevisionRepository)

        first = skills.create(agent_id, content_hash="same", files={}, notes="")
        again = skills.create(agent_id, content_hash="same", files={}, notes="")

        assert again["id"] == first["id"]

    def test_skill_summarises_the_current_agent(self, guidelines, agent_id):
        skill = guidelines.get_skill(agent_id)

        assert skill.name == "improve-clinic-bot"
        assert "- Nodes: 2" in skill.files[SKILL_FILE]


class TestReopen:
    async def test_reopening_withdraws_evidence_and_retires_guidelines_left_without_any(
        self, services, guidelines, findings, make_finding, agent_id
    ):
        lone, shared_a, shared_b = make_finding(), make_finding(), make_finding()
        for finding in (lone, shared_a, shared_b):
            _close(services, finding, "not_reproduced")
        (lone_guideline,) = await guidelines.propose_for_findings([lone["id"]])
        await guidelines.propose_for_findings([shared_a["id"], shared_b["id"]])
        guidelines.decide([lone_guideline.id], "accept")
        assert "Stub cue" in _skill_guidelines(guidelines, agent_id)

        findings.set_status([lone["id"], shared_a["id"], shared_b["id"]], "open")

        (guideline,) = guidelines.list_for_agent(agent_id)
        assert guideline.status == "retired"
        assert all(e.withdrawn_at for e in guideline.evidence)
        assert "Stub cue" not in _skill_guidelines(guidelines, agent_id)

    async def test_guidelines_with_live_evidence_stay(
        self, services, guidelines, findings, make_finding, agent_id
    ):
        first, second = make_finding(), make_finding()
        _close(services, first, "false_positive")
        _close(services, second, "false_positive")
        await guidelines.propose_for_findings([first["id"], second["id"]])

        findings.set_status([first["id"]], "open")

        (guideline,) = guidelines.list_for_agent(agent_id)
        assert guideline.status == "proposed"
        assert [e.finding_id for e in guideline.live_evidence] == [second["id"]]


class TestSelectionAndStats:
    @pytest.fixture
    def make_guideline(self, services, agent_id, make_finding):
        source = make_finding(status="fixed")

        def _make(status: str, scope: dict, cue: str) -> str:
            return services.resolve(GuidelineRepository).create(
                agent_id,
                evidence=[{"finding_id": source["id"]}],
                kind="fix_pattern",
                scope=scope,
                cue=cue,
                action=f"act on {cue}",
                status=status,
            )["id"]

        return _make

    async def test_diagnosis_gets_matching_active_guidelines_and_logs_shadow_uses(
        self, services, guidelines, findings, agent_id, result, make_guideline
    ):
        agent_wide = make_guideline("active", {"type": "agent"}, "agent cue")
        on_main = make_guideline("active", _anchor_scope(MAIN), "main cue")
        make_guideline("active", _anchor_scope(END), "end cue")
        make_guideline("retired", {"type": "agent"}, "retired cue")
        shadow = make_guideline(
            "proposed", {"type": "metric", "metric_key": REFUND_KEY}, "metric cue"
        )
        diagnosis = DiagnosisResult(
            diagnosis=Diagnosis(fault_locations=[], root_cause="r"),
            fix=FixSuggestion(changes=[], summary="s", confidence=0.5),
        )
        with patch.object(
            DiagnosisService, "diagnose_failure", AsyncMock(return_value=diagnosis)
        ) as mock:
            outcome = await findings.diagnose(agent_id, result_id=result["id"])

        text = mock.call_args.kwargs["guidelines"]
        assert "agent cue" in text
        assert "main cue" in text
        assert "end cue" not in text
        assert "metric cue" not in text
        assert "retired cue" not in text
        stats = {g.id: g.stats for g in guidelines.list_for_agent(agent_id)}
        assert stats[agent_wide].used.findings == 1
        assert stats[on_main].used.findings == 1
        assert stats[shadow].shadow.findings == 1
        assert stats[shadow].used.findings == 0
        revision = services.resolve(SkillRevisionRepository).latest(agent_id)
        assert outcome.finding["skill_revision_id"] == revision["id"]

    def test_fix_selection_matches_the_finding_anchors(self, guidelines, agent_id, make_guideline):
        anchored = make_guideline("active", _anchor_scope(EDGE), "edge")

        by_node = guidelines.select(agent_id, node_ids=["end"])
        by_anchor = guidelines.select(agent_id, anchors=[EDGE])

        assert by_node.used == []
        assert [g.id for g in by_anchor.used] == [anchored]
        assert by_anchor.text.startswith("- [edge to_end] When: edge")

    async def test_outcome_stats_from_the_attempts_that_used_a_guideline(
        self, guidelines, agent_id, make_guideline, make_finding, make_attempt
    ):
        guideline_id = make_guideline("active", {"type": "agent"}, "agent cue")
        finding = make_finding()
        regressed = make_attempt(finding, "regressed", iteration=1)
        fixed = make_attempt(finding, "fixed", iteration=2)
        other = make_attempt(make_finding(), "no_change", iteration=1)
        selection = guidelines.select(agent_id)
        for attempt in (regressed, fixed):
            guidelines.record_uses(
                selection, finding_id=finding["id"], fix_attempt_id=attempt["id"]
            )
        guidelines.record_uses(
            GuidelineSelection(shadow=selection.used), fix_attempt_id=other["id"]
        )

        (record,) = [g for g in guidelines.list_for_agent(agent_id) if g.id == guideline_id]
        stats = record.stats

        assert record.used_in_findings == [finding["id"]]
        assert stats.used.attempts == 2
        assert stats.used.verdicts == {"regressed": 1, "fixed": 1}
        assert stats.used.regressions == 1
        assert stats.used.mean_iterations_to_fixed == 2
        assert stats.shadow.attempts == 1
        assert stats.shadow.verdicts == {"no_change": 1}


class TestFixLoopsRecordGuidelinesAndRevision:
    async def test_loop_input_carries_guidelines_and_the_skill_revision(
        self, services, guidelines, agent_id, make_finding
    ):
        finding = make_finding()
        services.resolve(GuidelineRepository).create(
            agent_id,
            evidence=[{"finding_id": finding["id"]}],
            kind="avoid",
            scope=_anchor_scope(MAIN),
            cue="main cue",
            action="act",
            status="active",
        )

        job = await services.resolve(FixLoopService).start(agent_id, finding_id=finding["id"])
        services.resolve(RunCoordinator).end_fix_loop(job.loop_id)

        revision = services.resolve(SkillRevisionRepository).latest(agent_id)
        assert job.input.skill_revision_id == revision["id"]
        assert "main cue" in job.input.guidelines
        assert [g.cue for g in job.guidelines.used] == ["main cue"]


class TestWriteSkillToDisk:
    @pytest.fixture
    def linked_agent(self, services, tmp_path) -> tuple[str, Path]:
        path = tmp_path / "agents" / "clinic.json"
        path.parent.mkdir()
        path.write_text(json.dumps(_CONFIG))
        agent = services.resolve(AgentService).create_agent(name="Clinic", path=str(path))
        return agent["id"], path

    def _enable(self, services) -> None:
        settings = services.resolve(SettingsService)
        current = settings.get_settings()
        current.diagnosis.write_skill_to_disk = True
        settings.update_settings(current)

    def test_writes_each_new_revision_next_to_the_linked_file(
        self, services, guidelines, linked_agent
    ):
        self._enable(services)
        agent_id, path = linked_agent

        guidelines.set_notes(agent_id, "first notes")

        directory = path.parent / "clinic.improve"
        assert (directory / "SKILL.md").read_text().startswith("---\nname: improve-clinic\n")
        assert "first notes" in (directory / "references" / "notes.md").read_text()
        assert (directory / "references" / "guidelines.md").exists()

        guidelines.set_notes(agent_id, "second notes")

        assert "second notes" in (directory / "references" / "notes.md").read_text()

    def test_off_by_default(self, guidelines, linked_agent):
        agent_id, path = linked_agent

        guidelines.set_notes(agent_id, "notes")

        assert not (path.parent / "clinic.improve").exists()

    def test_database_agents_are_never_written(self, services, guidelines, agent_id, tmp_path):
        self._enable(services)

        guidelines.set_notes(agent_id, "notes")

        assert not list(tmp_path.glob("*.improve"))


def test_versions_are_untouched_by_skill_revisions(services, guidelines, agent_id):
    versions = services.resolve(AgentVersionService)
    before = versions.list_versions(agent_id)

    guidelines.set_notes(agent_id, "notes")

    assert versions.list_versions(agent_id) == before


async def test_deleting_the_agent_deletes_guidelines_uses_and_skill_revisions(
    services, guidelines, make_finding, agent_id
):
    finding = make_finding()
    _close(services, finding, "false_positive")
    (proposed,) = await guidelines.propose_for_findings([finding["id"]])
    guidelines.record_uses(guidelines.select(agent_id, metric_keys=[REFUND_KEY]), finding_id="f")
    guidelines.set_notes(agent_id, "notes")

    services.resolve(AgentService).delete_agent(agent_id)

    assert services.resolve(GuidelineRepository).get(proposed.id) is None
    assert services.resolve(SkillRevisionRepository).latest(agent_id) is None
