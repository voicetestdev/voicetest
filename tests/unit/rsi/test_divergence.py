import pytest

from voicetest.models.results import Message
from voicetest.rsi.divergence import DivergencePoint
from voicetest.rsi.divergence import divergence
from voicetest.rsi.divergence import first_tool_call


def _agent(text, node=None):
    return Message(role="assistant", content=text, metadata={"node_id": node} if node else {})


def _user(text):
    return Message(role="user", content=text)


def _tool(name):
    return Message(role="tool", content=name, metadata={"tool_name": name})


BASELINE = [
    _agent("Hello, how can I help?", "greeting"),
    _user("Billing please."),
    _tool("route_to_billing"),
    _agent("Sure, what's your account?", "billing"),
    _user("A-1."),
    _agent("Thanks.", "billing"),
]


class TestDivergence:
    def test_identical_transcripts_do_not_diverge(self):
        result = divergence(BASELINE, list(BASELINE))

        assert result.node_path is None
        assert result.text is None
        assert result.first is None

    def test_whitespace_differences_are_not_text_divergence(self):
        patched = [*BASELINE[:5], _agent("  Thanks. ", "billing")]

        assert divergence(BASELINE, patched).text is None

    def test_text_divergence_at_changed_reply(self):
        patched = [*BASELINE[:3], _agent("Of course. Account number?", "billing"), *BASELINE[4:]]

        result = divergence(BASELINE, patched)

        assert result.text == DivergencePoint(turn=1, message_index=3)
        assert result.node_path is None

    def test_node_path_divergence(self):
        patched = [
            *BASELINE[:2],
            _tool("route_to_support"),
            _agent("Sure, what's your account?", "support"),
            *BASELINE[4:],
        ]

        result = divergence(BASELINE, patched)

        assert result.node_path == DivergencePoint(turn=1, message_index=3)
        assert result.text is None
        assert result.first is not None
        assert result.first.turn == 1

    def test_shorter_patched_replay_diverges_where_it_ends(self):
        result = divergence(BASELINE, BASELINE[:4])

        assert result.text == DivergencePoint(turn=2, message_index=None)

    def test_tool_call_turn(self):
        patched = [*BASELINE[:4], _tool("lookup_account"), *BASELINE[4:]]

        result = divergence(BASELINE, patched)

        assert result.tool_call == DivergencePoint(turn=2, message_index=4)
        assert result.first is not None
        assert result.first.turn == 2


class TestFirstToolCall:
    @pytest.mark.parametrize("name", ["route_to_billing", "extract_variables"])
    def test_transitions_and_extractions_are_not_tool_calls(self, name):
        assert first_tool_call([_agent("Hi"), _tool(name)]) is None

    def test_tool_call_before_any_reply_is_turn_zero(self):
        assert first_tool_call([_tool("lookup"), _agent("Hi")]) == DivergencePoint(
            turn=0, message_index=0
        )
