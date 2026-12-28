"""Test execution service: run_test, run_tests."""

from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
import logging
from typing import cast
import uuid

import litellm

from voicetest.engine.session import ConversationRunner
from voicetest.judges.flow import FlowJudge
from voicetest.judges.flow import FlowResult
from voicetest.judges.metric import Conversation
from voicetest.judges.metric import MetricJudge
from voicetest.judges.metric import conversation_for_judge
from voicetest.judges.rule import RuleJudge
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.events import JudgeEvent
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import ModelOverride
from voicetest.models.results import ModelRole
from voicetest.models.results import ModelSource
from voicetest.models.results import ModelsUsed
from voicetest.models.results import TestResult
from voicetest.models.results import TestRun
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.rsi.metrics import tag_global
from voicetest.rsi.metrics import tag_llm
from voicetest.services.settings import SettingsService
from voicetest.settings import ModelChoice
from voicetest.settings import choose_model
from voicetest.settings import default_model
from voicetest.simulator.user_sim import SimulatorResponse
from voicetest.simulator.user_sim import UserSimulator
from voicetest.util.audio import AudioRoundTrip
from voicetest.util.concurrency import run_bounded
from voicetest.util.retry import OnErrorCallback
from voicetest.util.templating import substitute_variables


OnTurnCallback = Callable[[list[Message]], Awaitable[None] | None]
OnTokenCallback = Callable[[str, str], Awaitable[None] | None]


def resolve_run_options(
    options: RunOptions | None,
    settings_service: SettingsService,
) -> RunOptions:
    """Fill run params (max_turns, timeout, etc.) the caller didn't set from settings.

    Model fields are left alone: they are per-run overrides, and
    TestExecutionService.choose_models picks the models."""
    settings = settings_service.get_settings()
    run = settings.run
    run_defaults = {
        "max_turns": run.max_turns,
        "turn_timeout_seconds": run.turn_timeout_seconds,
        "verbose": run.verbose,
        "flow_judge": run.flow_judge,
        "streaming": run.streaming,
        "global_model_precedence": run.global_model_precedence,
        "audio_eval": run.audio_eval,
        "no_cache": run.no_cache,
        "pattern_engine": run.pattern_engine,
        "judge_input": run.judge_input,
    }
    options = options or RunOptions()
    return options.model_copy(
        update={
            **{k: v for k, v in run_defaults.items() if k not in options.model_fields_set},
            "default_start_speaker": options.default_start_speaker or run.start_speaker,
            **({"no_cache": True} if options.repeat > 1 else {}),
        }
    )


class TestExecutionService:
    """Runs tests against agent graphs. Stateless."""

    def __init__(self, settings_service: SettingsService):
        self._settings = settings_service

    async def evaluate_global_metrics(
        self,
        transcript: Conversation,
        metrics_config: MetricsConfig,
        judge_model: str | None = None,
        on_error: OnErrorCallback | None = None,
        use_heard: bool = False,
    ) -> list[MetricResult]:
        """Evaluate a transcript against an agent's global metrics."""
        judge_model = choose_model(
            ModelRole.JUDGE, self._settings.get_settings(), override=judge_model
        ).model
        metric_judge = MetricJudge(judge_model)
        threshold = metrics_config.threshold
        results: list[MetricResult] = []

        for gm in metrics_config.global_metrics:
            if gm.enabled:
                gm_threshold = gm.threshold if gm.threshold is not None else threshold
                result = await metric_judge.evaluate(
                    transcript,
                    gm.criteria,
                    threshold=gm_threshold,
                    on_error=on_error,
                    use_heard=use_heard,
                )
                results.append(tag_global(result, gm))

        return results

    async def evaluate_metrics(
        self,
        transcript: Conversation,
        metrics: list[str],
        threshold: float = 0.7,
        judge_model: str | None = None,
        on_error: OnErrorCallback | None = None,
        use_heard: bool = False,
    ) -> list[MetricResult]:
        """Evaluate a transcript against a list of LLM metric criteria."""
        judge_model = choose_model(
            ModelRole.JUDGE, self._settings.get_settings(), override=judge_model
        ).model
        metric_judge = MetricJudge(judge_model)
        return await metric_judge.evaluate_all(
            transcript, metrics, threshold=threshold, on_error=on_error, use_heard=use_heard
        )

    def choose_models(
        self, graph: AgentGraph, options: RunOptions, test_case: TestCase | None = None
    ) -> tuple[RunOptions, tuple[ModelChoice, ModelChoice, ModelChoice]]:
        """Pick the agent, simulator and judge models for one run.

        Returns the options with all three models filled in, plus how each was chosen.
        Model fields set on the options are overrides for this run."""
        settings = self._settings.get_settings()
        precedence = options.global_model_precedence
        agent = choose_model(
            ModelRole.AGENT,
            settings,
            own=graph.default_model,
            override=options.agent_model,
            global_precedence=precedence,
        )
        simulator = choose_model(
            ModelRole.SIMULATOR,
            settings,
            own=test_case.llm_model if test_case else None,
            override=options.simulator_model,
            global_precedence=precedence,
        )
        judge = choose_model(ModelRole.JUDGE, settings, override=options.judge_model)
        chosen = options.model_copy(
            update={
                "agent_model": agent.model,
                "simulator_model": simulator.model,
                "judge_model": judge.model,
            }
        )
        return chosen, (agent, simulator, judge)

    async def run_test(
        self,
        graph: AgentGraph,
        test_case: TestCase,
        options: RunOptions | None = None,
        metrics_config: MetricsConfig | None = None,
        _mock_mode: bool = False,
        on_turn: OnTurnCallback | None = None,
        on_token: OnTokenCallback | None = None,
        on_error: OnErrorCallback | None = None,
    ) -> TestResult:
        """Run a single test case against an agent."""
        options = resolve_run_options(options, self._settings)
        options, choices = self.choose_models(graph, options, test_case)
        overrides = [o for choice in choices if (o := _model_override(choice)) is not None]
        resolved_agent, resolved_sim, resolved_judge = (choice.model for choice in choices)
        models_used = ModelsUsed(
            agent=resolved_agent,
            simulator=resolved_sim,
            judge=resolved_judge,
        )

        start_time = datetime.now()

        error_transcript: list[Message] = []

        original_on_turn = on_turn

        async def tracking_on_turn(transcript: list[Message]) -> None:
            error_transcript.clear()
            error_transcript.extend(transcript)
            if original_on_turn:
                result = original_on_turn(transcript)
                if result is not None and hasattr(result, "__await__"):
                    await result

        try:
            dynamic_vars = test_case.dynamic_variables
            user_prompt = substitute_variables(test_case.user_prompt, dynamic_vars)

            runner = ConversationRunner(
                graph,
                options,
                mock_mode=_mock_mode,
                dynamic_variables=dynamic_vars,
            )
            simulator = UserSimulator(user_prompt, resolved_sim)
            metric_judge = MetricJudge(resolved_judge)
            rule_judge = RuleJudge(pattern_engine=options.pattern_engine)
            flow_judge = FlowJudge(resolved_judge)

            threshold = metrics_config.threshold if metrics_config else 0.7

            if _mock_mode:
                simulator._mock_mode = True  # pyright: ignore[reportPrivateUsage]
                simulator._mock_responses = [  # pyright: ignore[reportPrivateUsage]
                    SimulatorResponse(message="Hello, I need help."),
                    SimulatorResponse(message="Thanks, that's helpful."),
                ]
                metric_judge._mock_mode = True  # pyright: ignore[reportPrivateUsage]

                mock_results = [
                    tag_llm(
                        MetricResult(
                            metric=m,
                            score=0.9,
                            passed=True,
                            reasoning="Mock evaluation",
                            threshold=threshold,
                            confidence=0.9,
                        ),
                        m,
                    )
                    for m in test_case.metrics
                ]
                if metrics_config:
                    for gm in metrics_config.global_metrics:
                        if gm.enabled:
                            gm_threshold = gm.threshold if gm.threshold is not None else threshold
                            mock_results.append(
                                tag_global(
                                    MetricResult(
                                        metric=f"[{gm.name}]",
                                        score=0.9,
                                        passed=True,
                                        reasoning="Mock global metric evaluation",
                                        threshold=gm_threshold,
                                        confidence=0.9,
                                    ),
                                    gm,
                                )
                            )
                metric_judge._mock_results = mock_results  # pyright: ignore[reportPrivateUsage]

                flow_judge._mock_mode = True  # pyright: ignore[reportPrivateUsage]
                flow_judge._mock_result = FlowResult(  # pyright: ignore[reportPrivateUsage]
                    valid=True, issues=[], reasoning="Mock flow validation"
                )

            state = await runner.run(
                test_case, simulator, on_turn=tracking_on_turn, on_token=on_token, on_error=on_error
            )

            conversation = conversation_for_judge(state.transcript, options.judge_input)

            test_type = test_case.effective_type
            if test_type == "rule":
                metric_results = await rule_judge.evaluate(
                    state.transcript,
                    test_case.includes,
                    test_case.excludes,
                    test_case.patterns,
                )
            else:
                metric_results = await metric_judge.evaluate_all(
                    conversation, test_case.metrics, threshold=threshold, on_error=on_error
                )

            if metrics_config:
                global_results = await self.evaluate_global_metrics(
                    conversation,
                    metrics_config,
                    judge_model=options.judge_model,
                    on_error=on_error,
                )
                metric_results.extend(global_results)

            audio_metric_results: list[MetricResult] = []
            if options.audio_eval:
                try:
                    audio_rt = AudioRoundTrip.from_settings()
                    state.transcript = await audio_rt.transform_transcript(state.transcript)
                    audio_conversation = conversation_for_judge(
                        state.transcript, options.judge_input, use_heard=True
                    )

                    if test_type == "rule":
                        audio_metric_results = await rule_judge.evaluate(
                            state.transcript,
                            test_case.includes,
                            test_case.excludes,
                            test_case.patterns,
                            use_heard=True,
                        )
                    else:
                        audio_metric_results = await metric_judge.evaluate_all(
                            audio_conversation,
                            test_case.metrics,
                            threshold=threshold,
                            on_error=on_error,
                            use_heard=True,
                        )

                    if metrics_config:
                        audio_global_results = await self.evaluate_global_metrics(
                            audio_conversation,
                            metrics_config,
                            judge_model=options.judge_model,
                            on_error=on_error,
                            use_heard=True,
                        )
                        audio_metric_results.extend(audio_global_results)

                    await audio_rt.close()
                except Exception:
                    logging.getLogger(__name__).exception("Audio evaluation failed")

            flow_issues: list[str] = []
            if options.flow_judge:
                flow_result = await flow_judge.evaluate(
                    graph, state.transcript, state.nodes_visited, on_error=on_error
                )
                flow_issues = flow_result.issues

            metrics_passed = all(r.passed for r in metric_results)
            status = "pass" if metrics_passed else "fail"

            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)

            return TestResult(
                test_id=test_case.name,
                test_name=test_case.name,
                status=status,
                transcript=state.transcript,
                metric_results=metric_results,
                audio_metric_results=audio_metric_results,
                nodes_visited=state.nodes_visited,
                tools_called=state.tools_called,
                constraint_violations=flow_issues,
                turn_count=state.turn_count,
                duration_ms=duration_ms,
                end_reason=state.end_reason,
                models_used=models_used,
                model_overrides=overrides,
                judge_input=options.judge_input,
                events=cast(list[JudgeEvent], conversation)
                if options.judge_input == JUDGE_INPUT_EVENTS
                else [],
                dynamic_variables=test_case.dynamic_variables,
            )

        except BaseExceptionGroup as eg:
            # DSPy streamify wraps exceptions in ExceptionGroup - unwrap to surface real error
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            real_error = eg.exceptions[0] if eg.exceptions else eg
            return TestResult(
                test_id=test_case.name,
                test_name=test_case.name,
                status="error",
                transcript=error_transcript,
                duration_ms=duration_ms,
                error_message=str(real_error) + _missing_key_hint(choices),
                models_used=models_used,
                model_overrides=overrides,
                judge_input=options.judge_input,
                dynamic_variables=test_case.dynamic_variables,
            )
        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            return TestResult(
                test_id=test_case.name,
                test_name=test_case.name,
                status="error",
                transcript=error_transcript,
                duration_ms=duration_ms,
                error_message=str(e) + _missing_key_hint(choices),
                models_used=models_used,
                model_overrides=overrides,
                judge_input=options.judge_input,
                dynamic_variables=test_case.dynamic_variables,
            )

    async def run_tests(
        self,
        graph: AgentGraph,
        test_cases: list[TestCase],
        options: RunOptions | None = None,
        _mock_mode: bool = False,
    ) -> TestRun:
        """Run multiple test cases, return aggregated results."""
        run_id = str(uuid.uuid4())
        started_at = datetime.now()

        options = resolve_run_options(options, self._settings)

        async def run_one(test_case: TestCase) -> TestResult:
            return await self.run_test(graph, test_case, options, _mock_mode=_mock_mode)

        results = [
            result
            async for _, result in run_bounded(
                test_cases, run_one, options.concurrency, ordered=True
            )
        ]

        return TestRun(
            run_id=run_id,
            started_at=started_at,
            completed_at=datetime.now(),
            results=results,
        )


def _missing_key_hint(choices: tuple[ModelChoice, ...]) -> str:
    for choice in choices:
        if choice.source != ModelSource.OWN:
            continue
        environment = cast(
            dict[str, list[str]],
            litellm.validate_environment(choice.model),  # pyright: ignore[reportUnknownMemberType]
        )
        missing = environment["missing_keys"]
        if missing:
            owner = "agent" if choice.role == ModelRole.AGENT else "test"
            return (
                f"\nThe {choice.role} model {choice.model} is set on the {owner} itself and needs "
                f"{', '.join(missing)}, which is not set. Set it, pass --model, or turn on "
                "global_model_precedence to use your configured models."
            )
    return ""


def _model_override(choice: ModelChoice) -> ModelOverride | None:
    """Record why a role ran on a model other than the one it would otherwise get."""
    role = choice.role
    if choice.source == ModelSource.OVERRIDE:
        fallback = choice.own if choice.own else choice.configured
        if fallback == choice.model:
            return None
        return ModelOverride(
            role=role,
            requested=fallback or default_model(),
            actual=choice.model,
            reason=f"{role} model chosen for this run",
        )
    if not choice.own or choice.own == choice.configured:
        return None
    if choice.source == ModelSource.OWN and not choice.configured:
        return ModelOverride(
            role=role,
            requested="(not configured)",
            actual=choice.own,
            reason=f"{role}'s own model used (global {role} model not configured)",
        )
    if choice.source == ModelSource.OWN:
        return ModelOverride(
            role=role,
            requested=cast(str, choice.configured),
            actual=choice.own,
            reason=f"{role}'s own model takes precedence over global settings",
        )
    return ModelOverride(
        role=role,
        requested=choice.own,
        actual=choice.model,
        reason=f"global settings override {role}'s own model (global_model_precedence enabled)",
    )
