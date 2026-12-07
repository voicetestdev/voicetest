import io
import zipfile

import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.guideline import GuidelineRecord
from voicetest.models.guideline import GuidelineScope
from voicetest.rsi.skill import GUIDELINES_FILE
from voicetest.rsi.skill import NO_GUIDELINES
from voicetest.rsi.skill import NOTES_FILE
from voicetest.rsi.skill import SKILL_FILE
from voicetest.rsi.skill import format_guidelines
from voicetest.rsi.skill import render_skill
from voicetest.rsi.skill import scope_matches
from voicetest.rsi.skill import skill_hash
from voicetest.rsi.skill import skill_name
from voicetest.rsi.skill import skill_zip


GRAPH = AgentGraph.model_validate(
    {
        "source_type": "retell",
        "entry_node_id": "main",
        "nodes": {
            "main": {"id": "main", "state_prompt": "Greet.", "node_type": "conversation"},
            "help": {
                "id": "help",
                "state_prompt": "Help.",
                "node_type": "conversation",
                "global_node_setting": {"condition": "Caller asks for help"},
            },
            "end": {"id": "end", "state_prompt": "Bye.", "node_type": "end"},
        },
    }
)

METRICS = MetricsConfig(global_metrics=[GlobalMetric(name="Politeness", criteria="Is polite")])

NODE_ANCHOR = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")


def _guideline(gid, status="active", scope=None, cue="cue", action="action", **extra):
    return GuidelineRecord.model_validate(
        {
            "id": gid,
            "agent_id": "a",
            "kind": extra.pop("kind", "fix_pattern"),
            "scope": scope or {"type": "agent"},
            "cue": cue,
            "action": action,
            "status": status,
            "evidence": [{"id": "e", "finding_id": "f1", "fix_attempt_id": "t1"}],
            **extra,
        }
    )


def _frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n")
    block = text.split("---\n")[1]
    return dict(line.split(": ", 1) for line in block.strip().splitlines())


class TestSkillName:
    @pytest.mark.parametrize(
        ("agent_name", "expected"),
        [
            ("Test Agent", "improve-test-agent"),
            ("  Dental -- Clinic!! ", "improve-dental-clinic"),
            ("***", "improve-agent"),
        ],
    )
    def test_is_lowercase_hyphenated(self, agent_name, expected):
        assert skill_name(agent_name) == expected

    def test_is_at_most_64_characters(self):
        name = skill_name("x" * 100)

        assert len(name) <= 64
        assert not name.endswith("-")


class TestRenderSkill:
    def test_skill_md_has_agent_skills_frontmatter_and_summary(self):
        files = render_skill("Clinic Bot", GRAPH, METRICS, [], "")

        assert set(files) == {SKILL_FILE, GUIDELINES_FILE, NOTES_FILE}
        meta = _frontmatter(files[SKILL_FILE])
        assert meta["name"] == "improve-clinic-bot"
        assert "Clinic Bot" in meta["description"]
        skill = files[SKILL_FILE]
        assert "- Platform: retell" in skill
        assert "- Nodes: 3" in skill
        assert "`help`" in skill
        assert "Politeness" in skill
        assert "references/guidelines.md" in skill
        assert "dynamic_variable" in skill

    def test_only_active_guidelines_are_rendered_grouped_by_scope(self):
        guidelines = [
            _guideline("g-node", scope={"type": "anchor", "anchor": NODE_ANCHOR}, cue="node cue"),
            _guideline("g-proposed", status="proposed", cue="proposed cue"),
            _guideline("g-retired", status="retired", cue="retired cue"),
            _guideline(
                "g-metric",
                scope={"type": "metric", "metric_key": "k", "metric": "Offers refund"},
                cue="metric cue",
                kind="judge_caution",
                metric_wording="Better wording",
            ),
            _guideline("g-agent", cue="agent cue"),
        ]

        text = render_skill("A", GRAPH, None, guidelines, "")[GUIDELINES_FILE]

        assert "proposed cue" not in text
        assert "retired cue" not in text
        positions = [
            text.index(h)
            for h in ("## Whole agent", "## Metric: metric Offers refund", "## Anchor: node main")
        ]
        assert positions == sorted(positions)
        assert "Better wording" in text
        assert "finding `f1` (attempt `t1`)" in text

    def test_notes_are_kept_verbatim(self):
        files = render_skill("A", GRAPH, None, [], "Ask Dana before editing the end node.")

        assert "Ask Dana before editing the end node." in files[NOTES_FILE]

    def test_hash_changes_with_content(self):
        first = render_skill("A", GRAPH, None, [], "")
        same = render_skill("A", GRAPH, None, [_guideline("g", status="proposed")], "")
        changed = render_skill("A", GRAPH, None, [_guideline("g")], "")

        assert skill_hash(first) == skill_hash(same)
        assert skill_hash(first) != skill_hash(changed)


class TestSkillZip:
    def test_holds_one_directory_named_after_the_skill(self):
        files = render_skill("Clinic Bot", GRAPH, None, [], "notes")

        archive = zipfile.ZipFile(io.BytesIO(skill_zip("improve-clinic-bot", files)))

        assert sorted(archive.namelist()) == [
            "improve-clinic-bot/SKILL.md",
            "improve-clinic-bot/references/guidelines.md",
            "improve-clinic-bot/references/notes.md",
        ]
        skill = archive.read("improve-clinic-bot/SKILL.md").decode()
        assert _frontmatter(skill)["name"] == "improve-clinic-bot"


class TestScopeMatches:
    def test_agent_scope_always_matches(self):
        assert scope_matches(GuidelineScope(type="agent"))

    def test_metric_scope_matches_its_key(self):
        scope = GuidelineScope(type="metric", metric_key="k1")

        assert scope_matches(scope, metric_keys=["k1"])
        assert not scope_matches(scope, metric_keys=["k2"])

    def test_anchor_scope_matches_anchors_or_visited_nodes(self):
        scope = GuidelineScope(type="anchor", anchor=NODE_ANCHOR)
        edge = Anchor(kind=AnchorKind.EDGE_CONDITION, edge_id="e1", node_id="main")

        assert scope_matches(scope, anchors=[NODE_ANCHOR])
        assert scope_matches(scope, anchors=[edge])
        assert scope_matches(scope, node_ids=["end", "main"])
        assert not scope_matches(scope, node_ids=["end"])
        assert not scope_matches(scope, metric_keys=["k1"])


class TestFormatGuidelines:
    def test_lists_scope_cue_and_action(self):
        text = format_guidelines([_guideline("g", cue="When X", action="check Y")])

        assert text == "- [agent] When: When X Do: check Y"

    def test_none(self):
        assert format_guidelines([]) == NO_GUIDELINES
