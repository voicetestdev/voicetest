"""Push feeds of list changes, keyed by channel.

Services publish from synchronous code that may run on the event loop or in a
worker thread, so `publish` hops onto the loop captured at attach time.
Nothing is queued: a channel with no subscribers drops its events, and
clients refetch the list on (re)connect.
"""

import asyncio
from typing import Any

from voicetest.web.broadcast import BroadcastBus


class PushFeed:
    def __init__(self) -> None:
        self._bus = BroadcastBus()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._watched: set[str] = set()

    @property
    def watched(self) -> bool:
        return bool(self._watched)

    async def attach(self, channel: str, websocket: Any) -> None:
        self._loop = asyncio.get_running_loop()
        if not self._bus.is_active(channel):
            self._bus.start(channel)
            self._watched.add(channel)
        await self._bus.attach(channel, websocket)

    def detach(self, channel: str, websocket: Any) -> None:
        self._bus.detach(channel, websocket)
        if not self._bus.subscribers(channel):
            self._bus.end(channel)
            self._watched.discard(channel)

    def publish(self, channel: str, data: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._bus.subscribers(channel):
            return
        loop.call_soon_threadsafe(self._schedule, channel, data)

    def _schedule(self, channel: str, data: dict[str, Any]) -> None:
        task = asyncio.ensure_future(self._bus.broadcast(channel, data))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class RunFeed(PushFeed):
    pass


class AgentFeed(PushFeed):
    CHANNEL = "agents"

    def publish_changed(self) -> None:
        self.publish(self.CHANNEL, {"type": "agents_changed"})

    def publish_agent_changed(self, agent_id: str) -> None:
        self.publish(self.CHANNEL, {"type": "agent_changed", "agent_id": agent_id})
