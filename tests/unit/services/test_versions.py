import json
from pathlib import Path
import shutil
import threading

import pytest

from voicetest.exceptions import PromoteRefusedError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.exceptions import RoundTripError
from voicetest.exceptions import VersionConflictError
from voicetest.exporters.retell_cf import RetellCFExporter
from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import PromptChange
from voicetest.rsi.anchors import resolve
from voicetest.services.agents import AgentService
from voicetest.services.snippets import SnippetService
from voicetest.services.versions import ACTOR
from voicetest.services.versions import AgentVersionService
from voicetest.services.versions import content_hash
from voicetest.storage.repositories import AgentRepository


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
                    "target_node_id": "end",
                    "condition": {"type": "llm_prompt", "value": "Caller is done"},
                }
            ],
        },
        "end": {"id": "end", "state_prompt": "Say goodbye.", "node_type": "end"},
    },
    "source_metadata": {"general_prompt": "Be kind."},
    "snippets": {"sign_off": "Bye."},
}

_RETELL_CF = {
    "start_node_id": "greeting",
    "global_prompt": "Be friendly.",
    "nodes": [
        {
            "id": "greeting",
            "type": "conversation",
            "instruction": {"type": "prompt", "text": "Hello."},
            "edges": [],
        },
        {
            "id": "help",
            "type": "conversation",
            "instruction": {"type": "prompt", "text": "How can I help?"},
            "edges": [],
        },
    ],
}


@pytest.fixture
def services(tmp_path, monkeypatch, container):
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    return (
        container.resolve(AgentService),
        container.resolve(AgentVersionService),
        container.resolve(SnippetService),
    )


@pytest.fixture
def agents(services):
    return services[0]


@pytest.fixture
def versions(services):
    return services[1]


@pytest.fixture
def snippets(services):
    return services[2]


@pytest.fixture
def agent_id(agents):
    return agents.create_agent(name="Versioned", config=_CONFIG)["id"]


def _write_linked(tmp_path: Path, data: dict, name: str = "agent_cf.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data))
    return path


def _cf_nodes(path: Path) -> dict:
    data = json.loads(path.read_text())
    flow = data.get("conversationFlow", data)
    return {node["id"]: node for node in flow["nodes"]}


_FIXTURES = Path(__file__).parents[2] / "fixtures"
_WRITABLE_FIXTURES = [
    *sorted((_FIXTURES / "retell").glob("sample_config*.json")),
    *sorted((_FIXTURES / "retell").glob("sample_llm_*.json")),
    *sorted((_FIXTURES / "telnyx").glob("*.json")),
]


def _leaf_paths(data, prefix: str = "") -> set[str]:
    if isinstance(data, dict) and data:
        return {p for key, value in data.items() for p in _leaf_paths(value, f"{prefix}.{key}")}
    if isinstance(data, list) and data:
        return {p for value in data for p in _leaf_paths(value, f"{prefix}[]")}
    return {prefix}


def _origins(versions, agent_id) -> list[str]:
    return [v["origin"] for v in reversed(versions.list_versions(agent_id))]


class TestCreation:
    def test_create_records_one_import_version(self, agents, versions, agent_id):
        listed = versions.list_versions(agent_id)

        assert [(v["number"], v["origin"], v["kind"]) for v in listed] == [(1, "import", "saved")]
        assert listed[0]["created_by"] == "api"
        assert agents.get_agent(agent_id)["current_version_id"] == listed[0]["id"]

    def test_create_from_graph_records_one_import_version(self, agents, versions):
        graph = AgentGraph.model_validate(_CONFIG)

        created = agents.create_agent_from_graph("Uploaded", graph)

        assert _origins(versions, created["id"]) == ["import"]

    def test_linked_registration_records_bytes_once(self, agents, versions, tmp_path):
        path = _write_linked(tmp_path, _RETELL_CF)

        first = agents.register_linked_agent(path)
        again = agents.register_linked_agent(path)

        assert again["id"] == first["id"]
        listed = versions.list_versions(first["id"])
        assert [v["origin"] for v in listed] == ["import"]
        assert listed[0]["source_hash"] is not None

    def test_cli_actor_is_recorded(self, agents, versions):
        token = ACTOR.set("cli")
        try:
            created = agents.create_agent(name="From CLI", config=_CONFIG)
        finally:
            ACTOR.reset(token)

        assert versions.list_versions(created["id"])[0]["created_by"] == "cli"


class TestWritePaths:
    @pytest.mark.parametrize(
        "write",
        [
            lambda a, s, i: a.update_prompt(
                i, "Greet warmly.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
            ),
            lambda a, s, i: a.update_prompt(i, "Be very kind."),
            lambda a, s, i: a.update_prompt(
                i,
                "All done",
                anchor=Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="main", target_node_id="end"),
            ),
            lambda a, s, i: a.update_metadata(i, {"voice": "calm"}),
            lambda a, s, i: a.update_global_node_setting(i, "end", {"condition": "Caller leaves"}),
            lambda a, s, i: a.update_agent(i, default_model="openai/gpt-4o"),
            lambda a, s, i: a.update_agent(
                i, graph_json=json.dumps({**_CONFIG, "source_metadata": {"general_prompt": "Hi"}})
            ),
            lambda a, s, i: s.update_snippet(i, "sign_off", "Goodbye."),
            lambda a, s, i: s.update_all_snippets(i, {"other": "Text."}),
            lambda a, s, i: s.delete_snippet(i, "sign_off"),
            lambda a, s, i: s.apply_snippets(i, [{"name": "greet", "text": "Greet"}]),
        ],
    )
    def test_each_write_creates_exactly_one_version(
        self, agents, versions, snippets, agent_id, write
    ):
        write(agents, snippets, agent_id)

        assert _origins(versions, agent_id) == ["import", "edit"]
        _agent, graph, current = versions.load(agent_id)
        assert current["content_hash"] == content_hash(graph)

    def test_identical_content_creates_no_version(self, agents, versions, agent_id):
        agents.update_prompt(
            agent_id,
            "Greet the caller.",
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
        )
        agents.update_agent(agent_id, name="Renamed")

        assert _origins(versions, agent_id) == ["import"]

    def test_failed_edit_creates_no_version(self, agents, versions, agent_id):
        with pytest.raises(ValueError, match="Not found: node missing"):
            agents.update_prompt(
                agent_id, "x", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="missing")
            )

        assert _origins(versions, agent_id) == ["import"]

    def test_model_update_reads_current_version_not_stale_column(self, agents, versions, agent_id):
        agents.update_prompt(
            agent_id, "Greet warmly.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
        )

        agents.update_agent(agent_id, default_model="openai/gpt-4o")

        _agent, graph = agents.load_graph(agent_id)
        assert graph.default_model == "openai/gpt-4o"
        assert graph.nodes["main"].state_prompt == "Greet warmly."


class TestMigration:
    _LEGACY = {
        "nodes": {
            "greeting": {"id": "greeting", "state_prompt": "Hi", "transitions": []},
            "router": {
                "id": "router",
                "state_prompt": "",
                "transitions": [
                    {
                        "target_node_id": "greeting",
                        "condition": {
                            "type": "equation",
                            "value": "tier == vip",
                            "equations": [{"left": "tier", "operator": "==", "right": "vip"}],
                        },
                    }
                ],
            },
        },
        "entry_node_id": "greeting",
        "source_type": "custom",
        "source_metadata": {},
    }

    def _legacy_agent(self, container) -> str:
        repo = container.resolve(AgentRepository)
        return repo.create(
            name="Legacy", source_type="custom", graph_json=json.dumps(self._LEGACY)
        )["id"]

    def test_migrate_node_types_records_a_migration_version(self, agents, versions, container):
        legacy_id = self._legacy_agent(container)

        result = agents.migrate_node_types()

        assert result["agents_updated"] == 1
        assert result["nodes_updated"] == 2
        assert _origins(versions, legacy_id) == ["migration"]
        _agent, graph = agents.load_graph(legacy_id)
        assert graph.nodes["router"].node_type.value == "logic"

    def test_migrate_node_types_is_idempotent(self, agents, agent_id):
        first = agents.migrate_node_types()
        second = agents.migrate_node_types()

        assert first["nodes_updated"] == 0
        assert second["nodes_updated"] == 0

    def test_first_load_of_unversioned_agent_records_migration(self, agents, versions, container):
        legacy_id = self._legacy_agent(container)

        _agent, graph, version = versions.load(legacy_id)
        versions.load(legacy_id)

        assert version["origin"] == "migration"
        assert _origins(versions, legacy_id) == ["migration"]
        assert graph.nodes["greeting"].node_type.value == "conversation"


class TestConflicts:
    def test_stale_edit_is_refused(self, versions, agent_id):
        _agent, _graph, base = versions.load(agent_id)
        versions.commit(agent_id, base["id"], lambda g: g.snippets.update(a="1"))

        with pytest.raises(VersionConflictError):
            versions.commit(agent_id, base["id"], lambda g: g.snippets.update(b="2"))

        _agent, graph, _current = versions.load(agent_id)
        assert "b" not in graph.snippets

    def test_concurrent_commits_serialise(self, versions, agent_id):
        errors: list[Exception] = []

        def edit(n: int) -> None:
            try:
                versions.commit(agent_id, None, lambda g: g.snippets.update({f"s{n}": str(n)}))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=edit, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        _agent, graph, _current = versions.load(agent_id)
        assert {f"s{n}" for n in range(8)} <= set(graph.snippets)
        numbers = [v["number"] for v in versions.list_versions(agent_id)]
        assert sorted(numbers) == list(range(1, 10))

    def test_stress_many_agents_and_threads(self, agents, versions):
        ids = [agents.create_agent(name=f"A{i}", config=_CONFIG)["id"] for i in range(3)]
        errors: list[Exception] = []

        def worker(n: int) -> None:
            try:
                for k in range(5):
                    target = ids[(n + k) % len(ids)]
                    versions.commit(
                        target, None, lambda g, key=f"t{n}_{k}": g.snippets.update({key: key})
                    )
                    versions.load(target)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        total = 0
        for agent in ids:
            numbers = sorted(v["number"] for v in versions.list_versions(agent))
            assert numbers == list(range(1, len(numbers) + 1))
            total += len(numbers) - 1
        assert total == 30


class TestPromote:
    def _change(self, original: str, proposed: str) -> PromptChange:
        return PromptChange(
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
            original_text=original,
            proposed_text=proposed,
            rationale="test",
        )

    def test_promote_on_unchanged_base(self, versions, agent_id):
        _agent, _graph, base = versions.load(agent_id)

        graph, saved = versions.promote(
            agent_id, base["id"], [self._change("Greet", "Welcome")], fix_attempt_id="att-1"
        )

        assert graph.nodes["main"].state_prompt == "Welcome the caller."
        assert (saved["origin"], saved["kind"], saved["parent_id"]) == ("fix", "saved", base["id"])
        assert saved["fix_attempt_id"] == "att-1"

    def test_promote_rebases_onto_moved_current(self, agents, versions, agent_id):
        _agent, _graph, base = versions.load(agent_id)
        agents.update_prompt(agent_id, "Be patient.")

        graph, saved = versions.promote(agent_id, base["id"], [self._change("Greet", "Welcome")])

        assert graph.nodes["main"].state_prompt == "Welcome the caller."
        assert graph.source_metadata["general_prompt"] == "Be patient."
        assert saved["parent_id"] != base["id"]

    def test_promote_refuses_changes_that_no_longer_apply(self, agents, versions, agent_id):
        _agent, _graph, base = versions.load(agent_id)
        agents.update_prompt(
            agent_id, "Hello there.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
        )

        with pytest.raises(PromoteRefusedError) as refused:
            versions.promote(agent_id, base["id"], [self._change("Greet", "Welcome")])

        assert refused.value.skipped[0].reason == "not_found"
        assert _origins(versions, agent_id) == ["import", "edit"]

    def test_candidate_is_never_current(self, agents, versions, agent_id):
        _agent, graph, base = versions.load(agent_id)
        graph.nodes["main"].state_prompt = "Candidate."

        candidate = versions.create_candidate(agent_id, base["id"], graph, fix_attempt_id="a")

        assert candidate["kind"] == "candidate"
        assert agents.get_agent(agent_id)["current_version_id"] == base["id"]
        assert versions.get_version(candidate["id"])["graph"]["nodes"]["main"]["state_prompt"] == (
            "Candidate."
        )


class TestRevertAndDiff:
    def test_revert_database_agent(self, agents, versions, agent_id):
        first = versions.list_versions(agent_id)[0]
        agents.update_prompt(
            agent_id, "Changed.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
        )

        graph, reverted = versions.revert(agent_id, first["id"])

        assert graph.nodes["main"].state_prompt == "Greet the caller."
        assert reverted["origin"] == "revert"
        assert reverted["content_hash"] == first["content_hash"]
        assert len(versions.list_versions(agent_id)) == 3

    def test_revert_to_current_content_is_a_no_op(self, versions, agent_id):
        first = versions.list_versions(agent_id)[0]

        _graph, current = versions.revert(agent_id, first["id"])

        assert current["id"] == first["id"]

    def test_revert_rejects_another_agents_version(self, agents, versions, agent_id):
        other = agents.create_agent(name="Other", config=_CONFIG)["id"]
        foreign = versions.list_versions(other)[0]

        with pytest.raises(ValueError, match="Version not found"):
            versions.revert(agent_id, foreign["id"])

    def test_diff_between_versions(self, agents, versions, agent_id):
        first = versions.list_versions(agent_id)[0]
        agents.update_prompt(
            agent_id, "Changed.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
        )
        second = versions.list_versions(agent_id)[0]

        changes = versions.diff(agent_id, first["id"], second["id"])

        assert changes == [
            {
                "kind": "node_prompt",
                "node_id": "main",
                "edge_id": None,
                "go_back_id": None,
                "snippet_name": None,
                "before": "Greet the caller.",
                "after": "Changed.",
            }
        ]

    def test_find_version_by_content(self, versions, agent_id):
        _agent, graph, current = versions.load(agent_id)

        assert versions.find_version(agent_id, graph)["id"] == current["id"]
        graph.nodes["main"].state_prompt = "Never saved."
        assert versions.find_version(agent_id, graph) is None


class TestLinkedFiles:
    def test_outside_edit_is_captured_before_save(self, agents, versions, tmp_path):
        path = _write_linked(tmp_path, _RETELL_CF)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]
        outside = json.loads(path.read_text())
        outside["nodes"][1]["instruction"]["text"] = "What do you need?"
        path.write_text(json.dumps(outside))
        outside_bytes = path.read_bytes()

        agents.update_prompt(
            agent_id, "Hi there.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")
        )

        assert _origins(versions, agent_id) == ["import", "file", "edit"]
        file_version = versions.list_versions(agent_id)[1]
        assert versions._versions.get_source(file_version["id"]) == outside_bytes
        nodes = _cf_nodes(path)
        assert nodes["greeting"]["instruction"]["text"] == "Hi there."
        assert nodes["help"]["instruction"]["text"] == "What do you need?"

    def test_unchanged_file_creates_no_version_on_load(self, agents, versions, tmp_path):
        path = _write_linked(tmp_path, _RETELL_CF)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]

        versions.load(agent_id)
        versions.load(agent_id)

        assert _origins(versions, agent_id) == ["import"]

    def test_saved_version_stores_written_bytes(self, agents, versions, tmp_path):
        path = _write_linked(tmp_path, _RETELL_CF)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]

        agents.update_prompt(
            agent_id, "Hi there.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")
        )

        current = versions.list_versions(agent_id)[0]
        assert versions._versions.get_source(current["id"]) == path.read_bytes()
        assert list(tmp_path.glob(".*.tmp*")) == []

    def test_revert_restores_exact_bytes(self, agents, versions, tmp_path):
        path = tmp_path / "agent_cf.json"
        path.write_text(json.dumps(_RETELL_CF, separators=(",", ":")))
        original = path.read_bytes()
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]
        first = versions.list_versions(agent_id)[0]
        agents.update_prompt(
            agent_id, "Hi there.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")
        )
        assert path.read_bytes() != original

        _graph, reverted = versions.revert(agent_id, first["id"])

        assert path.read_bytes() == original
        assert reverted["origin"] == "revert"
        assert versions.load(agent_id)[2]["id"] == reverted["id"]

    def test_file_mode_is_kept(self, agents, tmp_path):
        path = _write_linked(tmp_path, _RETELL_CF)
        path.chmod(0o640)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]

        agents.update_prompt(
            agent_id, "Hi there.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")
        )

        assert path.stat().st_mode & 0o777 == 0o640

    def test_agent_without_json_exporter_is_read_only(self, agents, versions, tmp_path):
        path = _write_linked(tmp_path, _CONFIG, name="custom.json")
        agent_id = agents.create_agent(name="Custom", path=str(path))["id"]
        before = path.read_bytes()

        with pytest.raises(ReadOnlyAgentError, match="read-only"):
            agents.update_prompt(
                agent_id, "Changed.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
            )

        assert path.read_bytes() == before
        assert _origins(versions, agent_id) == ["import"]

    def test_voicetest_graph_file_with_retell_source_type_is_read_only(self, agents, tmp_path):
        path = tmp_path / "graph.json"
        shutil.copy(_FIXTURES / "graphs" / "graph_with_logic_split.json", path)
        agent_id = agents.create_agent(name="Graph", path=str(path))["id"]
        before = path.read_bytes()

        with pytest.raises(ReadOnlyAgentError, match="read-only"):
            agents.update_prompt(
                agent_id, "Changed.", anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")
            )

        assert path.read_bytes() == before

    def test_file_changed_during_save_is_refused(self, agents, versions, tmp_path, monkeypatch):
        path = _write_linked(tmp_path, _RETELL_CF)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]
        importers = versions._importers
        real_import = importers.import_agent

        def import_and_race(source, *args, **kwargs):
            if Path(source).name.startswith("."):
                path.write_text(json.dumps({**_RETELL_CF, "global_prompt": "Outside."}))
            return real_import(source, *args, **kwargs)

        monkeypatch.setattr(importers, "import_agent", import_and_race)

        with pytest.raises(VersionConflictError, match="changed on disk"):
            agents.update_prompt(
                agent_id,
                "Hi there.",
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
            )

        assert json.loads(path.read_text())["global_prompt"] == "Outside."
        assert list(tmp_path.glob(".*.tmp*")) == []

    def test_change_lost_in_round_trip_is_refused(self, agents, versions, tmp_path, monkeypatch):
        path = _write_linked(tmp_path, _RETELL_CF)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]
        before = path.read_bytes()
        monkeypatch.setattr(RetellCFExporter, "export", lambda self, graph: before.decode())

        with pytest.raises(RoundTripError, match="node_prompt"):
            agents.update_prompt(
                agent_id,
                "Hi there.",
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
            )

        assert path.read_bytes() == before
        assert _origins(versions, agent_id) == ["import"]


class TestLinkedWriteBackPreservesFile:
    @pytest.fixture(params=_WRITABLE_FIXTURES, ids=lambda p: f"{p.parent.name}/{p.name}")
    def linked(self, request, agents, versions, tmp_path):
        path = tmp_path / request.param.name
        shutil.copy(request.param, path)
        agent_id = agents.create_agent(name="Linked", path=str(path))["id"]
        _agent, graph, _version = versions.load(agent_id)
        node_id = next((n for n, node in graph.nodes.items() if node.state_prompt), None)
        anchor = (
            Anchor(kind=AnchorKind.NODE_PROMPT, node_id=node_id)
            if node_id
            else Anchor(kind=AnchorKind.GENERAL_PROMPT)
        )
        return path, agent_id, anchor, resolve(anchor, graph).text

    def test_prompt_edit_keeps_every_field(self, agents, versions, linked):
        path, agent_id, anchor, _prompt = linked
        original = json.loads(path.read_text())

        agents.update_prompt(agent_id, "Edited prompt.", anchor=anchor)

        edited = json.loads(path.read_text())
        assert _leaf_paths(original) <= _leaf_paths(edited)
        assert set(original) <= set(edited)
        assert resolve(anchor, versions.load(agent_id)[1]).text == "Edited prompt."

    def test_undoing_an_edit_restores_the_file(self, agents, linked):
        path, agent_id, anchor, prompt = linked
        original = json.loads(path.read_text())

        agents.update_prompt(agent_id, "Edited prompt.", anchor=anchor)
        agents.update_prompt(agent_id, prompt, anchor=anchor)

        assert json.loads(path.read_text()) == original

    def test_model_edit_is_written(self, agents, versions, linked):
        path, agent_id, _anchor, _prompt = linked
        original = json.loads(path.read_text())

        agents.update_agent(agent_id, default_model="openai/gpt-4.1")

        assert versions.load(agent_id)[1].default_model == "openai/gpt-4.1"
        assert _leaf_paths(original) - _leaf_paths(json.loads(path.read_text())) <= {
            ".model_choice.model",
            ".conversationFlow.model_choice.model",
        }
