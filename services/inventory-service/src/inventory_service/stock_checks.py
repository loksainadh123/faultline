"""Bugs planted behind feature flags, for the fault injector's scenarios (chaos/scenarios).

Each flag is off unless a scenario turns it on at runtime; then the reservation handler behaves
like a service with that bug. With every flag off, ``before_reservation`` does nothing.

=========================  ==========================  ==========================================
flag                       scenario                    what the handler then does
=========================  ==========================  ==========================================
reservation_cache_kb       memory-leak-inventory       keeps N KiB per reservation forever: a
                                                       cache without eviction
stock_audit_s              pool-exhaustion-inventory   starts an N-second audit query per
                                                       reservation without waiting for it; each
                                                       holds a pooled connection meanwhile
price_recalc_ms            cpu-hog-inventory           N ms of CPU-bound work per reservation,
                                                       on the event loop
slow_reservations_ms       cascading-inventory-slow    answers N ms late
verbose_stock_warnings     red-herring-warnings        logs harmless warnings, several per item
=========================  ==========================  ==========================================

The module and its logger are named for what the code pretends to be, not for faults, because
both appear in logs the incident agent reads.
"""

import asyncio
import logging
import time

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from inventory_service.flags import FeatureFlags

log = logging.getLogger("inventory_service.stock")

_cache: list[bytes] = []
# References to the audit tasks: asyncio keeps only weak ones, so an unreferenced task could be
# garbage-collected mid-query.
_audits: set[asyncio.Task[None]] = set()


async def before_reservation(
    flags: FeatureFlags, pool: AsyncConnectionPool, skus: list[str]
) -> None:
    if (kb := flags.number("reservation_cache_kb", 0)) > 0:
        # Filled, not just allocated: zeroed memory may not count until it is written.
        _cache.append(b"r" * (kb * 1024))
    if (seconds := flags.number("stock_audit_s", 0)) > 0:
        task = asyncio.create_task(_audit(pool, seconds))
        _audits.add(task)
        task.add_done_callback(_audits.discard)
    if (ms := flags.number("price_recalc_ms", 0)) > 0:
        _recalculate_prices(ms / 1000)
    if (ms := flags.number("slow_reservations_ms", 0)) > 0:
        await asyncio.sleep(ms / 1000)
    if flags.is_on("verbose_stock_warnings"):
        for sku in skus:
            for check in ("reorder point", "safety stock", "forecast", "supplier lead time"):
                log.warning("stock check for %s: %s not configured, using defaults", sku, check)


async def _audit(pool: AsyncConnectionPool, seconds: int) -> None:
    try:
        async with pool.connection() as conn:
            await conn.execute("SELECT pg_sleep(%s)", (seconds,))
    except (PoolTimeout, psycopg.Error) as e:
        log.warning("stock audit failed: %s", e)


def _recalculate_prices(seconds: float) -> None:
    """Busy for the given time, holding the event loop as CPU-bound code in a handler does."""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass
