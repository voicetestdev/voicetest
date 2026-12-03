"""Tests for the Retell transcript adapter."""

import json
from pathlib import Path

import pytest

from voicetest.importers.transcripts.retell import parse_retell
from voicetest.importers.transcripts.retell import parse_retell_file


# A 4-turn transcript used by the parsing tests below — overrides the
# 2-turn default in the shared retell_call fixture.
_FOUR_TURN_TRANSCRIPT = [
    {"role": "agent", "content": "Hi, how can I help?"},
    {"role": "user", "content": "I need to cancel my appointment."},
    {"role": "agent", "content": "Sure — what's your account number?"},
    {"role": "user", "content": "12345."},
]


class TestParseRetell:
    def test_single_call_object(self, retell_call):
        result = parse_retell(retell_call(transcript_object=_FOUR_TURN_TRANSCRIPT))

        assert len(result) == 1
        tr = result[0]
        assert tr.status == "imported"
        assert tr.test_name == "call_001"
        assert tr.test_id == "call_001"
        assert len(tr.transcript) == 4
        assert tr.transcript[0].role == "assistant"
        assert tr.transcript[0].content == "Hi, how can I help?"
        assert tr.transcript[1].role == "user"
        assert tr.turn_count == 4
        assert tr.duration_ms == 60000

    def test_role_mapping_agent_to_assistant(self, retell_call):
        result = parse_retell(retell_call(transcript_object=_FOUR_TURN_TRANSCRIPT))

        roles = [m.role for m in result[0].transcript]
        assert roles == ["assistant", "user", "assistant", "user"]

    def test_array_of_calls(self, retell_call):
        payload = [retell_call("call_a"), retell_call("call_b")]

        result = parse_retell(payload)

        assert len(result) == 2
        assert result[0].test_name == "call_a"
        assert result[1].test_name == "call_b"

    def test_webhook_envelope(self, retell_call):
        payload = {"event": "call_ended", "call": retell_call("call_wh")}

        result = parse_retell(payload)

        assert len(result) == 1
        assert result[0].test_name == "call_wh"

    def test_array_of_webhook_envelopes(self, retell_call):
        payload = [
            {"event": "call_ended", "call": retell_call("call_a")},
            {"event": "call_ended", "call": retell_call("call_b")},
        ]

        result = parse_retell(payload)

        assert len(result) == 2
        assert {tr.test_name for tr in result} == {"call_a", "call_b"}

    def test_v3_list_envelope(self, retell_call):
        payload = {
            "items": [retell_call("call_a"), retell_call("call_b")],
            "pagination_key": "next_page_token",
            "has_more": True,
        }

        result = parse_retell(payload)

        assert len(result) == 2
        assert {tr.test_name for tr in result} == {"call_a", "call_b"}

    def test_v3_list_envelope_empty_items(self):
        with pytest.raises(ValueError, match="No Retell call objects"):
            parse_retell({"items": [], "pagination_key": None, "has_more": False})

    def test_skips_turns_with_empty_content(self, retell_call):
        transcript = _FOUR_TURN_TRANSCRIPT + [
            {"role": "user", "content": ""},
            {"role": "agent", "content": None},
        ]
        call = retell_call(transcript_object=transcript)

        result = parse_retell(call)

        # Only the original 4 turns survive — the empty/null ones are skipped
        assert len(result[0].transcript) == 4
        assert result[0].turn_count == 4

    def test_derives_duration_from_timestamps_if_missing(self, retell_call):
        call = retell_call()
        del call["duration_ms"]

        result = parse_retell(call)

        assert result[0].duration_ms == 60000

    def test_duration_zero_when_neither_field_present(self):
        call = {"call_id": "no_timing", "transcript_object": []}

        result = parse_retell(call)

        assert result[0].duration_ms == 0

    def test_uses_disconnection_reason_for_end_reason(self, retell_call):
        call = retell_call(disconnection_reason="user_hangup")

        result = parse_retell(call)

        assert result[0].end_reason == "user_hangup"

    def test_falls_back_to_call_status_for_end_reason(self, retell_call):
        result = parse_retell(retell_call())

        assert result[0].end_reason == "ended"

    def test_raises_when_no_calls_found(self):
        with pytest.raises(ValueError, match="No Retell call objects"):
            parse_retell({"unrelated": "payload"})

    def test_raises_when_payload_is_garbage(self):
        with pytest.raises(ValueError, match="No Retell call objects"):
            parse_retell([1, 2, 3])

    def test_handles_call_without_transcript_object(self):
        # A call that ended before any transcript was generated — still valid,
        # just produces zero messages.
        call = {"call_id": "empty", "transcript_object": []}

        result = parse_retell(call)

        assert len(result) == 1
        assert result[0].transcript == []
        assert result[0].turn_count == 0
        assert result[0].test_name == "empty"

    def test_falls_back_to_default_test_name_when_no_call_id(self):
        call = {"transcript_object": [{"role": "user", "content": "hi"}]}

        result = parse_retell(call)

        assert result[0].test_name == "imported call"
        assert result[0].test_id is None


class TestParseRetellFile:
    def test_reads_file(self, tmp_path, retell_call):
        path = tmp_path / "call.json"
        path.write_text(json.dumps(retell_call()), encoding="utf-8")

        result = parse_retell_file(path)

        assert len(result) == 1
        assert result[0].test_name == "call_001"

    def test_invalid_json_raises_value_error(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text("not json at all", encoding="utf-8")

        with pytest.raises(ValueError, match="Not valid JSON"):
            parse_retell_file(path)


_CALLS = Path(__file__).parents[3] / "fixtures" / "retell" / "calls"
_FLOW = Path(__file__).parents[3] / "fixtures" / "retell" / "sample_config.json"


def _flow_call():
    return parse_retell_file(_CALLS / "call_flow_judged.json")[0]


class TestTranscriptWithToolCalls:
    def test_node_ids_match_the_conversation_flow(self):
        flow_nodes = {n["id"] for n in json.loads(_FLOW.read_text())["nodes"]}

        result = _flow_call()

        assert result.nodes_visited == ["greeting", "billing", "support", "billing", "end_call"]
        assert set(result.nodes_visited) <= flow_nodes

    def test_messages_carry_the_node_they_were_spoken_in(self):
        transcript = _flow_call().transcript
        spoken = [(m.role, m.metadata.get("node_id")) for m in transcript if m.role != "tool"]

        assert spoken[:2] == [("assistant", "greeting"), ("user", "greeting")]
        assert ("assistant", "support") in spoken
        assert spoken[-1] == ("assistant", "end_call")

    def test_transitions_keep_their_type(self):
        transitions = [
            m.metadata
            for m in _flow_call().transcript
            if m.role == "tool" and m.metadata["tool_name"].startswith("route_to_")
        ]

        assert [(t["former_node_id"], t["node_id"], t["transition_type"]) for t in transitions] == [
            ("greeting", "billing", "normal"),
            ("billing", "support", "global"),
            ("support", "billing", "global_go_back"),
            ("billing", "end_call", "normal"),
        ]

    def test_tool_call_is_paired_with_its_result(self):
        result = _flow_call()
        lookup = next(
            m for m in result.transcript if m.metadata.get("tool_name") == "lookup_account"
        )

        assert lookup.role == "tool"
        assert lookup.metadata["arguments"] == {"account_number": "A-1001"}
        assert lookup.metadata["result"] == '{"balance": 42.5, "duplicate_charge": true}'
        assert lookup.metadata["successful"] is True
        assert lookup.metadata["node_id"] == "billing"
        assert [(t.name, t.result) for t in result.tools_called] == [
            ("lookup_account", '{"balance": 42.5, "duplicate_charge": true}'),
            ("end_call", None),
        ]

    def test_dtmf_and_injected_messages(self):
        transcript = _flow_call().transcript

        dtmf = next(m for m in transcript if "dtmf" in m.metadata)
        injected = next(m for m in transcript if m.metadata.get("injected"))
        assert (dtmf.role, dtmf.content) == ("user", "[DTMF 1]")
        assert (injected.role, injected.content) == ("system", "Caller is a premium member.")

    def test_consecutive_utterances_are_merged(self):
        contents = [m.content for m in _flow_call().transcript if m.role == "assistant"]

        assert "I can see a duplicate charge of $42.50. Would you like a refund?" in contents

    def test_dynamic_variables_and_call_metadata(self):
        result = _flow_call()

        assert result.dynamic_variables == {"customer_name": "Dana", "account_number": "A-1001"}
        assert result.call_ref == "call_flow_judged_001"
        assert result.source_metadata["agent_version"] == 3
        assert result.source_metadata["collected_dynamic_variables"] == {"refund_confirmed": "true"}

    def test_utterances_get_timestamps_from_word_timings(self):
        first = _flow_call().transcript[0]

        assert first.timestamp is not None
        assert first.timestamp.timestamp() == pytest.approx(1764590400.4)

    def test_webhook_envelope_with_tool_call_transcript(self):
        result = parse_retell_file(_CALLS / "call_webhook.json")[0]

        assert result.call_ref == "call_webhook_002"
        assert result.nodes_visited == ["greeting", "support"]
        assert result.dynamic_variables["customer_name"] == "Sam"

    def test_transcript_object_only_call_behaves_as_before(self):
        result = parse_retell_file(_CALLS / "call_transcript_object_only.json")[0]

        assert [m.role for m in result.transcript] == ["assistant", "user", "assistant"]
        assert all(m.metadata == {} for m in result.transcript)
        assert result.nodes_visited == []
        assert result.call_ref == "call_transcript_only_003"

    def test_transfer_target_and_sms_entries(self, retell_call):
        call = retell_call(
            transcript_with_tool_calls=[
                {"role": "agent", "content": "Transferring you now."},
                {"role": "transfer_target", "content": "Billing desk, this is Pat."},
                {"role": "sms", "content": "Here is my email.", "time_sec": 3.0},
                {"role": "tool_call_result", "tool_call_id": "orphan", "content": "ok"},
            ]
        )

        transcript = parse_retell(call)[0].transcript

        assert transcript[1].role == "user"
        assert transcript[1].metadata["speaker"] == "transfer_target"
        assert transcript[2].metadata["channel"] == "sms"
        assert transcript[3].metadata["result"] == "ok"

    def test_non_string_dynamic_variables_are_stringified(self, retell_call):
        call = retell_call(retell_llm_dynamic_variables={"count": 3, "name": "Dana"})

        assert parse_retell(call)[0].dynamic_variables == {"count": "3", "name": "Dana"}
