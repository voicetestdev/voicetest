"""Centralized LLM call handling."""

from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
import json
from typing import Any
from typing import cast

import dspy
from dspy.adapters.baml_adapter import BAMLAdapter
from dspy.streaming import StreamListener
from dspy.streaming import streamify
from dspy.utils.exceptions import AdapterParseError
from litellm.exceptions import Timeout as LiteLLMTimeout
import openai

from voicetest.llm.claudecode import ClaudeCodeLM
from voicetest.llm.usage import history_mark
from voicetest.llm.usage import record_lm_call
from voicetest.util.cache import try_evict_last_call
from voicetest.util.retry import OnErrorCallback
from voicetest.util.retry import with_retry


# Timeouts cost the full request timeout per attempt (unlike rate limits which
# fail fast), so we cap them tightly to bound worst-case wallclock. Other
# retryable errors keep the default budget.
_MAX_ATTEMPTS_BY_EXCEPTION: dict[type, int] = {
    LiteLLMTimeout: 2,
    openai.APITimeoutError: 2,
}


OnTokenCallback = Callable[[str], Awaitable[None] | None]


def _create_lm(model: str, cache_salt: str | None = None, no_cache: bool = False) -> dspy.LM:
    """Create an LM instance for the given model string.

    cache_salt is injected into litellm metadata so it participates in the DSPy
    cache key without appearing in the prompt, used by split-mode response
    calls to bust the cache when outbound edges change."""
    if model.startswith("claudecode/"):
        extra_cc: dict[str, Any] = {}
        if cache_salt:
            extra_cc["metadata"] = {"_cache_salt": cache_salt}
        if no_cache:
            extra_cc["cache"] = False
        return ClaudeCodeLM(model, **extra_cc)
    extra: dict[str, Any] = {}
    if cache_salt:
        extra["metadata"] = {"_cache_salt": cache_salt}
    if no_cache:
        extra["cache"] = False
    return dspy.LM(model, engine="litellm", **extra)


async def _invoke_callback(callback: Callable[..., Any], *args: Any) -> None:
    """Invoke callback, handling both sync and async."""
    result = callback(*args)
    if result is not None and hasattr(result, "__await__"):
        await result


async def call_llm(
    model: str,
    signature_class: type[dspy.Signature],
    on_token: OnTokenCallback | None = None,
    stream_field: str | None = None,
    on_error: OnErrorCallback | None = None,
    *,
    cache_salt: str | None = None,
    no_cache: bool = False,
    predictor_class: Callable[[type[dspy.Signature]], dspy.Module],
    **kwargs: Any,
) -> dspy.Prediction:
    """Call an LLM and return its Prediction.

    The returned Prediction has a `_voicetest_lm` attribute holding the LM
    instance used for the call, so callers can pass it to
    `voicetest.util.cache.try_evict_last_call` if downstream validation detects a
    poisoned cache entry."""
    if on_token:
        if not stream_field:
            raise ValueError("stream_field required when on_token is provided")
        result = await _call_llm_streaming(
            model,
            signature_class,
            on_token,
            stream_field,
            on_error,
            cache_salt=cache_salt,
            no_cache=no_cache,
            predictor_class=predictor_class,
            **kwargs,
        )
    else:
        result = await _call_llm_sync(
            model,
            signature_class,
            on_error,
            cache_salt=cache_salt,
            no_cache=no_cache,
            predictor_class=predictor_class,
            **kwargs,
        )
    _unwrap_json_wrapped_fields(result, signature_class)
    return result


def _unwrap_json_wrapped_fields(
    result: dspy.Prediction, signature_class: type[dspy.Signature]
) -> None:
    output_names = set(signature_class.output_fields)
    for name in output_names:
        value = getattr(result, name, None)
        if not isinstance(value, str):
            continue
        stripped = value.strip()
        if not (stripped.startswith("{") and stripped.endswith("}")):
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError:
            continue
        fields = cast(dict[str, Any], parsed)
        if (
            isinstance(parsed, dict)
            and isinstance(fields.get(name), str)
            and set(fields) <= output_names
        ):
            setattr(result, name, fields[name])


async def _call_llm_sync(
    model: str,
    signature_class: type[dspy.Signature],
    on_error: OnErrorCallback | None = None,
    *,
    cache_salt: str | None = None,
    no_cache: bool = False,
    predictor_class: Callable[[type[dspy.Signature]], dspy.Module],
    **kwargs: Any,
) -> dspy.Prediction:
    """Non-streaming LLM call with structured output adapter."""
    lm = _create_lm(model, cache_salt=cache_salt, no_cache=no_cache)
    adapter = getattr(lm, "preferred_adapter", BAMLAdapter())
    mark = history_mark(lm)

    async def run_predictor():
        with dspy.context(lm=lm, adapter=adapter):
            predictor = predictor_class(signature_class)
            try:
                return await predictor.acall(**kwargs)
            except AdapterParseError:
                try_evict_last_call(lm)
                raise

    try:
        result = cast(
            dspy.Prediction,
            await with_retry(
                run_predictor,
                on_error=on_error,
                max_attempts_by_exception=_MAX_ATTEMPTS_BY_EXCEPTION,
            ),
        )
    finally:
        record_lm_call(lm, mark)
    result._voicetest_lm = lm
    return result


async def _call_llm_streaming(
    model: str,
    signature_class: type[dspy.Signature],
    on_token: OnTokenCallback,
    stream_field: str,
    on_error: OnErrorCallback | None = None,
    *,
    cache_salt: str | None = None,
    no_cache: bool = False,
    predictor_class: Callable[[type[dspy.Signature]], dspy.Module],
    **kwargs: Any,
) -> dspy.Prediction:
    """Streaming LLM call with token callbacks."""

    async def stream():
        lm = _create_lm(model, cache_salt=cache_salt, no_cache=no_cache)
        mark = history_mark(lm)
        predictor = predictor_class(signature_class)
        stream_listeners = [StreamListener(signature_field_name=stream_field)]

        streaming_predictor = cast(
            Callable[..., AsyncIterator[Any]],
            streamify(
                predictor,
                stream_listeners=stream_listeners,
                is_async_program=True,
            ),
        )

        result = None
        try:
            with dspy.context(lm=lm, adapter=None):
                async for chunk in streaming_predictor(**kwargs):
                    if isinstance(chunk, dspy.Prediction):
                        result = chunk
                    elif (
                        hasattr(chunk, "chunk")
                        and hasattr(chunk, "signature_field_name")
                        and chunk.signature_field_name == stream_field
                    ):
                        await _invoke_callback(on_token, chunk.chunk)
        finally:
            record_lm_call(lm, mark)

        if result is None:
            raise RuntimeError("Streaming predictor did not return a Prediction")

        result._voicetest_lm = lm
        return result

    try:
        return cast(
            dspy.Prediction,
            await with_retry(
                stream,
                on_error=on_error,
                max_attempts_by_exception={**_MAX_ATTEMPTS_BY_EXCEPTION, AdapterParseError: 1},
            ),
        )
    except AdapterParseError:
        result = await _call_llm_sync(
            model,
            signature_class,
            on_error,
            cache_salt=cache_salt,
            no_cache=no_cache,
            predictor_class=predictor_class,
            **kwargs,
        )
        value = getattr(result, stream_field, None)
        if value:
            await _invoke_callback(on_token, value)
        return result
