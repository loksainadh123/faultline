# 0010. Runbook search: pgvector in the existing Postgres, Gemini embeddings with a hashing fallback

- Status: Accepted
- Date: 2026-12-14

## Context

The agent should be able to look up how a kind of failure is confirmed and
told apart from similar ones, the way an on-call engineer opens a runbook.
That is retrieval over ten runbooks, one per failure category, each with the
same seven sections: 70 sections in all. The spec asks for pgvector. The
default LLM provider is Gemini on the free tier, which also offers
embeddings, but the stack must still work with no API key: in CI, and for
anyone who clones the repo. And the eval harness (Phase 6) has to know which
embedder produced a given result.

## Decision

- **pgvector in the Postgres the stack already runs.** One table,
  `runbook_chunks`, in the `faultline` database, holds one row per section
  per model. The image is `pgvector/pgvector` (Postgres 17 with the extension
  installed). The extension is enabled by `make up-agent` as the superuser.
- **One section is one chunk.** The runbooks are written so each section
  stands alone (Symptoms, How to confirm, Telling it apart…). A section's
  text starts with the runbook's title, so a hit says which failure it is
  about.
- **Two embedders behind one interface, and every row says which one made
  it.**
  - Gemini `gemini-embedding-2` at 768 dimensions, when `GEMINI_API_KEY` is
    set. It takes no task type parameter, so the query and the document get
    the text prefixes from Google's documentation (`task: search result |
    query: …` and `title: … | text: …`). A client-side limiter (30 requests a
    minute by default) and retries that honor `Retry-After` handle 429s.
  - A hashing embedder, with no key and no network: words and word pairs
    hashed into 768 signed buckets. It is a keyword match with a vector
    shape, not a semantic model.

  The `model` column ("gemini-embedding-2/768", "hashing-v1/768") is part of
  the primary key, and a search reads only rows from its own embedder.
  Vectors from different models can't be compared.
- **Exact search, no vector index.** The query orders by cosine distance
  (`<=>`) over at most 70 rows per model. An HNSW or IVFFlat index would make
  results approximate for no measurable gain at this size.
- **Indexing is a one-shot job with its own role.** `make index-runbooks`
  runs the `runbook-indexer` container. It re-embeds only the sections whose
  SHA-256 changed and deletes sections that no longer exist. All changes go
  in one transaction. `runbook_indexer` can change rows of `runbook_chunks`
  and do nothing else; the MCP server reads the table as `mcp_reader`.
- **`search_runbooks` returns guidance, not evidence.** Its description says
  so: a runbook says what to look for, and the metrics, logs and traces say
  what happened.

## Consequences

- Measured on the live stack with ten questions written before measuring,
  one per category (`scripts/check_mcp_tools.py`):
  - Gemini put the right runbook first for 9 of 10 and in the top 3 for 9 of
    10. The miss was a config_error question, answered with dependency_latency.
  - Hashing put the right runbook first for 6 of 10 and in the top 3 for 7
    of 10, locally and in CI.

  The fallback keeps the stack and CI working without a key. It is not good
  enough to rely on in an eval, and every result records which model
  produced it.
- **These scores flatter the system.** The same author wrote the runbooks,
  the scenarios and the ten questions, so the vocabulary overlaps more than
  it would with real incidents. Ten questions is also too few to tell a
  small difference from noise. Phase 6 compares variants on the scenarios'
  ground truth, which is the measurement that counts.
- Gemini's free-tier rate limits for embeddings are not published (Google's
  documentation points to the AI Studio console). In the tool server the
  embedder tries twice. A long rate-limit wait is reported to the agent as
  an error with the delay, not waited out inside the 10 s tool timeout.
- A search took about 425 ms with Gemini, measured live. Building the whole
  index takes one batch request. A re-run with nothing changed embedded 0
  sections in 2.7 s.
- Changing a runbook needs `make index-runbooks`; `make up-agent` runs it.

## Alternatives considered

- **A dedicated vector database** (Qdrant, Chroma). Another container to run
  and fit in the memory budget, for 70 rows per model that Postgres already
  holds.
- **A local embedding model** (sentence-transformers). Probably better than
  hashing without a key, but it needs PyTorch, a heavy dependency for a
  container capped at 96 MiB. It was not tried here.
  Ollama is optional by the project's rules, so it can't be the default
  either.
- **Embedding at server startup instead of a separate job.** It would
  re-embed on every restart and spend the free-tier quota, and the server's
  database role would need write access.
- **Whole runbooks as chunks.** Fewer rows, but a hit would return a whole
  runbook (about 350 words) when the agent needs one section, and every
  section's vector would be diluted by the others.
