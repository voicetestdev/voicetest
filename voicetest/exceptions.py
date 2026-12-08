"""Voicetest exception types."""

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from voicetest.models.diagnosis import SkippedChange


class QuotaExhaustedError(Exception):
    """Raised when the LLM provider's usage quota is exhausted."""

    def __init__(self, message: str, reset_message: str | None = None):
        super().__init__(message)
        self.reset_message = reset_message


class StaleGraphSchemaError(Exception):
    """Raised when a stored graph_json predates a required schema change.

    Surfaces as a 400 with an actionable message at the REST layer.
    Run `voicetest migrate-node-types` to bring stored graphs forward."""


class VersionConflictError(Exception):
    pass


class ReadOnlyAgentError(Exception):
    pass


class RoundTripError(Exception):
    pass


class PromoteRefusedError(Exception):
    def __init__(self, message: str, skipped: "list[SkippedChange]"):
        super().__init__(message)
        self.skipped = skipped


class InvalidAnchorError(ValueError):
    pass


class AnchorNotFoundError(ValueError):
    pass


class NotFoundError(LookupError):
    pass


class NothingToDiagnoseError(ValueError):
    pass


class InvalidTransitionError(ValueError):
    pass


class NotRejudgeableError(ValueError):
    pass
