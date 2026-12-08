"""LiveKit plugin adapters for mlx-audio (macOS/Apple Silicon).

Provides STT (Whisper) and TTS (Kokoro) implementations that run on Metal.

Requires the 'macos' optional dependency group:
    uv sync --extra macos
"""

import asyncio
import os
import tempfile
from typing import Any
import uuid
import wave

from livekit import rtc
from livekit.agents import APIConnectOptions
from livekit.agents import stt
from livekit.agents import tts
from livekit.agents import utils
from livekit.agents.types import NotGivenOr
from mlx_audio.stt.generate import generate_transcription
from mlx_audio.tts.utils import load_model
import numpy as np


_DEFAULT_CONN_OPTIONS = APIConnectOptions()
SAMPLE_RATE = 24000


def _generate_pcm(model: Any, text: str, voice: str, speed: float, lang_code: str) -> list[bytes]:
    chunks: list[bytes] = []
    for result in model.generate(text=text, voice=voice, speed=speed, lang_code=lang_code):
        audio = np.array(result.audio)
        chunks.append((audio * 32767).astype(np.int16).tobytes())
    return chunks


class MlxWhisperSTT(stt.STT[Any]):
    """Speech-to-text using Whisper via mlx-audio.

    Runs on Apple Silicon with Metal acceleration."""

    def __init__(
        self,
        *,
        model: str = "mlx-community/whisper-large-v3-turbo-asr-fp16",
        language: str = "en",
    ):
        super().__init__(
            capabilities=stt.STTCapabilities(streaming=False, interim_results=False),
        )
        self._model_name = model
        self._language = language

    @property
    def label(self) -> str:
        return "mlx-whisper"

    async def _recognize_impl(
        self,
        buffer: utils.AudioBuffer,
        *,
        language: NotGivenOr[str] | None = None,
        conn_options: APIConnectOptions = _DEFAULT_CONN_OPTIONS,
    ) -> stt.SpeechEvent:
        """Transcribe audio buffer using Whisper."""

        # Convert AudioBuffer to WAV file for mlx-audio
        frames = buffer if isinstance(buffer, list) else [buffer]
        if not frames:
            return stt.SpeechEvent(
                type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                request_id=str(uuid.uuid4()),
                alternatives=[
                    stt.SpeechData(
                        language=language or self._language,
                        text="",
                        start_time=0.0,
                        end_time=0.0,
                        confidence=0.0,
                    )
                ],
            )

        # Combine frames into single audio buffer
        sample_rate = frames[0].sample_rate
        num_channels = frames[0].num_channels
        samples_per_channel = sum(f.samples_per_channel for f in frames)

        combined = rtc.AudioFrame(
            data=b"".join(f.data for f in frames),
            sample_rate=sample_rate,
            num_channels=num_channels,
            samples_per_channel=samples_per_channel,
        )

        # Write to temporary WAV file
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            wav_path = f.name
            with wave.open(f, "wb") as wav:
                wav.setnchannels(num_channels)
                wav.setsampwidth(2)  # 16-bit
                wav.setframerate(sample_rate)
                wav.writeframes(combined.data)

        # Run transcription in executor to avoid blocking
        loop = asyncio.get_event_loop()
        model_name = self._model_name
        try:
            result = await loop.run_in_executor(
                None,
                lambda: generate_transcription(model=model_name, audio=wav_path),
            )
        finally:
            os.unlink(wav_path)

        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            request_id=str(uuid.uuid4()),
            alternatives=[
                stt.SpeechData(
                    language=language or self._language,
                    text=result.text.strip(),
                    start_time=0.0,
                    end_time=0.0,
                    confidence=1.0,
                )
            ],
        )

    def stream(
        self,
        *,
        language: NotGivenOr[str] | None = None,
        conn_options: APIConnectOptions | None = None,
    ) -> stt.RecognizeStream:
        """Whisper doesn't support streaming, use VAD + recognize instead."""
        raise NotImplementedError(
            "MlxWhisperSTT doesn't support streaming. "
            "Use VAD with StreamAdapter for turn-based recognition."
        )


class MlxKokoroTTS(tts.TTS[Any]):
    """Text-to-speech using Kokoro via mlx-audio.

    Runs on Apple Silicon with Metal acceleration."""

    def __init__(
        self,
        *,
        model: str = "mlx-community/Kokoro-82M-bf16",
        voice: str = "af_heart",
        speed: float = 1.0,
        lang_code: str = "a",
    ):
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=True),
            sample_rate=SAMPLE_RATE,
            num_channels=1,
        )
        self._model_name = model
        self._voice = voice
        self._speed = speed
        self._lang_code = lang_code
        self._model: Any = None

    @property
    def label(self) -> str:
        return "mlx-kokoro"

    def _ensure_model(self) -> None:
        if self._model is None:
            self._model = load_model(self._model_name)

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions | None = None,
    ) -> tts.ChunkedStream:
        """Synthesize speech from text."""
        self._ensure_model()
        return MlxKokoroChunkedStream(
            tts=self,
            text=text,
            model=self._model,
            voice=self._voice,
            speed=self._speed,
            lang_code=self._lang_code,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions | None = None,
    ) -> tts.SynthesizeStream:
        """Return a streaming synthesis interface."""
        self._ensure_model()
        return MlxKokoroSynthesizeStream(
            tts=self,
            model=self._model,
            voice=self._voice,
            speed=self._speed,
            lang_code=self._lang_code,
        )


class MlxKokoroChunkedStream(tts.ChunkedStream):
    """Chunked stream for Kokoro TTS synthesis."""

    def __init__(
        self,
        *,
        tts: MlxKokoroTTS,
        text: str,
        model: Any,
        voice: str,
        speed: float,
        lang_code: str,
        conn_options: APIConnectOptions = _DEFAULT_CONN_OPTIONS,
    ):
        super().__init__(tts=tts, input_text=text, conn_options=conn_options)  # pyright: ignore[reportUnknownMemberType]
        self._model = model
        self._voice = voice
        self._speed = speed
        self._lang_code = lang_code
        self._request_id = str(uuid.uuid4())

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        loop = asyncio.get_event_loop()
        audio_chunks = await loop.run_in_executor(
            None,
            _generate_pcm,
            self._model,
            self.input_text,
            self._voice,
            self._speed,
            self._lang_code,
        )
        output_emitter.initialize(
            request_id=self._request_id,
            sample_rate=SAMPLE_RATE,
            num_channels=1,
            mime_type="audio/pcm",
        )
        for chunk in audio_chunks:
            output_emitter.push(chunk)
        output_emitter.flush()


class MlxKokoroSynthesizeStream(tts.SynthesizeStream):
    """Streaming synthesis interface for Kokoro TTS."""

    def __init__(
        self,
        *,
        tts: MlxKokoroTTS,
        model: Any,
        voice: str,
        speed: float,
        lang_code: str,
        conn_options: APIConnectOptions = _DEFAULT_CONN_OPTIONS,
    ):
        super().__init__(tts=tts, conn_options=conn_options)  # pyright: ignore[reportUnknownMemberType]
        self._model = model
        self._voice = voice
        self._speed = speed
        self._lang_code = lang_code

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        output_emitter.initialize(
            request_id=str(uuid.uuid4()),
            sample_rate=SAMPLE_RATE,
            num_channels=1,
            mime_type="audio/pcm",
            stream=True,
        )
        text = ""
        async for input_data in self._input_ch:
            if isinstance(input_data, str):
                text += input_data
                continue
            if text:
                await self._synthesize_segment(output_emitter, text)
            text = ""

    async def _synthesize_segment(self, output_emitter: tts.AudioEmitter, text: str) -> None:
        output_emitter.start_segment(segment_id=str(uuid.uuid4()))
        if text.strip():
            loop = asyncio.get_event_loop()
            audio_chunks = await loop.run_in_executor(
                None,
                _generate_pcm,
                self._model,
                text,
                self._voice,
                self._speed,
                self._lang_code,
            )
            for chunk in audio_chunks:
                output_emitter.push(chunk)
        output_emitter.end_segment()
