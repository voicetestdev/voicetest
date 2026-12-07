import pytest

from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.results import Message
from voicetest.rsi.evidence import normalise
from voicetest.rsi.evidence import split_quote
from voicetest.rsi.evidence import strip_prefixes
from voicetest.rsi.evidence import verify_evidence
from voicetest.rsi.evidence import verify_quote


TRANSCRIPT = [
    Message(role="assistant", content="Hello!  Thanks for calling Acme."),
    Message(role="user", content="I'd like a refund for order 5."),
    Message(role="assistant", content="I can’t help with refunds. Goodbye."),
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a  b\n\tc", "a b c"),
        ("“quoted”", '"quoted"'),
        ("can’t", "can't"),
        ("  padded  ", "padded"),
    ],
)
def test_normalise(text, expected):
    assert normalise(text) == expected


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("ASSISTANT: Goodbye.", "Goodbye."),
        ("2 [greeting] ASSISTANT: Goodbye.", "Goodbye."),
        ('"Goodbye."', "Goodbye."),
        ("Turn 2: user: 'refund'", "refund"),
        ("[node greeting] Hello", "Hello"),
    ],
)
def test_strip_prefixes(quote, expected):
    assert strip_prefixes(quote) == expected


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("Hello! ... Goodbye.", ["Hello!", "Goodbye."]),
        ("Hello!…Goodbye.", ["Hello!", "Goodbye."]),
        ("... Goodbye.", ["Goodbye."]),
        ("Goodbye.", ["Goodbye."]),
    ],
)
def test_split_quote(quote, expected):
    assert split_quote(quote) == expected


@pytest.mark.parametrize(
    ("quote", "verified"),
    [
        (
            EvidenceQuote(turn_index=2, quote="I can't help with refunds."),
            (2, "I can't help with refunds."),
        ),
        (EvidenceQuote(turn_index=0, quote="Hello! Thanks"), (0, "Hello! Thanks")),
        (EvidenceQuote(turn_index=2, quote="ASSISTANT: “Goodbye.”"), (2, "Goodbye.")),
        (
            EvidenceQuote(turn_index=1, quote="1 USER: a refund for order 5"),
            (1, "a refund for order 5"),
        ),
        (EvidenceQuote(quote="refund for order 5"), (1, "refund for order 5")),
        (EvidenceQuote(turn_index=1, quote="order 5"), (1, "order 5")),
    ],
)
def test_verify_quote_keeps_quotes_found_in_their_turn(quote, verified):
    result = verify_quote(TRANSCRIPT, quote)

    assert [(q.turn_index, q.quote) for q in result.verified] == [verified]
    assert result.dropped == []


@pytest.mark.parametrize(
    "quote",
    [
        EvidenceQuote(turn_index=0, quote="I can't help with refunds."),
        EvidenceQuote(turn_index=2, quote="We never offer refunds."),
        EvidenceQuote(turn_index=7, quote="Goodbye."),
        EvidenceQuote(quote="Not said by anyone"),
        EvidenceQuote(turn_index=2, quote="i can't HELP with refunds"),
    ],
)
def test_verify_quote_drops_quotes_not_in_their_turn(quote):
    result = verify_quote(TRANSCRIPT, quote)

    assert result.verified == []
    assert len(result.dropped) == 1


def test_verify_quote_checks_each_part_of_an_elided_quote():
    result = verify_quote(
        TRANSCRIPT,
        EvidenceQuote(turn_index=2, quote="I can't help ... Goodbye. ... Refunds galore"),
    )

    assert [q.quote for q in result.verified] == ["I can't help", "Goodbye."]
    assert [q.quote for q in result.dropped] == ["Refunds galore"]


def test_verify_evidence_keeps_order_and_drops_duplicates():
    result = verify_evidence(
        TRANSCRIPT,
        [
            EvidenceQuote(turn_index=2, quote="Goodbye."),
            EvidenceQuote(turn_index=0, quote="Hello!"),
            EvidenceQuote(turn_index=2, quote='"Goodbye."'),
            EvidenceQuote(turn_index=1, quote="made up"),
        ],
    )

    assert [(q.turn_index, q.quote) for q in result.verified] == [(2, "Goodbye."), (0, "Hello!")]
    assert [q.quote for q in result.dropped] == ["made up"]
