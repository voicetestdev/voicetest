import pytest

from voicetest.services import RunService
from voicetest.storage.repositories import FindingRepository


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
                    "id": "main-help",
                    "target_node_id": "help",
                    "condition": {"type": "llm_prompt", "value": "Needs help"},
                }
            ],
        },
        "help": {
            "id": "help",
            "state_prompt": "Help.",
            "node_type": "conversation",
            "transitions": [],
        },
    },
}


@pytest.fixture
def agent_id(make_agent):
    return make_agent(config=_CONFIG)["id"]


def _versions(db_client, agent_id) -> list[dict]:
    return db_client.get(f"/api/agents/{agent_id}/versions").json()


def _edit_prompt(db_client, agent_id, text: str, headers: dict | None = None) -> None:
    response = db_client.put(
        f"/api/agents/{agent_id}/prompts",
        json={"node_id": "main", "prompt_text": text},
        headers=headers or {},
    )
    assert response.status_code == 200, response.text


class TestPlot:
    def test_plot_of_current_version(self, db_client, agent_id):
        response = db_client.get(f"/api/agents/{agent_id}/plot")

        assert response.status_code == 200, response.text
        plot = response.json()
        current = _versions(db_client, agent_id)[0]
        assert (plot["version_id"], plot["version_number"]) == (current["id"], 1)
        assert {n["id"]: n["mid"] for n in plot["nodes"]} == {"main": "n0", "help": "n1"}
        (edge,) = plot["edges"]
        assert edge == {
            "mid": "e0",
            "id": "main-help",
            "source": "main",
            "target": "help",
            "kind": "prompt",
        }
        assert "e0@-->" in plot["mermaid"]

    def test_plot_of_earlier_version(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "Hello there.")
        old = _versions(db_client, agent_id)[-1]

        plot = db_client.get(f"/api/agents/{agent_id}/plot", params={"version": old["id"]}).json()

        assert plot["version_id"] == old["id"]
        assert "Greet the caller." in plot["mermaid"]

    def test_unknown_agent_or_version_is_404(self, db_client, agent_id, make_agent):
        other = make_agent("Other", config=_CONFIG)["id"]
        foreign = _versions(db_client, other)[0]["id"]

        assert db_client.get("/api/agents/missing/plot").status_code == 404
        for version in ("missing", foreign):
            response = db_client.get(f"/api/agents/{agent_id}/plot", params={"version": version})
            assert response.status_code == 404


class TestCoverage:
    def test_counts_visits_of_the_version_and_open_findings(
        self, db_client, agent_id, resolved, imported_test_result
    ):
        results = [
            imported_test_result(name).model_copy(update={"nodes_visited": path})
            for name, path in (("c1", ["main", "help"]), ("c2", ["main"]))
        ]
        resolved(RunService).import_calls(agent_id, results)
        findings = resolved(FindingRepository)
        for status, anchor in (
            ("open", {"kind": "edge_condition", "node_id": "main", "edge_id": "main-help"}),
            ("fix_proposed", {"kind": "node_prompt", "node_id": "help"}),
            ("fixed", {"kind": "node_prompt", "node_id": "help"}),
            ("open", {"kind": "general_prompt"}),
            ("open", {"kind": "edge_condition", "node_id": "main", "edge_id": "gone"}),
        ):
            findings.create(agent_id, status=status, root_cause="r", anchors=[anchor], evidence=[])

        response = db_client.get(f"/api/agents/{agent_id}/coverage")

        assert response.status_code == 200, response.text
        coverage = response.json()
        assert coverage["version_id"] == _versions(db_client, agent_id)[0]["id"]
        assert (coverage["runs"], coverage["results"]) == (1, 2)
        assert coverage["nodes"]["main"]["results"] == 2
        assert coverage["nodes"]["main"]["calls"] == 2
        assert coverage["nodes"]["main"]["stale_findings"] == 1
        assert coverage["nodes"]["help"]["results"] == 1
        assert coverage["nodes"]["help"]["open_findings"] == 1
        assert coverage["edges"]["main-help"] == {
            "results": 1,
            "tests": 0,
            "calls": 1,
            "open_findings": 1,
            "stale_findings": 0,
        }
        assert coverage["unplaced_findings"] == 1

    def test_runs_of_other_versions_are_not_counted(
        self, db_client, agent_id, resolved, imported_test_result
    ):
        resolved(RunService).import_calls(
            agent_id, [imported_test_result().model_copy(update={"nodes_visited": ["main"]})]
        )
        old = _versions(db_client, agent_id)[0]["id"]
        _edit_prompt(db_client, agent_id, "Hello there.")

        current = db_client.get(f"/api/agents/{agent_id}/coverage").json()
        earlier = db_client.get(f"/api/agents/{agent_id}/coverage", params={"version": old}).json()

        assert (current["runs"], current["nodes"]) == (0, {})
        assert earlier["nodes"]["main"]["results"] == 1

    def test_unknown_version_is_404(self, db_client, agent_id):
        response = db_client.get(f"/api/agents/{agent_id}/coverage", params={"version": "x"})

        assert response.status_code == 404


class TestClientActor:
    def test_ui_header_marks_versions_as_created_by_ui(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "From the UI.", headers={"X-Voicetest-Client": "ui"})
        _edit_prompt(db_client, agent_id, "From a script.")

        created_by = [v["created_by"] for v in _versions(db_client, agent_id)]

        assert created_by[:2] == ["api", "ui"]

    def test_unknown_client_header_counts_as_api(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "Spoofed.", headers={"X-Voicetest-Client": "cli"})

        assert _versions(db_client, agent_id)[0]["created_by"] == "api"
