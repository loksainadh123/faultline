"""HTTP API and process lifecycle.

Run with: uvicorn --factory inventory_service.app:create_app
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from inventory_service import consumer, db, metrics, reservations, stock_checks, telemetry
from inventory_service.config import Settings
from inventory_service.flags import FeatureFlags
from inventory_service.logging_setup import configure_logging
from inventory_service.reservations import Item, Outcome

log = logging.getLogger("inventory_service")


class ReservationLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: Annotated[str, Field(pattern=r"^[A-Z0-9-]{3,32}$")]
    quantity: Annotated[int, Field(ge=1, le=100)]


class ReservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    items: Annotated[list[ReservationLine], Field(min_length=1, max_length=20)]

    @field_validator("items")
    @classmethod
    def skus_are_unique(cls, items: list[ReservationLine]) -> list[ReservationLine]:
        if len({i.sku for i in items}) != len(items):
            raise ValueError("each sku may appear only once")
        return items


def create_app(settings: Settings | None = None, *, consume: bool = True) -> FastAPI:
    """App factory. Tests pass their own settings, and consume=False to test the API alone."""
    # First, so that what happens while the app is built (reading the flags) is logged too.
    configure_logging()
    settings = settings or Settings.from_env()
    tracing = telemetry.create_tracer_provider(settings)
    pool = db.create_pool(settings, configure=telemetry.instrument_connection(tracing))
    flags = FeatureFlags(Path(settings.flags_file))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await pool.open(wait=True)
        await db.apply_schema(pool)
        flags_watch = asyncio.create_task(flags.watch(), name="feature-flags")
        task: asyncio.Task[None] | None = None
        kafka = None
        if consume:
            kafka = consumer.create_consumer(settings)
            await kafka.start()
            task = asyncio.create_task(consumer.run(kafka, pool, tracing), name="payment-events")
        app.state.consumer_task = task
        try:
            yield
        finally:
            # Stop consuming first, so no message is half-handled when the pool closes.
            for background in (task, flags_watch):
                if background is not None:
                    background.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await background
            if kafka is not None:
                await kafka.stop()
            await pool.close()
            tracing.shutdown()  # flushes spans still waiting in the export batch

    app = FastAPI(title="inventory-service", lifespan=lifespan)
    app.state.pool = pool
    app.state.flags = flags
    app.state.tracer_provider = tracing
    app.state.consumer_task = None
    metrics.instrument_app(app)
    metrics.register_collectors(pool)
    metrics.CONSUMER_RUNNING.set_function(lambda: 0.0 if _consumer_died(app) else 1.0)
    telemetry.instrument_app(app, tracing)

    @app.post("/reservations")
    async def reserve(request: ReservationRequest) -> JSONResponse:
        items = [Item(line.sku, line.quantity) for line in request.items]
        await stock_checks.before_reservation(flags, pool, [i.sku for i in items])
        try:
            outcome = await reservations.reserve(pool, request.order_id, items)
        except reservations.UnknownSkuError as e:
            return _error(422, "unknown_sku", str(e))
        except reservations.ContentionError as e:
            # Transient: payment-service retries the whole payment later.
            log.warning("reservation gave up under contention", extra={"error": str(e)})
            return _error(503, "contention", "stock is changing too fast, retry later")
        extra = {"order_id": str(request.order_id), "outcome": outcome.value}
        log.info("reservation request handled", extra=extra)
        body = {"order_id": str(request.order_id), "status": outcome.value}
        match outcome:
            case Outcome.RESERVED:
                return JSONResponse(body, status_code=201)
            case Outcome.ALREADY_RESERVED:
                return JSONResponse(body, status_code=200)
            case Outcome.OUT_OF_STOCK:
                return _error(409, "out_of_stock", "not enough stock for at least one item")
            case Outcome.ALREADY_RELEASED:
                return _error(409, "reservation_released", "this order's stock was released")

    @app.get("/health/live")
    async def live() -> JSONResponse:
        # Ignores the database and Kafka: restarting would not fix an outage of either.
        # A dead consumer task is different: the process is broken and a restart fixes it.
        if _consumer_died(app):
            return JSONResponse({"status": "DOWN", "reason": "consumer stopped"}, status_code=503)
        return JSONResponse({"status": "UP"})

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        if _consumer_died(app):
            return JSONResponse({"status": "DOWN", "reason": "consumer stopped"}, status_code=503)
        try:
            async with pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
        except Exception as e:
            return JSONResponse({"status": "DOWN", "reason": repr(e)}, status_code=503)
        return JSONResponse({"status": "UP"})

    return app


def _consumer_died(app: FastAPI) -> bool:
    """True if the Kafka consumer task ended. It only ends on its own after a crash; on
    shutdown it is cancelled, after the server has stopped answering health checks."""
    task: asyncio.Task[None] | None = app.state.consumer_task
    return task is not None and task.done()


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    return JSONResponse(body, status_code=status_code)
