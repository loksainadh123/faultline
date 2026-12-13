"""Runtime behaviour of the simulator. The fault injector (Phase 3) changes it via PUT /config."""

import os

from pydantic import BaseModel, ConfigDict, Field


class SimConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latency_ms: int = Field(default=50, ge=0, le=60_000)
    """Base delay before answering a charge."""

    latency_jitter_ms: int = Field(default=20, ge=0, le=60_000)
    """Extra random delay, uniform in [0, latency_jitter_ms]."""

    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    """Share of charges answered with 503 (transient, not remembered: a retry may succeed)."""

    decline_rate: float = Field(default=0.02, ge=0.0, le=1.0)
    """Share of charges declined with 402 (a final business answer, remembered per key)."""

    @classmethod
    def from_env(cls) -> "SimConfig":
        defaults = cls()
        return cls(
            latency_ms=int(os.environ.get("SIM_LATENCY_MS", defaults.latency_ms)),
            latency_jitter_ms=int(
                os.environ.get("SIM_LATENCY_JITTER_MS", defaults.latency_jitter_ms)
            ),
            error_rate=float(os.environ.get("SIM_ERROR_RATE", defaults.error_rate)),
            decline_rate=float(os.environ.get("SIM_DECLINE_RATE", defaults.decline_rate)),
        )
