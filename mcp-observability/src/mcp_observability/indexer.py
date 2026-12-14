"""The runbook indexer: a one-shot job (`make index-runbooks`) that embeds every
runbook section into runbook_chunks, where search_runbooks finds them.

It connects as runbook_indexer, the only role that may write the table. Running it
again is cheap and safe: sections whose text didn't change aren't sent to the
embedding API again, sections that no longer exist are deleted, and all writes are
one transaction, so a search never sees a half-written index.
"""

import asyncio
import logging
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import psycopg

from mcp_observability.config import Settings
from mcp_observability.db import Database, vector_literal
from mcp_observability.embeddings import Embedder, make_embedder
from mcp_observability.errors import ToolCallError
from mcp_observability.logging_setup import configure_logging
from mcp_observability.redaction import redact_text
from mcp_observability.runbooks import Chunk, load

log = logging.getLogger("mcp_observability.indexer")

UPSERT = """
INSERT INTO runbook_chunks (model, runbook, section, title, content, content_sha, embedding)
VALUES (%(model)s, %(runbook)s, %(section)s, %(title)s, %(content)s, %(sha)s, %(embedding)s)
ON CONFLICT (model, runbook, section) DO UPDATE SET
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    content_sha = EXCLUDED.content_sha,
    embedding = EXCLUDED.embedding,
    indexed_at = now()
"""
DELETE = "DELETE FROM runbook_chunks WHERE model = %s AND runbook = %s AND section = %s"


@dataclass(frozen=True)
class IndexReport:
    model: str
    sections: int
    embedded: int
    unchanged: int
    deleted: int


async def index(database: Database, embedder: Embedder, chunks: list[Chunk]) -> IndexReport:
    async with await psycopg.AsyncConnection.connect(
        host=database.host,
        port=database.port,
        dbname=database.name,
        user=database.user,
        password=database.password,
        connect_timeout=5,
        application_name="runbook-indexer",
        autocommit=True,
    ) as conn:
        cursor = await conn.execute(
            "SELECT runbook, section, content_sha FROM runbook_chunks WHERE model = %s",
            (embedder.model,),
        )
        stored = {(row[0], row[1]): row[2] for row in await cursor.fetchall()}
        changed = [c for c in chunks if stored.get((c.runbook, c.section)) != c.sha]
        stale = sorted(set(stored) - {(c.runbook, c.section) for c in chunks})
        # Embed before the transaction opens: API calls, and rate-limit waits, can take
        # a while, and an open transaction would hold its locks all that time.
        vectors = await embedder.embed_documents(changed)
        async with conn.transaction():
            for chunk, vector in zip(changed, vectors, strict=True):
                await conn.execute(
                    UPSERT,
                    {
                        "model": embedder.model,
                        "runbook": chunk.runbook,
                        "section": chunk.section,
                        "title": chunk.title,
                        "content": chunk.text,
                        "sha": chunk.sha,
                        "embedding": vector_literal(vector),
                    },
                )
            for runbook, section in stale:
                await conn.execute(DELETE, (embedder.model, runbook, section))
    return IndexReport(
        model=embedder.model,
        sections=len(chunks),
        embedded=len(changed),
        unchanged=len(chunks) - len(changed),
        deleted=len(stale),
    )


def main() -> int:
    configure_logging()
    settings = Settings.from_env()
    embedder = make_embedder(
        settings.embedding_provider,
        settings.gemini_api_key,
        requests_per_minute=settings.gemini_requests_per_minute,
        timeout_s=30,
        # A one-shot job can afford to wait out a rate limit; a tool call can't.
        max_attempts=6,
        max_wait_s=300,
    )
    database = Database(
        settings.db_host, settings.db_port, settings.db_name, settings.db_user, settings.db_password
    )
    try:
        chunks = load(Path(settings.runbooks_dir))
        report = asyncio.run(index(database, embedder, chunks))
    except (ValueError, ToolCallError, psycopg.Error) as exc:
        log.error("runbook indexing failed", extra={"error": redact_text(str(exc))})
        return 1
    log.info("runbooks indexed", extra=asdict(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
