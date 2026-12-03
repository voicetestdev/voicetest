"""Voicetest exception types."""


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
    """Raised when a save is based on a version that is no longer the agent's current one."""


class ReadOnlyAgentError(Exception):
    """Raised when a save would have to write a linked file voicetest cannot write."""


class RoundTripError(Exception):
    """Raised when a change does not survive exporting and re-importing a linked file."""


class PromoteRefusedError(Exception):
    """Raised when a fix's changes no longer apply to the agent's current version."""

    def __init__(self, message: str, skipped: list):
        super().__init__(message)
        self.skipped = skipped


class InvalidAnchorError(ValueError):
    """Raised when an anchor is incomplete or points at text that cannot be edited."""


class AnchorNotFoundError(ValueError):
    """Raised when an anchor points at something the agent graph does not contain."""


class NotFoundError(LookupError):
    """Raised when a finding, result or version a request names does not exist."""


class NothingToDiagnoseError(ValueError):
    """Raised when a diagnosis is requested for a result with no failed metrics."""


class InvalidTransitionError(ValueError):
    """Raised when a finding cannot move to the requested status."""


class NotRejudgeableError(ValueError):
    """A fix loop's target metric can't be judged again on a replay."""
