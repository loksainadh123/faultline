"""The remediation executor: what it runs, what it refuses, what it records, and what its
database role may do (real Postgres, see conftest.py); and the host runner, with the
Docker CLI faked."""

import json
import os
import stat
import subprocess
from collections.abc import Iterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from incident_agent import executor as executor_module
from incident_agent.config import Settings
from incident_agent.executor import (
    ActionFailedError,
    Executor,
    ExecutorSettings,
    HostRunner,
)
from incident_agent.remediation import Kind, Proposal
from incident_agent.store import Store
from incident_agent.topology import Topology

from conftest import NOW, WINDOW, alert, smoke_investigator

PASSWORD = "executor-test-only"
FLAGS = Proposal(Kind.UNSET_FLAGS, "payment-service", "turn off", {"new_receipt_format": True})
RESTART = Proposal(Kind.RESTART_SERVICE, "payment-service", "restart")
MAX_AGE = timedelta(minutes=5)


class FakeRunner:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def unset_flags(self, service: str, approved: Any) -> str:
        self.calls.append(("unset_flags", service, dict(approved)))
        if self.error:
            raise self.error
        return f"turned off flags on {service}"

    def restart(self, service: str) -> str:
        self.calls.append(("restart", service, {}))
        if self.error:
            raise self.error
        return f"restarted {service}"


def connect(settings: Settings, user: str, password: str) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=user,
        password=password,
        autocommit=True,
    )


@pytest.fixture(autouse=True)
def executor_role(settings: Settings) -> None:
    """Autouse, so it exists before `store` applies the schema, which grants it its
    privileges, whatever order a test asks for its fixtures in."""
    with connect(settings, settings.db_user, settings.db_password) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'executor_svc')"
            f" THEN CREATE ROLE executor_svc LOGIN PASSWORD '{PASSWORD}'; END IF; END $$"
        )


@pytest.fixture
def owner(settings: Settings) -> Iterator[psycopg.Connection[Any]]:
    """The tables' owner, to set up states the API would not produce."""
    with connect(settings, settings.db_user, settings.db_password) as conn:
        yield conn


@pytest.fixture
def conn(
    executor_role: None, store: Store, settings: Settings
) -> Iterator[psycopg.Connection[Any]]:
    with connect(settings, "executor_svc", PASSWORD) as connection:
        yield connection


async def approved(
    store: Store, topology: Topology, *proposals: Proposal, minutes: list[int] | None = None
) -> tuple[UUID, list[UUID]]:
    """An incident whose proposals were approved, the n-th at NOW + minutes[n]."""
    placed = await store.record_alert(
        alert("f1", "payment-service"), topology, now=NOW, window=WINDOW
    )
    assert placed is not None
    result = await smoke_investigator(topology).investigate("alert")
    await store.save_investigation(
        placed[0], result, provider="fake", model="m", started_at=NOW, proposals=proposals
    )
    incident = await store.get_incident(placed[0])
    assert incident is not None
    ids = [a["id"] for a in incident["actions"]]
    for action_id, minute in zip(ids, minutes or [0] * len(ids), strict=True):
        await store.decide(
            action_id, approve=True, operator="sam", note="", now=NOW + timedelta(minutes=minute)
        )
    return placed[0], ids


def executor(conn: psycopg.Connection[Any], runner: FakeRunner, minutes: int = 1) -> Executor:
    return Executor(
        conn, runner, max_approval_age=MAX_AGE, now=lambda: NOW + timedelta(minutes=minutes)
    )


def action(store_conn: psycopg.Connection[Any], action_id: UUID) -> tuple[str, str | None]:
    row = store_conn.execute(
        "SELECT status, result FROM actions WHERE id = %s", (action_id,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def audit(store_conn: psycopg.Connection[Any], action_id: UUID) -> list[tuple[str, str]]:
    return store_conn.execute(
        "SELECT event, actor_kind FROM audit_log WHERE action_id = %s ORDER BY id", (action_id,)
    ).fetchall()


# --- the run loop -------------------------------------------------------------


async def test_an_approved_action_runs_once_and_is_recorded(
    store: Store, topology: Topology, conn: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, FLAGS)
    runner = FakeRunner()
    run = executor(conn, runner)
    assert run.run_once() is True
    assert run.run_once() is False  # nothing left
    assert runner.calls == [("unset_flags", "payment-service", {"new_receipt_format": True})]
    assert action(owner, action_id) == ("succeeded", "turned off flags on payment-service")
    assert audit(owner, action_id) == [
        ("proposed", "agent"),
        ("approved", "operator"),
        ("started", "executor"),
        ("succeeded", "executor"),
    ]


async def test_proposed_and_rejected_actions_are_never_run(
    store: Store, topology: Topology, conn: psycopg.Connection[Any]
) -> None:
    placed = await store.record_alert(
        alert("f1", "payment-service"), topology, now=NOW, window=WINDOW
    )
    assert placed is not None
    result = await smoke_investigator(topology).investigate("alert")
    await store.save_investigation(
        placed[0], result, provider="f", model="m", started_at=NOW, proposals=[FLAGS, RESTART]
    )
    incident = await store.get_incident(placed[0])
    assert incident is not None
    await store.decide(incident["actions"][1]["id"], approve=False, operator="s", note="", now=NOW)
    runner = FakeRunner()
    assert executor(conn, runner).run_once() is False
    assert runner.calls == []


async def test_actions_run_in_the_order_they_were_approved(
    store: Store, topology: Topology, conn: psycopg.Connection[Any]
) -> None:
    await approved(store, topology, FLAGS, RESTART, minutes=[2, 1])
    runner = FakeRunner()
    run = executor(conn, runner, minutes=3)
    while run.run_once():
        pass
    assert [c[0] for c in runner.calls] == ["restart", "unset_flags"]


async def test_an_approval_left_waiting_too_long_is_not_acted_on(
    store: Store, topology: Topology, conn: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    runner = FakeRunner()
    late = executor(conn, runner, minutes=6)  # approved at NOW, five minutes allowed
    assert late.run_once() is False
    assert runner.calls == []
    assert action(owner, action_id) == (
        "expired",
        "the approval is too old to act on; nothing was run",
    )
    assert audit(owner, action_id)[-1] == ("expired", "executor")


async def test_an_approval_for_a_resolved_incident_is_not_acted_on(
    store: Store, topology: Topology, conn: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    await store.record_alert(
        alert("f1", "payment-service", "resolved"), topology, now=NOW, window=WINDOW
    )
    runner = FakeRunner()
    assert executor(conn, runner).run_once() is False
    assert runner.calls == []
    assert action(owner, action_id)[0] == "expired"


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (ActionFailedError("flags changed"), "flags changed"),
        (RuntimeError("disk full"), "unexpected error: RuntimeError: disk full"),
    ],
)
async def test_a_failing_action_is_recorded_and_the_executor_goes_on(
    store: Store,
    topology: Topology,
    conn: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    error: Exception,
    result: str,
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    assert executor(conn, FakeRunner(error)).run_once() is True
    assert action(owner, action_id) == ("failed", result)
    assert audit(owner, action_id)[-1] == ("failed", "executor")


async def test_a_row_outside_the_allowlist_is_refused_whatever_the_database_says(
    store: Store, topology: Topology, conn: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    owner.execute("UPDATE actions SET service = 'postgres' WHERE id = %s", (action_id,))
    runner = FakeRunner()
    assert executor(conn, runner).run_once() is True
    assert runner.calls == []
    assert action(owner, action_id) == (
        "failed",
        "'postgres' is not a service actions may touch",
    )


async def test_an_action_cut_off_by_a_crash_is_failed_not_rerun(
    store: Store, topology: Topology, conn: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    owner.execute("UPDATE actions SET status = 'running' WHERE id = %s", (action_id,))
    runner = FakeRunner()
    run = executor(conn, runner)
    assert run.recover() == 1
    assert run.run_once() is False
    assert runner.calls == []
    status, result = action(owner, action_id)
    assert status == "failed" and result is not None and "check the system" in result


async def test_the_executor_role_can_do_nothing_else(
    store: Store, topology: Topology, conn: psycopg.Connection[Any]
) -> None:
    _, [action_id] = await approved(store, topology, RESTART)
    refused = [
        "DELETE FROM audit_log",
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM actions",
        f"UPDATE actions SET status = 'approved', decided_by = 'x' WHERE id = '{action_id}'",
        "INSERT INTO incidents (id, title, status, created_at, last_alert_at)"
        " VALUES (gen_random_uuid(), 't', 'pending', now(), now())",
        "SELECT title FROM incidents",
        "SELECT content FROM tool_calls",
    ]
    for statement in refused:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)


# --- the host runner ------------------------------------------------------------


def write_flags(directory: Path, flags: Any) -> Path:
    path = directory / "payment-service.json"
    path.write_text(json.dumps(flags))
    return path


def runner(tmp_path: Path, command: Any = None, **kwargs: Any) -> HostRunner:
    return HostRunner(
        tmp_path, Path("/repo"), restart_timeout_s=60, command=command or Commands([]), **kwargs
    )


def test_unset_flags_removes_exactly_the_approved_flags(tmp_path: Path) -> None:
    path = write_flags(tmp_path, {"new_receipt_format": True, "inventory_timeout_ms": 5, "x": 1})
    result = runner(tmp_path).unset_flags(
        "payment-service", {"new_receipt_format": True, "inventory_timeout_ms": 5}
    )
    assert result == "turned off inventory_timeout_ms, new_receipt_format on payment-service"
    assert json.loads(path.read_text()) == {"x": 1}
    # Readable by the services' non-root user; no temporary file left behind.
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644
    assert [p.name for p in tmp_path.iterdir()] == ["payment-service.json"]


@pytest.mark.parametrize(
    "current",
    [
        {"new_receipt_format": False},  # changed since the approval
        {"other": True},  # already turned off by someone else
    ],
)
def test_unset_flags_refuses_when_the_flags_changed(tmp_path: Path, current: Any) -> None:
    path = write_flags(tmp_path, current)
    with pytest.raises(ActionFailedError, match=r"flags changed since the approval \(new_rec"):
        runner(tmp_path).unset_flags("payment-service", {"new_receipt_format": True})
    assert json.loads(path.read_text()) == current


def test_unset_flags_without_a_file_refuses(tmp_path: Path) -> None:
    with pytest.raises(ActionFailedError, match="flags changed"):
        runner(tmp_path).unset_flags("payment-service", {"new_receipt_format": True})


@pytest.mark.parametrize(("content", "problem"), [("[]", "JSON object"), ("{x", "cannot read")])
def test_unset_flags_refuses_a_broken_file(tmp_path: Path, content: str, problem: str) -> None:
    (tmp_path / "payment-service.json").write_text(content)
    with pytest.raises(ActionFailedError, match=problem):
        runner(tmp_path).unset_flags("payment-service", {"a": True})


class Commands:
    """Plays back (returncode, stdout) per call, records every argv."""

    def __init__(self, replies: Sequence[tuple[int, str] | Exception]) -> None:
        self.replies = list(replies)
        self.argvs: list[list[str]] = []

    def __call__(self, argv: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        self.argvs.append(list(argv))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return subprocess.CompletedProcess(argv, reply[0], reply[1], "boom" if reply[0] else "")


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def test_restart_waits_until_the_service_is_healthy(tmp_path: Path) -> None:
    commands = Commands([(0, ""), (0, "abc123\n"), (0, "starting\n"), (0, "healthy\n")])
    clock = Clock()
    result = runner(tmp_path, commands, sleep=clock.sleep, clock=clock).restart("payment-service")
    assert result == "restarted payment-service; healthy after 2 s"
    compose = ["docker", "compose", "--project-directory", "/repo", "-f"]
    assert commands.argvs[0][:5] == compose
    assert commands.argvs[0][-2:] == ["restart", "payment-service"]
    assert commands.argvs[1][-3:] == ["ps", "-q", "payment-service"]
    assert commands.argvs[2][0:2] == ["docker", "inspect"] and commands.argvs[2][-1] == "abc123"


@pytest.mark.parametrize(
    ("replies", "problem"),
    [
        ([(1, "")], "exited 1: boom"),
        ([subprocess.TimeoutExpired("docker", 60)], "timed out after 60 s"),
        ([(0, ""), (0, "\n")], "has no container"),
    ],
)
def test_restart_failures(
    tmp_path: Path, replies: list[tuple[int, str] | Exception], problem: str
) -> None:
    with pytest.raises(ActionFailedError, match=problem):
        runner(tmp_path, Commands(replies)).restart("payment-service")


def test_restart_gives_up_on_a_service_that_stays_unhealthy(tmp_path: Path) -> None:
    clock = Clock()
    commands = Commands([(0, ""), (0, "abc\n")] + [(0, "unhealthy\n")] * 40)
    with pytest.raises(ActionFailedError, match="still unhealthy after 62 s"):
        runner(tmp_path, commands, sleep=clock.sleep, clock=clock).restart("payment-service")


# --- settings and entry point -----------------------------------------------------


def test_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXECUTOR_DB_PASSWORD", "pw")
    monkeypatch.setenv("POLL_S", "0.5")
    settings = ExecutorSettings.from_env()
    assert (settings.executor_db_password, settings.poll_s) == ("pw", 0.5)
    assert "pw" not in repr(settings)


class StopError(Exception):
    pass


async def test_main_recovers_then_serves_approved_actions(
    store: Store,
    topology: Topology,
    conn: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, [interrupted, waiting] = await approved(store, topology, FLAGS, RESTART)
    owner.execute("UPDATE actions SET status = 'running' WHERE id = %s", (interrupted,))
    # Approved just now, by the database's clock, so the real-clock executor acts on it.
    owner.execute("UPDATE actions SET decided_at = now() WHERE id = %s", (waiting,))
    for name, value in {
        "DB_HOST": settings.db_host,
        "DB_PORT": str(settings.db_port),
        "EXECUTOR_DB_PASSWORD": PASSWORD,
        "FLAGS_DIR": str(tmp_path),
        "POLL_S": "0.01",
    }.items():
        monkeypatch.setenv(name, value)
    restarts: list[str] = []

    def restart(self: HostRunner, service: str) -> str:
        restarts.append(service)
        return "ok"

    monkeypatch.setattr(HostRunner, "restart", restart)

    def stop(_: float) -> None:
        raise StopError

    with pytest.raises(StopError):
        executor_module.main(sleep=stop)  # recovers, runs one action, finds nothing, sleeps
    assert restarts == ["payment-service"]
    assert action(owner, interrupted)[0] == "failed"
    assert action(owner, waiting) == ("succeeded", "ok")
