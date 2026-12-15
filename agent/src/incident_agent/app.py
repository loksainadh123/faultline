"""HTTP API and process lifecycle.

Run with: uvicorn --factory incident_agent.app:create_app

POST /alerts is Alertmanager's webhook. GET /incidents and /incidents/{id} show what
the agent did: alerts, every model step and tool call, the diagnosis and its evidence
check. The port is published on 127.0.0.1 only; there is no login (yet).
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from incident_agent.alerts import AlertmanagerPayload
from incident_agent.config import Settings
from incident_agent.llm import make_provider
from incident_agent.llm.base import LLMProvider
from incident_agent.llm.fake import FakeProvider
from incident_agent.logging_setup import configure_logging
from incident_agent.loop import Investigator
from incident_agent.smoke import smoke_script
from incident_agent.store import Store, create_pool
from incident_agent.tools import McpTools
from incident_agent.topology import Topology, load_topology
from incident_agent.worker import Worker

log = logging.getLogger("incident_agent")


@dataclass(frozen=True)
class Investigators:
    """How to build an investigator, and what to record about the model it uses."""

    provider: str
    model: str
    new: Callable[[], Investigator]


def investigators(settings: Settings, topology: Topology) -> Investigators:
    tools = McpTools(settings.mcp_url, timeout_s=settings.tool_timeout_s)

    def build(provider: LLMProvider) -> Investigator:
        return Investigator(
            provider,
            tools,
            topology.nodes,
            settings.budget(),
            apply_verification=settings.apply_verification,
        )

    if settings.llm_provider == "fake":
        # A fresh script per investigation: the fake provider plays its steps once.
        return Investigators("fake", "smoke-script", lambda: build(FakeProvider(smoke_script())))
    # One provider for every investigation, so they share one rate limiter.
    provider = make_provider(
        settings.llm_provider,
        model=settings.llm_model,
        gemini_api_key=settings.gemini_api_key,
        anthropic_api_key=settings.anthropic_api_key,
        ollama_url=settings.ollama_url,
        requests_per_minute=settings.llm_requests_per_minute,
        timeout_s=settings.llm_timeout_s,
        max_output_tokens=settings.llm_max_output_tokens,
    )
    return Investigators(provider.name, provider.model, lambda: build(provider))


def create_app(
    settings: Settings | None = None,
    *,
    investigators_override: Investigators | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    """App factory. Tests pass their own settings and investigators."""
    configure_logging()
    settings = settings or Settings.from_env()
    # Read once at startup: a broken topology file should stop the agent, not an alert.
    topology = load_topology(Path(settings.topology_file))
    chosen = investigators_override or investigators(settings, topology)
    pool = create_pool(settings)
    store = Store(pool)
    worker = Worker(
        store,
        chosen.new,
        provider=chosen.provider,
        model=chosen.model,
        settle_s=settings.settle_s,
        now=now,
    )
    window = timedelta(seconds=settings.group_window_s)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await pool.open(wait=True)
        await store.apply_schema()
        await worker.recover()
        task = asyncio.create_task(worker.run(), name="investigations")
        log.info("agent started", extra={"provider": chosen.provider, "model": chosen.model})
        try:
            yield
        finally:
            await worker.stop()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await pool.close()

    app = FastAPI(title="Faultline incident agent", lifespan=lifespan)
    app.state.worker = worker

    @app.post("/alerts", status_code=202)
    async def receive_alerts(payload: AlertmanagerPayload) -> dict[str, Any]:
        incidents = []
        for alert in payload.alerts:
            received = now()
            placed = await store.record_alert(alert, topology, now=received, window=window)
            if placed is None:
                continue
            incident_id, is_new = placed
            if is_new:
                worker.schedule(incident_id, received)
            incidents.append({"id": incident_id, "new": is_new, "fingerprint": alert.fingerprint})
        return {"incidents": incidents}

    @app.get("/incidents")
    async def list_incidents(
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[dict[str, Any]]:
        return await store.list_incidents(limit)

    @app.get("/incidents/{incident_id}")
    async def get_incident(incident_id: UUID) -> dict[str, Any]:
        incident = await store.get_incident(incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="no such incident")
        return incident

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "UP"})

    return app
