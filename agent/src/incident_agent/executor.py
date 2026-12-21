"""The remediation executor: runs actions a human approved, and nothing else (ADR 0017).

Run on the host with ``make executor``. It is the only part of Faultline that changes
the running system on the agent's behalf, so it is kept apart from the agent:

- a separate process with no model in it, never in a container, so no container is
  handed the Docker socket;
- its own database role, which can read actions, record how they ended and append to
  the audit log, and nothing more (agent/src/incident_agent/schema.sql);
- it trusts no row: every action goes through ``remediation.check`` again, and a flag
  change runs only if the flags are still exactly what the human approved;
- fixed commands, run without a shell, with a timeout;
- no retries. An action cut off by a crash is marked failed for a human to look at.

One action at a time, in the order they were approved.
"""

import json
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from incident_agent.logging_setup import configure_logging
from incident_agent.remediation import Kind, NotAllowedError, check

log = logging.getLogger("incident_agent.executor")

ACTOR = "executor"


class ActionFailedError(Exception):
    """The action did not happen, or not completely; the message says why."""


class Runner(Protocol):
    def unset_flags(self, service: str, approved: Mapping[str, Any]) -> str: ...

    def restart(self, service: str) -> str: ...


@dataclass(frozen=True)
class Claimed:
    id: UUID
    incident_id: UUID
    kind: str
    service: str
    flags: Mapping[str, Any]


class Executor:
    def __init__(
        self,
        conn: psycopg.Connection[Any],
        runner: Runner,
        *,
        max_approval_age: timedelta,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._conn = conn
        self._runner = runner
        self._max_approval_age = max_approval_age
        self._now = now

    def recover(self) -> int:
        """Fails actions a previous run left half done. Running one again could repeat a
        change; a human checks the system instead."""
        now = self._now()
        with self._conn.transaction():
            rows = self._conn.execute(
                "UPDATE actions SET status = 'failed', finished_at = %s, result = %s"
                " WHERE status = 'running' RETURNING id, incident_id",
                (now, _INTERRUPTED),
            ).fetchall()
            for action_id, incident_id in rows:
                self._audit(now, action_id, incident_id, "failed", {"result": _INTERRUPTED})
        return len(rows)

    def run_once(self) -> bool:
        """Runs the oldest approved action, if any; returns whether there was one."""
        claimed = self._claim()
        if claimed is None:
            return False
        try:
            result = self._run(claimed)
        except (ActionFailedError, NotAllowedError) as e:
            self._finish(claimed, "failed", str(e))
        except Exception as e:
            # Unexpected: record it and keep serving, rather than leave it "running".
            log.exception("action crashed", extra={"action_id": str(claimed.id)})
            self._finish(claimed, "failed", f"unexpected error: {type(e).__name__}: {e}")
        else:
            self._finish(claimed, "succeeded", result)
        return True

    def _claim(self) -> Claimed | None:
        now = self._now()
        with self._conn.transaction():
            # SKIP LOCKED: a second executor, started by mistake, takes a different row.
            row = self._conn.execute(
                "SELECT a.id, a.incident_id, a.kind, a.service, a.flags, a.decided_at,"
                " i.resolved_at FROM actions a JOIN incidents i ON i.id = a.incident_id"
                " WHERE a.status = 'approved' ORDER BY a.decided_at, a.seq"
                " LIMIT 1 FOR UPDATE OF a SKIP LOCKED"
            ).fetchone()
            if row is None:
                return None
            action_id, incident_id, kind, service, flags, decided_at, resolved_at = row
            stale = None
            if resolved_at is not None:
                stale = "the incident resolved after the approval; nothing was run"
            elif now - decided_at > self._max_approval_age:
                stale = "the approval is too old to act on; nothing was run"
            if stale is not None:
                self._conn.execute(
                    "UPDATE actions SET status = 'expired', finished_at = %s, result = %s"
                    " WHERE id = %s",
                    (now, stale, action_id),
                )
                self._audit(now, action_id, incident_id, "expired", {"result": stale})
                return None
            self._conn.execute(
                "UPDATE actions SET status = 'running', started_at = %s WHERE id = %s",
                (now, action_id),
            )
            self._audit(now, action_id, incident_id, "started", {})
        log.info("action started", extra={"action_id": str(action_id), "kind": kind})
        return Claimed(action_id, incident_id, kind, service, flags)

    def _run(self, action: Claimed) -> str:
        kind = check(action.kind, action.service, list(action.flags))
        if kind is Kind.UNSET_FLAGS:
            return self._runner.unset_flags(action.service, action.flags)
        return self._runner.restart(action.service)

    def _finish(self, action: Claimed, status: str, result: str) -> None:
        now = self._now()
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE actions SET status = %s, finished_at = %s, result = %s WHERE id = %s",
                (status, now, result, action.id),
            )
            self._audit(now, action.id, action.incident_id, status, {"result": result})
        log.info(
            "action finished",
            extra={"action_id": str(action.id), "status": status, "result": result},
        )

    def _audit(
        self, at: datetime, action_id: UUID, incident_id: UUID, event: str, detail: dict[str, Any]
    ) -> None:
        self._conn.execute(
            "INSERT INTO audit_log (at, action_id, incident_id, event, actor_kind, actor, detail)"
            " VALUES (%s, %s, %s, %s, 'executor', %s, %s)",
            (at, action_id, incident_id, event, ACTOR, Jsonb(detail)),
        )


_INTERRUPTED = "the executor stopped while running it; check the system before acting again"

CommandRunner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]


def run_command(argv: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    # A list, never a shell string: nothing in argv is interpreted.
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, check=False)


class HostRunner:
    """Changes the local Compose stack: flag files on disk, containers through the
    Docker CLI. Every argument has passed remediation.check before it gets here."""

    def __init__(
        self,
        flags_dir: Path,
        repo_root: Path,
        *,
        restart_timeout_s: float,
        command: CommandRunner = run_command,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._flags_dir = flags_dir
        self._compose = [
            "docker",
            "compose",
            "--project-directory",
            str(repo_root),
            "-f",
            str(repo_root / "docker-compose.yml"),
            # Every profile, so a service is found whichever profiles started it.
            "--profile",
            "*",
        ]
        self._restart_timeout_s = restart_timeout_s
        self._command = command
        self._sleep = sleep
        self._clock = clock

    def unset_flags(self, service: str, approved: Mapping[str, Any]) -> str:
        path = self._flags_dir / f"{service}.json"
        try:
            current = json.loads(path.read_text())
        except FileNotFoundError:
            current = {}
        except (OSError, ValueError) as e:
            raise ActionFailedError(f"cannot read {path.name}: {e}") from e
        if not isinstance(current, dict):
            raise ActionFailedError(f"{path.name} does not hold a JSON object")
        # The human approved turning off these flags at these values. Anything else is
        # a different situation from the one they saw.
        changed = sorted(n for n, v in approved.items() if n not in current or current[n] != v)
        if changed:
            raise ActionFailedError(
                f"flags changed since the approval ({', '.join(changed)}); nothing was changed"
            )
        _write_atomically(path, {k: v for k, v in current.items() if k not in approved})
        return f"turned off {', '.join(sorted(approved))} on {service}"

    def restart(self, service: str) -> str:
        started = self._clock()
        self._docker([*self._compose, "restart", service], self._restart_timeout_s)
        # Wait for the health check, so "succeeded" means the service came back.
        container = self._docker([*self._compose, "ps", "-q", service], 30).strip()
        if not container:
            raise ActionFailedError(f"{service} has no container after the restart")
        while True:
            health = self._docker(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                    container,
                ],
                30,
            ).strip()
            took = self._clock() - started
            if health in ("healthy", "none"):
                return f"restarted {service}; {health} after {took:.0f} s"
            if took > self._restart_timeout_s:
                raise ActionFailedError(
                    f"restarted {service}, but it was still {health} after {took:.0f} s"
                )
            self._sleep(2)

    def _docker(self, argv: Sequence[str], timeout_s: float) -> str:
        try:
            done = self._command(argv, timeout_s)
        except subprocess.TimeoutExpired as e:
            raise ActionFailedError(f"`{' '.join(argv)}` timed out after {timeout_s:.0f} s") from e
        if done.returncode != 0:
            raise ActionFailedError(
                f"`{' '.join(argv)}` exited {done.returncode}: {done.stderr.strip()[-300:]}"
            )
        return done.stdout


def _write_atomically(path: Path, flags: dict[str, Any]) -> None:
    """Same as the chaos CLI and scripts/deploy.sh: replace the file whole, by rename,
    so a service polling it never reads half a file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(flags, f, sort_keys=True)
            f.write("\n")
        # The services run as a non-root user and only need to read it.
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ExecutorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "agent"
    db_user: str = "executor_svc"
    executor_db_password: str = Field(default="", repr=False)
    flags_dir: str = "../.chaos/flags"
    repo_root: str = ".."
    poll_s: float = Field(default=2.0, gt=0, le=60)
    # An approval left waiting longer (the executor was down) is not acted on.
    max_approval_age_s: float = Field(default=300.0, ge=10, le=3_600)
    restart_timeout_s: float = Field(default=180.0, ge=10, le=900)

    @classmethod
    def from_env(cls) -> "ExecutorSettings":
        env = {f: os.environ[f.upper()] for f in cls.model_fields if f.upper() in os.environ}
        return cls.model_validate(env)


def main(sleep: Callable[[float], None] = time.sleep) -> None:
    configure_logging()
    settings = ExecutorSettings.from_env()
    conninfo = make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.executor_db_password,
        connect_timeout=5,
        application_name="remediation-executor",
    )
    runner = HostRunner(
        Path(settings.flags_dir).resolve(),
        Path(settings.repo_root).resolve(),
        restart_timeout_s=settings.restart_timeout_s,
    )
    with psycopg.connect(conninfo, autocommit=True) as conn:
        executor = Executor(
            conn, runner, max_approval_age=timedelta(seconds=settings.max_approval_age_s)
        )
        interrupted = executor.recover()
        if interrupted:
            log.warning("actions interrupted by a restart", extra={"count": interrupted})
        log.info("executor started", extra={"flags_dir": settings.flags_dir})
        while True:
            if not executor.run_once():
                sleep(settings.poll_s)


if __name__ == "__main__":
    main()
