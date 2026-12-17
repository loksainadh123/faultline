import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from incident_agent.tools import ToolServerError
from mcp_observability.embeddings import HashingEmbedder
from mcp_observability.errors import ToolCallError
from mcp_observability.runbooks import Chunk, parse

from evals import runbooks
from evals.fixture import Fixture
from evals.runbooks import (
    EmbeddingFailedError,
    QueryCache,
    RunbookIndex,
    RunbookIndexError,
    RunbookSearch,
    build_index,
    compare_with_recordings,
    cosine,
    load_cache,
    load_index,
    pack,
    save_index,
    stale_sections,
    unpack,
)
from evals.tools import ReplayTools

from conftest import make_fixture, recorded

CHUNKS = [
    *parse(
        "dependency_down",
        "# Dependency down\n\nA dependency refuses connections.\n\n"
        "## Confirm\n\nredis connection refused in the logs.\n",
    ),
    *parse(
        "consumer_stall",
        "# Consumer stall\n\nConsumer lag grows while the consumer is alive.\n\n"
        "## Confirm\n\nconsumer lag keeps rising, no errors.\n",
    ),
]
HASHING = HashingEmbedder()


class Counting:
    """The hashing embedder, counting its requests; or failing them, like a spent quota."""

    model = HASHING.model

    def __init__(self, fail: bool = False) -> None:
        self.requests = 0
        self.fail = fail

    async def embed_documents(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        return await HASHING.embed_documents(chunks)

    async def embed_query(self, text: str) -> list[float]:
        self.requests += 1
        if self.fail:
            raise ToolCallError("Gemini rejected the request (HTTP 429): quota")
        return await HASHING.embed_query(text)


async def index() -> RunbookIndex:
    return build_index(CHUNKS, await HASHING.embed_documents(CHUNKS), HASHING.model)


async def search(
    embedder: Counting | None = None, cache_path: Path | None = None, **cached: list[float]
) -> RunbookSearch:
    cache = QueryCache(model=HASHING.model, vectors={q: pack(v) for q, v in cached.items()})
    return RunbookSearch(await index(), CHUNKS, cache, cache_path, embedder)


def test_vectors_round_trip_as_float32() -> None:
    assert unpack(pack([0.5, -2.0])) == [0.5, -2.0]
    # 0.1 is not a float32; it comes back as pgvector would store it.
    (stored,) = unpack(pack([0.1]))
    assert stored != 0.1 and abs(stored - 0.1) < 1e-8


def test_cosine() -> None:
    assert cosine([1.0, 0.0], [2.0, 0.0]) == 1.0
    assert cosine([1.0, 0.0], [0.0, 3.0]) == 0.0
    assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


async def test_index_files_and_staleness(tmp_path: Path) -> None:
    built = await index()
    save_index(built, tmp_path / "i" / "index.json")
    assert load_index(tmp_path / "i" / "index.json") == built
    assert stale_sections(built, CHUNKS) == []
    edited = parse("dependency_down", "# Dependency down\n\nSomething else entirely.\n")
    assert stale_sections(built, [*edited, *CHUNKS[2:]]) == [
        "dependency_down/Confirm",
        "dependency_down/Overview",
    ]
    with pytest.raises(ValueError, match="1 vectors for 4"):
        build_index(CHUNKS, [[1.0]], "m")
    assert load_cache(tmp_path / "none.json", "m") == QueryCache(model="m", vectors={})


async def test_a_stale_or_mismatched_snapshot_is_refused() -> None:
    built = await index()
    cache = QueryCache(model=HASHING.model, vectors={})
    with pytest.raises(RunbookIndexError, match="stale"):
        RunbookSearch(built, CHUNKS[:3], cache, None, None)
    with pytest.raises(RunbookIndexError, match="disagree"):
        RunbookSearch(built, CHUNKS, QueryCache(model="other/768", vectors={}), None, None)


async def test_answers_in_the_live_tools_format_best_first() -> None:
    s = await search(Counting())
    text = await s.answer({"query": "redis connection refused", "limit": 2}, "tc_00000000000000ab")
    assert text is not None
    # Compact JSON with the base fields first, as the agent's MCP client renders it.
    assert text.startswith('{"tool_call_id":"tc_00000000000000ab","truncated":false,"query":')
    result = json.loads(text)
    assert result["model"] == HASHING.model and len(result["hits"]) == 2
    top = result["hits"][0]
    assert (top["runbook"], top["section"]) == ("dependency_down", "Confirm")
    assert top["text"] == "Dependency down: Confirm\n\nredis connection refused in the logs."
    assert top["score"] == round(top["score"], 3) and top["score"] >= result["hits"][1]["score"]
    # The tool's default limit is 3.
    default = await s.answer({"query": "redis connection refused"}, "tc_1")
    assert default is not None and len(json.loads(default)["hits"]) == 3


async def test_arguments_the_server_would_refuse_are_not_worked_out() -> None:
    s = await search(Counting())
    assert await s.answer({"query": "redis", "limit": 6}, "tc_1") is None
    assert await s.answer({"query": "ab"}, "tc_1") is None
    assert await s.answer({"query": "redis", "minutes": 5}, "tc_1") is None


async def test_a_new_question_is_embedded_once_then_cached(tmp_path: Path) -> None:
    embedder = Counting()
    cache_path = tmp_path / "queries.json"
    s = await search(embedder, cache_path)
    s.save_cache()
    assert not cache_path.exists()  # nothing new, nothing written
    first = await s.answer({"query": "consumer lag"}, "tc_1")
    again = await s.answer({"query": "consumer lag", "limit": 1}, "tc_2")
    assert first is not None and again is not None
    assert embedder.requests == 1 and s.embedded == 1
    s.save_cache()
    saved = load_cache(cache_path, HASHING.model)
    assert list(saved.vectors) == ["consumer lag"]

    # A later session answers it from the cache alone, with no embedder at all.
    offline = RunbookSearch(await index(), CHUNKS, saved, None, None)
    assert await offline.answer({"query": "consumer lag"}, "tc_1") == first
    assert await offline.answer({"query": "something new"}, "tc_1") is None


async def test_an_embedding_failure_is_not_an_answer() -> None:
    s = await search(Counting(fail=True))
    with pytest.raises(EmbeddingFailedError, match="429"):
        await s.answer({"query": "consumer lag"}, "tc_1")


async def test_a_result_over_the_size_cap_is_cut_or_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = await search(Counting())
    monkeypatch.setattr(runbooks, "MAX_RESULT_BYTES", 300)
    text = await s.answer({"query": "consumer lag", "limit": 5}, "tc_1")
    assert text is not None
    cut = json.loads(text)
    assert cut["truncated"] and len(cut["hits"]) < 4
    monkeypatch.setattr(runbooks, "MAX_RESULT_BYTES", 10)
    assert await s.answer({"query": "consumer lag"}, "tc_1") is None


async def test_compare_with_recordings() -> None:
    s = await search(Counting())
    live = await s.answer({"query": "redis connection refused"}, "tc_00000000000000aa")
    assert live is not None
    reordered = json.loads(live)
    reordered["hits"].reverse()
    agreement = await compare_with_recordings(
        s,
        [
            recorded("search_runbooks", {"query": "redis connection refused"}, live),
            recorded(
                "search_runbooks",
                {"query": "redis connection refused"},
                json.dumps(reordered),
            ),
            recorded("search_runbooks", {"query": "x"}, '{"tool_call_id": "tc_1"}'),
            recorded("search_runbooks", {"query": "redis"}, "boom", is_error=True),
            recorded("search_logs", {}, "lines"),
        ],
    )
    assert (agreement.calls, agreement.same_order, agreement.same_content) == (3, 1, 1)
    assert agreement.max_score_difference == 0.0
    assert "could not be worked out" in agreement.differing[1]
    assert "recorded" in agreement.differing[0]


def runbook_fixture() -> Fixture:
    data = make_fixture().model_dump()
    data["calls"].append(
        recorded("search_runbooks", {"query": "recorded question"}, "as recorded").model_dump()
    )
    return Fixture.model_validate(data)


async def test_replay_prefers_the_recording_then_computes_then_misses() -> None:
    replay = ReplayTools(runbook_fixture(), await search(Counting()))
    assert (await replay.call("search_runbooks", {"query": "recorded question"})).content == (
        "as recorded"
    )
    computed = await replay.call("search_runbooks", {"query": "consumer lag", "limit": 1})
    assert not computed.is_error
    # The result names the id the agent sees, as a live result does.
    assert json.loads(computed.content)["tool_call_id"] == computed.tool_call_id
    refused = await replay.call("search_runbooks", {"query": "ab"})
    assert refused.is_error and "not in the recording" in refused.content
    stats = replay.stats
    assert (stats.exact, stats.computed, len(stats.missed), stats.calls) == (1, 1, 1, 3)
    # Without a snapshot, a new question stays a miss.
    plain = ReplayTools(runbook_fixture())
    assert (await plain.call("search_runbooks", {"query": "consumer lag"})).is_error


async def test_an_embedding_failure_ends_the_run_and_is_remembered() -> None:
    replay = ReplayTools(runbook_fixture(), await search(Counting(fail=True)))
    with pytest.raises(ToolServerError, match="could not embed"):
        await replay.call("search_runbooks", {"query": "consumer lag"})
    assert replay.failure is not None and "429" in replay.failure
