import pytest
from sqlalchemy import func
from sqlalchemy.orm import Session

from voicetest.models.results import TestResult
from voicetest.storage.engine import create_db_engine
from voicetest.storage.models import Agent
from voicetest.storage.models import AgentVersion
from voicetest.storage.models import Call
from voicetest.storage.models import Finding
from voicetest.storage.models import FindingAnchor
from voicetest.storage.models import FindingEvidence
from voicetest.storage.models import FixAttempt
from voicetest.storage.models import FixLoop
from voicetest.storage.models import Guideline
from voicetest.storage.models import GuidelineEvidence
from voicetest.storage.models import GuidelineUse
from voicetest.storage.models import Result
from voicetest.storage.models import Run
from voicetest.storage.models import SkillRevision
from voicetest.storage.models import TestCase as TestCaseModel
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import AgentVersionRepository
from voicetest.storage.repositories import RunRepository


ALL_TABLES = (
    Agent,
    AgentVersion,
    Call,
    Finding,
    FindingAnchor,
    FindingEvidence,
    FixAttempt,
    FixLoop,
    Guideline,
    GuidelineEvidence,
    GuidelineUse,
    Result,
    Run,
    SkillRevision,
    TestCaseModel,
)


@pytest.fixture
def session(tmp_path):
    engine = create_db_engine(f"duckdb:///{tmp_path / 'versions.duckdb'}")
    with Session(engine) as session:
        yield session
    engine.dispose()


def _count(session: Session, model) -> int:
    return session.query(func.count()).select_from(model).scalar()


def _populate(session: Session, name: str) -> dict[str, str]:
    agent = AgentRepository(session).create(name=name, source_type="custom", graph_json="{}")
    assert agent is not None
    agent_id = agent["id"]
    runs = RunRepository(session)
    versions = AgentVersionRepository(session)
    version = versions.insert(
        agent_id,
        graph_json="{}",
        content_hash="h",
        kind="saved",
        origin="import",
        created_by="api",
        source=b"file",
        source_hash="s",
    )
    assert version is not None
    source_run = runs.create(agent_id, purpose="import")
    source_result = runs.add_result(
        source_run["id"], TestResult(test_name="call", status="imported", source_kind="imported")
    )
    fix_run = runs.create(agent_id, purpose="fix_attempt")
    runs.add_result(
        fix_run["id"],
        TestResult(
            test_name="replay", status="pass", source_kind="replay", source_result_id=source_result
        ),
    )
    other_run = runs.create(agent_id, purpose="test")
    session.add_all(
        [
            TestCaseModel(id=f"{agent_id}-tc", agent_id=agent_id, name="t", user_prompt="u"),
            Call(id=f"{agent_id}-call", agent_id=agent_id, room_name="r"),
            Finding(id=f"{agent_id}-f", agent_id=agent_id, status="open"),
            Guideline(id=f"{agent_id}-g", agent_id=agent_id, kind="k", status="active"),
            SkillRevision(id=f"{agent_id}-s", agent_id=agent_id, number=1, content_hash="c"),
        ]
    )
    session.commit()
    session.add_all(
        [
            FindingAnchor(id=f"{agent_id}-fa", finding_id=f"{agent_id}-f", kind="node_prompt"),
            FindingEvidence(
                id=f"{agent_id}-fe", finding_id=f"{agent_id}-f", result_id=source_result
            ),
            FixLoop(
                id=f"{agent_id}-l",
                agent_id=agent_id,
                finding_id=f"{agent_id}-f",
                status="completed",
                baseline_run_id=source_run["id"],
            ),
            GuidelineEvidence(id=f"{agent_id}-ge", guideline_id=f"{agent_id}-g"),
            GuidelineUse(id=f"{agent_id}-gu", guideline_id=f"{agent_id}-g", mode="used"),
        ]
    )
    session.commit()
    session.add(
        FixAttempt(
            id=f"{agent_id}-a",
            fix_loop_id=f"{agent_id}-l",
            iteration=1,
            run_id=fix_run["id"],
            candidate_version_id=version["id"],
        )
    )
    session.commit()
    return {
        "agent": agent_id,
        "source_run": source_run["id"],
        "fix_run": fix_run["id"],
        "other_run": other_run["id"],
    }


class TestDeletion:
    def test_deleting_agent_removes_every_dependent_row(self, session):
        doomed = _populate(session, "doomed")
        _populate(session, "kept")
        before = {model: _count(session, model) for model in ALL_TABLES}

        AgentRepository(session).delete(doomed["agent"])

        for model in ALL_TABLES:
            assert _count(session, model) == before[model] / 2, model.__tablename__

    def test_deleting_run_removes_its_fix_runs_and_unlinks_fix_records(self, session):
        ids = _populate(session, "agent")
        agent_id = ids["agent"]

        RunRepository(session).delete(ids["source_run"])

        remaining = {row[0] for row in session.query(Run.id)}
        assert remaining == {ids["other_run"]}
        assert _count(session, Result) == 0
        assert _count(session, FindingEvidence) == 0
        session.expire_all()
        assert session.get(FixAttempt, f"{agent_id}-a").run_id is None
        assert session.get(FixLoop, f"{agent_id}-l").baseline_run_id is None
        assert _count(session, AgentVersion) == 1


class TestAgentVersionRepository:
    def test_numbers_versions_per_agent_and_moves_current(self, session):
        one = _populate(session, "one")["agent"]
        two = _populate(session, "two")["agent"]
        versions = AgentVersionRepository(session)

        second = versions.insert(
            one,
            graph_json='{"a": 1}',
            content_hash="h2",
            kind="saved",
            origin="edit",
            created_by="cli",
        )

        assert second is not None
        assert second["number"] == 2
        current = versions.get_current(one)
        assert current is not None
        assert current["id"] == second["id"]
        assert AgentRepository(session).get_graph_json(one) == '{"a": 1}'
        assert [v["number"] for v in versions.list_for_agent(two)] == [1]

    def test_candidate_does_not_move_current(self, session):
        one = _populate(session, "one")["agent"]
        versions = AgentVersionRepository(session)
        current = versions.get_current(one)
        assert current is not None

        candidate = versions.insert(
            one,
            graph_json="{}",
            content_hash="c",
            kind="candidate",
            origin="fix",
            created_by="fix_loop",
            make_current=False,
        )

        now_current = versions.get_current(one)
        assert now_current is not None
        assert candidate is not None
        assert now_current["id"] == current["id"]
        assert candidate["kind"] == "candidate"

    def test_blobs_round_trip_and_listing_omits_them(self, session):
        one = _populate(session, "one")["agent"]
        versions = AgentVersionRepository(session)
        current = versions.get_current(one)
        assert current is not None

        assert versions.get_source(current["id"]) == b"file"
        assert versions.get_graph_json(current["id"]) == "{}"
        assert "graph" not in versions.list_for_agent(one)[0]
        assert "source" not in versions.list_for_agent(one)[0]
