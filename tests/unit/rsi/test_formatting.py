from collections.abc import Mapping
from typing import Any

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import EquationClause
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.rsi.formatting import MAX_VARIABLE_CHARS
from voicetest.rsi.formatting import TEMPLATE_NOTE
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import classify_dynamic_variables
from voicetest.rsi.formatting import format_graph_for_diagnosis


def _graph() -> AgentGraph:
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet {{caller_name}}.\n{%sign_off%}",
                node_type=NodeType.CONVERSATION,
                metadata={"name": "Greeting"},
                transitions=[
                    Transition(
                        id="edge-1",
                        target_node_id="route",
                        condition=TransitionCondition(
                            type="llm_prompt", value="Caller states a need"
                        ),
                        description="Main path",
                    )
                ],
            ),
            "route": AgentNode(
                id="route",
                state_prompt="",
                node_type=NodeType.LOGIC,
                transitions=[
                    Transition(
                        target_node_id="vip",
                        condition=TransitionCondition(
                            type="equation",
                            value="tier == gold OR tier == platinum",
                            logical_operator="or",
                            equations=[
                                EquationClause(left="tier", operator="==", right="gold"),
                                EquationClause(left="tier", operator="==", right="platinum"),
                            ],
                        ),
                    ),
                    Transition(
                        target_node_id="greeting",
                        condition=TransitionCondition(type="always", value="Else"),
                    ),
                ],
            ),
            "vip": AgentNode(
                id="vip", state_prompt="Offer the VIP line.", node_type=NodeType.CONVERSATION
            ),
            "operator": AgentNode(
                id="operator",
                state_prompt="Transfer to a human.",
                node_type=NodeType.CONVERSATION,
                global_node_setting=GlobalNodeSetting(
                    condition="Caller asks for a human",
                    go_back_conditions=[
                        GoBackCondition(
                            id="gb-1",
                            condition=TransitionCondition(
                                type="llm_prompt", value="Caller changes their mind"
                            ),
                        )
                    ],
                ),
            ),
        },
        entry_node_id="greeting",
        source_type="retell",
        source_metadata={"general_prompt": "You are Acme support."},
        snippets={"sign_off": "Thanks for calling Acme."},
    )


EXPECTED = (
    TEMPLATE_NOTE
    + """

=== GENERAL PROMPT [general_prompt] ===
You are Acme support.

=== SNIPPETS ===
[snippet sign_off]
Thanks for calling Acme.

=== NODE greeting (conversation, entry) [node greeting] ===
Name: Greeting
Prompt:
Greet {{caller_name}}.
{%sign_off%}
Edges, evaluated in order:
  [edge edge-1] -> route (llm_prompt)
    condition: Caller states a need
    description: Main path

=== NODE route (logic) [node route] ===
Edges, evaluated in order:
  [edge route__vip__0] -> vip (equation)
    equations: tier == gold OR tier == platinum
  [edge route__greeting__0] -> greeting (always)
    condition: Else

=== NODE vip (conversation) [node vip] ===
Prompt:
Offer the VIP line.

=== NODE operator (conversation) [node operator] ===
Prompt:
Transfer to a human.
Global node, entered from any conversation node when:
  [global_entry operator] Caller asks for a human
Returns to the originating node when:
  [go_back gb-1] Caller changes their mind
"""
)


class TestFormatGraphForDiagnosis:
    def test_snapshot(self):
        assert format_graph_for_diagnosis(_graph()) == EXPECTED

    def test_prompts_are_raw_not_rendered(self):
        formatted = format_graph_for_diagnosis(_graph())
        assert "{{caller_name}}" in formatted
        assert "{%sign_off%}" in formatted


class TestFormatGraphOrLogic:
    def test_or_equations_joined_with_or(self):
        formatted = _graph().format_graph()
        assert "-> vip: tier == gold OR tier == platinum" in formatted


class TestClassifyDynamicVariables:
    def test_identical_in_every_call_is_static_else_generated(self):
        calls: list[Mapping[str, Any]] = [
            {"company": "Acme", "caller_name": "Alice", "tier": "gold"},
            {"company": "Acme", "caller_name": "Bob"},
        ]
        assert classify_dynamic_variables(calls) == {
            "caller_name": "generated",
            "company": "static",
            "tier": "generated",
        }

    def test_no_calls_is_empty(self):
        assert classify_dynamic_variables([]) == {}


class TestFormatDynamicVariables:
    def test_section_lists_each_variable_with_label_origin_and_value(self):
        context = DynamicVariableContext.for_call(
            {"caller_name": "Alice", "company": "Acme"},
            [
                {"caller_name": "Alice", "company": "Acme"},
                {"caller_name": "Bob", "company": "Acme"},
            ],
        )
        text = format_graph_for_diagnosis(_graph(), context)
        section = text[
            text.index("=== DYNAMIC VARIABLES (supplied by the caller at runtime) ===") :
        ]
        assert "can't be changed by a fix" in section
        assert "[dynamic_variable caller_name] (generated)\nAlice" in section
        assert "[dynamic_variable company] (static)\nAcme" in section

    def test_long_values_are_truncated(self):
        value = "x" * (MAX_VARIABLE_CHARS + 50)
        text = format_graph_for_diagnosis(
            _graph(), DynamicVariableContext(values={"context": value})
        )
        assert "x" * MAX_VARIABLE_CHARS in text
        assert "x" * (MAX_VARIABLE_CHARS + 1) not in text
        assert "truncated: 50 more characters" in text

    def test_no_section_without_variables(self):
        assert "DYNAMIC VARIABLES" not in format_graph_for_diagnosis(_graph())
        assert "DYNAMIC VARIABLES" not in format_graph_for_diagnosis(
            _graph(), DynamicVariableContext(values={})
        )
