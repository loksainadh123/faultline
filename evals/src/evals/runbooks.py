"""Runbook search in replay mode (ADR 0015).

`search_runbooks` reads nothing from the running stack: it embeds the question and ranks
the runbook sections, which are files in this repository, by cosine similarity. So a
replay can answer a question the recording never held by doing the same ranking over a
snapshot of the index, instead of returning a miss.

Two committed files make that reproducible without the stack:

* the index: each section's place, the hash of its text and its vector;
* the query cache: the vector of every question embedded so far. A cached question needs
  no key and no network; a new one costs one embedding request and then joins the cache.

Vectors are kept as pgvector keeps them, 32-bit floats, so the ranking and the rounded
scores come out as the live tool's do.
"""

import base64
import json
import math
import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from mcp_observability.embeddings import Embedder
from mcp_observability.errors import ToolCallError
from mcp_observability.redaction import redact
from mcp_observability.runbook_search import MAX_TEXT, Limit, Query, RunbookHit, RunbookSearchResult
from mcp_observability.runbooks import Chunk
from mcp_observability.toolkit import fit_to_size
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from evals.fixture import RecordedCall
from evals.variants import RUNBOOK_TOOL

# The server's default result cap (MAX_RESULT_BYTES, unset in docker-compose.yml).
MAX_RESULT_BYTES = 16_384
# The most hits the tool may return; a cached ranking of this many serves any limit.
MAX_LIMIT = 5

_QUERY: TypeAdapter[str] = TypeAdapter(Query)
_LIMIT: TypeAdapter[int] = TypeAdapter(Limit)


class RunbookIndexError(Exception):
    """The snapshot can't stand in for the live index: stale, or from another model."""


class EmbeddingFailedError(Exception):
    """A new question could not be embedded (a spent quota, an outage): the replay run
    would measure the embedding API, not the agent, so the session stops."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IndexedSection(_Strict):
    runbook: str
    section: str
    # Chunk.sha of the text that was embedded: a changed runbook no longer matches.
    sha: str
    vector: str  # base64 of little-endian float32s


class RunbookIndex(_Strict):
    version: Literal[1] = 1
    model: str
    sections: list[IndexedSection]


class QueryCache(_Strict):
    version: Literal[1] = 1
    model: str
    # Question text -> base64 float32 vector.
    vectors: dict[str, str]


def pack(vector: Sequence[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode()


def unpack(text: str) -> list[float]:
    data = base64.b64decode(text)
    return list(struct.unpack(f"<{len(data) // 4}f", data))


def build_index(
    chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]], model: str
) -> RunbookIndex:
    if len(chunks) != len(vectors):
        raise ValueError(f"{len(vectors)} vectors for {len(chunks)} runbook sections")
    return RunbookIndex(
        model=model,
        sections=[
            IndexedSection(runbook=c.runbook, section=c.section, sha=c.sha, vector=pack(v))
            for c, v in zip(chunks, vectors, strict=True)
        ],
    )


def stale_sections(index: RunbookIndex, chunks: Sequence[Chunk]) -> list[str]:
    """Sections that differ between the snapshot and runbooks/*.md, as runbook/section."""
    indexed = {(s.runbook, s.section): s.sha for s in index.sections}
    current = {(c.runbook, c.section): c.sha for c in chunks}
    return sorted(
        f"{runbook}/{section}"
        for runbook, section in indexed.keys() | current.keys()
        if indexed.get((runbook, section)) != current.get((runbook, section))
    )


def load_index(path: Path) -> RunbookIndex:
    return RunbookIndex.model_validate_json(path.read_text())


def load_cache(path: Path, model: str) -> QueryCache:
    """The cache at `path`, or an empty one when there is none yet."""
    if not path.exists():
        return QueryCache(model=model, vectors={})
    return QueryCache.model_validate_json(path.read_text())


def _save(model: BaseModel, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(model.model_dump_json(indent=1) + "\n")


def save_index(index: RunbookIndex, path: Path) -> None:
    _save(index, path)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norms = math.sqrt(math.fsum(x * x for x in a)) * math.sqrt(math.fsum(y * y for y in b))
    return dot / norms if norms else 0.0


class RunbookSearch:
    """Answers `search_runbooks` from the snapshot, in the live tool's exact format."""

    def __init__(
        self,
        index: RunbookIndex,
        chunks: Sequence[Chunk],
        cache: QueryCache,
        cache_path: Path | None,
        embedder: Embedder | None,
    ) -> None:
        if stale := stale_sections(index, chunks):
            raise RunbookIndexError(
                f"the runbook index snapshot is stale ({', '.join(stale)}); "
                "rebuild it with make eval-index-runbooks"
            )
        models = {index.model, cache.model} | ({embedder.model} if embedder else set())
        if len(models) > 1:
            raise RunbookIndexError(f"index, query cache and embedder disagree: {sorted(models)}")
        self._model = index.model
        by_place = {(c.runbook, c.section): c for c in chunks}
        self._sections = [
            (by_place[(s.runbook, s.section)], unpack(s.vector)) for s in index.sections
        ]
        self._vectors = dict(cache.vectors)
        self._cache_path = cache_path
        self._embedder = embedder
        # Questions embedded during this session; the cache is written only if there are any.
        self.embedded = 0

    async def answer(self, arguments: Mapping[str, Any], tool_call_id: str) -> str | None:
        """The tool's result as the agent would have read it live, or None when it can't be
        worked out here: arguments the server would refuse, or a new question with no
        embedder to turn it into a vector."""
        if set(arguments) - {"query", "limit"}:
            return None
        try:
            query = _QUERY.validate_python(arguments.get("query"))
            limit = _LIMIT.validate_python(arguments.get("limit", 3))
        except ValidationError:
            return None
        vector = await self._vector(query)
        if vector is None:
            return None
        ranked = sorted(
            ((cosine(v, vector), chunk) for chunk, v in self._sections),
            key=lambda pair: pair[0],
            reverse=True,
        )[:limit]
        output = RunbookSearchResult(
            query=query,
            model=self._model,
            hits=[
                RunbookHit(
                    runbook=chunk.runbook,
                    title=chunk.title,
                    section=chunk.section,
                    score=round(score, 3),
                    text=chunk.text[:MAX_TEXT],
                )
                for score, chunk in ranked
            ],
        )
        # What the server's `register` wrapper does to every result, in the same order.
        clean = RunbookSearchResult.model_validate(redact(output.model_dump(mode="json")))
        clean.tool_call_id = tool_call_id
        try:
            clean = RunbookSearchResult.model_validate(fit_to_size(clean, MAX_RESULT_BYTES))
        except ToolCallError:
            return None
        # As the agent's MCP client renders structured content (incident_agent.tools).
        return json.dumps(clean.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))

    async def _vector(self, query: str) -> list[float] | None:
        if query in self._vectors:
            return unpack(self._vectors[query])
        if self._embedder is None:
            return None
        try:
            vector = await self._embedder.embed_query(query)
        except ToolCallError as exc:
            raise EmbeddingFailedError(str(exc)) from exc
        self._vectors[query] = pack(vector)
        self.embedded += 1
        # Round-trip through float32, so this run ranks exactly as a later cached one will.
        return unpack(self._vectors[query])

    def save_cache(self) -> None:
        if self.embedded and self._cache_path is not None:
            vectors = dict(sorted(self._vectors.items()))
            _save(QueryCache(model=self._model, vectors=vectors), self._cache_path)


@dataclass
class Agreement:
    """How closely the snapshot reproduces the runbook searches recorded live."""

    calls: int = 0
    # The same sections in the same order.
    same_order: int = 0
    # Byte for byte the recorded result, given the recorded tool_call_id.
    same_content: int = 0
    max_score_difference: float = 0.0
    differing: list[str] = field(default_factory=list)


async def compare_with_recordings(
    search: RunbookSearch, calls: Iterable[RecordedCall]
) -> Agreement:
    agreement = Agreement()
    for call in calls:
        if call.tool != RUNBOOK_TOOL or call.is_error:
            continue
        agreement.calls += 1
        recorded = json.loads(call.content)
        computed_text = await search.answer(call.arguments, recorded["tool_call_id"])
        label = json.dumps(call.arguments, sort_keys=True)
        if computed_text is None:
            agreement.differing.append(f"{label}: could not be worked out")
            continue
        computed = json.loads(computed_text)
        places = [[(h["runbook"], h["section"]) for h in r["hits"]] for r in (recorded, computed)]
        if places[0] == places[1]:
            agreement.same_order += 1
            for a, b in zip(recorded["hits"], computed["hits"], strict=True):
                difference = abs(a["score"] - b["score"])
                agreement.max_score_difference = max(agreement.max_score_difference, difference)
        else:
            agreement.differing.append(f"{label}: recorded {places[0]}, computed {places[1]}")
        if computed_text == call.content:
            agreement.same_content += 1
    return agreement
