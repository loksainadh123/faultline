"""`search_logs`: log lines from Loki, with the LogQL built on the server.

The model picks a source, a minimum level and a plain text to look for; it never
writes LogQL. The text is escaped into a literal, so it can't add filters, parsers
or other streams to the query.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, Field

from mcp_observability.errors import ToolCallError
from mcp_observability.http_json import Backend
from mcp_observability.metrics import Minutes, iso, window
from mcp_observability.toolkit import ToolFn, ToolOutput


class LogSource(StrEnum):
    """Containers whose logs the agent may read.

    Two that Loki also holds are left out on purpose: toxiproxy, whose logs name the
    injected fault (the answer the eval is checking for), and mcp-observability,
    whose logs are this server's record of the agent's own tool calls.
    """

    ORDER = "order-service"
    PAYMENT = "payment-service"
    INVENTORY = "inventory-service"
    NOTIFICATION = "notification-service"
    POSTGRES = "postgres"
    REDIS = "redis"
    REDPANDA = "redpanda"


class LogLevel(StrEnum):
    ERROR = "error"
    WARN = "warn"
    INFO = "info"
    DEBUG = "debug"


# Loki's detected_level for each minimum level: that level and everything more severe.
# Lines Loki can't classify ("unknown") appear only when no level is given.
_AT_LEAST: dict[LogLevel, str] = {
    LogLevel.ERROR: "error|critical|fatal",
    LogLevel.WARN: "warn|error|critical|fatal",
    LogLevel.INFO: "info|warn|error|critical|fatal",
    LogLevel.DEBUG: "trace|debug|info|warn|error|critical|fatal",
}

# Fields every JSON log line has; the rest (order_id, outcome, ...) are kept as `fields`.
_STANDARD_FIELDS = {
    "@timestamp",
    "@version",
    "level",
    "level_value",
    "logger_name",
    "thread_name",
    "message",
    "trace_id",
    "span_id",
    "stack_trace",
    "tags",
}
MAX_MESSAGE_CHARS = 1_000
MAX_FIELD_CHARS = 200
MAX_FIELDS = 15
MAX_STACK_LINES = 20
MAX_STACK_CHARS = 2_000

Contains = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=200,
        # No control characters: a newline has no business in a one-line filter.
        pattern=r"^[^\x00-\x1f\x7f]*$",
        description="Only lines containing this text (case-insensitive, matched literally).",
    ),
]
Limit = Annotated[int, Field(ge=1, le=100, description="Most lines to return, newest first.")]

_RE2_SPECIAL = set("\\.+*?()|[]{}^$")


def _re2_literal(text: str) -> str:
    return "".join("\\" + ch if ch in _RE2_SPECIAL else ch for ch in text)


def _logql_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_logql(source: LogSource, level: LogLevel | None, contains: str | None) -> str:
    query = f'{{service_name="{source.value}"}}'
    if contains is not None:
        query += f" |~ {_logql_string('(?i)' + _re2_literal(contains))}"
    if level is not None:
        query += f' | detected_level=~"{_AT_LEAST[level]}"'
    return query


class LogEntry(BaseModel):
    time: str
    level: str
    message: str
    logger: str | None = None
    # Pass it to get_trace to see the request this line was written in.
    trace_id: str | None = None
    fields: dict[str, str | int | float | bool | None] = {}
    stack_trace: str | None = None


class LogSearchResult(ToolOutput):
    items_field = "entries"

    source: LogSource
    level: LogLevel | None
    contains: str | None
    start: str
    end: str
    logql: str
    # Lines matching in the whole range; more than len(entries) means the limit cut it.
    matched: int
    entries: list[LogEntry]


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"


def _stack(trace: str) -> str:
    lines = trace.splitlines()
    kept = "\n".join(lines[:MAX_STACK_LINES])
    if len(lines) > MAX_STACK_LINES:
        kept += f"\n... [{len(lines) - MAX_STACK_LINES} more lines]"
    return _cut(kept, MAX_STACK_CHARS)


def _scalar(value: Any) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool | int | float):
        return value
    return _cut(value if isinstance(value, str) else json.dumps(value), MAX_FIELD_CHARS)


def parse_entry(ts_ns: str, line: str, metadata: dict[str, str]) -> LogEntry:
    """One Loki value: the services' JSON lines are unpacked, anything else kept as text."""
    try:
        parsed = json.loads(line)
    except ValueError:
        parsed = None
    time = datetime.fromtimestamp(int(ts_ns) / 1e9, UTC).isoformat(timespec="milliseconds")
    level = metadata.get("detected_level", "unknown")
    trace_id = metadata.get("trace_id")
    if not isinstance(parsed, dict):
        return LogEntry(
            time=time, level=level, message=_cut(line, MAX_MESSAGE_CHARS), trace_id=trace_id
        )
    extra = [(k, v) for k, v in parsed.items() if k not in _STANDARD_FIELDS]
    stack = parsed.get("stack_trace")
    return LogEntry(
        time=time,
        level=level,
        message=_cut(str(parsed.get("message", "")), MAX_MESSAGE_CHARS),
        logger=parsed.get("logger_name"),
        trace_id=trace_id or parsed.get("trace_id"),
        fields={k: _scalar(v) for k, v in extra[:MAX_FIELDS]},
        stack_trace=_stack(stack) if isinstance(stack, str) else None,
    )


def make_search_logs(
    loki: Backend, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ToolFn:
    async def search_logs(
        source: LogSource,
        level: LogLevel | None = None,
        contains: Contains = None,
        minutes: Minutes = 15,
        limit: Limit = 30,
    ) -> LogSearchResult:
        """Search one container's logs over the last `minutes`, newest first. `level`
        keeps lines at that level or more severe; `contains` keeps lines with that text.
        Most postgres, redis and redpanda lines have no detectable level and show only
        when `level` is left out (their errors and fatals are detected). Returns how
        many lines matched in the whole range, and up to `limit` of them with message,
        logger, trace_id, extra fields and a shortened stack trace."""
        span = window(now(), minutes)
        logql = build_logql(source, level, contains)
        start_ns = str(int(span.start.timestamp() * 1e9))
        end_ns = str(int(span.end.timestamp() * 1e9))
        lines = await loki.get_json(
            "/loki/api/v1/query_range",
            {
                "query": logql,
                "start": start_ns,
                "end": end_ns,
                "limit": str(limit),
                "direction": "backward",
            },
        )
        counted = await loki.get_json(
            "/loki/api/v1/query",
            {"query": f"sum(count_over_time({logql} [{minutes}m]))", "time": end_ns},
        )
        values = [
            (ts, line, stream["stream"])
            for stream in _result(lines, "streams")
            for ts, line in stream["values"]
        ]
        # Each stream comes back sorted; merged, they need sorting again.
        values.sort(key=lambda v: int(v[0]), reverse=True)
        vector = _result(counted, "vector")
        return LogSearchResult(
            source=source,
            level=level,
            contains=contains,
            start=iso(span.start.timestamp()),
            end=iso(span.end.timestamp()),
            logql=logql,
            matched=int(float(vector[0]["value"][1])) if vector else 0,
            entries=[parse_entry(ts, line, meta) for ts, line, meta in values[:limit]],
        )

    return search_logs


def _result(body: Any, kind: str) -> list[dict[str, Any]]:
    if not isinstance(body, dict) or body.get("status") != "success":
        raise ToolCallError(f"Loki answered without success: {str(body)[:200]}")
    data = body["data"]
    if data.get("resultType") != kind:
        raise ToolCallError(f"Loki returned {data.get('resultType')!r}, expected {kind}")
    result: list[dict[str, Any]] = data["result"]
    return result
