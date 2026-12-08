"""Text chat management for voicetest.

Handles text-based live conversations using ConversationEngine directly.
No LiveKit or audio infrastructure required.
"""

import asyncio
from dataclasses import dataclass
from dataclasses import field
import logging
from typing import Any
from typing import cast
from uuid import uuid4

from voicetest.engine.conversation import ConversationEngine
from voicetest.exceptions import QuotaExhaustedError
from voicetest.llm import OnTokenCallback
from voicetest.models.agent import AgentGraph
from voicetest.models.test_case import RunOptions
from voicetest.services.settings import SettingsService
from voicetest.settings import resolve_model
from voicetest.web.broadcast import SessionRegistry


logger = logging.getLogger(__name__)


@dataclass
class ActiveChat:
    """Tracks state of an active chat session."""

    chat_id: str
    agent_id: str
    engine: ConversationEngine
    transcript: list[dict[str, Any]] = field(default_factory=list)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    # Serializes process_message calls for a single chat. ConversationEngine
    # holds turn-state (transcript, current node, pending tool calls) that
    # corrupts if two awaits interleave on the same chat.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ChatManager:
    """Manages text-based chat sessions with agents."""

    def __init__(self, settings_service: SettingsService) -> None:
        self._sessions: SessionRegistry[ActiveChat] = SessionRegistry()
        self._settings = settings_service

    async def start_chat(
        self,
        agent_id: str,
        graph: AgentGraph,
        call_repo: Any,
        agent_model: str | None = None,
        dynamic_variables: dict[str, Any] | None = None,
        agent_version_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a text chat session.

        Creates a Call record for persistence and instantiates a ConversationEngine."""
        chat_id = str(uuid4())
        room_name = f"chat-{chat_id[:8]}"

        settings = self._settings.get_settings()

        model = (
            agent_model
            if agent_model is not None
            else resolve_model(
                settings.models.agent,
                graph.default_model,
                settings.run.global_model_precedence,
            )
        )

        engine = ConversationEngine(graph, model, RunOptions(), dynamic_variables=dynamic_variables)

        # Persist using the Call table
        call_record = call_repo.create(agent_id, room_name, agent_version_id=agent_version_id)
        call_repo.update_status(call_record["id"], "active")

        active_chat = ActiveChat(
            chat_id=call_record["id"],
            agent_id=agent_id,
            engine=engine,
        )
        self._sessions.register(call_record["id"], active_chat)

        return {"chat_id": call_record["id"]}

    async def process_message(
        self,
        chat_id: str,
        content: str,
        call_repo: Any,
    ) -> None:
        """Process a user message and stream the agent response."""
        active_chat = self._sessions.get(chat_id)
        if active_chat is None:
            return
        if active_chat.cancel_event.is_set():
            return

        async with active_chat.lock:
            # Re-check cancellation: end_chat may have set it while we waited.
            if active_chat.cancel_event.is_set():
                return

            try:
                # Add user message to engine
                await active_chat.engine.add_user_message(content)

                # Update transcript with user message
                active_chat.transcript = [m.model_dump() for m in active_chat.engine.transcript]
                call_repo.update_transcript(chat_id, active_chat.transcript)

                # Broadcast user message in transcript
                await self._sessions.broadcast(
                    chat_id,
                    {
                        "type": "transcript_update",
                        "transcript": active_chat.transcript,
                    },
                )

                # Define streaming token callback
                async def on_token(token: str, source: str) -> None:
                    await self._sessions.broadcast(
                        chat_id,
                        {"type": "token", "content": token},
                    )

                # Process the turn
                turn_result = await active_chat.engine.advance(
                    on_token=cast(OnTokenCallback, on_token),
                )

                # Update transcript with agent response
                active_chat.transcript = [m.model_dump() for m in active_chat.engine.transcript]
                call_repo.update_transcript(chat_id, active_chat.transcript)

                # Broadcast full transcript update
                await self._sessions.broadcast(
                    chat_id,
                    {
                        "type": "transcript_update",
                        "transcript": active_chat.transcript,
                    },
                )

                # If agent ended the call, broadcast and clean up the session
                if turn_result.end_call_invoked:
                    call_repo.end_call(chat_id)
                    await self._sessions.close(
                        chat_id,
                        {"type": "chat_ended", "reason": "agent_ended"},
                    )

            except QuotaExhaustedError as e:
                logger.warning("Quota exhausted during chat %s: %s", chat_id, e)
                await self._sessions.broadcast(
                    chat_id,
                    {
                        "type": "quota_exhausted",
                        "message": str(e),
                        "reset_message": e.reset_message,
                    },
                )
            except Exception as e:
                logger.exception("Error processing chat message for %s", chat_id)
                await self._sessions.broadcast(
                    chat_id,
                    {"type": "error", "message": str(e)},
                )

    async def end_chat(self, chat_id: str, call_repo: Any) -> dict[str, Any] | None:
        """End a chat session and clean up resources."""
        active_chat = self._sessions.get(chat_id)
        if active_chat is None:
            return call_repo.end_call(chat_id)

        active_chat.cancel_event.set()
        await self._sessions.close(chat_id, {"type": "chat_ended"})

        return call_repo.end_call(chat_id)

    def get_active_chat(self, chat_id: str) -> ActiveChat | None:
        """Get active chat state."""
        return self._sessions.get(chat_id)

    async def attach_websocket(self, chat_id: str, websocket: Any) -> None:
        """Subscribe a WebSocket to chat updates (after replaying any backlog)."""
        await self._sessions.attach(chat_id, websocket)

    def detach_websocket(self, chat_id: str, websocket: Any) -> None:
        self._sessions.detach(chat_id, websocket)
