import os
from pathlib import Path

from voicetest.web.linked_watch import LinkedAgentWatcher


class FakeAgents:
    def __init__(self, path: Path):
        self.path = path
        self.loaded: list[str] = []

    def list_agents(self):
        return [{"id": "linked", "source_path": str(self.path)}, {"id": "stored"}]

    def load_graph(self, agent_id: str):
        self.loaded.append(agent_id)


class FakeFeed:
    def __init__(self):
        self.changed: list[str] = []

    def publish_agent_changed(self, agent_id: str) -> None:
        self.changed.append(agent_id)


def touch(path: Path, text: str, offset: int) -> None:
    path.write_text(text)
    stamp = path.stat().st_mtime + offset
    os.utime(path, (stamp, stamp))


class TestLinkedAgentWatcher:
    def test_reports_a_module_change_once(self, tmp_path):
        module = tmp_path / "agent.py"
        module.write_text("A = 1\n")
        agents, feed = FakeAgents(tmp_path), FakeFeed()
        watcher = LinkedAgentWatcher(agents, feed)  # pyright: ignore[reportArgumentType]

        assert watcher.check() == []
        touch(module, "A = 2\n", 5)

        assert watcher.check() == ["linked"]
        assert watcher.check() == []
        assert agents.loaded == ["linked"]
        assert feed.changed == ["linked"]

    def test_new_module_counts_as_a_change(self, tmp_path):
        (tmp_path / "agent.py").write_text("A = 1\n")
        watcher = LinkedAgentWatcher(FakeAgents(tmp_path), FakeFeed())  # pyright: ignore[reportArgumentType]
        watcher.check()

        (tmp_path / "prompts.py").write_text("B = 1\n")

        assert watcher.check() == ["linked"]

    def test_missing_path_is_skipped(self, tmp_path):
        watcher = LinkedAgentWatcher(FakeAgents(tmp_path / "gone"), FakeFeed())  # pyright: ignore[reportArgumentType]

        assert watcher.check() == []
