"""`search_runbooks`: the runbook sections closest in meaning to the agent's question.

The question is embedded with the same model as the stored sections, then pgvector
ranks the sections by cosine distance. Rows made by another model are left out:
their vectors live in a different space.
"""

from typing import Annotated

from pydantic import BaseModel, Field

from mcp_observability.db import Database, read, vector_literal
from mcp_observability.embeddings import Embedder
from mcp_observability.errors import ToolCallError
from mcp_observability.toolkit import ToolFn, ToolOutput

MAX_TEXT = 2000

Query = Annotated[
    str,
    Field(
        min_length=3,
        max_length=300,
        pattern=r"^[^\x00-\x1f\x7f]*$",
        description="What you want to know, in words: symptoms, a suspected failure, a question.",
    ),
]
Limit = Annotated[int, Field(ge=1, le=5, description="How many sections to return, best first.")]

SEARCH = """
SELECT runbook, title, section, content, 1 - (embedding <=> %(query)s::vector) AS score
FROM runbook_chunks
WHERE model = %(model)s
ORDER BY embedding <=> %(query)s::vector
LIMIT %(limit)s
"""


class RunbookHit(BaseModel):
    runbook: str  # the failure category the runbook covers
    title: str
    section: str
    # Cosine similarity, -1 to 1: higher is closer. Compare hits with each other; the
    # absolute value depends on the embedding model.
    score: float
    text: str


class RunbookSearchResult(ToolOutput):
    items_field = "hits"

    query: str
    model: str
    hits: list[RunbookHit]


def make_search_runbooks(database: Database, embedder: Embedder) -> ToolFn:
    async def search_runbooks(query: Query, limit: Limit = 3) -> RunbookSearchResult:
        """Search the team's runbooks, one per failure category, for the sections that
        best match `query`. Each runbook covers symptoms, how to confirm the failure
        with these tools, how to tell it apart from similar ones, which node to name as
        the root cause, mitigation and when to escalate. Runbooks are guidance, not
        evidence: a diagnosis cites the metrics, logs and traces that confirm it."""
        vector = await embedder.embed_query(query)
        rows = await read(
            database,
            SEARCH,
            {"query": vector_literal(vector), "model": embedder.model, "limit": limit},
            what="the runbook index",
        )
        if not rows:
            raise ToolCallError(
                f"the runbook index has nothing embedded with {embedder.model}; "
                "run make index-runbooks"
            )
        return RunbookSearchResult(
            query=query,
            model=embedder.model,
            hits=[
                RunbookHit(
                    runbook=row[0],
                    title=row[1],
                    section=row[2],
                    score=round(float(row[4]), 3),
                    text=row[3][:MAX_TEXT],
                )
                for row in rows
            ],
        )

    return search_runbooks
