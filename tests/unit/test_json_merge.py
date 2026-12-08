import json

from voicetest.util.json_merge import dumps_like
from voicetest.util.json_merge import three_way_merge


class TestThreeWayMerge:
    def test_unchanged_export_leaves_original_untouched(self):
        original = {"a": 1, "unknown": {"x": True}}
        export = {"a": 1}

        assert three_way_merge(original, export, dict(export)) == original

    def test_changed_value_is_applied_and_unknown_keys_kept(self):
        original = {"prompt": "old", "temperature": 0.2}

        merged = three_way_merge(original, {"prompt": "old"}, {"prompt": "new"})

        assert merged == {"prompt": "new", "temperature": 0.2}

    def test_key_dropped_by_new_export_is_removed(self):
        original = {"begin_message": "hi", "extra": 1}

        merged = three_way_merge(original, {"begin_message": "hi"}, {})

        assert merged == {"extra": 1}

    def test_lossy_export_of_untouched_value_does_not_overwrite(self):
        original = {"tools": [{"name": "t", "url": "https://x", "description": "d"}], "p": "a"}
        base = {"tools": [{"name": "t", "description": "d"}], "p": "a"}
        new = {"tools": [{"name": "t", "description": "d"}], "p": "b"}

        merged = three_way_merge(original, base, new)

        assert merged["tools"] == original["tools"]
        assert merged["p"] == "b"

    def test_list_items_matched_by_id_keep_their_extra_fields(self):
        original = {
            "nodes": [
                {"id": "a", "text": "A", "display_position": {"x": 1}},
                {"id": "b", "text": "B", "display_position": {"x": 2}},
            ]
        }
        base = {"nodes": [{"id": "b", "text": "B"}, {"id": "a", "text": "A"}]}
        new = {"nodes": [{"id": "b", "text": "B2"}, {"id": "a", "text": "A"}]}

        merged = three_way_merge(original, base, new)

        assert merged["nodes"] == [
            {"id": "a", "text": "A", "display_position": {"x": 1}},
            {"id": "b", "text": "B2", "display_position": {"x": 2}},
        ]

    def test_list_items_added_and_removed(self):
        original = {"nodes": [{"id": "a", "keep": 1}, {"id": "b"}, {"id": "c"}]}
        base = {"nodes": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}
        new = {"nodes": [{"id": "a"}, {"id": "new"}, {"id": "c"}]}

        merged = three_way_merge(original, base, new)

        assert merged["nodes"] == [{"id": "a", "keep": 1}, {"id": "new"}, {"id": "c"}]

    def test_items_only_the_exporter_generates_are_not_added(self):
        original = {"nodes": [{"id": "a", "text": "A"}]}
        base = {"nodes": [{"id": "a", "text": "A"}, {"id": "synth_end"}]}
        new = {"nodes": [{"id": "a", "text": "A2"}, {"id": "synth_end"}]}

        assert three_way_merge(original, base, new) == {"nodes": [{"id": "a", "text": "A2"}]}

    def test_original_wrapper_is_kept_when_export_is_bare(self):
        original = {"agent_name": "A", "retellLlmData": {"general_prompt": "old", "kb": [1]}}

        merged = three_way_merge(original, {"general_prompt": "old"}, {"general_prompt": "new"})

        assert merged == {"agent_name": "A", "retellLlmData": {"general_prompt": "new", "kb": [1]}}

    def test_bare_original_stays_bare_when_export_is_wrapped(self):
        original = {"nodes": [], "global_prompt": "old", "model_choice": {"model": "m"}}
        base = {"agent_id": "", "conversationFlow": {"nodes": [], "global_prompt": "old"}}
        new = {"agent_id": "", "conversationFlow": {"nodes": [], "global_prompt": "new"}}

        merged = three_way_merge(original, base, new)

        assert merged == {"nodes": [], "global_prompt": "new", "model_choice": {"model": "m"}}


class TestDumpsLike:
    def test_keeps_indent_and_trailing_newline(self):
        original = json.dumps({"a": 1}, indent=4).encode() + b"\n"

        assert dumps_like({"a": 2}, original) == b'{\n    "a": 2\n}\n'

    def test_keeps_compact_layout(self):
        assert dumps_like({"a": [1, 2]}, b'{"a":[1]}') == b'{"a":[1,2]}'

    def test_keeps_non_ascii_text_readable(self):
        original = json.dumps({"t": "café"}, ensure_ascii=False).encode()

        assert dumps_like({"t": "olé"}, original).decode() == '{"t": "olé"}'
