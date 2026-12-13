"""HTTP API of the simulator.

Run with: uvicorn --factory payment_provider_sim.app:create_app
"""

import asyncio
import logging
import random
import uuid
from typing import Annotated, Any

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from payment_provider_sim.config import SimConfig
from payment_provider_sim.ledger import Ledger, Lookup, StoredResponse, fingerprint
from payment_provider_sim.logging_setup import configure_logging

log = logging.getLogger("payment_provider_sim")


class ChargeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID
    amount_cents: int = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


def create_app(
    config: SimConfig | None = None, rng: random.Random | None = None, *, log_json: bool = True
) -> FastAPI:
    """App factory: tests pass a fixed config and a seeded random generator."""
    if log_json:
        configure_logging()
    state = {"config": config or SimConfig.from_env()}
    ledger = Ledger()
    rand = rng or random.Random()
    app = FastAPI(title="payment-provider-sim")
    app.state.ledger = ledger

    @app.post("/charges")
    async def create_charge(
        request: ChargeRequest,
        idempotency_key: Annotated[str | None, Header(max_length=255)] = None,
    ) -> JSONResponse:
        if not idempotency_key:
            return _error(400, "missing_idempotency_key", "Idempotency-Key header is required")
        body = request.model_dump(mode="json")
        lookup = ledger.begin(idempotency_key, fingerprint(body))
        if lookup.outcome is Lookup.IN_PROGRESS:
            return _error(409, "request_in_progress", "a request with this key is still running")
        if lookup.outcome is Lookup.KEY_REUSED:
            return _error(422, "idempotency_key_reused", "key was used with a different body")
        if lookup.outcome is Lookup.REPLAY:
            assert lookup.stored is not None
            return JSONResponse(
                lookup.stored.body,
                status_code=lookup.stored.status_code,
                headers={"Idempotent-Replayed": "true"},
            )

        cfg: SimConfig = state["config"]
        try:
            await asyncio.sleep((cfg.latency_ms + rand.uniform(0, cfg.latency_jitter_ms)) / 1000)
        except BaseException:
            # Cancelled mid-request (e.g. client disconnected): without this the key would
            # stay "in progress" forever and every retry would get 409.
            ledger.abandon(idempotency_key)
            raise

        if rand.random() < cfg.error_rate:
            ledger.abandon(idempotency_key)
            log.warning("simulated provider error", extra={"order_id": str(request.order_id)})
            return _error(503, "provider_unavailable", "simulated transient failure")

        if rand.random() < cfg.decline_rate:
            stored = StoredResponse(
                402, {"status": "declined", "decline_code": "insufficient_funds", **body}
            )
        else:
            ledger.charges_made += 1
            stored = StoredResponse(
                200, {"status": "succeeded", "charge_id": f"ch_{uuid.uuid4().hex[:24]}", **body}
            )
        ledger.complete(idempotency_key, stored)
        log.info(
            "charge %s",
            stored.body["status"],
            extra={"order_id": str(request.order_id), "amount_cents": request.amount_cents},
        )
        return JSONResponse(stored.body, status_code=stored.status_code)

    # Admin endpoints for the fault injector. Local only: Compose binds the port to 127.0.0.1.
    @app.get("/config")
    async def get_config() -> SimConfig:
        current: SimConfig = state["config"]
        return current

    @app.put("/config")
    async def put_config(new_config: SimConfig) -> SimConfig:
        state["config"] = new_config
        log.info("config changed", extra={"config": new_config.model_dump()})
        return new_config

    @app.get("/health/live")
    @app.get("/health/ready")
    async def health() -> dict[str, str]:
        return {"status": "UP"}

    return app


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    return JSONResponse(body, status_code=status_code)
