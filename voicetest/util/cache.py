"""Pluggable DSPy cache backend."""

from collections.abc import Callable
from collections.abc import MutableMapping
import logging
import threading
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol
from typing import cast
from typing import runtime_checkable

from cachetools import LRUCache
import cloudpickle
import dspy
from dspy.clients.cache import Cache


if TYPE_CHECKING:
    import boto3
    from botocore.exceptions import ClientError

    _HAS_BOTO3: bool
else:
    try:
        import boto3
        from botocore.exceptions import ClientError

        _HAS_BOTO3 = True
    except ImportError:
        _HAS_BOTO3 = False


logger = logging.getLogger(__name__)


@runtime_checkable
class CacheBackend(Protocol):
    """Dict-like interface matching DSPy's disk_cache access pattern."""

    def __contains__(self, key: str, /) -> bool: ...

    def __getitem__(self, key: str, /) -> Any: ...

    def __setitem__(self, key: str, value: Any, /) -> None: ...


def _require_boto3() -> None:
    if not _HAS_BOTO3:
        raise ImportError("boto3 is required for S3 cache backend. Install it with: uv add boto3")


class S3CacheBackend:
    """S3-backed cache backend using cloudpickle for serialization.

    S3 key format: {prefix}{cache_key}
    Error handling: GET/HEAD failures → cache miss, PUT failures → log + skip."""

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        region: str | None = None,
        client: Any = None,
    ):
        _require_boto3()
        self.bucket = bucket
        self.prefix = prefix
        self._client = client or boto3.client("s3", region_name=region)  # pyright: ignore[reportUnknownMemberType]

    def _s3_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def __contains__(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=self._s3_key(key))
            return True
        except ClientError as e:
            code = e.response["Error"]["Code"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
            if code in ("404", "NoSuchKey"):
                return False
            logger.warning("Cache check failed for key %s: %s", key, e)
            return False

    def __getitem__(self, key: str) -> Any:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=self._s3_key(key))
            return cloudpickle.loads(response["Body"].read())
        except ClientError as e:
            raise KeyError(key) from e

    def __setitem__(self, key: str, value: Any) -> None:
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=self._s3_key(key),
                Body=cast(Callable[[Any], bytes], cloudpickle.dumps)(value),
                ContentType="application/octet-stream",
            )
        except (ClientError, Exception):
            logger.warning("Failed to write cache key %s", key)

    def __delitem__(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=self._s3_key(key))
        except ClientError as e:
            logger.warning("Failed to delete cache key %s: %s", key, e)

    # DSPy's Cache calls .get/.set/.delete on the disk_cache rather than dunder
    # subscript access, so expose those alongside the dict-style interface.
    def get(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            return None

    def set(self, key: str, value: Any) -> None:
        self[key] = value

    def delete(self, key: str) -> None:
        del self[key]


class S3Cache(Cache):
    """DSPy Cache subclass that uses S3 for persistent storage."""

    memory_cache: MutableMapping[str, Any]

    def __init__(
        self,
        s3_bucket: str,
        s3_prefix: str = "",
        s3_region: str | None = None,
        s3_client: Any = None,
        enable_memory_cache: bool = True,
        memory_max_entries: int = 1_000_000,
        **kwargs: Any,
    ):
        _require_boto3()
        # Skip Cache.__init__ — it would create a FanoutCache we don't need.
        # Instead, set up the attributes it would have created.
        self.enable_disk_cache = True
        self.enable_memory_cache = enable_memory_cache
        if self.enable_memory_cache:
            self.memory_cache = LRUCache(maxsize=memory_max_entries)
        else:
            self.memory_cache = {}
        self.disk_cache = S3CacheBackend(
            bucket=s3_bucket,
            prefix=s3_prefix,
            region=s3_region,
            client=s3_client,
        )
        self._lock = threading.RLock()


def _reconstruct_last_request(lm: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Rebuild the request dict + fn_identifier used as the cache key on the LM's
    most recent call. Returns (None, None) if reconstruction is impossible.

    Two paths:

    - ClaudeCodeLM (voicetest/llm/claudecode.py) records `_voicetest_last_request`
      and `_voicetest_last_cache_fn_identifier` on each call because it overrides
      __call__ and does not populate lm.history.
    - Standard dspy.LM populates lm.history via `_process_lm_response`; we
      replicate dspy.LM.forward's request construction from the history entry.

    Only "chat" model_type is supported for the dspy.LM path. Other model types
    ("text", "responses") would need their own fn_identifier string and request
    shape — they aren't exercised by voicetest today, so reconstruction returns
    (None, None) for them (eviction silently skips, which is safe)."""
    last_request = getattr(lm, "_voicetest_last_request", None)
    if last_request:
        fn_identifier = getattr(lm, "_voicetest_last_cache_fn_identifier", None)
        if not fn_identifier:
            return None, None
        return dict(last_request), fn_identifier

    if not getattr(lm, "history", None):
        return None, None
    if getattr(lm, "model_type", None) != "chat":
        return None, None

    entry = lm.history[-1]

    forward_kwargs = dict(entry.get("kwargs", {}))
    forward_kwargs.pop("cache", None)
    merged = {**lm.kwargs, **forward_kwargs}
    if merged.get("rollout_id") is None:
        merged.pop("rollout_id", None)

    # history stores the original messages/prompt args — forward() converts
    # `prompt=` into messages before building the cache request.
    messages = entry.get("messages")
    if messages is None:
        prompt = entry.get("prompt")
        if prompt is None:
            return None, None
        messages = [{"role": "user", "content": prompt}]

    request = {"model": lm.model, "messages": messages, **merged}
    return request, "dspy.clients.lm.alitellm_completion"


def try_evict_last_call(lm: Any) -> bool:
    """Best-effort: evict the cache entry for this LM's most recent call.

    Used when a cached completion is poisoned (parses to None for a required field);
    eviction lets the next run re-roll against a clean cache instead of replaying
    the bad string forever.

    Returns True if at least one cache layer had the entry removed."""
    try:
        request, fn_identifier = _reconstruct_last_request(lm)
        if request is None or fn_identifier is None:
            return False
        request["_fn_identifier"] = fn_identifier

        key = dspy.cache.cache_key(
            request,
            ignored_args_for_cache_key=["api_key", "api_base", "base_url"],
        )

        cache: Any = dspy.cache
        evicted = False
        try:
            del cache.memory_cache[key]
            evicted = True
        except KeyError:
            # Cache miss is expected — entry may never have been written, may have
            # already been evicted, or may only live in the disk layer.
            pass
        try:
            del cache.disk_cache[key]
            evicted = True
        except KeyError:
            # Cache miss is expected in best-effort eviction; the key may not exist
            # in this layer or may already have been evicted.
            pass
        except Exception as e:  # noqa: BLE001 — disk backends (S3, FanoutCache) raise varied errors
            logger.debug("Disk cache eviction failure for key %s: %s", key, e)
        return evicted
    except Exception as e:  # noqa: BLE001 — eviction is best-effort
        logger.warning("Failed to reconstruct cache key for eviction: %s", e)
        return False


def setup_cache_from_settings(cache_settings: Any) -> None:
    """Configure DSPy cache from voicetest CacheSettings."""
    if cache_settings.cache_backend != "s3":
        return
    if not cache_settings.s3_bucket:
        logger.warning("Cache backend set to 's3' but no s3_bucket configured, using disk cache")
        return

    dspy.cache = S3Cache(
        s3_bucket=cache_settings.s3_bucket,
        s3_prefix=cache_settings.s3_prefix,
        s3_region=cache_settings.s3_region,
    )
    logger.info(
        "DSPy cache configured with S3 backend: s3://%s/%s",
        cache_settings.s3_bucket,
        cache_settings.s3_prefix,
    )
