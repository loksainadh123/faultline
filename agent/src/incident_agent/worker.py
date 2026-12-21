"""Runs investigations one at a time, each after its incident has settled.

One at a time keeps the agent inside the model's free-tier rate limit and the tool
server's concurrency cap, and fits the laptop's memory budget; incidents queue up.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from incident_agent.alerts import describe
from incident_agent.diagnosis import Diagnosis
from incident_agent.loop import Investigator, Outcome
from incident_agent.remediation import Proposal
from incident_agent.store import Store

log = logging.getLogger("incident_agent.worker")


class Worker:
    def __init__(
        self,
        store: Store,
        new_investigator: Callable[[], Investigator],
        *,
        provider: str,
        model: str,
        settle_s: float,
        propose: Callable[[Diagnosis], Sequence[Proposal]] = lambda _: (),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._new_investigator = new_investigator
        self._provider = provider
        self._model = model
        self._settle_s = settle_s
        self._propose = propose
        self._now = now
        self._sleep = sleep
        self._queue: asyncio.Queue[UUID] = asyncio.Queue()
        self._timers: set[asyncio.Task[None]] = set()

    def schedule(self, incident_id: UUID, opened_at: datetime) -> None:
        """Queue the investigation once `settle_s` has passed since the incident opened."""
        waited = (self._now() - opened_at).total_seconds()
        timer = asyncio.create_task(self._enqueue_after(incident_id, self._settle_s - waited))
        # Keep a reference: the event loop holds tasks only weakly.
        self._timers.add(timer)
        timer.add_done_callback(self._timers.discard)

    async def _enqueue_after(self, incident_id: UUID, delay_s: float) -> None:
        if delay_s > 0:
            await self._sleep(delay_s)
        await self._queue.put(incident_id)

    async def recover(self) -> None:
        """After a restart: fail what was cut off, re-queue what never started."""
        interrupted = await self._store.fail_interrupted()
        if interrupted:
            log.warning("investigations interrupted by a restart", extra={"count": interrupted})
        for incident_id, opened_at in await self._store.pending():
            self.schedule(incident_id, opened_at)

    async def run(self) -> None:
        while True:
            incident_id = await self._queue.get()
            try:
                await self.investigate(incident_id)
            except Exception:
                # The incident stays "investigating"; the next start marks it failed.
                log.exception("investigation crashed", extra={"incident_id": str(incident_id)})
            finally:
                self._queue.task_done()

    async def investigate(self, incident_id: UUID) -> None:
        alerts = await self._store.claim(incident_id)
        if alerts is None:
            return
        started_at = self._now()
        result = await self._new_investigator().investigate(describe(alerts))
        diagnosis = result.diagnosis
        proposals = (
            self._propose(diagnosis) if diagnosis and result.outcome is Outcome.DIAGNOSED else ()
        )
        await self._store.save_investigation(
            incident_id,
            result,
            provider=self._provider,
            model=self._model,
            started_at=started_at,
            proposals=proposals,
        )
        log.info(
            "investigation finished",
            extra={
                "incident_id": str(incident_id),
                "outcome": result.outcome.value,
                "root_cause_service": diagnosis.root_cause_service if diagnosis else None,
                "category": diagnosis.category.value if diagnosis else None,
                "confidence": diagnosis.confidence if diagnosis else None,
                "tool_calls": len(result.tool_calls),
                "proposals": [p.kind.value for p in proposals],
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "duration_s": result.duration_s,
                "error": result.error,
            },
        )

    async def drain(self) -> None:
        """Wait until every queued investigation is done (tests)."""
        await self._queue.join()

    async def stop(self) -> None:
        for timer in list(self._timers):
            timer.cancel()
        await asyncio.gather(*self._timers, return_exceptions=True)
