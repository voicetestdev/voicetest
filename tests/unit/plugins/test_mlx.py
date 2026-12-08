"""Tests for MLX audio plugins (macOS/Apple Silicon).

Tests marked requires_mlx need the 'macos' optional dependency group:
    uv sync --extra macos
"""

# ruff: noqa: PLC0415

import importlib
from pathlib import Path
import sys
import types
from types import ModuleType
from typing import Any

from livekit import rtc
from livekit.agents import stt
from livekit.agents import tts
import numpy as np
import pytest


def _mlx_available() -> bool:
    try:
        importlib.import_module("mlx.core")
    except Exception:
        return False
    return True


requires_mlx = pytest.mark.skipif(
    not _mlx_available(), reason="mlx requires Apple Silicon (libmlx.so not available)"
)


CHUNK_SAMPLES = 2400


class FakeKokoro:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def generate(self, text: str, **_kwargs: Any) -> list[Any]:
        self.texts.append(text)
        chunk = types.SimpleNamespace(audio=np.full(CHUNK_SAMPLES, 0.25, dtype=np.float32))
        return [chunk, chunk]


class FakeTranscription:
    def __init__(self) -> None:
        self.audio_paths: list[str] = []

    def __call__(self, model: str, audio: str) -> Any:
        self.audio_paths.append(audio)
        return types.SimpleNamespace(text=" hello there ")


@pytest.fixture
def transcribe() -> FakeTranscription:
    return FakeTranscription()


@pytest.fixture
def mlx(monkeypatch: pytest.MonkeyPatch, transcribe: FakeTranscription) -> ModuleType:
    names = [
        "mlx_audio",
        "mlx_audio.stt",
        "mlx_audio.stt.generate",
        "mlx_audio.tts",
        "mlx_audio.tts.utils",
    ]
    modules = {name: ModuleType(name) for name in names}
    vars(modules["mlx_audio.stt.generate"])["generate_transcription"] = transcribe
    vars(modules["mlx_audio.tts.utils"])["load_model"] = lambda _name: FakeKokoro()
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "voicetest.plugins.mlx", raising=False)
    return importlib.import_module("voicetest.plugins.mlx")


def _frame(samples: int) -> rtc.AudioFrame:
    return rtc.AudioFrame(
        data=b"\x00\x00" * samples,
        sample_rate=16000,
        num_channels=1,
        samples_per_channel=samples,
    )


async def test_synthesize_returns_all_generated_audio(mlx: ModuleType):
    kokoro_tts = mlx.MlxKokoroTTS()

    audio = await kokoro_tts.synthesize("Hello there").collect()

    assert audio.sample_rate == 24000
    assert audio.samples_per_channel >= 2 * CHUNK_SAMPLES
    assert kokoro_tts._model.texts == ["Hello there"]


async def test_stream_synthesizes_pushed_text_as_one_segment(mlx: ModuleType):
    kokoro_tts = mlx.MlxKokoroTTS()
    stream = kokoro_tts.stream()

    stream.push_text("Hello ")
    stream.push_text("there")
    stream.end_input()
    events = [event async for event in stream]

    assert kokoro_tts._model.texts == ["Hello there"]
    assert {event.segment_id for event in events} == {events[0].segment_id}
    assert sum(event.frame.samples_per_channel for event in events) >= 2 * CHUNK_SAMPLES
    assert events[-1].is_final


def test_capabilities_are_livekit_types(mlx: ModuleType):
    assert isinstance(mlx.MlxKokoroTTS().capabilities, tts.TTSCapabilities)
    assert isinstance(mlx.MlxWhisperSTT().capabilities, stt.STTCapabilities)


async def test_recognize_accepts_a_single_frame(mlx: ModuleType, transcribe: FakeTranscription):
    whisper = mlx.MlxWhisperSTT()

    event = await whisper.recognize(_frame(1600))

    assert event.alternatives[0].text == "hello there"
    (audio_path,) = transcribe.audio_paths
    assert not Path(audio_path).exists()


@requires_mlx
class TestMlxWhisperSTT:
    """Tests for MlxWhisperSTT speech-to-text."""

    def test_import(self):
        """Test that MlxWhisperSTT can be imported."""
        from voicetest.plugins.mlx import MlxWhisperSTT

        assert MlxWhisperSTT is not None

    def test_init_default_params(self):
        """Test initialization with default parameters."""
        from voicetest.plugins.mlx import MlxWhisperSTT

        stt = MlxWhisperSTT()

        assert stt._model_name == "mlx-community/whisper-large-v3-turbo-asr-fp16"
        assert stt._language == "en"
        assert stt.label == "mlx-whisper"

    def test_init_custom_params(self):
        """Test initialization with custom parameters."""
        from voicetest.plugins.mlx import MlxWhisperSTT

        stt = MlxWhisperSTT(
            model="custom-whisper-model",
            language="fr",
        )

        assert stt._model_name == "custom-whisper-model"
        assert stt._language == "fr"

    def test_capabilities(self):
        """Test that capabilities are correctly set."""
        from voicetest.plugins.mlx import MlxWhisperSTT

        stt = MlxWhisperSTT()

        assert stt.capabilities.streaming is False
        assert stt.capabilities.interim_results is False

    def test_stream_not_supported(self):
        """Test that streaming is not supported."""
        from voicetest.plugins.mlx import MlxWhisperSTT

        stt = MlxWhisperSTT()

        with pytest.raises(NotImplementedError, match="doesn't support streaming"):
            stt.stream()


@requires_mlx
class TestMlxKokoroTTS:
    """Tests for MlxKokoroTTS text-to-speech."""

    def test_import(self):
        """Test that MlxKokoroTTS can be imported."""
        from voicetest.plugins.mlx import MlxKokoroTTS

        assert MlxKokoroTTS is not None

    def test_init_default_params(self):
        """Test initialization with default parameters."""
        from voicetest.plugins.mlx import MlxKokoroTTS

        tts = MlxKokoroTTS()

        assert tts._model_name == "mlx-community/Kokoro-82M-bf16"
        assert tts._voice == "af_heart"
        assert tts._speed == 1.0
        assert tts._lang_code == "a"
        assert tts.label == "mlx-kokoro"

    def test_init_custom_params(self):
        """Test initialization with custom parameters."""
        from voicetest.plugins.mlx import MlxKokoroTTS

        tts = MlxKokoroTTS(
            model="custom-kokoro-model",
            voice="bm_daniel",
            speed=1.2,
            lang_code="b",
        )

        assert tts._model_name == "custom-kokoro-model"
        assert tts._voice == "bm_daniel"
        assert tts._speed == 1.2
        assert tts._lang_code == "b"

    def test_capabilities(self):
        """Test that capabilities are correctly set."""
        from voicetest.plugins.mlx import MlxKokoroTTS

        tts = MlxKokoroTTS()

        assert tts.capabilities.streaming is True

    def test_sample_rate(self):
        """Test that sample rate is set correctly."""
        from voicetest.plugins.mlx import MlxKokoroTTS

        tts = MlxKokoroTTS()

        assert tts.sample_rate == 24000
        assert tts.num_channels == 1


@requires_mlx
class TestMlxPluginsIntegration:
    """Integration tests requiring model loading (slower)."""

    @pytest.mark.slow
    @pytest.mark.asyncio
    async def test_tts_synthesize_returns_chunked_stream(self):
        """Test that synthesize returns a ChunkedStream."""
        from livekit.agents import tts

        from voicetest.plugins.mlx import MlxKokoroTTS

        tts_instance = MlxKokoroTTS()
        stream = tts_instance.synthesize("Hello, world!")

        assert isinstance(stream, tts.ChunkedStream)

    @pytest.mark.slow
    @pytest.mark.asyncio
    async def test_tts_stream_returns_synthesize_stream(self):
        """Test that stream returns a SynthesizeStream."""
        from livekit.agents import tts

        from voicetest.plugins.mlx import MlxKokoroTTS

        tts_instance = MlxKokoroTTS()
        stream = tts_instance.stream()

        assert isinstance(stream, tts.SynthesizeStream)
