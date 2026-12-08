from textual.app import App
from textual.app import ComposeResult

from voicetest.models.results import TestResult
from voicetest.models.test_case import TestCase
from voicetest.tui.widgets import TestList
from voicetest.tui.widgets import TestListItem


class _ListApp(App[None]):
    def compose(self) -> ComposeResult:
        yield TestList(id="test-list")


def _test_case(name: str) -> TestCase:
    return TestCase(name=name, user_prompt="Hi", metrics=["Greets the user"])


async def test_set_tests_lists_each_test_case():
    app = _ListApp()
    async with app.run_test():
        test_list = app.query_one(TestList)
        test_list.set_tests([_test_case("greeting"), _test_case("farewell")])

        items = list(test_list.query(TestListItem))
        assert [item.test_case.name for item in items] == ["greeting", "farewell"]


async def test_update_result_attaches_result_to_matching_test():
    app = _ListApp()
    async with app.run_test() as pilot:
        test_list = app.query_one(TestList)
        test_list.set_tests([_test_case("greeting"), _test_case("farewell")])
        await pilot.pause()

        result = TestResult(
            test_id="farewell",
            test_name="farewell",
            status="pass",
            transcript=[],
            metric_results=[],
            nodes_visited=[],
            tools_called=[],
            turn_count=0,
            duration_ms=0,
            end_reason="max_turns",
        )
        test_list.update_result(result)

        results = {item.test_case.name: item.result for item in test_list.query(TestListItem)}
        assert results == {"greeting": None, "farewell": result}
