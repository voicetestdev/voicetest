"""Conversation session management."""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol
from typing import cast

from voicetest.engine.conversation import ConversationEngine
from voicetest.llm import _invoke_callback
from voicetest.models.agent import AgentGraph
from voicetest.models.results import Message
from voicetest.models.results import ModelRole
from voicetest.models.results import ToolCall
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import StartSpeaker
from voicetest.models.test_case import TestCase
from voicetest.models.test_case import resolve_start_speaker
from voicetest.settings import Settings
from voicetest.settings import choose_model
from voicetest.util.retry import OnErrorCallback


if TYPE_CHECKING:
    from voicetest.simulator.user_sim import SimulatorResponse


OnTurnCallback = Callable[[list[Message]], Awaitable[None] | None]
OnTokenCallback = Callable[[str, str], Awaitable[None] | None]


class UserSimulatorLike(Protocol):
    async def generate(
        self,
        transcript: list[Message],
        on_token: OnTokenCallback | None = None,
        on_error: OnErrorCallback | None = None,
    ) -> "SimulatorResponse | None": ...


@dataclass
class ConversationState:
    """Tracks state during a conversation."""

    transcript: list[Message] = field(default_factory=list)
    nodes_visited: list[str] = field(default_factory=list)
    tools_called: list[ToolCall] = field(default_factory=list)
    turn_count: int = 0
    end_reason: str = ""
    end_call_invoked: bool = False


class NodeTracker:
    """Tracks node visits during conversation."""

    def __init__(self):
        self.visited: list[str] = []
        self.current_node: str | None = None

    def record(self, node_id: str) -> None:
        """Record a node visit."""
        self.visited.append(node_id)
        self.current_node = node_id


class ConversationRunner:
    """Runs simulated conversations."""

    def __init__(
        self,
        graph: AgentGraph,
        options: RunOptions | None = None,
        mock_mode: bool = False,
        dynamic_variables: dict[str, Any] | None = None,
    ):
        self.graph = graph
        self.options = options or RunOptions()
        self._mock_mode = mock_mode
        self._dynamic_variables = dynamic_variables or {}

        self._engine: ConversationEngine | None = None
        if not mock_mode:
            self._engine = ConversationEngine(
                graph=graph,
                model=choose_model(
                    ModelRole.AGENT,
                    Settings(),
                    own=graph.default_model,
                    override=self.options.agent_model,
                ).model,
                options=self.options,
                dynamic_variables=dynamic_variables,
            )

    @property
    def start_speaker(self) -> StartSpeaker:
        return resolve_start_speaker(
            self.options.start_speaker,
            self.graph.source_metadata.get("start_speaker"),
            self.options.default_start_speaker,
        )

    async def run(
        self,
        test_case: TestCase,
        user_simulator: UserSimulatorLike,
        on_turn: OnTurnCallback | None = None,
        on_token: OnTokenCallback | None = None,
        on_error: OnErrorCallback | None = None,
    ) -> ConversationState:
        """Run a complete conversation."""
        if self._mock_mode:
            return await self._run_mock(test_case, user_simulator, on_turn, on_token, on_error)

        state = ConversationState()

        agent_token_cb: Callable[[str], Awaitable[None]] | None = None
        if on_token and self.options.streaming:

            async def emit_agent_token(token: str) -> None:
                await _invoke_callback(on_token, token, "agent")

            agent_token_cb = emit_agent_token

        engine = cast(ConversationEngine, self._engine)
        engine._on_turn = on_turn  # pyright: ignore[reportPrivateUsage]

        if self.start_speaker == "agent":
            await engine.advance(
                on_token=agent_token_cb,
                on_error=on_error,
            )

        turn_timeout = self.options.turn_timeout_seconds

        for _turn in range(self.options.max_turns):
            try:
                sim_response = await asyncio.wait_for(
                    user_simulator.generate(
                        engine.transcript,
                        on_token=on_token if self.options.streaming else None,
                        on_error=on_error,
                    ),
                    timeout=turn_timeout,
                )
            except TimeoutError:
                state.end_reason = "turn_timeout"
                break

            if sim_response is None:
                state.end_reason = "simulator_exhausted"
                break

            await engine.add_user_message(sim_response.message)

            try:
                await asyncio.wait_for(
                    engine.advance(
                        on_token=agent_token_cb,
                        on_error=on_error,
                    ),
                    timeout=turn_timeout,
                )
            except TimeoutError:
                state.end_reason = "turn_timeout"
                break

            state.turn_count += 1

            if engine.end_call_invoked:
                state.end_reason = "agent_ended"
                break
        else:
            state.end_reason = "max_turns"

        state.transcript = engine.transcript
        state.nodes_visited = engine.nodes_visited
        state.tools_called = engine.tools_called
        state.end_call_invoked = engine.end_call_invoked
        return state

    async def _run_mock(
        self,
        test_case: TestCase,
        user_simulator: UserSimulatorLike,
        on_turn: OnTurnCallback | None = None,
        on_token: OnTokenCallback | None = None,
        on_error: OnErrorCallback | None = None,
    ) -> ConversationState:
        """Run a conversation in mock mode (no LLM calls)."""
        state = ConversationState()
        node_tracker = NodeTracker()
        node_tracker.record(self.graph.entry_node_id)
        current_node_id = self.graph.entry_node_id

        async def respond() -> None:
            state.transcript.append(
                Message(
                    role="assistant",
                    content=f"[Mock response from {current_node_id}]",
                    metadata={"node_id": node_tracker.current_node},
                )
            )
            if on_turn:
                await _invoke_callback(on_turn, state.transcript)

        if self.start_speaker == "agent":
            await respond()

        for _turn in range(self.options.max_turns):
            sim_response = await user_simulator.generate(
                state.transcript,
                on_token=on_token if self.options.streaming else None,
                on_error=on_error,
            )

            if sim_response is None:
                state.end_reason = "simulator_exhausted"
                break

            state.transcript.append(
                Message(
                    role="user",
                    content=sim_response.message,
                    metadata={"node_id": node_tracker.current_node},
                )
            )

            await respond()

            state.turn_count += 1
        else:
            state.end_reason = "max_turns"

        state.nodes_visited = node_tracker.visited
        return state
