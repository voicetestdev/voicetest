"""Verifying evidence quotes against the transcript turns they cite."""

import re

from pydantic import BaseModel

from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.results import Message


_QUOTE_CHARS = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "′": "'",
        "`": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "‟": '"',
        "″": '"',
        "«": '"',
        "»": '"',
    }
)
_WHITESPACE = re.compile(r"\s+")
_ELLIPSIS = re.compile(r"\.{3,}|…")
_OUTER_QUOTES = "\"'"
_PREFIXES = (
    re.compile(r"^(?:turn\s*)?\d+\s*[:.)\]-]?\s+", re.IGNORECASE),
    re.compile(r"^\[[^\]]*\]\s*"),
    re.compile(r"^(?:user|assistant|agent|caller|customer|bot|system|tool)\s*:\s*", re.IGNORECASE),
)


class VerifiedEvidence(BaseModel):
    """Quotes found in their turns, and those that were not."""

    verified: list[EvidenceQuote]
    dropped: list[EvidenceQuote]


def normalise(text: str) -> str:
    """Text with quote characters unified and whitespace collapsed."""
    return _WHITESPACE.sub(" ", text.translate(_QUOTE_CHARS)).strip()


def _strip_outer_quotes(text: str) -> str:
    stripped = text.strip()
    while len(stripped) >= 2 and stripped[0] in _OUTER_QUOTES and stripped[-1] == stripped[0]:
        stripped = stripped[1:-1].strip()
    return stripped


def strip_prefixes(quote: str) -> str:
    """A quote without leading turn numbers, node labels, roles or outer quotes."""
    text = _strip_outer_quotes(normalise(quote))
    changed = True
    while changed:
        changed = False
        for pattern in _PREFIXES:
            stripped = pattern.sub("", text, count=1)
            if stripped != text:
                text = _strip_outer_quotes(stripped)
                changed = True
    return text


def split_quote(quote: str) -> list[str]:
    """The parts of a quote that an ellipsis separates, without empty parts."""
    return [part.strip() for part in _ELLIPSIS.split(quote) if part.strip()]


def _candidates(fragment: str) -> list[str]:
    raw = _strip_outer_quotes(normalise(fragment))
    stripped = strip_prefixes(fragment)
    return [text for text in dict.fromkeys((raw, stripped)) if text]


def _find(transcript: list[Message], fragment: str, turn_index: int | None) -> EvidenceQuote | None:
    turns = [turn_index] if turn_index is not None else list(range(len(transcript)))
    for text in _candidates(fragment):
        for index in turns:
            if 0 <= index < len(transcript) and text in normalise(transcript[index].content):
                return EvidenceQuote(turn_index=index, quote=text)
    return None


def verify_quote(transcript: list[Message], quote: EvidenceQuote) -> VerifiedEvidence:
    """Verify each ellipsis-separated part of a quote against its turn.

    A quote without a turn index is looked for in every turn and takes the first
    turn that contains it."""
    verified: list[EvidenceQuote] = []
    dropped: list[EvidenceQuote] = []
    for fragment in split_quote(_strip_outer_quotes(normalise(quote.quote))):
        found = _find(transcript, fragment, quote.turn_index)
        if found is None:
            dropped.append(EvidenceQuote(turn_index=quote.turn_index, quote=fragment))
        elif found not in verified:
            verified.append(found)
    return VerifiedEvidence(verified=verified, dropped=dropped)


def verify_evidence(transcript: list[Message], quotes: list[EvidenceQuote]) -> VerifiedEvidence:
    """Verify every quote, keeping the parts found verbatim in their turns."""
    verified: list[EvidenceQuote] = []
    dropped: list[EvidenceQuote] = []
    for quote in quotes:
        result = verify_quote(transcript, quote)
        verified.extend(q for q in result.verified if q not in verified)
        dropped.extend(result.dropped)
    return VerifiedEvidence(verified=verified, dropped=dropped)
