import json
import os
import threading

import pytest

from voicetest.container import create_container
from voicetest.services.agents import AgentService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import AgentVersionRepository
from voicetest.web.rest import init_storage


POSTGRES_URL = os.environ.get("VOICETEST_TEST_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="set VOICETEST_TEST_POSTGRES_URL to run Postgres tests"
)

_RETELL_CF = {
    "start_node_id": "greeting",
    "global_prompt": "Be friendly.",
    "nodes": [
        {
            "id": "greeting",
            "type": "conversation",
            "instruction": {"type": "prompt", "text": "Hello."},
            "edges": [],
        }
    ],
}


def test_concurrent_edits_to_a_changed_linked_file_all_survive(tmp_path, monkeypatch):
    pytest.importorskip("psycopg")
    monkeypatch.setenv("VOICETEST_DATABASE_URL", POSTGRES_URL)
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    container = create_container()
    init_storage(container)
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(_RETELL_CF))
    agent = container.resolve(AgentService).create_agent(name="pg", path=str(path))
    assert agent is not None
    agent_id = agent["id"]
    path.write_text(json.dumps({**_RETELL_CF, "global_prompt": "Be friendly. Edited on disk."}))

    writers = 8
    barrier = threading.Barrier(writers)
    errors: list[Exception] = []

    def edit(i: int) -> None:
        service = container.resolve(AgentVersionService)

        def mutate(graph):
            prompt = graph.source_metadata.get("general_prompt", "")
            graph.source_metadata["general_prompt"] = f"{prompt} T{i}."

        barrier.wait()
        try:
            service.commit(agent_id, None, mutate)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=edit, args=(i,)) for i in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    _agent, graph, _version = container.resolve(AgentVersionService).load(agent_id)
    versions = container.resolve(AgentVersionRepository).list_for_agent(agent_id)
    numbers = [v["number"] for v in versions]
    prompt = graph.source_metadata["general_prompt"]
    assert errors == []
    assert [i for i in range(writers) if f"T{i}." not in prompt] == []
    assert len(numbers) == len(set(numbers))
    assert sum(v["origin"] == "file" for v in versions) == 1
