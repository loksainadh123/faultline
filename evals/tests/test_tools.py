from collections.abc import Mapping
from typing import Any

from incident_agent.llm.base import ToolSpec
from incident_agent.tools import ToolOutcome

from evals.fixture import Fixture
from evals.tools import RecordingTools, ReplayTools, Restricted

from conftest import ERROR_RATIO, make_fixture, recorded


class Live:
    """A stand-in for the MCP tools: ids for every call except `unreachable`."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(name, name, {"type": "object"}) for name in ("a", "b", "unreachable")]

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        self.calls.append(name)
        if name == "unreachable":
            return ToolOutcome("", "could not reach the tool server", is_error=True)
        return ToolOutcome(f"tc_{len(self.calls):016x}", f"{name} says hi")


async def test_restricted_offers_and_runs_only_allowed_tools() -> None:
    live = Live()
    only_a = Restricted(live, ["a"])
    assert [t.name for t in await only_a.list_tools()] == ["a"]
    refused = await only_a.call("b", {})
    assert refused.is_error and refused.tool_call_id == "" and "unknown tool" in refused.content
    assert live.calls == []
    assert (await only_a.call("a", {})).content == "a says hi"
    assert len(await Restricted(live, None).list_tools()) == 3
    assert await Restricted(live, []).list_tools() == []


async def test_recording_keeps_tools_and_every_answered_call() -> None:
    recorder = RecordingTools(Live(), source="sweep")
    await recorder.list_tools()
    await recorder.call("a", {"x": 1})
    await recorder.call("unreachable", {})
    assert [t.name for t in recorder.tools] == ["a", "b", "unreachable"]
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert (call.tool, call.arguments, call.content, call.source) == (
        "a",
        {"x": 1},
        "a says hi",
        "sweep",
    )
    assert call.tool_call_id.startswith("tc_")


async def test_replay_answers_an_exact_call_with_schema_defaults_filled_in(
    fixture: Fixture,
) -> None:
    replay = ReplayTools(fixture)
    # Recorded with minutes=15 spelled out; asked with the default left out.
    outcome = await replay.call(
        "query_metrics", {"template": "http_error_ratio", "service": "payment-service"}
    )
    assert outcome.content == ERROR_RATIO and not outcome.is_error
    assert replay.stats.exact == 1 and replay.stats.calls == 1


async def test_replay_falls_back_to_the_closest_window(fixture: Fixture) -> None:
    replay = ReplayTools(fixture)
    args = {"template": "http_error_ratio", "service": "payment-service"}
    assert (
        await replay.call("query_metrics", {**args, "minutes": 45})
    ).content == '{"value": 0.03}'
    assert (await replay.call("query_metrics", {**args, "minutes": 20})).content == ERROR_RATIO
    assert replay.stats.closest == 2 and replay.stats.exact == 0


async def test_replay_reports_a_call_it_has_no_recording_for(fixture: Fixture) -> None:
    replay = ReplayTools(fixture)
    outcome = await replay.call("query_metrics", {"template": "p99_latency", "service": "redis"})
    assert outcome.is_error and "not in the recording" in outcome.content
    # It still gets an id, so the loop's repeated-call guard can stop a model that retries it.
    assert outcome.tool_call_id
    assert len(replay.stats.missed) == 1
    unknown = await replay.call("drop_tables", {})
    assert unknown.is_error and unknown.tool_call_id == ""


async def test_replay_issues_fresh_ids_and_prefers_the_first_recording() -> None:
    fixture = Fixture.model_validate(
        {
            **_minimal(),
            "calls": [
                recorded("get_service_topology", {}, "first"),
                recorded("get_service_topology", {}, "second", source="sweep"),
            ],
        }
    )
    replay = ReplayTools(fixture)
    first = await replay.call("get_service_topology", {})
    again = await replay.call("get_service_topology", {})
    assert first.content == again.content == "first"
    assert first.tool_call_id != again.tool_call_id
    assert [t.name for t in await replay.list_tools()] == ["get_service_topology"]


async def test_a_window_that_cannot_be_compared_is_far(fixture: Fixture) -> None:
    replay = ReplayTools(fixture)
    args = {"template": "http_error_ratio", "service": "payment-service"}
    # "minutes" given as text: neither recording is closer by number; the first one wins.
    outcome = await replay.call("query_metrics", {**args, "minutes": "a while"})
    assert outcome.content == ERROR_RATIO and replay.stats.closest == 1


def _minimal() -> dict[str, Any]:
    data = make_fixture().model_dump()
    data["tools"] = [t for t in data["tools"] if t["name"] == "get_service_topology"]
    return data
