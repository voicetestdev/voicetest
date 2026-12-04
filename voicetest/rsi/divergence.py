"""Where a replayed conversation departs from a baseline replay of the same call.

Turns are counted in agent replies: turn k is the k-th assistant message (0-based),
and each point also gives that reply's index in the transcript it was found in."""

from pydantic import BaseModel

from voicetest.models.events import EXTRACT_TOOL_NAME
from voicetest.models.events import ROUTE_TOOL_PREFIX
from voicetest.models.results import Message


class DivergencePoint(BaseModel):
    """A turn, and the message index of that turn in the patched (or only) transcript."""

    turn: int
    message_index: int | None = None


class Divergence(BaseModel):
    """First points where a patched replay departs from its baseline replay.

    `tool_call` is the first turn reaching a tool call in either transcript: voicetest
    doesn't run tools (#51), so the replay can't be trusted past it."""

    node_path: DivergencePoint | None = None
    text: DivergencePoint | None = None
    tool_call: DivergencePoint | None = None

    @property
    def first(self) -> DivergencePoint | None:
        """The earliest of the three points, if any."""
        points = [p for p in (self.node_path, self.text, self.tool_call) if p is not None]
        return min(points, key=lambda p: p.turn) if points else None

    @property
    def structural(self) -> DivergencePoint | None:
        """The earlier of the node-path and tool-call points: reworded replies alone don't count."""
        points = [p for p in (self.node_path, self.tool_call) if p is not None]
        return min(points, key=lambda p: p.turn) if points else None


def _replies(transcript: list[Message]) -> list[tuple[int, Message]]:
    return [(i, m) for i, m in enumerate(transcript) if m.role == "assistant"]


def _normalise(text: str) -> str:
    return " ".join(text.split())


def is_tool_call(message: Message) -> bool:
    """Whether a message records a call to an agent tool, not a transition or extraction."""
    if message.role != "tool":
        return False
    name = message.metadata.get("tool_name") or ""
    return not name.startswith(ROUTE_TOOL_PREFIX) and name != EXTRACT_TOOL_NAME


def first_tool_call(transcript: list[Message]) -> DivergencePoint | None:
    """The turn at which a transcript first reaches a tool call, or None."""
    replies = 0
    for index, message in enumerate(transcript):
        if message.role == "assistant":
            replies += 1
        elif is_tool_call(message):
            return DivergencePoint(turn=replies, message_index=index)
    return None


def _first_difference(
    baseline: list[Message], patched: list[Message], key
) -> DivergencePoint | None:
    base, new = _replies(baseline), _replies(patched)
    for turn in range(max(len(base), len(new))):
        if turn >= len(base) or turn >= len(new):
            index = new[turn][0] if turn < len(new) else None
            return DivergencePoint(turn=turn, message_index=index)
        if key(base[turn][1]) != key(new[turn][1]):
            return DivergencePoint(turn=turn, message_index=new[turn][0])
    return None


def divergence(baseline: list[Message], patched: list[Message]) -> Divergence:
    """Compare a patched replay with the baseline replay of the same call."""
    tool_calls = [p for p in (first_tool_call(patched), first_tool_call(baseline)) if p]
    return Divergence(
        node_path=_first_difference(baseline, patched, lambda m: m.metadata.get("node_id")),
        text=_first_difference(baseline, patched, lambda m: _normalise(m.content)),
        tool_call=min(tool_calls, key=lambda p: p.turn) if tool_calls else None,
    )
