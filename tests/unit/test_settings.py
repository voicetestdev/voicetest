"""Tests for settings module."""

import os

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.events import JUDGE_INPUT_TRANSCRIPT
from voicetest.models.results import ModelRole
from voicetest.models.results import ModelSource
from voicetest.settings import CLAUDE_CODE_MODEL
from voicetest.settings import HOSTED_DEFAULT_MODEL
from voicetest.settings import HOSTED_DEFAULT_MODELS
from voicetest.settings import Settings
from voicetest.settings import choose_model
from voicetest.settings import load_settings
from voicetest.settings import save_settings
from voicetest.web.rest import app


class TestSettings:
    """Tests for Settings model."""

    def test_default_settings(self):
        settings = Settings()

        # Models default to None (not configured)
        assert settings.models.agent is None
        assert settings.models.simulator is None
        assert settings.models.judge is None
        assert settings.run.max_turns == 50
        assert settings.run.verbose is False
        assert settings.run.global_model_precedence is False
        assert settings.env == {}

    def test_env_settings(self):
        settings = Settings(env={"OPENAI_API_KEY": "sk-test123", "CUSTOM_VAR": "value"})

        assert settings.env["OPENAI_API_KEY"] == "sk-test123"
        assert settings.env["CUSTOM_VAR"] == "value"

    def test_apply_env(self, monkeypatch):
        monkeypatch.delenv("TEST_API_KEY", raising=False)

        settings = Settings(env={"TEST_API_KEY": "test-value-123"})
        settings.apply_env()

        assert os.environ.get("TEST_API_KEY") == "test-value-123"

    def test_apply_env_does_not_clear_existing(self, monkeypatch):
        monkeypatch.setenv("EXISTING_KEY", "existing-value")

        settings = Settings(env={"NEW_KEY": "new-value"})
        settings.apply_env()

        assert os.environ.get("EXISTING_KEY") == "existing-value"
        assert os.environ.get("NEW_KEY") == "new-value"

    def test_custom_settings(self):
        settings = Settings.model_validate(
            {
                "models": {"agent": "llamafile/qwen2.5-7b", "simulator": "gemini/gemini-1.5-flash"},
                "run": {"max_turns": 10, "verbose": True},
            }
        )

        assert settings.models.agent == "llamafile/qwen2.5-7b"
        assert settings.models.simulator == "gemini/gemini-1.5-flash"
        assert settings.models.judge is None  # default is None
        assert settings.run.max_turns == 10
        assert settings.run.verbose is True


class TestSettingsPersistence:
    """Tests for loading and saving settings."""

    def test_save_and_load(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        original = Settings.model_validate(
            {
                "models": {"agent": "anthropic/claude-3-haiku"},
                "run": {"max_turns": 5},
            }
        )
        save_settings(original, settings_file)

        loaded = load_settings(settings_file)

        assert loaded.models.agent == "anthropic/claude-3-haiku"
        assert loaded.run.max_turns == 5

    def test_load_missing_file_returns_defaults(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        settings = load_settings(settings_file)

        assert settings.models.agent is None  # default is None
        assert settings.run.max_turns == 50

    def test_toml_format(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        settings = Settings.model_validate(
            {
                "models": {"agent": "test/model"},
                "run": {"verbose": True},
            }
        )
        save_settings(settings, settings_file)

        content = settings_file.read_text()

        assert "[models]" in content
        assert 'agent = "test/model"' in content
        assert "[run]" in content
        assert "verbose = true" in content

    def test_judge_input_defaults_to_transcript(self):
        assert Settings().run.judge_input == JUDGE_INPUT_TRANSCRIPT

    def test_judge_input_roundtrip_toml(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        save_settings(
            Settings.model_validate({"run": {"judge_input": JUDGE_INPUT_EVENTS}}), settings_file
        )

        assert 'judge_input = "events"' in settings_file.read_text()
        assert Settings.load(settings_file).run.judge_input == JUDGE_INPUT_EVENTS

    def test_start_speaker_unset_by_default(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        save_settings(Settings(), settings_file)

        assert Settings().run.start_speaker is None
        assert "start_speaker" not in settings_file.read_text()

    def test_start_speaker_roundtrip_toml(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        save_settings(Settings.model_validate({"run": {"start_speaker": "user"}}), settings_file)

        assert 'start_speaker = "user"' in settings_file.read_text()
        assert Settings.load(settings_file).run.start_speaker == "user"

    def test_start_speaker_rejects_unknown_value(self):
        with pytest.raises(ValidationError):
            Settings.model_validate({"run": {"start_speaker": "nobody"}})

    def test_judge_input_rejects_unknown_value(self):
        with pytest.raises(ValidationError):
            Settings.model_validate({"run": {"judge_input": "legacy"}})

    def test_partial_toml_uses_defaults(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        settings_file.write_text('[models]\nagent = "custom/model"\n')

        settings = load_settings(settings_file)

        assert settings.models.agent == "custom/model"
        assert settings.models.simulator is None  # default is None
        assert settings.run.max_turns == 50  # default

    def test_save_and_load_with_env(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        original = Settings(env={"OPENAI_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "ant-test"})
        save_settings(original, settings_file)

        loaded = load_settings(settings_file)

        assert loaded.env["OPENAI_API_KEY"] == "sk-test"
        assert loaded.env["ANTHROPIC_API_KEY"] == "ant-test"

    def test_toml_format_with_env(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        settings = Settings(env={"MY_API_KEY": "secret123"})
        save_settings(settings, settings_file)

        content = settings_file.read_text()

        assert "[env]" in content
        assert 'MY_API_KEY = "secret123"' in content

    def test_toml_no_env_section_when_empty(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"

        settings = Settings()
        save_settings(settings, settings_file)

        content = settings_file.read_text()

        assert "[env]" not in content


class TestExportSettings:
    """Tests for ExportSettings and the [export] TOML section."""

    def test_export_layout_default_true(self):
        """export.layout defaults to True."""
        settings = Settings()
        assert settings.export.layout is True

    def test_export_layout_false(self):
        """export.layout can be set to False."""
        settings = Settings.model_validate({"export": {"layout": False}})
        assert settings.export.layout is False

    def test_export_layout_roundtrip_toml(self, tmp_path):
        """[export] section survives save/load roundtrip."""
        settings_file = tmp_path / ".voicetest.toml"

        original = Settings.model_validate({"export": {"layout": False}})
        save_settings(original, settings_file)

        content = settings_file.read_text()
        assert "[export]" in content
        assert "layout = false" in content

        loaded = load_settings(settings_file)
        assert loaded.export.layout is False

    def test_export_layout_true_roundtrip_toml(self, tmp_path):
        """[export] section with layout=true survives save/load."""
        settings_file = tmp_path / ".voicetest.toml"

        original = Settings.model_validate({"export": {"layout": True}})
        save_settings(original, settings_file)

        loaded = load_settings(settings_file)
        assert loaded.export.layout is True


class TestDiagnosisSettings:
    def test_defaults(self):
        diagnosis = Settings().diagnosis

        assert diagnosis.score_tolerance == 0.1
        assert diagnosis.max_calls == 50
        assert diagnosis.write_skill_to_disk is False

    def test_roundtrip_toml(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        settings = Settings.model_validate(
            {"diagnosis": {"score_tolerance": 0.25, "max_calls": 7, "write_skill_to_disk": True}}
        )

        save_settings(settings, settings_file)

        assert "[diagnosis]" in settings_file.read_text()
        assert load_settings(settings_file).diagnosis == settings.diagnosis

    def test_partial_section_uses_defaults(self, tmp_path):
        settings_file = tmp_path / ".voicetest.toml"
        settings_file.write_text("[diagnosis]\nmax_calls = 3\n")

        diagnosis = load_settings(settings_file).diagnosis

        assert diagnosis.max_calls == 3
        assert diagnosis.score_tolerance == 0.1

    @pytest.mark.parametrize(
        "values",
        [{"score_tolerance": -0.1}, {"score_tolerance": 1.5}, {"max_calls": 0}],
    )
    def test_rejects_out_of_range(self, values):
        with pytest.raises(ValidationError):
            Settings(diagnosis=values)

    def test_rest_rejects_invalid_values(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        client = TestClient(app)
        body = client.get("/api/settings").json()
        body["diagnosis"]["max_calls"] = 0

        assert client.put("/api/settings", json=body).status_code == 422


def _settings(agent=None, simulator=None, judge=None, precedence=False) -> Settings:
    return Settings.model_validate(
        {
            "models": {"agent": agent, "simulator": simulator, "judge": judge},
            "run": {"global_model_precedence": precedence},
        }
    )


class TestChooseModel:
    @pytest.mark.parametrize(
        ("configured", "own", "precedence", "expected"),
        [
            (None, None, False, (HOSTED_DEFAULT_MODEL, ModelSource.DEFAULT)),
            ("global/m", None, False, ("global/m", ModelSource.GLOBAL)),
            (None, "own/m", False, ("own/m", ModelSource.OWN)),
            ("global/m", "own/m", False, ("own/m", ModelSource.OWN)),
            ("global/m", "own/m", True, ("global/m", ModelSource.GLOBAL)),
            (None, "own/m", True, ("own/m", ModelSource.OWN)),
            (None, None, True, (HOSTED_DEFAULT_MODEL, ModelSource.DEFAULT)),
        ],
    )
    def test_own_model_wins_unless_global_precedence(self, configured, own, precedence, expected):
        settings = _settings(agent=configured, precedence=precedence)

        choice = choose_model(ModelRole.AGENT, settings, own=own)

        assert (choice.model, choice.source) == expected

    @pytest.mark.parametrize(
        ("ci", "claude_path", "keys", "expected"),
        [
            (None, "/usr/local/bin/claude", ["OPENAI_API_KEY"], CLAUDE_CODE_MODEL),
            (None, None, [], HOSTED_DEFAULT_MODEL),
            ("true", "/usr/local/bin/claude", [], HOSTED_DEFAULT_MODEL),
            ("true", None, ["ANTHROPIC_API_KEY"], HOSTED_DEFAULT_MODELS["ANTHROPIC_API_KEY"]),
            ("true", None, ["GROQ_API_KEY"], HOSTED_DEFAULT_MODELS["GROQ_API_KEY"]),
            (
                "true",
                None,
                ["GROQ_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"],
                HOSTED_DEFAULT_MODELS["OPENAI_API_KEY"],
            ),
        ],
    )
    def test_default_follows_claude_code_then_available_provider_key(
        self, monkeypatch, ci, claude_path, keys, expected
    ):
        monkeypatch.delenv("CI", raising=False)
        if ci:
            monkeypatch.setenv("CI", ci)
        for key in keys:
            monkeypatch.setenv(key, "test-key")
        monkeypatch.setattr("voicetest.settings.shutil.which", lambda _name: claude_path)

        choice = choose_model(ModelRole.AGENT, _settings())

        assert (choice.model, choice.source) == (expected, ModelSource.DEFAULT)

    @pytest.mark.parametrize("precedence", [False, True])
    def test_override_beats_everything(self, precedence):
        settings = _settings(agent="global/m", precedence=precedence)

        choice = choose_model(ModelRole.AGENT, settings, own="own/m", override="flag/m")

        assert (choice.model, choice.source) == ("flag/m", ModelSource.OVERRIDE)

    def test_each_role_reads_its_own_setting(self):
        settings = _settings(agent="a/m", simulator="s/m", judge="j/m")

        chosen = [choose_model(role, settings).model for role in ModelRole]

        assert chosen == ["a/m", "s/m", "j/m"]

    def test_explicit_precedence_replaces_the_setting(self):
        settings = _settings(agent="global/m", precedence=False)

        choice = choose_model(ModelRole.AGENT, settings, own="own/m", global_precedence=True)

        assert (choice.model, choice.source) == ("global/m", ModelSource.GLOBAL)

    def test_reports_the_models_it_passed_over(self):
        choice = choose_model(ModelRole.AGENT, _settings(agent="global/m"), own="own/m")

        assert (choice.configured, choice.own) == ("global/m", "own/m")
