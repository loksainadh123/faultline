"""Process lifecycle and health endpoints; the work happens in the Kafka consumer.

Run with: uvicorn --factory notification_service.app:create_app
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from notification_service import consumer, db, metrics, telemetry
from notification_service.config import Settings
from notification_service.flags import FeatureFlags
from notification_service.logging_setup import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    """App factory; tests pass their own settings."""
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
        kafka = consumer.create_consumer(settings)
        await kafka.start()
        task = asyncio.create_task(consumer.run(kafka, pool, tracing, flags), name="payment-events")
        app.state.consumer_task = task
        try:
            yield
        finally:
            # Stop consuming first, so no message is half-handled when the pool closes.
            for background in (task, flags_watch):
                background.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await background
            await kafka.stop()
            await pool.close()
            tracing.shutdown()  # flushes spans still waiting in the export batch

    app = FastAPI(title="notification-service", lifespan=lifespan)
    app.state.tracer_provider = tracing
    app.state.flags = flags
    app.state.consumer_task = None
    metrics.instrument_app(app)
    metrics.register_collectors(pool)
    metrics.CONSUMER_RUNNING.set_function(lambda: 0.0 if _consumer_died(app) else 1.0)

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
