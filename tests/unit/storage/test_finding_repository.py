import pytest
from sqlalchemy.orm import Session

from voicetest.models.results import TestResult
from voicetest.storage.engine import create_db_engine
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import RunRepository


@pytest.fixture
def session(tmp_path):
    engine = create_db_engine(f"duckdb:///{tmp_path / 'findings.duckdb'}")
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def repo(session):
    return FindingRepository(session)


@pytest.fixture
def agent_id(session):
    agent = AgentRepository(session).create(name="a", source_type="custom", graph_json="{}")
    assert agent is not None
    return agent["id"]


@pytest.fixture
def results(session, agent_id):
    runs = RunRepository(session)
    imported = runs.create(agent_id, purpose="import")
    simulated = runs.create(agent_id, purpose="test")
    return {
        "imported": runs.add_result(
            imported["id"],
            TestResult(test_name="call", status="fail", source_kind="imported"),
        ),
        "simulated": runs.add_result(simulated["id"], TestResult(test_name="test", status="fail")),
        "imported_run": imported["id"],
    }


def _create(repo, agent_id, *, anchors=None, result_id=None, status="open"):
    return repo.create(
        agent_id,
        status=status,
        root_cause="cause",
        anchors=anchors if anchors is not None else [{"kind": "node_prompt", "node_id": "n1"}],
        evidence=[
            {
                "result_id": result_id,
                "metric_key": "llm:m",
                "quotes": [{"turn_index": 1, "quote": "q"}],
            }
        ]
        if result_id
        else [],
        agent_version_id="v1",
        judge_model="judge/model",
    )


def test_create_stores_anchors_and_evidence_in_order(repo, agent_id, results):
    finding = repo.create(
        agent_id,
        status="open",
        root_cause="cause",
        anchors=[
            {"kind": "node_prompt", "node_id": "n1"},
            {"kind": "edge_condition", "node_id": "n1", "edge_id": "e1", "target_node_id": "n2"},
            {"kind": "dynamic_variable", "variable_name": "plan", "variable_origin": "generated"},
        ],
        evidence=[
            {"result_id": results["imported"], "metric_key": "a", "quotes": []},
            {
                "result_id": results["imported"],
                "metric_key": "b",
                "quotes": [{"turn_index": 0, "quote": "x"}],
            },
        ],
        agent_version_id="v1",
        judge_model="judge/model",
    )

    stored = repo.get(finding["id"])
    assert stored["status"] == "open"
    assert stored["agent_version_id"] == "v1"
    assert [a["kind"] for a in stored["anchors"]] == [
        "node_prompt",
        "edge_condition",
        "dynamic_variable",
    ]
    assert stored["anchors"][1]["edge_id"] == "e1"
    assert stored["anchors"][2]["variable_origin"] == "generated"
    assert {a["agent_version_id"] for a in stored["anchors"]} == {"v1"}
    assert [e["metric_key"] for e in stored["evidence"]] == ["a", "b"]
    assert stored["evidence"][1]["quotes"] == [{"turn_index": 0, "quote": "x"}]
    assert stored["evidence"][0]["run_id"] == results["imported_run"]
    assert stored["evidence"][0]["source_kind"] == "imported"


def test_get_missing_returns_none(repo):
    assert repo.get("missing") is None


def test_list_filters(repo, agent_id, results):
    on_node = _create(repo, agent_id, result_id=results["imported"])
    on_edge = _create(
        repo,
        agent_id,
        anchors=[{"kind": "edge_condition", "node_id": "n2", "edge_id": "e2"}],
        result_id=results["simulated"],
        status="wont_fix",
    )
    other = AgentRepository(repo.session).create(name="b", source_type="custom", graph_json="{}")
    assert other is not None
    other_agent = other["id"]
    _create(repo, other_agent)

    def ids(**filters):
        return {f["id"] for f in repo.list_for_agent(agent_id, **filters)}

    assert ids() == {on_node["id"], on_edge["id"]}
    assert ids(statuses=["open"]) == {on_node["id"]}
    assert ids(statuses=["open", "wont_fix"]) == {on_node["id"], on_edge["id"]}
    assert ids(node_id="n2") == {on_edge["id"]}
    assert ids(anchor_kind="node_prompt") == {on_node["id"]}
    assert ids(node_id="n2", anchor_kind="node_prompt") == set()
    assert ids(run_id=results["imported_run"]) == {on_node["id"]}
    assert ids(source_kind="simulated") == {on_edge["id"]}
    assert ids(source_kind="replay") == set()


def test_list_is_newest_first(repo, agent_id):
    first = _create(repo, agent_id)
    second = _create(repo, agent_id)

    assert [f["id"] for f in repo.list_for_agent(agent_id)] == [second["id"], first["id"]]


def test_set_status_updates_several_and_records_fixing_version(repo, agent_id):
    a = _create(repo, agent_id)
    b = _create(repo, agent_id)

    updated = repo.set_status([a["id"], b["id"], "missing"], "fixed", fixed_by_version_id="v9")

    assert [(f["id"], f["status"], f["fixed_by_version_id"]) for f in updated] == [
        (a["id"], "fixed", "v9"),
        (b["id"], "fixed", "v9"),
    ]
    assert updated[0]["updated_at"] >= a["updated_at"]

    (reopened,) = repo.set_status([a["id"]], "open", fixed_by_version_id=None)
    assert reopened["fixed_by_version_id"] is None
    (kept,) = repo.set_status([b["id"]], "wont_fix")
    assert kept["fixed_by_version_id"] == "v9"


def test_add_evidence_and_anchors(repo, agent_id, results):
    finding = _create(repo, agent_id)

    repo.add_evidence(finding["id"], [{"result_id": results["simulated"], "metric_key": "k"}])
    updated = repo.add_anchors(finding["id"], [{"kind": "general_prompt"}], "v2")

    assert [e["result_id"] for e in updated["evidence"]] == [results["simulated"]]
    assert [(a["kind"], a["agent_version_id"]) for a in updated["anchors"]] == [
        ("node_prompt", "v1"),
        ("general_prompt", "v2"),
    ]
    assert repo.add_evidence("missing", []) is None


def test_deleting_run_removes_its_evidence(repo, session, agent_id, results):
    finding = _create(repo, agent_id, result_id=results["imported"])

    RunRepository(session).delete(results["imported_run"])

    stored = repo.get(finding["id"])
    assert stored["evidence"] == []
    assert [a["kind"] for a in stored["anchors"]] == ["node_prompt"]


def test_deleting_agent_removes_findings(repo, session, agent_id, results):
    finding = _create(repo, agent_id, result_id=results["imported"])

    AgentRepository(session).delete(agent_id)

    assert repo.get(finding["id"]) is None
