import threading

from voicetest.storage.engine import create_db_engine
from voicetest.storage.engine import get_session_factory
from voicetest.storage.repositories import AgentRepository


GRAPH = '{"nodes": {}, "entry_node_id": "main", "source_type": "custom"}'


def test_concurrent_queries_on_the_shared_session_do_not_collide(tmp_path):
    engine = create_db_engine(f"duckdb:///{tmp_path / 'shared.duckdb'}")
    repo = AgentRepository(get_session_factory(engine)())
    for index in range(300):
        repo.create(name=f"agent {index}", source_type="custom", graph_json=GRAPH + " " * 4000)
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def read() -> None:
        barrier.wait(timeout=5)
        for _ in range(60):
            try:
                assert len(repo.list_all()) == 300
            except Exception as error:
                errors.append(error)

    threads = [threading.Thread(target=read) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)

    assert errors == []
