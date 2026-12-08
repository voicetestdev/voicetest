"""Tests for voicetest text chat manager."""

import asyncio
import json
from typing import Any
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import pytest

from voicetest.exceptions import QuotaExhaustedError
from voicetest.llm import _invoke_callback
from voicetest.llm.base import OnTokenCallback
from voicetest.settings import Settings
from voicetest.web.chat import ActiveChat
from voicetest.web.chat import ChatManager


class _EmptySettingsService:
    """SettingsService stub: precedence tests assume no global config."""

    def get_settings(self) -> Settings:
        return Settings()


@pytest.fixture
def chat_manager():
    """Create a ChatManager instance."""
    return ChatManager(cast(Any, _EmptySettingsService()))


@pytest.fixture
def call_repo():
    """Create a mock CallRepository."""
    repo = MagicMock()
    repo.create.return_value = {
        "id": "test-chat-id",
        "agent_id": "agent-1",
        "room_name": "chat-test1234",
        "status": "pending",
        "transcript_json": [],
        "started_at": "2026-01-01T00:00:00",
        "ended_at": None,
    }
    repo.update_status.return_value = {
        "id": "test-chat-id",
        "status": "active",
    }
    repo.end_call.return_value = {
        "id": "test-chat-id",
        "status": "ended",
        "ended_at": "2026-01-01T00:01:00",
    }
    repo.update_transcript = MagicMock()
    repo.get.return_value = {
        "id": "test-chat-id",
        "agent_id": "agent-1",
        "room_name": "chat-test1234",
        "status": "active",
        "transcript_json": [],
        "started_at": "2026-01-01T00:00:00",
        "ended_at": None,
    }
    return repo


class TestChatManagerStartChat:
    """Tests for ChatManager.start_chat."""

    @pytest.mark.asyncio
    async def test_start_chat_returns_chat_id(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        assert "chat_id" in result
        assert result["chat_id"] == "test-chat-id"

    @pytest.mark.asyncio
    async def test_start_chat_creates_call_record(self, chat_manager, call_repo, single_node_graph):
        await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        call_repo.create.assert_called_once()
        args = call_repo.create.call_args
        assert args[0][0] == "agent-1"
        assert args[0][1].startswith("chat-")

    @pytest.mark.asyncio
    async def test_start_chat_sets_status_active(self, chat_manager, call_repo, single_node_graph):
        await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        call_repo.update_status.assert_called_once_with("test-chat-id", "active")

    @pytest.mark.asyncio
    async def test_start_chat_registers_active_session(
        self, chat_manager, call_repo, single_node_graph
    ):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        active = chat_manager.get_active_chat(result["chat_id"])
        assert active is not None
        assert active.agent_id == "agent-1"
        assert active.engine is not None

    @pytest.mark.asyncio
    async def test_start_chat_with_graph_default_model(
        self, chat_manager, call_repo, single_node_graph
    ):
        single_node_graph.default_model = "openai/gpt-4o"
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model=None
        )

        active = chat_manager.get_active_chat(result["chat_id"])
        assert active.engine.model == "openai/gpt-4o"

    @pytest.mark.asyncio
    async def test_start_chat_with_dynamic_variables(
        self, chat_manager, call_repo, single_node_graph
    ):
        variables = {"name": "Alice", "company": "Acme"}
        result = await chat_manager.start_chat(
            "agent-1",
            single_node_graph,
            call_repo,
            agent_model="groq/llama-3.1-8b-instant",
            dynamic_variables=variables,
        )

        active = chat_manager.get_active_chat(result["chat_id"])
        assert active.engine._dynamic_variables == variables

    @pytest.mark.asyncio
    async def test_start_chat_without_dynamic_variables(
        self, chat_manager, call_repo, single_node_graph
    ):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        active = chat_manager.get_active_chat(result["chat_id"])
        assert active.engine._dynamic_variables == {}


class TestChatManagerEndChat:
    """Tests for ChatManager.end_chat."""

    @pytest.mark.asyncio
    async def test_end_chat_cleans_up_session(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        await chat_manager.end_chat(chat_id, call_repo)

        assert chat_manager.get_active_chat(chat_id) is None

    @pytest.mark.asyncio
    async def test_end_chat_calls_repo_end(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )

        await chat_manager.end_chat(result["chat_id"], call_repo)

        call_repo.end_call.assert_called_once_with("test-chat-id")

    @pytest.mark.asyncio
    async def test_end_chat_sets_cancel_event(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        active = chat_manager.get_active_chat(chat_id)

        await chat_manager.end_chat(chat_id, call_repo)

        assert active.cancel_event.is_set()

    @pytest.mark.asyncio
    async def test_end_nonexistent_chat_falls_through(self, chat_manager, call_repo):
        await chat_manager.end_chat("nonexistent", call_repo)

        call_repo.end_call.assert_called_once_with("nonexistent")


class TestChatManagerWebSocket:
    """Tests for WebSocket management."""

    @pytest.mark.asyncio
    async def test_attach_websocket(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        ws = AsyncMock()

        await chat_manager.attach_websocket(chat_id, ws)

        # Empty queue means no replay; the websocket is subscribed for future broadcasts.
        await chat_manager._sessions.broadcast(chat_id, {"type": "ping"})
        ws.send_text.assert_called_once()

    @pytest.mark.asyncio
    async def test_detach_websocket(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        chat_manager.detach_websocket(chat_id, ws)

        # After detach the websocket should not receive broadcasts.
        await chat_manager._sessions.broadcast(chat_id, {"type": "ping"})
        ws.send_text.assert_not_called()

    @pytest.mark.asyncio
    async def test_attach_replays_queued_messages(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        # Broadcast while no WebSocket connected (queues messages)
        await chat_manager._sessions.broadcast(chat_id, {"type": "test"})

        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        ws.send_text.assert_called_once()
        assert '"type": "test"' in ws.send_text.call_args.args[0]

    @pytest.mark.asyncio
    async def test_broadcast_sends_to_connected_websockets(
        self, chat_manager, call_repo, single_node_graph
    ):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        await chat_manager._sessions.broadcast(chat_id, {"type": "test_msg"})

        ws.send_text.assert_called_once()

    @pytest.mark.asyncio
    async def test_broadcast_removes_dead_sockets(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        ws = AsyncMock()
        ws.send_text.side_effect = Exception("Connection closed")
        await chat_manager.attach_websocket(chat_id, ws)

        await chat_manager._sessions.broadcast(chat_id, {"type": "test_msg"})

        # A second broadcast should not try to send to the dead socket again.
        ws.send_text.reset_mock()
        ws.send_text.side_effect = None
        await chat_manager._sessions.broadcast(chat_id, {"type": "test_msg2"})
        ws.send_text.assert_not_called()

    @pytest.mark.asyncio
    async def test_attach_to_nonexistent_chat_is_noop(self, chat_manager):
        ws = AsyncMock()
        await chat_manager.attach_websocket("nonexistent", ws)
        ws.send_text.assert_not_called()


class TestChatManagerProcessMessage:
    """Tests for ChatManager.process_message."""

    @pytest.mark.asyncio
    async def test_process_message_skips_cancelled_chat(
        self, chat_manager, call_repo, single_node_graph
    ):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        active = chat_manager.get_active_chat(chat_id)
        active.cancel_event.set()

        await chat_manager.process_message(chat_id, "hello", call_repo)

        assert active.transcript == []

    @pytest.mark.asyncio
    async def test_process_message_skips_nonexistent_chat(self, chat_manager, call_repo):
        await chat_manager.process_message("nonexistent", "hello", call_repo)

    @pytest.mark.asyncio
    async def test_process_message_serializes_concurrent_calls(
        self, chat_manager, call_repo, single_node_graph
    ):
        """Two concurrent process_message calls on the same chat must run serially.

        Engine state (transcript, current node) corrupts if two turns interleave;
        the per-chat asyncio.Lock guarantees ordering. We block the first call
        inside `advance`, confirm the second hasn't entered the critical section,
        then release and verify both calls completed in order.
        """
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        active = chat_manager.get_active_chat(chat_id)

        gate = asyncio.Event()
        order: list[str] = []

        async def slow_advance(on_token=None):
            order.append("advance-start")
            await gate.wait()
            order.append("advance-end")
            return MagicMock(end_call_invoked=False)

        async def record_add(msg: str):
            order.append(f"add:{msg}")

        mock_engine = MagicMock()
        mock_engine.add_user_message = AsyncMock(side_effect=record_add)
        mock_engine.advance = AsyncMock(side_effect=slow_advance)
        mock_engine.transcript = []
        active.engine = mock_engine

        first = asyncio.create_task(chat_manager.process_message(chat_id, "one", call_repo))
        # Yield until the first call is parked inside advance.
        while "advance-start" not in order:
            await asyncio.sleep(0)

        second = asyncio.create_task(chat_manager.process_message(chat_id, "two", call_repo))
        # Give the second task several scheduling rounds; it must not enter the
        # critical section while the first holds the lock.
        for _ in range(10):
            await asyncio.sleep(0)
        assert order == ["add:one", "advance-start"]

        gate.set()
        await asyncio.gather(first, second)

        assert order == [
            "add:one",
            "advance-start",
            "advance-end",
            "add:two",
            "advance-start",
            "advance-end",
        ]


class TestChatManagerStreaming:
    async def test_streamed_tokens_are_broadcast(self, chat_manager, call_repo, single_node_graph):
        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]
        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        async def streaming_advance(on_token: OnTokenCallback):
            await _invoke_callback(on_token, "Hel")
            await _invoke_callback(on_token, "lo")
            return MagicMock(end_call_invoked=False)

        mock_engine = MagicMock()
        mock_engine.add_user_message = AsyncMock()
        mock_engine.advance = AsyncMock(side_effect=streaming_advance)
        mock_engine.transcript = []
        chat_manager.get_active_chat(chat_id).engine = mock_engine

        await chat_manager.process_message(chat_id, "hello", call_repo)

        sent = [json.loads(call.args[0]) for call in ws.send_text.call_args_list]
        assert [m["content"] for m in sent if m["type"] == "token"] == ["Hel", "lo"]
        assert [m for m in sent if m["type"] == "error"] == []


class TestChatManagerQuotaExhausted:
    """Tests for quota exhaustion handling in chat sessions."""

    @pytest.mark.asyncio
    async def test_quota_exhausted_broadcasts_structured_message(
        self, chat_manager, call_repo, single_node_graph
    ):
        """QuotaExhaustedError should broadcast a 'quota_exhausted' message, not a generic error."""

        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        active = chat_manager.get_active_chat(chat_id)
        mock_engine = MagicMock()
        mock_engine.add_user_message = AsyncMock()
        mock_engine.advance = AsyncMock(
            side_effect=QuotaExhaustedError(
                "Claude Code quota exhausted. Resets 3pm (America/New_York).",
                reset_message="3pm (America/New_York)",
            )
        )
        mock_engine.transcript = []
        active.engine = mock_engine

        await chat_manager.process_message(chat_id, "hello", call_repo)

        sent_messages = [json.loads(call.args[0]) for call in ws.send_text.call_args_list]
        rate_limit_msgs = [m for m in sent_messages if m.get("type") == "quota_exhausted"]

        assert len(rate_limit_msgs) == 1
        assert rate_limit_msgs[0]["reset_message"] == "3pm (America/New_York)"

    @pytest.mark.asyncio
    async def test_quota_exhausted_does_not_set_error_status(
        self, chat_manager, call_repo, single_node_graph
    ):
        """QuotaExhaustedError should not send a generic 'error' message type."""

        result = await chat_manager.start_chat(
            "agent-1", single_node_graph, call_repo, agent_model="groq/llama-3.1-8b-instant"
        )
        chat_id = result["chat_id"]

        ws = AsyncMock()
        await chat_manager.attach_websocket(chat_id, ws)

        active = chat_manager.get_active_chat(chat_id)
        mock_engine = MagicMock()
        mock_engine.add_user_message = AsyncMock()
        mock_engine.advance = AsyncMock(side_effect=QuotaExhaustedError("Quota exhausted."))
        mock_engine.transcript = []
        active.engine = mock_engine

        await chat_manager.process_message(chat_id, "hello", call_repo)

        sent_messages = [json.loads(call.args[0]) for call in ws.send_text.call_args_list]
        error_msgs = [m for m in sent_messages if m.get("type") == "error"]

        assert len(error_msgs) == 0


class TestActiveChatDataclass:
    """Tests for ActiveChat dataclass."""

    def test_active_chat_defaults(self):
        chat = ActiveChat(
            chat_id="test-id",
            agent_id="agent-1",
            engine=MagicMock(),
        )
        assert chat.transcript == []
        assert not chat.cancel_event.is_set()
        assert not chat.lock.locked()
