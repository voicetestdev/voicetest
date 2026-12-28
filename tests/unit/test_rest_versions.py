import json
from unittest.mock import patch

import pytest

from voicetest.models.results import TestResult
from voicetest.models.test_case import TestCase
from voicetest.rsi.metrics import metrics_config_hash
from voicetest.services import AgentService
from voicetest.services import RunService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import CallRepository
from voicetest.storage.repositories import TestCaseRepository
from voicetest.web.coordinator import RunCoordinator


_CONFIG = {
    "source_type": "custom",
    "entry_node_id": "main",
    "nodes": {
        "main": {
            "id": "main",
            "state_prompt": "Greet the caller.",
            "node_type": "conversation",
            "transitions": [],
        }
    },
    "source_metadata": {"general_prompt": "Be kind."},
}


@pytest.fixture
def agent_id(make_agent):
    return make_agent(config=_CONFIG)["id"]


def _versions(db_client, agent_id) -> list[dict]:
    response = db_client.get(f"/api/agents/{agent_id}/versions")
    assert response.status_code == 200
    return response.json()


def _edit_prompt(db_client, agent_id, text: str) -> None:
    response = db_client.put(
        f"/api/agents/{agent_id}/prompts", json={"node_id": "main", "prompt_text": text}
    )
    assert response.status_code == 200, response.text


class TestVersionEndpoints:
    def test_list_versions_newest_first_without_graphs(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "Hello.")

        listed = _versions(db_client, agent_id)

        assert [(v["number"], v["origin"]) for v in listed] == [(2, "edit"), (1, "import")]
        assert all("graph" not in v for v in listed)
        assert (
            db_client.get(f"/api/agents/{agent_id}").json()["current_version_id"]
            == (listed[0]["id"])
        )

    def test_list_versions_for_unknown_agent_is_404(self, db_client):
        assert db_client.get("/api/agents/missing/versions").status_code == 404

    def test_get_version_includes_graph(self, db_client, agent_id):
        version = _versions(db_client, agent_id)[0]

        response = db_client.get(f"/api/agent-versions/{version['id']}")

        assert response.status_code == 200
        assert response.json()["graph"]["nodes"]["main"]["state_prompt"] == "Greet the caller."
        assert db_client.get("/api/agent-versions/missing").status_code == 404

    def test_diff(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "Hello.")
        new, old = _versions(db_client, agent_id)

        response = db_client.get(f"/api/agents/{agent_id}/versions/{old['id']}/diff/{new['id']}")

        assert response.status_code == 200
        assert [(c["kind"], c["before"], c["after"]) for c in response.json()] == [
            ("node_prompt", "Greet the caller.", "Hello.")
        ]

    def test_revert(self, db_client, agent_id):
        _edit_prompt(db_client, agent_id, "Hello.")
        original = _versions(db_client, agent_id)[-1]

        response = db_client.post(f"/api/agent-versions/{original['id']}/revert")

        assert response.status_code == 200, response.text
        assert response.json()["origin"] == "revert"
        graph = db_client.get(f"/api/agents/{agent_id}/graph").json()
        assert graph["nodes"]["main"]["state_prompt"] == "Greet the caller."

    def test_revert_unknown_version_is_404(self, db_client):
        assert db_client.post("/api/agent-versions/missing/revert").status_code == 404


class TestWritesThroughVersions:
    def test_full_graph_update_creates_a_version(self, db_client, agent_id):
        graph = {**_CONFIG, "source_metadata": {"general_prompt": "Be brief."}}

        response = db_client.put(f"/api/agents/{agent_id}", json={"graph_json": json.dumps(graph)})

        assert response.status_code == 200, response.text
        assert [v["origin"] for v in _versions(db_client, agent_id)] == ["edit", "import"]

    def test_stale_base_version_is_409(self, db_client, agent_id):
        base = _versions(db_client, agent_id)[0]["id"]
        _edit_prompt(db_client, agent_id, "Hello.")

        response = db_client.put(
            f"/api/agents/{agent_id}",
            json={"default_model": "openai/gpt-4o", "base_version_id": base},
        )

        assert response.status_code == 409
        assert len(_versions(db_client, agent_id)) == 2

    def test_invalid_graph_is_400(self, db_client, agent_id):
        response = db_client.put(f"/api/agents/{agent_id}", json={"graph_json": "{}"})

        assert response.status_code == 400

    def test_save_fix_creates_a_version(self, db_client, agent_id):
        response = db_client.post(
            f"/api/agents/{agent_id}/save-fix",
            json={
                "changes": [
                    {
                        "anchor": {"kind": "node_prompt", "node_id": "main"},
                        "original_text": "Greet",
                        "proposed_text": "Welcome",
                        "rationale": "warmer",
                    }
                ]
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["nodes"]["main"]["state_prompt"] == "Welcome the caller."
        assert [v["origin"] for v in _versions(db_client, agent_id)] == ["edit", "import"]

    def test_upload_and_demo_create_import_versions(self, db_client):
        upload = db_client.post(
            "/api/agents/upload",
            files={"file": ("agent.json", json.dumps(_CONFIG), "application/json")},
        ).json()
        demo = db_client.post("/api/demo").json()

        assert [v["origin"] for v in _versions(db_client, upload["id"])] == ["import"]
        assert [v["origin"] for v in _versions(db_client, demo["agent_id"])] == ["import"]

    def test_read_only_linked_agent_is_400(self, db_client, tmp_path):
        path = tmp_path / "custom.json"
        path.write_text(json.dumps(_CONFIG))
        agent_id = db_client.post("/api/agents", json={"name": "L", "path": str(path)}).json()["id"]

        response = db_client.put(
            f"/api/agents/{agent_id}/prompts", json={"node_id": "main", "prompt_text": "x"}
        )

        assert response.status_code == 400
        assert "read-only" in response.json()["detail"]


class TestRunsRecordVersions:
    def test_test_run_records_version_purpose_and_metrics_hash(self, db_client, agent_id, resolved):
        test_case = resolved(TestCaseRepository).create(
            agent_id, TestCase(name="t", user_prompt="u", dynamic_variables={"name": "Ann"})
        )

        async def fake_run_test(self, graph, case, **kwargs):
            return TestResult(
                test_name=case.name,
                status="pass",
                dynamic_variables=case.dynamic_variables,
            )

        with patch(
            "voicetest.services.testing.execution.TestExecutionService.run_test", fake_run_test
        ):
            run_id = db_client.post(
                f"/api/agents/{agent_id}/runs", json={"test_ids": [test_case["id"]]}
            ).json()["id"]

        run = db_client.get(f"/api/runs/{run_id}").json()
        current = _versions(db_client, agent_id)[0]
        assert run["agent_version_id"] == current["id"]
        assert run["purpose"] == "test"
        metrics = resolved(AgentService).get_metrics_config(agent_id)
        assert run["metrics_config_hash"] == metrics_config_hash(metrics)
        assert run["results"][0]["dynamic_variables"] == {"name": "Ann"}

    def test_import_records_version(self, db_client, agent_id, retell_call):
        run = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("call.json", json.dumps(retell_call()), "application/json")},
        ).json()

        assert run["purpose"] == "import"
        assert run["agent_version_id"] == _versions(db_client, agent_id)[0]["id"]

    def test_replay_records_version_and_links_results(
        self, db_client, agent_id, resolved, imported_test_result, stub_conversation_runner
    ):
        source_result = imported_test_result("call_a").model_copy(
            update={"dynamic_variables": {"tier": "gold"}}
        )
        source = resolved(RunService).import_calls(agent_id, [source_result])
        _edit_prompt(db_client, agent_id, "Hello.")

        started = db_client.post(f"/api/runs/{source['id']}/replay").json()
        replay = db_client.get(f"/api/runs/{started['id']}").json()

        assert replay["purpose"] == "replay"
        assert replay["agent_version_id"] == _versions(db_client, agent_id)[0]["id"]
        result = replay["results"][0]
        assert result["source_kind"] == "replay"
        assert result["source_result_id"] == source["results"][0]["id"]
        assert result["dynamic_variables"] == {"tier": "gold"}

    async def test_replay_is_registered_while_running_and_records_failures(
        self, db_client, agent_id, resolved, imported_test_result, monkeypatch
    ):
        runs = resolved(RunService)
        coordinator = resolved(RunCoordinator)
        source = runs.import_calls(agent_id, [imported_test_result("call_a")])
        active_during_run: list[bool] = []

        async def failing_run(self, test_case, simulator, **kwargs):
            replay_run = runs.list_runs(agent_id)[0]
            active_during_run.append(coordinator.is_active(replay_run["id"]))
            raise RuntimeError("agent crashed")

        monkeypatch.setattr("voicetest.engine.session.ConversationRunner.run", failing_run)

        replay = await runs.replay_run(source["id"])

        assert active_during_run == [True]
        assert replay["completed_at"] is not None
        assert not coordinator.is_active(replay["id"])
        assert replay["results"][0]["status"] == "error"
        assert replay["results"][0]["error_message"] == "agent crashed"

    async def test_live_call_run_copies_version_from_call(self, db_client, agent_id, resolved):
        _agent, _graph, version = resolved(AgentVersionService).load(agent_id)
        call = resolved(CallRepository).create(agent_id, "room", agent_version_id=version["id"])
        _edit_prompt(db_client, agent_id, "Hello.")
        call["transcript_json"] = [{"role": "assistant", "content": "Hi"}]

        run_id = await resolved(RunService).save_call_as_run(call)

        run = resolved(RunService).get_run(run_id)
        assert run["purpose"] == "live"
        assert run["agent_version_id"] == version["id"]


LIVEKIT_MODULES = {
    "prompts.py": 'GREETING = "Greet the caller."\n',
    "agents/greeter.py": (
        "from livekit.agents import Agent\n"
        "from prompts import GREETING\n\n\n"
        "class Greeter(Agent):\n"
        "    def __init__(self):\n"
        "        super().__init__(instructions=GREETING)\n"
    ),
}


class TestLiveKitModules:
    def test_uploaded_folder_becomes_one_agent(self, db_client):
        response = db_client.post(
            "/api/agents/upload",
            files=[
                ("files", (f"support_bot/{name}", code, "text/x-python"))
                for name, code in LIVEKIT_MODULES.items()
            ],
        )

        assert response.status_code == 200, response.text
        agent = response.json()
        assert agent["name"] == "support_bot"
        graph = db_client.get(f"/api/agents/{agent['id']}/graph").json()
        assert graph["nodes"]["Greeter"]["state_prompt"] == "Greet the caller."

    def test_upload_rejects_paths_outside_the_folder(self, db_client):
        response = db_client.post(
            "/api/agents/upload",
            files=[("files", ("../evil.py", "x = 1", "text/x-python"))],
        )

        assert response.status_code == 400

    def test_linked_directory_reloads_when_a_module_changes(self, db_client, tmp_path):
        for name, code in LIVEKIT_MODULES.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(code)
        agent_id = db_client.post(
            "/api/agents", json={"name": "linked", "path": str(tmp_path)}
        ).json()["id"]

        (tmp_path / "prompts.py").write_text('GREETING = "Say hello."\n')
        graph = db_client.get(f"/api/agents/{agent_id}/graph").json()

        assert graph["nodes"]["Greeter"]["state_prompt"] == "Say hello."
        assert [v["origin"] for v in _versions(db_client, agent_id)][0] == "file"
