"""Reload linked agents when their files change on disk."""

import asyncio
import logging
from pathlib import Path

from voicetest.services.agents import AgentService
from voicetest.storage.linked_file import source_version
from voicetest.web.feeds import AgentFeed


logger = logging.getLogger(__name__)


class LinkedAgentWatcher:
    def __init__(self, agents: AgentService, feed: AgentFeed, interval: float = 1.0):
        self._agents = agents
        self._feed = feed
        self._interval = interval
        self._seen: dict[str, float] = {}

    def check(self) -> list[str]:
        changed: list[str] = []
        for agent in self._agents.list_agents():
            source_path = agent.get("source_path")
            if not source_path:
                continue
            try:
                version = source_version(Path(source_path))
            except OSError:
                continue
            previous = self._seen.get(agent["id"])
            self._seen[agent["id"]] = version
            if previous is None or previous == version:
                continue
            try:
                self._agents.load_graph(agent["id"])
            except Exception:
                logger.exception("Could not reload linked agent %s", source_path)
                continue
            changed.append(agent["id"])
            self._feed.publish_agent_changed(agent["id"])
        return changed

    async def run(self) -> None:
        while True:
            if self._feed.watched:
                await asyncio.to_thread(self.check)
            await asyncio.sleep(self._interval)
