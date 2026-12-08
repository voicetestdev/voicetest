"""Tests for voicetest.util.retry module."""

from typing import Any
from typing import cast

import dspy
from dspy.utils.exceptions import AdapterParseError
import httpx
import litellm
import openai
import pytest

from voicetest.exceptions import QuotaExhaustedError
from voicetest.util.retry import EmptyLLMOutputError
from voicetest.util.retry import RetryError
from voicetest.util.retry import _calculate_delay
from voicetest.util.retry import with_retry
from voicetest.util.retry import with_retry_sync


class TestWithRetry:
    """Tests for with_retry async function."""

    async def test_success_on_first_attempt(self):
        call_count = 0

        async def succeed():
            nonlocal call_count
            call_count += 1
            return "success"

        result = await with_retry(succeed)
        assert result == "success"
        assert call_count == 1

    async def test_retry_on_rate_limit_then_succeed(self):
        call_count = 0

        async def fail_then_succeed():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.RateLimitError(
                    message="Rate limit exceeded",
                    llm_provider="test",
                    model="test-model",
                )
            return "success"

        result = await with_retry(fail_then_succeed, base_delay=0.01)
        assert result == "success"
        assert call_count == 3

    async def test_raises_after_max_attempts(self):
        call_count = 0

        async def always_fail():
            nonlocal call_count
            call_count += 1
            raise litellm.RateLimitError(
                message="Rate limit exceeded",
                llm_provider="test",
                model="test-model",
            )

        with pytest.raises(litellm.RateLimitError):
            await with_retry(always_fail, max_attempts=3, base_delay=0.01)

        assert call_count == 3

    async def test_on_error_callback_called(self):
        errors_received: list[RetryError] = []

        async def on_error(error: RetryError):
            errors_received.append(error)

        call_count = 0

        async def fail_twice():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.RateLimitError(
                    message="Rate limit exceeded",
                    llm_provider="test",
                    model="test-model",
                )
            return "success"

        await with_retry(fail_twice, base_delay=0.01, on_error=on_error)

        assert len(errors_received) == 2
        assert errors_received[0].attempt == 1
        assert errors_received[1].attempt == 2
        assert errors_received[0].error_type == "RateLimitError"

    async def test_non_rate_limit_error_not_retried(self):
        call_count = 0

        async def raise_other_error():
            nonlocal call_count
            call_count += 1
            raise ValueError("Not a rate limit error")

        with pytest.raises(ValueError, match="Not a rate limit error"):
            await with_retry(raise_other_error, base_delay=0.01)

        assert call_count == 1


class TestWithRetrySync:
    """Tests for with_retry_sync function."""

    def test_success_on_first_attempt(self):
        call_count = 0

        def succeed():
            nonlocal call_count
            call_count += 1
            return "success"

        result = with_retry_sync(succeed)
        assert result == "success"
        assert call_count == 1

    def test_retry_on_rate_limit_then_succeed(self):
        call_count = 0

        def fail_then_succeed():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.RateLimitError(
                    message="Rate limit exceeded",
                    llm_provider="test",
                    model="test-model",
                )
            return "success"

        result = with_retry_sync(fail_then_succeed, base_delay=0.01)
        assert result == "success"
        assert call_count == 3

    def test_raises_after_max_attempts(self):
        call_count = 0

        def always_fail():
            nonlocal call_count
            call_count += 1
            raise litellm.RateLimitError(
                message="Rate limit exceeded",
                llm_provider="test",
                model="test-model",
            )

        with pytest.raises(litellm.RateLimitError):
            with_retry_sync(always_fail, max_attempts=3, base_delay=0.01)

        assert call_count == 3

    def test_on_error_callback_called(self):
        """on_error callback should be invoked on each retry attempt."""

        errors_received: list[RetryError] = []

        def on_error(error: RetryError):
            errors_received.append(error)

        call_count = 0

        def fail_twice():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.RateLimitError(
                    message="Rate limit exceeded",
                    llm_provider="test",
                    model="test-model",
                )
            return "success"

        with_retry_sync(fail_twice, base_delay=0.01, on_error=on_error)

        assert len(errors_received) == 2
        assert errors_received[0].attempt == 1
        assert errors_received[1].attempt == 2
        assert errors_received[0].error_type == "RateLimitError"


class TestRetryableExceptions:
    """Tests for retrying on various exception types."""

    async def test_retry_on_timeout(self):
        """Should retry on litellm.Timeout."""

        call_count = 0

        async def fail_with_timeout():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.Timeout(
                    message="Request timed out",
                    model="test-model",
                    llm_provider="test",
                )
            return "success"

        result = await with_retry(fail_with_timeout, base_delay=0.01)
        assert result == "success"
        assert call_count == 3

    async def test_retry_on_api_connection_error(self):
        """Should retry on litellm.APIConnectionError."""

        call_count = 0

        async def fail_with_connection_error():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise litellm.APIConnectionError(
                    message="Connection failed",
                    model="test-model",
                    llm_provider="test",
                )
            return "success"

        result = await with_retry(fail_with_connection_error, base_delay=0.01)
        assert result == "success"
        assert call_count == 3

    async def test_retry_on_openai_timeout(self):
        """Should retry on openai.APITimeoutError."""

        call_count = 0

        async def fail_with_openai_timeout():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise openai.APITimeoutError(
                    request=cast(
                        Any, httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
                    )
                )
            return "success"

        result = await with_retry(fail_with_openai_timeout, base_delay=0.01)
        assert result == "success"
        assert call_count == 3

    async def test_on_error_reports_correct_type_for_timeout(self):
        """on_error should report correct error_type for different exceptions."""

        errors_received: list[RetryError] = []

        async def on_error(error: RetryError):
            errors_received.append(error)

        call_count = 0

        async def fail_with_timeout():
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise litellm.Timeout(
                    message="Request timed out",
                    model="test-model",
                    llm_provider="test",
                )
            return "success"

        await with_retry(fail_with_timeout, base_delay=0.01, on_error=on_error)

        assert len(errors_received) == 1
        assert errors_received[0].error_type == "Timeout"

    async def test_retry_on_adapter_parse_error(self):
        """Should retry on DSPy AdapterParseError (malformed LLM output)."""

        # Create a minimal signature for the error constructor
        class DummySig(dspy.Signature):
            """Dummy."""

            output: str = dspy.OutputField()

        call_count = 0

        async def fail_with_parse_error():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise AdapterParseError(
                    adapter_name="JSONAdapter",
                    signature=cast(Any, DummySig),
                    lm_response='{"NEW:experimentation": "..."}',
                )
            return "success"

        result = await with_retry(fail_with_parse_error, base_delay=0.01)
        assert result == "success"
        assert call_count == 3


class TestQuotaExhaustedNotRetried:
    """QuotaExhaustedError should NOT be retried — it's a hard stop."""

    async def test_quota_exhausted_not_retried_async(self):
        """Should immediately propagate QuotaExhaustedError without retrying."""

        call_count = 0

        async def fail_with_quota():
            nonlocal call_count
            call_count += 1
            raise QuotaExhaustedError(
                "Claude Code quota exhausted. Resets 3pm (America/New_York).",
                reset_message="3pm (America/New_York)",
            )

        with pytest.raises(QuotaExhaustedError):
            await with_retry(fail_with_quota, max_attempts=5, base_delay=0.01)

        assert call_count == 1

    def test_quota_exhausted_not_retried_sync(self):
        """Should immediately propagate QuotaExhaustedError without retrying (sync)."""

        call_count = 0

        def fail_with_quota():
            nonlocal call_count
            call_count += 1
            raise QuotaExhaustedError("Claude Code quota exhausted.")

        with pytest.raises(QuotaExhaustedError):
            with_retry_sync(fail_with_quota, max_attempts=5, base_delay=0.01)

        assert call_count == 1


class TestCalculateDelay:
    """Tests for delay calculation."""

    def test_exponential_backoff(self):
        # With base_delay=1.0, delays should be approximately 1, 2, 4, 8, 16...
        # (plus jitter up to 10%)
        delay1 = _calculate_delay(1, 1.0, 60.0)
        delay2 = _calculate_delay(2, 1.0, 60.0)
        delay3 = _calculate_delay(3, 1.0, 60.0)

        assert 1.0 <= delay1 <= 1.1
        assert 2.0 <= delay2 <= 2.2
        assert 4.0 <= delay3 <= 4.4

    def test_respects_max_delay(self):
        # Attempt 10 with base_delay=1 would be 512s, but max_delay=60 caps it
        delay = _calculate_delay(10, 1.0, 60.0)
        assert delay <= 66.0  # 60 + 10% jitter


class TestEmptyLLMOutputError:
    """Tests for EmptyLLMOutputError — the diagnostic raised when an LLM
    returns None for a required output field after retries are exhausted."""

    def test_message_includes_field_and_model(self):
        err = EmptyLLMOutputError(field_name="message", model="gemini/gemini-3.1-flash-lite")

        msg = str(err)
        assert "message" in msg
        assert "gemini/gemini-3.1-flash-lite" in msg
        assert "None" in msg

    def test_exposes_field_and_model_attributes(self):
        err = EmptyLLMOutputError(field_name="answer", model="openai/gpt-4o-mini")

        assert err.field_name == "answer"
        assert err.model == "openai/gpt-4o-mini"

    def test_is_an_exception(self):
        err = EmptyLLMOutputError(field_name="f", model="m")
        assert isinstance(err, Exception)
