from typing import Any

class STTOutput:
    text: str

def generate_transcription(*, model: str, audio: str, **kwargs: Any) -> STTOutput: ...
