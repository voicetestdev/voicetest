"""Settings management for voicetest."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import tomllib

from pydantic import BaseModel
from pydantic import Field

from voicetest.config import get_settings_path
from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.events import JUDGE_INPUT_TRANSCRIPT
from voicetest.models.events import JudgeInput
from voicetest.models.results import ModelRole
from voicetest.models.results import ModelSource
from voicetest.models.test_case import StartSpeaker


CLAUDE_CODE_MODEL = "claudecode/sonnet"
HOSTED_DEFAULT_MODELS = {
    "OPENAI_API_KEY": "openai/gpt-mini-latest",
    "ANTHROPIC_API_KEY": "anthropic/claude-haiku-latest",
    "GROQ_API_KEY": "groq/openai/gpt-oss-20b",
}
HOSTED_DEFAULT_MODEL = HOSTED_DEFAULT_MODELS["OPENAI_API_KEY"]


def default_model() -> str:
    if not os.environ.get("CI") and shutil.which("claude"):
        return CLAUDE_CODE_MODEL
    for key, model in HOSTED_DEFAULT_MODELS.items():
        if os.environ.get(key):
            return model
    return HOSTED_DEFAULT_MODEL


class ModelSettings(BaseModel):
    """LLM model configuration. None means not configured (use defaults or test overrides)."""

    agent: str | None = Field(default=None, description="Model for agent responses")
    simulator: str | None = Field(default=None, description="Model for user simulation")
    judge: str | None = Field(default=None, description="Model for evaluation")


class CacheSettings(BaseModel):
    """DSPy cache backend configuration."""

    cache_backend: str = Field(
        default="disk", description="Cache backend: 'disk' (default) or 's3'"
    )
    s3_bucket: str = Field(default="", description="S3 bucket for cache storage")
    s3_prefix: str = Field(default="dspy-cache/", description="S3 key prefix")
    s3_region: str | None = Field(default=None, description="AWS region (uses default if unset)")


class AudioSettings(BaseModel):
    """TTS/STT service configuration for audio evaluation and live calls."""

    tts_url: str = Field(
        default_factory=lambda: os.environ.get("KOKORO_URL", "http://localhost:8002/v1")
    )
    stt_url: str = Field(
        default_factory=lambda: os.environ.get("WHISPER_URL", "http://localhost:8001/v1")
    )
    tts_model: str = Field(default="kokoro")
    stt_model: str = Field(default="Systran/faster-whisper-base.en")
    voice: str = Field(default="af_heart")


class RunSettings(BaseModel):
    """Test run configuration."""

    max_turns: int = Field(default=50, description="Maximum conversation turns")
    turn_timeout_seconds: float = Field(
        default=60.0,
        description="Per-turn timeout in seconds (covers user simulator + agent response)",
    )
    verbose: bool = Field(default=False, description="Verbose output")
    flow_judge: bool = Field(default=False, description="Run flow judge to validate transitions")
    streaming: bool = Field(default=False, description="Stream tokens as they are generated")
    global_model_precedence: bool = Field(
        default=False,
        description=(
            "When enabled, global [models] settings override an agent's default model "
            "and a test's llm_model"
        ),
    )
    audio_eval: bool = Field(
        default=False,
        description="Auto-run TTS→STT audio evaluation on every test",
    )
    no_cache: bool = Field(default=False, description="Bypass the LLM response cache")
    pattern_engine: str = Field(
        default="fnmatch",
        description="Pattern engine: 'fnmatch' (wildcards) or 're2' (regex)",
    )
    judge_input: JudgeInput = Field(
        default=JUDGE_INPUT_TRANSCRIPT,
        description=(
            f"Metric judge input: '{JUDGE_INPUT_TRANSCRIPT}' (role-prefixed text) "
            f"or '{JUDGE_INPUT_EVENTS}'"
        ),
    )
    start_speaker: StartSpeaker | None = Field(
        default=None,
        description=(
            "Fallback opener for simulations when neither the agent override "
            "nor the agent template sets one: 'agent' or 'user'"
        ),
    )


class ExportSettings(BaseModel):
    """Export configuration."""

    layout: bool = Field(default=True, description="Compute display positions for exported nodes")


class DiagnosisSettings(BaseModel):
    score_tolerance: float = Field(
        default=0.1,
        ge=0.0,
        le=1.0,
        description="Largest score change between replays still counted as unchanged",
    )
    max_calls: int = Field(
        default=50, ge=1, description="Most recorded calls a fix check or run diagnosis uses"
    )
    write_skill_to_disk: bool = Field(
        default=False, description="Also write each agent's improvement skill to disk"
    )


class Settings(BaseModel):
    """Voicetest settings."""

    models: ModelSettings = Field(default_factory=ModelSettings)
    run: RunSettings = Field(default_factory=RunSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    export: ExportSettings = Field(default_factory=ExportSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    diagnosis: DiagnosisSettings = Field(default_factory=DiagnosisSettings)
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Environment variables to set (e.g., API keys for LLM providers)",
    )

    def apply_env(self) -> None:
        """Apply configured environment variables."""
        for key, value in self.env.items():
            if value:
                os.environ[key] = value

    def save(self, path: Path | None = None) -> None:
        """Save settings to TOML file."""
        path = path or get_settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        content = _to_toml(self)
        path.write_text(content)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        """Load settings from TOML file, or return defaults if not found."""
        path = path or get_settings_path()
        if not path.exists():
            return cls()

        with open(path, "rb") as f:
            data = tomllib.load(f)

        return cls.model_validate(data)


def _to_toml(settings: Settings) -> str:
    """Convert settings to TOML string."""
    lines: list[str] = []

    model_lines: list[str] = []
    if settings.models.agent is not None:
        model_lines.append(f'agent = "{settings.models.agent}"')
    if settings.models.simulator is not None:
        model_lines.append(f'simulator = "{settings.models.simulator}"')
    if settings.models.judge is not None:
        model_lines.append(f'judge = "{settings.models.judge}"')
    if model_lines:
        lines.append("[models]")
        lines.extend(model_lines)
        lines.append("")

    lines.append("[run]")
    lines.append(f"max_turns = {settings.run.max_turns}")
    lines.append(f"verbose = {str(settings.run.verbose).lower()}")
    lines.append(f"flow_judge = {str(settings.run.flow_judge).lower()}")
    lines.append(f"streaming = {str(settings.run.streaming).lower()}")
    lines.append(f"global_model_precedence = {str(settings.run.global_model_precedence).lower()}")
    lines.append(f"audio_eval = {str(settings.run.audio_eval).lower()}")
    lines.append(f"no_cache = {str(settings.run.no_cache).lower()}")
    lines.append(f'pattern_engine = "{settings.run.pattern_engine}"')
    lines.append(f'judge_input = "{settings.run.judge_input}"')
    if settings.run.start_speaker is not None:
        lines.append(f'start_speaker = "{settings.run.start_speaker}"')
    lines.append("")

    lines.append("[audio]")
    lines.append(f'tts_url = "{settings.audio.tts_url}"')
    lines.append(f'stt_url = "{settings.audio.stt_url}"')
    lines.append("")

    lines.append("[export]")
    lines.append(f"layout = {str(settings.export.layout).lower()}")
    lines.append("")

    lines.append("[diagnosis]")
    lines.append(f"score_tolerance = {settings.diagnosis.score_tolerance}")
    lines.append(f"max_calls = {settings.diagnosis.max_calls}")
    lines.append(f"write_skill_to_disk = {str(settings.diagnosis.write_skill_to_disk).lower()}")
    lines.append("")

    if settings.cache.cache_backend != "disk":
        lines.append("[cache]")
        lines.append(f'cache_backend = "{settings.cache.cache_backend}"')
        if settings.cache.s3_bucket:
            lines.append(f's3_bucket = "{settings.cache.s3_bucket}"')
        lines.append(f's3_prefix = "{settings.cache.s3_prefix}"')
        if settings.cache.s3_region:
            lines.append(f's3_region = "{settings.cache.s3_region}"')
        lines.append("")

    if settings.env:
        lines.append("[env]")
        for key, value in sorted(settings.env.items()):
            lines.append(f'{key} = "{value}"')
        lines.append("")

    return "\n".join(lines)


@dataclass(frozen=True)
class ModelChoice:
    role: ModelRole
    model: str
    source: ModelSource
    configured: str | None
    own: str | None


def choose_model(
    role: ModelRole,
    settings: Settings,
    *,
    own: str | None = None,
    override: str | None = None,
    global_precedence: bool | None = None,
) -> ModelChoice:
    """The one place that decides which model a role uses.

    An override (a model chosen for this call) wins. Otherwise the agent's or
    test's own model wins over the global setting, unless global precedence is on.
    The built-in default applies when nothing else is set."""
    configured = {
        ModelRole.AGENT: settings.models.agent,
        ModelRole.SIMULATOR: settings.models.simulator,
        ModelRole.JUDGE: settings.models.judge,
    }[role]
    if global_precedence is None:
        global_precedence = settings.run.global_model_precedence

    def choice(model: str, source: ModelSource) -> ModelChoice:
        return ModelChoice(role=role, model=model, source=source, configured=configured, own=own)

    if override:
        return choice(override, ModelSource.OVERRIDE)
    if own and not global_precedence:
        return choice(own, ModelSource.OWN)
    if configured:
        return choice(configured, ModelSource.GLOBAL)
    if own:
        return choice(own, ModelSource.OWN)
    return choice(default_model(), ModelSource.DEFAULT)


def load_settings(path: Path | None = None) -> Settings:
    """Load settings from .voicetest.toml."""
    return Settings.load(path)


def save_settings(settings: Settings, path: Path | None = None) -> None:
    """Save settings to .voicetest.toml."""
    settings.save(path)
