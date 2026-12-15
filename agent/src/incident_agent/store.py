"""Incidents, their alerts and investigations in Postgres (plain SQL with psycopg 3)."""

from datetime import datetime, timedelta
from importlib.resources import files
from typing import Any
from uuid import UUID, uuid4

from psycopg import AsyncConnection, AsyncCursor
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from incident_agent.alerts import Alert
from incident_agent.config import Settings
from incident_agent.diagnosis import Diagnosis
from incident_agent.grouping import Join, New, OpenIncident, Repeat, place
from incident_agent.loop import Investigation, Outcome
from incident_agent.topology import Topology
from incident_agent.verifier import Verification

# Any constants work; they only have to be the same for every instance of the agent.
_SCHEMA_LOCK = 5_201_001
_GROUPING_LOCK = 5_201_002


def create_pool(settings: Settings) -> AsyncConnectionPool:
    conninfo = make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        connect_timeout=5,
        application_name="incident-agent",
    )
    # open=False: the pool is opened in the app's lifespan, inside the running event loop.
    return AsyncConnectionPool(
        conninfo, min_size=1, max_size=settings.db_pool_max, open=False, timeout=5
    )


class Store:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def apply_schema(self) -> None:
        schema = files("incident_agent").joinpath("schema.sql").read_text()
        async with self._pool.connection() as conn, conn.transaction():
            # CREATE ... IF NOT EXISTS is not safe against a concurrent CREATE.
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
            await conn.execute(schema)  # a file shipped with the agent, never user input

    async def record_alert(
        self, alert: Alert, topology: Topology, *, now: datetime, window: timedelta
    ) -> tuple[UUID, bool] | None:
        """Files a firing alert into an incident, or marks a resolved one as resolved.
        Returns the incident and whether it is new; None for an unknown resolved alert."""
        async with self._pool.connection() as conn, conn.transaction():
            # One webhook at a time decides placement, so two alerts of one fault that
            # arrive together cannot open two incidents.
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_GROUPING_LOCK,))
            if alert.status == "resolved":
                return await _resolve(conn, alert, now)
            placement = place(
                alert.service,
                alert.fingerprint,
                await _open_incidents(conn),
                topology,
                now=now,
                window=window,
            )
            match placement:
                case Repeat(incident_id):
                    await _upsert_alert(conn, incident_id, alert, now)
                    return incident_id, False
                case Join(incident_id):
                    await _upsert_alert(conn, incident_id, alert, now)
                    await conn.execute(
                        "UPDATE incidents SET last_alert_at = %s WHERE id = %s",
                        (now, incident_id),
                    )
                    return incident_id, False
                case New():
                    incident_id = uuid4()
                    title = alert.annotations.get("summary") or f"{alert.name} on {alert.service}"
                    await conn.execute(
                        "INSERT INTO incidents (id, title, status, created_at, last_alert_at)"
                        " VALUES (%s, %s, 'pending', %s, %s)",
                        (incident_id, title[:300], now, now),
                    )
                    await _upsert_alert(conn, incident_id, alert, now)
                    return incident_id, True

    async def pending(self) -> list[tuple[UUID, datetime]]:
        """Incidents still waiting for their investigation, oldest first."""
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT id, created_at FROM incidents WHERE status = 'pending' ORDER BY created_at"
            )
            return [(row[0], row[1]) for row in await cursor.fetchall()]

    async def fail_interrupted(self) -> int:
        """Marks investigations cut off by a restart as failed: re-running one could
        repeat whatever stopped it, and a human should look either way."""
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "UPDATE incidents SET status = 'failed' WHERE status = 'investigating'"
            )
            return cursor.rowcount

    async def claim(self, incident_id: UUID) -> list[Alert] | None:
        """Moves a pending incident to investigating; returns its alerts, or None if
        it was not pending (already claimed)."""
        async with self._pool.connection() as conn, conn.transaction():
            cursor = await conn.execute(
                "UPDATE incidents SET status = 'investigating'"
                " WHERE id = %s AND status = 'pending'",
                (incident_id,),
            )
            if cursor.rowcount == 0:
                return None
            cursor = await conn.execute(
                "SELECT status, labels, annotations, starts_at, ends_at, fingerprint"
                " FROM alerts WHERE incident_id = %s ORDER BY received_at, fingerprint",
                (incident_id,),
            )
            # The webhook's field names, as Alert reads them.
            return [
                Alert.model_validate(
                    {
                        "status": status,
                        "labels": labels,
                        "annotations": annotations,
                        "startsAt": starts_at,
                        "endsAt": ends_at,
                        "fingerprint": fingerprint,
                    }
                )
                for status, labels, annotations, starts_at, ends_at, fingerprint in (
                    await cursor.fetchall()
                )
            ]

    async def save_investigation(
        self,
        incident_id: UUID,
        result: Investigation,
        *,
        provider: str,
        model: str,
        started_at: datetime,
    ) -> UUID:
        investigation_id = uuid4()
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO investigations (id, incident_id, provider, model, outcome, error,"
                " budget_exhausted, repairs, repair_problems, input_tokens, output_tokens,"
                " started_at, duration_s)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    investigation_id,
                    incident_id,
                    provider,
                    model,
                    result.outcome.value,
                    result.error,
                    result.budget_exhausted,
                    result.repairs,
                    result.repair_problems,
                    result.usage.input_tokens,
                    result.usage.output_tokens,
                    started_at,
                    result.duration_s,
                ),
            )
            async with conn.cursor() as cursor:
                await cursor.executemany(
                    "INSERT INTO steps (investigation_id, step, stop, input_tokens, output_tokens,"
                    " text, tool_calls, duration_ms, final_turn)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            investigation_id,
                            s.index,
                            s.stop.value,
                            s.usage.input_tokens,
                            s.usage.output_tokens,
                            s.text,
                            list(s.tool_calls),
                            s.duration_ms,
                            s.final_turn,
                        )
                        for s in result.steps
                    ],
                )
                await cursor.executemany(
                    "INSERT INTO tool_calls (investigation_id, seq, step, name, arguments,"
                    " tool_call_id, is_error, content, duration_ms, injection_suspected)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            investigation_id,
                            seq,
                            c.step,
                            c.name,
                            Jsonb(c.arguments),
                            c.tool_call_id,
                            c.is_error,
                            c.content,
                            c.duration_ms,
                            c.injection_suspected,
                        )
                        for seq, c in enumerate(result.tool_calls)
                    ],
                )
            if result.diagnosis and result.submitted and result.verification:
                await _insert_diagnosis(
                    conn,
                    investigation_id,
                    result.diagnosis,
                    submitted_confidence=result.submitted.confidence,
                    verification=result.verification,
                )
            await conn.execute(
                "UPDATE incidents SET status = %s WHERE id = %s",
                (_status(result), incident_id),
            )
        return investigation_id

    async def list_incidents(self, limit: int) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT i.id, i.title, i.status, i.created_at, i.resolved_at,"
                " array_agg(DISTINCT a.service ORDER BY a.service) AS services,"
                " d.root_cause_service, d.category, d.confidence"
                " FROM incidents i"
                " JOIN alerts a ON a.incident_id = i.id"
                " LEFT JOIN LATERAL (SELECT id FROM investigations"
                "   WHERE incident_id = i.id ORDER BY started_at DESC LIMIT 1) v ON true"
                " LEFT JOIN diagnoses d ON d.investigation_id = v.id"
                " GROUP BY i.id, d.investigation_id"
                " ORDER BY i.created_at DESC LIMIT %s",
                (limit,),
            )
            return await cur.fetchall()

    async def get_incident(self, incident_id: UUID) -> dict[str, Any] | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, title, status, created_at, last_alert_at, resolved_at"
                " FROM incidents WHERE id = %s",
                (incident_id,),
            )
            incident = await cur.fetchone()
            if incident is None:
                return None
            await cur.execute(
                "SELECT fingerprint, name, service, status, labels, annotations, starts_at,"
                " ends_at, received_at FROM alerts WHERE incident_id = %s"
                " ORDER BY received_at, fingerprint",
                (incident_id,),
            )
            incident["alerts"] = await cur.fetchall()
            await cur.execute(
                "SELECT id, provider, model, outcome, error, budget_exhausted, repairs,"
                " repair_problems,"
                " input_tokens, output_tokens, started_at, duration_s"
                " FROM investigations WHERE incident_id = %s ORDER BY started_at",
                (incident_id,),
            )
            investigations = await cur.fetchall()
            for investigation in investigations:
                investigation.update(await _investigation_detail(cur, investigation["id"]))
            incident["investigations"] = investigations
            return incident


async def _open_incidents(conn: AsyncConnection[Any]) -> list[OpenIncident]:
    cursor = await conn.execute(
        "SELECT i.id, i.last_alert_at, array_agg(a.service), array_agg(a.fingerprint)"
        " FROM incidents i JOIN alerts a ON a.incident_id = i.id"
        " WHERE i.resolved_at IS NULL GROUP BY i.id"
    )
    return [
        OpenIncident(incident_id, frozenset(services), frozenset(fingerprints), last_alert_at)
        for incident_id, last_alert_at, services, fingerprints in await cursor.fetchall()
    ]


async def _upsert_alert(
    conn: AsyncConnection[Any], incident_id: UUID, alert: Alert, now: datetime
) -> None:
    await conn.execute(
        "INSERT INTO alerts (incident_id, fingerprint, name, service, status, labels,"
        " annotations, starts_at, ends_at, received_at, updated_at)"
        " VALUES (%s, %s, %s, %s, 'firing', %s, %s, %s, NULL, %s, %s)"
        " ON CONFLICT (incident_id, fingerprint) DO UPDATE SET status = 'firing',"
        " labels = EXCLUDED.labels, annotations = EXCLUDED.annotations,"
        " ends_at = NULL, updated_at = EXCLUDED.updated_at",
        (
            incident_id,
            alert.fingerprint,
            alert.name,
            alert.service,
            Jsonb(alert.labels),
            Jsonb(alert.annotations),
            alert.starts_at,
            now,
            now,
        ),
    )


async def _resolve(
    conn: AsyncConnection[Any], alert: Alert, now: datetime
) -> tuple[UUID, bool] | None:
    cursor = await conn.execute(
        "UPDATE alerts a SET status = 'resolved', ends_at = %s, updated_at = %s"
        " FROM incidents i WHERE a.incident_id = i.id AND i.resolved_at IS NULL"
        " AND a.fingerprint = %s RETURNING a.incident_id",
        (alert.ends_at or now, now, alert.fingerprint),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    incident_id: UUID = row[0]
    # The incident resolves with its last firing alert.
    await conn.execute(
        "UPDATE incidents SET resolved_at = %s WHERE id = %s AND NOT EXISTS"
        " (SELECT 1 FROM alerts WHERE incident_id = %s AND status = 'firing')",
        (now, incident_id, incident_id),
    )
    return incident_id, False


async def _insert_diagnosis(
    conn: AsyncConnection[Any],
    investigation_id: UUID,
    diagnosis: Diagnosis,
    *,
    submitted_confidence: float,
    verification: Verification,
) -> None:
    evidence = [
        {**item.model_dump(mode="json"), "verified": check.verified, "problem": check.problem}
        for item, check in zip(diagnosis.evidence, verification.checks, strict=True)
    ]
    await conn.execute(
        "INSERT INTO diagnoses (investigation_id, root_cause_service, category, confidence,"
        " submitted_confidence, summary, suggested_action, needs_human, alternative, evidence,"
        " verified_fraction) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            investigation_id,
            diagnosis.root_cause_service,
            diagnosis.category.value,
            diagnosis.confidence,
            submitted_confidence,
            diagnosis.summary,
            diagnosis.suggested_action,
            diagnosis.needs_human,
            Jsonb(diagnosis.alternative.model_dump(mode="json")) if diagnosis.alternative else None,
            Jsonb(evidence),
            verification.verified_fraction,
        ),
    )


async def _investigation_detail(
    cur: AsyncCursor[dict[str, Any]], investigation_id: UUID
) -> dict[str, Any]:
    await cur.execute(
        "SELECT step, stop, input_tokens, output_tokens, text, tool_calls, duration_ms,"
        " final_turn FROM steps WHERE investigation_id = %s ORDER BY step",
        (investigation_id,),
    )
    steps = await cur.fetchall()
    await cur.execute(
        "SELECT seq, step, name, arguments, tool_call_id, is_error, content, duration_ms,"
        " injection_suspected FROM tool_calls WHERE investigation_id = %s ORDER BY seq",
        (investigation_id,),
    )
    tool_calls = await cur.fetchall()
    await cur.execute(
        "SELECT root_cause_service, category, confidence, submitted_confidence, summary,"
        " suggested_action, needs_human, alternative, evidence, verified_fraction"
        " FROM diagnoses WHERE investigation_id = %s",
        (investigation_id,),
    )
    return {"steps": steps, "tool_calls": tool_calls, "diagnosis": await cur.fetchone()}


def _status(result: Investigation) -> str:
    if result.outcome is Outcome.FAILED or result.diagnosis is None:
        return "failed"
    return "needs_human" if result.diagnosis.needs_human else "diagnosed"
