"""Incidents, their alerts and investigations in Postgres (plain SQL with psycopg 3)."""

from collections.abc import Sequence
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
from incident_agent.remediation import Proposal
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


_ACTION_COLUMNS = (
    "id, incident_id, investigation_id, seq, kind, service, flags, reason, status,"
    " proposed_at, expires_at, decided_at, decided_by, decision_note, started_at,"
    " finished_at, result"
)


class ActionConflictError(Exception):
    """The action cannot be decided on: it is not (or no longer) waiting for a decision."""

    def __init__(self, status: str) -> None:
        super().__init__(f"the action is {status}")
        self.status = status


class Store:
    def __init__(
        self, pool: AsyncConnectionPool, *, action_ttl: timedelta = timedelta(minutes=30)
    ) -> None:
        self._pool = pool
        self._action_ttl = action_ttl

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
                alert.starts_at,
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
        proposals: Sequence[Proposal] = (),
    ) -> UUID:
        """Saves the investigation, and its proposals if it reached a diagnosis."""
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
                proposed_at = started_at + timedelta(seconds=result.duration_s)
                for seq, proposal in enumerate(proposals):
                    await self._insert_action(
                        conn, incident_id, investigation_id, seq, proposal, proposed_at
                    )
            await conn.execute(
                "UPDATE incidents SET status = %s WHERE id = %s",
                (_status(result), incident_id),
            )
        return investigation_id

    async def _insert_action(
        self,
        conn: AsyncConnection[Any],
        incident_id: UUID,
        investigation_id: UUID,
        seq: int,
        proposal: Proposal,
        now: datetime,
    ) -> None:
        action_id = uuid4()
        await conn.execute(
            "INSERT INTO actions (id, incident_id, investigation_id, seq, kind, service, flags,"
            " reason, status, proposed_at, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'proposed', %s, %s)",
            (
                action_id,
                incident_id,
                investigation_id,
                seq,
                proposal.kind.value,
                proposal.service,
                Jsonb(dict(proposal.flags)),
                proposal.reason,
                now,
                now + self._action_ttl,
            ),
        )
        await _audit(
            conn,
            now,
            action_id,
            incident_id,
            "proposed",
            "agent",
            "incident-agent",
            {
                "kind": proposal.kind.value,
                "service": proposal.service,
                "flags": dict(proposal.flags),
            },
        )

    async def decide(
        self, action_id: UUID, *, approve: bool, operator: str, note: str, now: datetime
    ) -> dict[str, Any] | None:
        """Approves or rejects a proposed action; None if there is no such action.

        Raises ActionConflictError if it was already decided, or if it went stale: past its
        expiry, or its incident resolved. A stale one is marked expired on the way.
        """
        async with self._pool.connection() as conn, conn.transaction():
            # FOR UPDATE: two operators clicking at once are decided one after the other.
            cursor = await conn.execute(
                "SELECT a.status, a.incident_id, a.expires_at, i.resolved_at"
                " FROM actions a JOIN incidents i ON i.id = a.incident_id"
                " WHERE a.id = %s FOR UPDATE OF a",
                (action_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            status, incident_id, expires_at, resolved_at = row
            if status != "proposed":
                raise ActionConflictError(status)
            stale = _stale_reason(expires_at, resolved_at, now)
            if stale is not None:
                await conn.execute(
                    "UPDATE actions SET status = 'expired' WHERE id = %s", (action_id,)
                )
                await _audit(
                    conn,
                    now,
                    action_id,
                    incident_id,
                    "expired",
                    "agent",
                    "incident-agent",
                    {"reason": stale},
                )
            else:
                status = "approved" if approve else "rejected"
                await conn.execute(
                    "UPDATE actions SET status = %s, decided_at = %s, decided_by = %s,"
                    " decision_note = %s WHERE id = %s",
                    (status, now, operator, note or None, action_id),
                )
                await _audit(
                    conn,
                    now,
                    action_id,
                    incident_id,
                    status,
                    "operator",
                    operator,
                    {"note": note},
                )
        if stale is not None:
            # Committed above: the expiry stands even though the decision is refused.
            raise ActionConflictError("expired")
        return await self.get_action(action_id)

    async def expire_stale(self, now: datetime) -> int:
        """Marks proposals nobody decided on in time, or whose incident resolved, expired."""
        async with self._pool.connection() as conn, conn.transaction():
            cursor = await conn.execute(
                "UPDATE actions a SET status = 'expired' FROM incidents i"
                " WHERE i.id = a.incident_id AND a.status = 'proposed'"
                " AND (a.expires_at <= %s OR i.resolved_at IS NOT NULL)"
                " RETURNING a.id, a.incident_id, a.expires_at, i.resolved_at",
                (now,),
            )
            expired = await cursor.fetchall()
            for action_id, incident_id, expires_at, resolved_at in expired:
                reason = _stale_reason(expires_at, resolved_at, now)
                await _audit(
                    conn,
                    now,
                    action_id,
                    incident_id,
                    "expired",
                    "agent",
                    "incident-agent",
                    {"reason": reason},
                )
            return len(expired)

    async def get_action(self, action_id: UUID) -> dict[str, Any] | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_ACTION_COLUMNS} FROM actions WHERE id = %s", (action_id,))
            return await cur.fetchone()

    async def list_incidents(self, limit: int) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT i.id, i.title, i.status, i.created_at, i.resolved_at,"
                " array_agg(DISTINCT a.service ORDER BY a.service) AS services,"
                # The most severe alert decides; a label outside our scale sorts last.
                " (array_agg(a.labels->>'severity' ORDER BY"
                "   array_position(ARRAY['critical', 'warning', 'info'], a.labels->>'severity')"
                "  ))[1] AS severity,"
                " d.root_cause_service, d.category, d.confidence,"
                " (SELECT count(*) FROM actions WHERE incident_id = i.id"
                "   AND status = 'proposed') AS proposed_actions"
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
            await cur.execute(
                f"SELECT {_ACTION_COLUMNS} FROM actions WHERE incident_id = %s"
                " ORDER BY proposed_at, seq",
                (incident_id,),
            )
            incident["actions"] = await cur.fetchall()
            await cur.execute(
                "SELECT id, at, action_id, event, actor_kind, actor, detail FROM audit_log"
                " WHERE incident_id = %s ORDER BY id",
                (incident_id,),
            )
            incident["audit"] = await cur.fetchall()
            return incident


def _stale_reason(expires_at: datetime, resolved_at: datetime | None, now: datetime) -> str | None:
    if resolved_at is not None:
        return "the incident resolved before a decision"
    if expires_at <= now:
        return "no decision before the proposal expired"
    return None


async def _audit(
    conn: AsyncConnection[Any],
    at: datetime,
    action_id: UUID,
    incident_id: UUID,
    event: str,
    actor_kind: str,
    actor: str,
    detail: dict[str, Any],
) -> None:
    await conn.execute(
        "INSERT INTO audit_log (at, action_id, incident_id, event, actor_kind, actor, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (at, action_id, incident_id, event, actor_kind, actor, Jsonb(detail)),
    )


async def _open_incidents(conn: AsyncConnection[Any]) -> list[OpenIncident]:
    cursor = await conn.execute(
        "SELECT i.id, i.last_alert_at, array_agg(a.service), array_agg(a.fingerprint),"
        " array_agg(a.starts_at) FROM incidents i JOIN alerts a ON a.incident_id = i.id"
        " WHERE i.resolved_at IS NULL GROUP BY i.id"
    )
    return [
        OpenIncident(
            incident_id,
            frozenset(services),
            dict(zip(fingerprints, starts, strict=True)),
            last_alert_at,
        )
        for incident_id, last_alert_at, services, fingerprints, starts in await cursor.fetchall()
    ]


async def _upsert_alert(
    conn: AsyncConnection[Any], incident_id: UUID, alert: Alert, now: datetime
) -> None:
    await conn.execute(
        "INSERT INTO alerts (incident_id, fingerprint, name, service, status, labels,"
        " annotations, starts_at, ends_at, received_at, updated_at)"
        " VALUES (%s, %s, %s, %s, 'firing', %s, %s, %s, NULL, %s, %s)"
        " ON CONFLICT (incident_id, fingerprint) DO UPDATE SET status = 'firing',"
        # A firing that rejoins its incident becomes the one on record, so its later
        # notifications are repeats; a late notification of an older one changes nothing.
        " starts_at = GREATEST(alerts.starts_at, EXCLUDED.starts_at),"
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
    # Usually one incident; two when a stale incident still holds an earlier firing of
    # this alert. That firing has ended too, so both are updated.
    incident_ids: list[UUID] = sorted({row[0] for row in await cursor.fetchall()})
    if not incident_ids:
        return None
    for incident_id in incident_ids:
        # An incident resolves with its last firing alert.
        await conn.execute(
            "UPDATE incidents SET resolved_at = %s WHERE id = %s AND NOT EXISTS"
            " (SELECT 1 FROM alerts WHERE incident_id = %s AND status = 'firing')",
            (now, incident_id, incident_id),
        )
    return incident_ids[0], False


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
