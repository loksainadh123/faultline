"""The runbook indexer, search_runbooks and the two roles, against a real pgvector.

Each test indexes under its own model tag, so tests sharing the container don't see
each other's rows: the same isolation that keeps Gemini and hashing vectors apart.
"""

import logging
import subprocess
import sys

import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer

from mcp_observability import indexer
from mcp_observability.db import Database
from mcp_observability.embeddings import HashingEmbedder
from mcp_observability.errors import ToolCallError
from mcp_observability.indexer import IndexReport, index
from mcp_observability.runbook_search import RunbookSearchResult, make_search_runbooks
from mcp_observability.runbooks import Chunk, load

from conftest import (
    INDEXER_PASSWORD,
    READER_PASSWORD,
    REPO_ROOT,
    connect,
    database,
    run_sql_file,
)

RUNBOOKS = load(REPO_ROOT / "runbooks")


class Tagged(HashingEmbedder):
    """The hashing embedder under another model name."""

    def __init__(self, model: str) -> None:
        self.model = model


def writer(postgres: PostgresContainer) -> Database:
    return database(postgres, "runbook_indexer", INDEXER_PASSWORD)


async def search(postgres: PostgresContainer, model: str, query: str, limit: int = 3) -> list[str]:
    tool = make_search_runbooks(database(postgres), Tagged(model))
    result = await tool(query=query, limit=limit)
    assert isinstance(result, RunbookSearchResult)
    return [hit.runbook for hit in result.hits]


async def test_indexing_twice_embeds_only_what_changed(postgres: PostgresContainer) -> None:
    db = database(postgres, "runbook_indexer", INDEXER_PASSWORD)
    embedder = Tagged("test-rerun")
    count = len(RUNBOOKS)
    assert await index(db, embedder, RUNBOOKS) == IndexReport("test-rerun", count, count, 0, 0)
    assert await index(db, embedder, RUNBOOKS) == IndexReport("test-rerun", count, 0, count, 0)

    edited = Chunk(RUNBOOKS[0].runbook, RUNBOOKS[0].title, RUNBOOKS[0].section, "Rewritten.")
    changed = [edited, *RUNBOOKS[1:-1]]  # one section edited, the last one removed
    report = await index(db, embedder, changed)
    assert report == IndexReport("test-rerun", count - 1, 1, count - 2, 1)
    with connect(postgres, "mcp_reader", READER_PASSWORD) as conn:
        rows = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE content LIKE %s)"
            " FROM runbook_chunks WHERE model = 'test-rerun'",
            ("%Rewritten.",),
        ).fetchone()
    assert rows == (count - 1, 1)


async def test_search_returns_the_closest_sections(postgres: PostgresContainer) -> None:
    await index(writer(postgres), Tagged("test-search"), RUNBOOKS)
    tool = make_search_runbooks(database(postgres), Tagged("test-search"))
    # Shares rare words with one runbook only: this checks the plumbing (embed, store,
    # rank, map rows), not ranking quality, which the live check measures.
    result = await tool(query="dead-lettered to payments.dlq, rejected as malformed", limit=2)
    assert isinstance(result, RunbookSearchResult)
    assert result.model == "test-search"
    assert len(result.hits) == 2
    best = result.hits[0]
    assert (best.runbook, best.title) == ("poison_message", "Poison message")
    assert best.text.startswith(f"Poison message: {best.section}\n\n")
    assert 0 < result.hits[1].score <= best.score <= 1


async def test_search_never_mixes_models(postgres: PostgresContainer) -> None:
    await index(writer(postgres), Tagged("test-model-a"), RUNBOOKS[:3])
    with pytest.raises(ToolCallError, match="nothing embedded with test-model-b"):
        await search(postgres, "test-model-b", "redis down")


async def test_search_errors_are_tool_errors(postgres: PostgresContainer) -> None:
    tool = make_search_runbooks(database(postgres, password=""), HashingEmbedder())
    with pytest.raises(ToolCallError, match="the runbook index is not configured"):
        await tool(query="redis down")
    tool = make_search_runbooks(database(postgres), HashingEmbedder())
    with pytest.raises(ToolCallError, match="no searchable words"):
        await tool(query="the ...")


def test_the_reader_can_read_the_index_but_not_change_it(postgres: PostgresContainer) -> None:
    with connect(postgres, "mcp_reader", READER_PASSWORD) as conn:
        conn.execute("SELECT count(*) FROM runbook_chunks")
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM runbook_chunks")


def test_the_indexer_can_write_only_the_index(postgres: PostgresContainer) -> None:
    with connect(postgres, "runbook_indexer", INDEXER_PASSWORD) as conn:
        for statement in [
            "SELECT count(*) FROM deploys",
            "DROP TABLE runbook_chunks",
            "ALTER TABLE runbook_chunks ADD COLUMN note text",
            "CREATE TABLE notes (x int)",
        ]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        connect(postgres, "runbook_indexer", INDEXER_PASSWORD, dbname="orders")


def test_the_index_setup_is_idempotent_and_needs_a_password(postgres: PostgresContainer) -> None:
    code, output = run_sql_file(
        postgres, "runbook-index.sql", {"RUNBOOK_DB_PASSWORD": INDEXER_PASSWORD}
    )
    assert code == 0, output
    code, output = run_sql_file(postgres, "runbook-index.sql", {})
    assert code != 0
    assert "RUNBOOK_DB_PASSWORD is not set" in output


def test_main_indexes_and_logs_a_report(
    postgres: PostgresContainer, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db = database(postgres, "runbook_indexer", INDEXER_PASSWORD)
    for name, value in {
        "DB_HOST": db.host,
        "DB_PORT": str(db.port),
        "DB_USER": db.user,
        "DB_PASSWORD": db.password,
        "EMBEDDING_PROVIDER": "hashing",
        "RUNBOOKS_DIR": str(REPO_ROOT / "runbooks"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(indexer, "configure_logging", lambda: None)
    with caplog.at_level(logging.INFO, logger="mcp_observability.indexer"):
        assert indexer.main() == 0
    [record] = caplog.records
    assert record.getMessage() == "runbooks indexed"
    assert record.__dict__["model"] == "hashing-v1/768"
    assert record.__dict__["sections"] == len(RUNBOOKS)


@pytest.mark.parametrize(
    ("env", "error"),
    [
        ({"RUNBOOKS_DIR": "/nonexistent"}, "no runbooks"),
        ({"DB_PASSWORD": "wrong"}, "password authentication failed"),
        ({"EMBEDDING_PROVIDER": "gemini", "GEMINI_API_KEY": ""}, "GEMINI_API_KEY is empty"),
    ],
)
def test_main_reports_failures_and_exits_non_zero(
    postgres: PostgresContainer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    env: dict[str, str],
    error: str,
) -> None:
    db = database(postgres, "runbook_indexer", INDEXER_PASSWORD)
    defaults = {
        "DB_HOST": db.host,
        "DB_PORT": str(db.port),
        "DB_USER": db.user,
        "DB_PASSWORD": db.password,
        "EMBEDDING_PROVIDER": "hashing",
        "RUNBOOKS_DIR": str(REPO_ROOT / "runbooks"),
    }
    for name, value in {**defaults, **env}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(indexer, "configure_logging", lambda: None)
    with caplog.at_level(logging.INFO, logger="mcp_observability.indexer"):
        assert indexer.main() == 1
    [record] = caplog.records
    assert record.getMessage() == "runbook indexing failed"
    assert error in record.__dict__["error"]


def test_the_indexer_does_not_load_the_mcp_sdk() -> None:
    # The SDK alone costs about 32 MiB, a third of the job's memory limit; a fresh
    # interpreter shows what importing the indexer really pulls in.
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, mcp_observability.indexer; print(sorted(sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "'mcp'" not in loaded and "'starlette'" not in loaded
