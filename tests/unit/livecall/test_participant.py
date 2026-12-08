"""Tests for voice participant builders."""

from typing import Any
from unittest.mock import patch

from voicetest.livecall.participant import CascadeParticipant
from voicetest.livecall.participant import VoiceParticipant


def _component() -> Any:
    return object()


class TestCascadeParticipant:
    """Characterization of the cascade AgentSession construction."""

    @patch("voicetest.livecall.participant.AgentSession")
    def test_build_session_passes_components(self, mock_session):
        stt, llm, tts, vad = _component(), _component(), _component(), _component()
        participant = CascadeParticipant(stt=stt, llm=llm, tts=tts, vad=vad)

        participant.build_session()

        mock_session.assert_called_once_with(
            stt=stt, llm=llm, tts=tts, vad=vad, allow_interruptions=False
        )

    @patch("voicetest.livecall.participant.AgentSession")
    def test_allow_interruptions_defaults_false(self, mock_session):
        participant = CascadeParticipant(
            stt=_component(), llm=_component(), tts=_component(), vad=_component()
        )

        participant.build_session()

        _, kwargs = mock_session.call_args
        assert kwargs["allow_interruptions"] is False

    @patch("voicetest.livecall.participant.AgentSession")
    def test_allow_interruptions_override(self, mock_session):
        participant = CascadeParticipant(
            stt=_component(),
            llm=_component(),
            tts=_component(),
            vad=_component(),
            allow_interruptions=True,
        )

        participant.build_session()

        _, kwargs = mock_session.call_args
        assert kwargs["allow_interruptions"] is True

    def test_exposes_intended_text(self):
        participant = CascadeParticipant(
            stt=_component(), llm=_component(), tts=_component(), vad=_component()
        )
        assert participant.intended_text_available is True


class TestVoiceParticipantContract:
    """The interface must not assume intended text is available.

    Guards the S2S seam: a future RealtimeParticipant has no separable LLM and
    no intended-text channel. Consumers must treat intended text as optional."""

    def test_participant_without_intended_text_satisfies_protocol(self):
        class FakeRealtimeParticipant:
            intended_text_available = False

            def build_session(self) -> Any:
                return "session"

        participant: VoiceParticipant = FakeRealtimeParticipant()

        assert participant.intended_text_available is False
        assert participant.build_session() == "session"
