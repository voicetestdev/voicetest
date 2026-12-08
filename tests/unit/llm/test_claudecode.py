"""Tests for ClaudeCodeLM provider."""

import json
import subprocess
from typing import Any
from typing import cast
from unittest.mock import MagicMock
from unittest.mock import patch

import dspy
import litellm
import pytest

from voicetest.exceptions import QuotaExhaustedError
from voicetest.llm import OnErrorCallback
from voicetest.llm import OnTokenCallback
from voicetest.llm import _call_llm_streaming
from voicetest.llm import _call_llm_sync
from voicetest.llm import _invoke_callback
from voicetest.llm import call_llm
from voicetest.llm.base import _create_lm
from voicetest.llm.claudecode import ClaudeCodeLM


def _error_response(message: str, api_error_status: int | None = None) -> MagicMock:
    """Build a MagicMock subprocess.run return value simulating an is_error JSON payload."""
    body: dict = {"is_error": True, "result": message}
    if api_error_status is not None:
        body["api_error_status"] = api_error_status
    result = MagicMock()
    result.returncode = 1
    result.stdout = json.dumps(body)
    return result


class TestClaudeCodeLMInit:
    """Test ClaudeCodeLM initialization."""

    def test_raises_when_cli_not_found(self):
        """Should raise RuntimeError when claude CLI is not installed."""

        with (
            patch("shutil.which", return_value=None),
            pytest.raises(RuntimeError, match="Claude Code CLI not found"),
        ):
            ClaudeCodeLM()

    def test_default_model_is_sonnet(self):
        """Should default to sonnet variant."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = ClaudeCodeLM()
            assert lm.variant == "sonnet"

    def test_parses_model_variant_from_string(self):
        """Should parse variant from model string like claudecode/opus."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = ClaudeCodeLM(model="claudecode/opus")
            assert lm.variant == "opus"

    def test_handles_model_without_prefix(self):
        """Should use model string directly if no slash present."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = ClaudeCodeLM(model="haiku")
            assert lm.variant == "haiku"


class TestClaudeCodeLMCall:
    """Test ClaudeCodeLM.__call__ method."""

    def test_calls_claude_cli_with_correct_args(self):
        """Should invoke claude CLI with correct arguments."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "Hello, world!"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(model="claudecode/sonnet", cache=False)
            lm("What is 2+2?")

            mock_run.assert_called_once()
            args = mock_run.call_args[0][0]
            assert args[0] == "claude"
            assert "-p" in args
            assert "--output-format" in args
            assert "json" in args
            assert "--model" in args
            assert "sonnet" in args
            assert "User: What is 2+2?" in args

    def test_clears_anthropic_api_key_from_env(self):
        """Should remove ANTHROPIC_API_KEY to use Max quota."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-test-key"}),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm("prompt")

            call_kwargs = mock_run.call_args[1]
            assert "env" in call_kwargs
            assert "ANTHROPIC_API_KEY" not in call_kwargs["env"]

    def test_returns_list_with_content_dict(self):
        """Should return response in DSPy expected format."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "The answer is 4."})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
        ):
            lm = ClaudeCodeLM(cache=False)
            result = lm("What is 2+2?")

            assert isinstance(result, list)
            assert len(result) == 1
            assert result[0]["text"] == "The answer is 4."

    async def test_acall_runs_the_cli(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "The answer is 4."})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            result = await lm.acall(messages=[{"role": "user", "content": "What is 2+2?"}])

        assert result == [{"text": "The answer is 4."}]
        assert "User: What is 2+2?" in mock_run.call_args[0][0]

    def test_raises_on_nonzero_exit_code(self):
        """Should raise RuntimeError when CLI returns non-zero exit code with invalid JSON."""

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = "not valid json"
        mock_result.stderr = "Error: API key not found"

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError, match="Claude Code failed"):
                lm("test prompt")

    def test_raises_on_is_error_in_json_response(self):
        """Should raise RuntimeError when JSON response has is_error=true."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=_error_response("Credit balance is too low")),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError, match="Credit balance is too low"):
                lm("test prompt")

    def test_raises_on_timeout(self):
        """Subprocess timeouts are translated to litellm.Timeout (retryable)
        so with_retry handles them alongside other timeout errors. The original
        TimeoutExpired is preserved on __cause__ for diagnostics."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 600)),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.Timeout) as excinfo:
                lm("test prompt")

        assert "600s" in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, subprocess.TimeoutExpired)

    def test_uses_correct_variant_in_command(self):
        """Should use the variant specified in model string."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(model="claudecode/haiku", cache=False)
            lm("prompt")

            args = mock_run.call_args[0][0]
            model_idx = args.index("--model")
            assert args[model_idx + 1] == "haiku"

    def test_passes_custom_timeout(self):
        """Should pass custom timeout to subprocess."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm("prompt", timeout=300)

            call_kwargs = mock_run.call_args[1]
            assert call_kwargs["timeout"] == 300


class TestClaudeCodeLMCallEdgeCases:
    """Test edge cases for ClaudeCodeLM.__call__ method."""

    def test_handles_multiline_prompt(self):
        """Should handle prompts with newlines correctly."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        prompt = "Line 1\nLine 2\nLine 3"

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm(prompt)

            args = mock_run.call_args[0][0]
            # Prompt goes through _messages_to_prompt which adds "User: " prefix
            assert f"User: {prompt}" in args

    def test_handles_special_characters_in_prompt(self):
        """Should handle prompts with special characters."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        prompt = "Test with 'quotes' and \"double quotes\" and $dollars"

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm(prompt)

            args = mock_run.call_args[0][0]
            # Prompt goes through _messages_to_prompt which adds "User: " prefix
            assert f"User: {prompt}" in args

    def test_handles_empty_result(self):
        """Should handle empty result from CLI."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": ""})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
        ):
            lm = ClaudeCodeLM(cache=False)
            result = lm("prompt")

            assert result[0]["text"] == ""

    def test_raises_on_invalid_json_response(self):
        """Should raise error when CLI returns invalid JSON."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "not valid json"

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(json.JSONDecodeError):
                lm("prompt")

    def test_subprocess_called_with_capture_and_text(self):
        """Should call subprocess with capture_output=True and text=True."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm("prompt")

            kwargs = mock_run.call_args[1]
            assert kwargs["capture_output"] is True
            assert kwargs["text"] is True

    def test_error_includes_stderr_content(self):
        """Should include stderr content in error message."""

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = "not valid json"
        mock_result.stderr = "Specific error: authentication failed"

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError) as exc_info:
                lm("prompt")

            assert "authentication failed" in str(exc_info.value)


class TestClaudeCodeLMModelVariants:
    """Test all supported model variants."""

    @pytest.mark.parametrize(
        "model_string,expected_variant",
        [
            ("claudecode/sonnet", "sonnet"),
            ("claudecode/opus", "opus"),
            ("claudecode/haiku", "haiku"),
            ("sonnet", "sonnet"),
            ("opus", "opus"),
            ("haiku", "haiku"),
        ],
    )
    def test_model_variant_parsing(self, model_string, expected_variant):
        """Should correctly parse variant from model string."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = ClaudeCodeLM(model=model_string)
            assert lm.variant == expected_variant


class TestCreateLmFactory:
    """Test _create_lm factory function."""

    def test_creates_claudecode_lm_for_claudecode_prefix(self):
        """Should create ClaudeCodeLM when model starts with claudecode/."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = _create_lm("claudecode/sonnet")
            assert isinstance(lm, ClaudeCodeLM)

    def test_creates_dspy_lm_for_other_models(self):
        """Should create standard dspy.LM for non-claudecode models."""

        lm = _create_lm("openai/gpt-4o-mini")
        assert isinstance(lm, dspy.LM)
        assert not hasattr(lm, "variant")

    def test_factory_passes_full_model_string_to_claudecode(self):
        """Should pass the full model string to ClaudeCodeLM."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = _create_lm("claudecode/opus")
            assert isinstance(lm, ClaudeCodeLM)
            assert lm.variant == "opus"

    def test_factory_with_anthropic_model(self):
        """Should create dspy.LM for anthropic/ models."""

        lm = _create_lm("anthropic/claude-3-5-sonnet-20241022")
        assert isinstance(lm, dspy.LM)


class TestClaudeCodeLMIntegrationWithCallLlm:
    """Test ClaudeCodeLM integration with call_llm function."""

    @pytest.mark.asyncio
    async def test_call_llm_uses_claudecode_provider(self):
        """call_llm should use ClaudeCodeLM when model starts with claudecode/."""

        class TestSignature(dspy.Signature):
            """Test signature."""

            question: str = dspy.InputField()
            answer: str = dspy.OutputField()

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "The answer is 42."})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result),
            patch.object(
                dspy.Predict,
                "acall",
                return_value=dspy.Prediction(answer="42"),
            ),
        ):
            result = await call_llm(
                "claudecode/sonnet",
                TestSignature,
                predictor_class=dspy.Predict,
                question="What is the answer?",
            )

            assert result.answer == "42"


class TestClaudeCodeLMCaching:
    """Test DSPy cache integration for ClaudeCodeLM."""

    @pytest.fixture(autouse=True)
    def _fresh_cache(self, tmp_path):
        """Use a fresh temporary DSPy cache so tests don't pollute each other."""

        original_cache = dspy.cache
        dspy.cache = cast(Any, dspy).clients.cache.Cache(
            enable_disk_cache=True,
            enable_memory_cache=True,
            disk_cache_dir=str(tmp_path / "dspy_cache"),
        )
        yield
        dspy.cache = original_cache

    def test_cache_hit_skips_cli_call(self):
        """Identical prompts should return cached result without calling CLI twice."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "cached response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM()
            # First call hits CLI (cache miss); second is served from cache
            result1 = lm(prompt="cache_test_unique_1")
            assert mock_run.call_count == 1
            result2 = lm(prompt="cache_test_unique_1")
            assert mock_run.call_count == 1
            assert result1 == result2

    def test_different_prompts_are_cached_separately(self):
        """Different prompts should each call CLI once."""

        call_count = 0

        def mock_subprocess_run(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            result.returncode = 0
            result.stdout = json.dumps({"result": f"response {call_count}"})
            return result

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", side_effect=mock_subprocess_run),
        ):
            lm = ClaudeCodeLM()
            r1 = lm(prompt="cache_test_a")
            r2 = lm(prompt="cache_test_b")
            assert call_count == 2
            assert r1[0]["text"] != r2[0]["text"]

    def test_cache_disabled_calls_cli_every_time(self):
        """When cache=False, CLI should be called every time."""

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({"result": "response"})

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=mock_result) as mock_run,
        ):
            lm = ClaudeCodeLM(cache=False)
            lm(prompt="cache_test_disabled")
            lm(prompt="cache_test_disabled")
            assert mock_run.call_count == 2

    def test_cache_salt_differentiates_cache_keys(self):
        """Different metadata should produce different cache keys."""

        call_count = 0

        def mock_subprocess_run(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            result.returncode = 0
            result.stdout = json.dumps({"result": f"response {call_count}"})
            return result

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", side_effect=mock_subprocess_run),
        ):
            lm1 = ClaudeCodeLM(metadata={"_cache_salt": "salt_a"})
            lm2 = ClaudeCodeLM(metadata={"_cache_salt": "salt_b"})
            lm1(prompt="cache_test_salt")
            lm2(prompt="cache_test_salt")
            # Different salts → different cache keys → both hit CLI
            assert call_count == 2


class TestCreateLmCachePassthrough:
    """Test that _create_lm passes cache options to ClaudeCodeLM."""

    def test_cache_salt_passed_to_claudecode(self):
        """_create_lm should pass cache_salt as metadata to ClaudeCodeLM."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = _create_lm("claudecode/sonnet", cache_salt="abc123")
            assert isinstance(lm, ClaudeCodeLM)
            assert lm.kwargs.get("metadata", {}).get("_cache_salt") == "abc123"

    def test_no_cache_passed_to_claudecode(self):
        """_create_lm should pass no_cache as cache=False to ClaudeCodeLM."""

        with patch("shutil.which", return_value="/usr/local/bin/claude"):
            lm = _create_lm("claudecode/sonnet", no_cache=True)
            assert isinstance(lm, ClaudeCodeLM)
            assert lm.cache is False


class TestClaudeCodeLMQuotaExhausted:
    """Test quota exhaustion detection from Claude Code CLI."""

    def test_detects_hit_your_limit(self):
        """Should raise QuotaExhaustedError for the known Claude Code quota message."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "You've hit your limit · resets 3pm (America/New_York)"
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(QuotaExhaustedError) as exc_info:
                lm("test prompt")

            assert "quota exhausted" in str(exc_info.value).lower()

    def test_parses_reset_time_from_message(self):
        """Should extract reset time into reset_message attribute."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "You've hit your limit · resets 3pm (America/New_York)"
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(QuotaExhaustedError) as exc_info:
                lm("test prompt")

            assert exc_info.value.reset_message == "3pm (America/New_York)"

    def test_detection_is_case_insensitive(self):
        """Should detect 'hit your limit' regardless of case."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "You've HIT YOUR LIMIT · resets 5pm (America/Chicago)"
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(QuotaExhaustedError):
                lm("test prompt")

    def test_other_errors_still_raise_runtime_error(self):
        """Non-quota is_error responses should still raise RuntimeError."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=_error_response("Credit balance is too low")),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError, match="Credit balance is too low"):
                lm("test prompt")


class TestClaudeCodeLMTransientServerErrors:
    """Transient upstream errors should map to retryable litellm exceptions for with_retry."""

    def test_500_maps_to_apiconnectionerror(self):
        """5xx server errors are transient — raise litellm.APIConnectionError
        so with_retry catches them."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "API Error: 500 Internal server error. This is a server-side issue, "
                    "usually temporary — try again in a moment.",
                    api_error_status=500,
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.APIConnectionError) as exc_info:
                lm("test prompt")

            assert "500" in str(exc_info.value)

    def test_502_maps_to_apiconnectionerror(self):
        """502 Bad Gateway is also a transient upstream error."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response("API Error: 502 Bad Gateway", api_error_status=502),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.APIConnectionError):
                lm("test prompt")

    def test_503_maps_to_apiconnectionerror(self):
        """503 Service Unavailable is transient."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "API Error: 503 Service Unavailable", api_error_status=503
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.APIConnectionError):
                lm("test prompt")

    def test_429_maps_to_ratelimiterror(self):
        """429 Too Many Requests is a rate limit — raise litellm.RateLimitError."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "API Error: 429 Too Many Requests", api_error_status=429
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.RateLimitError):
                lm("test prompt")

    def test_408_maps_to_timeout(self):
        """408 Request Timeout maps to litellm.Timeout."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "API Error: 408 Request Timeout", api_error_status=408
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.Timeout):
                lm("test prompt")

    def test_504_maps_to_timeout(self):
        """504 Gateway Timeout maps to litellm.Timeout (timeout-shaped, not generic 5xx)."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "API Error: 504 Gateway Timeout", api_error_status=504
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(litellm.Timeout):
                lm("test prompt")

    def test_400_still_raises_runtime_error(self):
        """Non-transient client errors (400 Credit balance, etc.) stay as
        RuntimeError — retrying won't help."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response("Credit balance is too low", api_error_status=400),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError, match="Credit balance is too low"):
                lm("test prompt")

    def test_is_error_without_api_status_still_raises_runtime_error(self):
        """If api_error_status is missing we can't classify — fall back to
        the original RuntimeError so non-transient failures (auth, malformed
        request) aren't silently retried forever."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch("subprocess.run", return_value=_error_response("Some opaque CLI failure")),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(RuntimeError, match="Some opaque CLI failure"):
                lm("test prompt")

    def test_hit_your_limit_still_takes_precedence(self):
        """The quota-exhausted path stays distinct from transient errors —
        a quota response shouldn't be retried, even if api_error_status is
        somehow present alongside it."""

        with (
            patch("shutil.which", return_value="/usr/local/bin/claude"),
            patch(
                "subprocess.run",
                return_value=_error_response(
                    "You've hit your limit · resets 3pm (America/New_York)",
                    api_error_status=429,
                ),
            ),
        ):
            lm = ClaudeCodeLM(cache=False)
            with pytest.raises(QuotaExhaustedError):
                lm("test prompt")


class TestPackageExports:
    """Test that package exports match the original llm.py module."""

    def test_call_llm_exported(self):
        """call_llm should be importable from voicetest.llm."""

        assert callable(call_llm)

    def test_on_token_callback_exported(self):
        """OnTokenCallback should be importable from voicetest.llm."""

        assert OnTokenCallback is not None

    def test_on_error_callback_exported(self):
        """OnErrorCallback should be importable from voicetest.llm."""

        assert OnErrorCallback is not None

    def test_private_functions_exported(self):
        """Private functions should still be accessible for tests."""

        assert callable(_call_llm_sync)
        assert callable(_call_llm_streaming)
        assert callable(_invoke_callback)
