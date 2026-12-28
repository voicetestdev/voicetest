"""Rule-based judge for deterministic pattern matching evaluation."""

import re
from typing import cast

from voicetest.judges.pattern import compile_pattern
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.rsi.metrics import tag_rule


class RuleJudge:
    """Evaluate conversation against deterministic rules."""

    def __init__(self, pattern_engine: str = "fnmatch"):
        self._pattern_engine = pattern_engine

    async def evaluate(
        self,
        transcript: list[Message],
        includes: list[str],
        excludes: list[str],
        patterns: list[str],
        use_heard: bool = False,
    ) -> list[MetricResult]:
        """Evaluate transcript against rules."""
        text = self._format_transcript(transcript, use_heard=use_heard)
        results: list[MetricResult] = []

        for include in includes:
            passed = include.lower() in text.lower()
            results.append(
                MetricResult(
                    metric=f"includes: {include}",
                    passed=passed,
                    reasoning=(
                        f"Found '{include}' in what the agent said"
                        if passed
                        else f"'{include}' not found in what the agent said"
                    ),
                    confidence=1.0,
                )
            )

        for exclude in excludes:
            passed = exclude.lower() not in text.lower()
            results.append(
                MetricResult(
                    metric=f"excludes: {exclude}",
                    passed=passed,
                    reasoning=(
                        f"'{exclude}' correctly absent from what the agent said"
                        if passed
                        else f"Found forbidden string '{exclude}' in what the agent said"
                    ),
                    confidence=1.0,
                )
            )

        for pattern in patterns:
            try:
                compiled = compile_pattern(pattern, engine=self._pattern_engine)
                match = compiled.search(text)
                passed = match is not None
                results.append(
                    MetricResult(
                        metric=f"pattern: {pattern}",
                        passed=passed,
                        reasoning=(
                            f"Pattern '{pattern}' matched: {cast(re.Match[str], match).group()}"
                            if passed
                            else f"Pattern '{pattern}' not found in what the agent said"
                        ),
                        confidence=1.0,
                    )
                )
            except (re.error, ImportError) as e:
                results.append(
                    MetricResult(
                        metric=f"pattern: {pattern}",
                        passed=False,
                        reasoning=f"Invalid pattern: {e}",
                        confidence=1.0,
                    )
                )

        return [tag_rule(r) for r in results]

    def _format_transcript(self, transcript: list[Message], use_heard: bool = False) -> str:
        """Join the agent's lines for text matching; caller and tool lines are left out."""
        lines: list[str] = []
        for msg in transcript:
            if msg.role != "assistant":
                continue
            content = msg.content
            if use_heard:
                heard = msg.audio().heard
                content = heard if heard is not None else content
            lines.append(content)
        return "\n".join(lines)
