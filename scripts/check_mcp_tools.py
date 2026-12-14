"""Calls every MCP tool of the running mcp-observability server over HTTP.

Unit tests answer for Prometheus, Loki and Tempo with canned data, so a renamed metric,
label or attribute would pass them. This runs each query_metrics template against the
live stack, for every service its description lists, and expects data back: a template
that returns nothing for a service it claims to cover is a bug (wrong name, wrong label,
or a wrong description). It also searches every log source, fetches the trace of the
smoke order by its id, follows a slow span to its trace and reads the deploy log.
Run after some traffic, so every counter exists.

Usage: python3 scripts/check_mcp_tools.py http://127.0.0.1:8087/mcp <trace id>
Standard library only. Exit status 1 if any check failed.
"""

import json
import re
import sys
import urllib.request
from typing import Any

TOOLS = {
    "get_service_topology",
    "query_metrics",
    "get_kafka_lag",
    "search_logs",
    "get_trace",
    "find_slow_spans",
    "get_recent_deploys",
    "search_runbooks",
}
APPS = {"order-service", "payment-service", "inventory-service", "notification-service"}
# "- <template>: <meaning> (<unit>; <service>, <service>)" lines of the description.
TEMPLATE_LINE = re.compile(r"^- (\w+): .*; ([a-z, -]+)\)$")

failures = 0


def check(description: str, ok: bool, detail: str = "") -> None:
    global failures
    print(f"    {'ok  ' if ok else 'FAIL'}  {description}{f' ({detail})' if detail else ''}")
    failures += not ok


def rpc(url: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        result: dict[str, Any] = json.load(response)["result"]
        return result


def call(url: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return rpc(url, "tools/call", {"name": tool, "arguments": arguments})


def has_data(series: list[dict[str, Any]]) -> bool:
    return any(v is not None for s in series for _, v in s["points"])


def error_text(result: dict[str, Any]) -> str:
    return " | ".join(block["text"] for block in result["content"]) if result.get("isError") else ""


def main(url: str, trace_id: str) -> int:
    tools = {t["name"]: t for t in rpc(url, "tools/list", {})["tools"]}
    check("exactly the expected tools", set(tools) == TOOLS, ", ".join(sorted(tools)))
    check(
        "every tool is marked read-only",
        all(t.get("annotations", {}).get("readOnlyHint") is True for t in tools.values()),
    )

    topology = call(url, "get_service_topology", {})
    nodes = topology.get("structuredContent", {}).get("nodes", {})
    check("topology has 11 nodes", len(nodes) == 11, str(len(nodes)))

    pairs = [
        (m.group(1), service.strip())
        for line in tools["query_metrics"]["description"].splitlines()
        if (m := TEMPLATE_LINE.match(line))
        for service in m.group(2).split(",")
    ]
    check("description lists 40 template/service pairs", len(pairs) == 40, str(len(pairs)))
    for template, service in pairs:
        result = call(
            url, "query_metrics", {"template": template, "service": service, "minutes": 5}
        )
        content = result.get("structuredContent") or {}
        detail = result["content"][0]["text"][:120] if result.get("isError") else ""
        check(
            f"query_metrics {template} for {service} returns data",
            not result.get("isError") and has_data(content.get("series", [])),
            detail,
        )

    for group in sorted(tools["get_kafka_lag"]["inputSchema"]["$defs"]["ConsumerGroup"]["enum"]):
        result = call(url, "get_kafka_lag", {"consumer_group": group, "minutes": 5})
        measures = {
            m["name"]: m for m in (result.get("structuredContent") or {}).get("measures", [])
        }
        members = [s["last"] for s in measures.get("members", {}).get("series", [])]
        check(f"get_kafka_lag {group}: one member connected", members == [1.0], str(members))
        check(
            f"get_kafka_lag {group}: lag reported",
            has_data(measures.get("total_lag", {}).get("series", [])),
        )

    check_logs(url, tools["search_logs"])
    check_traces(url, trace_id)

    result = call(url, "get_recent_deploys", {"hours": 168})
    times = [d["deployed_at"] for d in (result.get("structuredContent") or {}).get("deploys", [])]
    check(
        "get_recent_deploys reads the deploy log, newest first",
        not result.get("isError") and times == sorted(times, reverse=True),
        error_text(result) or f"{len(times)} deploys",
    )

    rejected = call(url, "query_metrics", {"template": "up", "service": "order-service", "x": 1})
    texts = [block["text"] for block in rejected["content"]]
    check(
        "an undeclared argument is rejected with a tool_call_id",
        bool(rejected.get("isError")) and texts[-1].startswith("tool_call_id: tc_"),
        " | ".join(texts),
    )
    return 1 if failures else 0


def check_logs(url: str, tool: dict[str, Any]) -> None:
    sources = tool["inputSchema"]["$defs"]["LogSource"]["enum"]
    check(
        "search_logs offers neither toxiproxy nor its own logs",
        not {"toxiproxy", "mcp-observability"} & set(sources),
        ", ".join(sources),
    )
    for source in sorted(sources):
        # No level: most infra lines have none Loki can detect (see the tool description).
        result = call(url, "search_logs", {"source": source, "minutes": 60, "limit": 5})
        entries = (result.get("structuredContent") or {}).get("entries", [])
        # Infra containers can be quiet for an hour; the services log every request.
        wanted = source not in APPS or bool(entries)
        check(
            f"search_logs {source}",
            not result.get("isError") and wanted,
            error_text(result) or f"{len(entries)} entries",
        )
    result = call(url, "search_logs", {"source": "toxiproxy"})
    check("search_logs refuses toxiproxy", bool(result.get("isError")), error_text(result)[:80])


def check_traces(url: str, trace_id: str) -> None:
    result = call(url, "get_trace", {"trace_id": trace_id})
    services = set((result.get("structuredContent") or {}).get("services", []))
    check(
        "get_trace of the smoke order has spans from every service",
        services == APPS,
        error_text(result) or ", ".join(sorted(services)),
    )

    result = call(
        url, "find_slow_spans", {"service": "order-service", "min_duration_ms": 1, "minutes": 5}
    )
    spans = (result.get("structuredContent") or {}).get("spans", [])
    check(
        "find_slow_spans finds order-service spans",
        not result.get("isError") and bool(spans),
        error_text(result) or f"{len(spans)} spans",
    )
    if spans:
        slowest = spans[0]
        result = call(url, "get_trace", {"trace_id": slowest["trace_id"]})
        ids = {s["span_id"] for s in (result.get("structuredContent") or {}).get("spans", [])}
        check(
            "the slowest span's trace contains that span",
            slowest["span_id"] in ids,
            error_text(result) or slowest["trace_id"],
        )

    result = call(url, "get_trace", {"trace_id": "0" * 31 + "1"})
    check(
        "an unknown trace is reported as not found",
        bool(result.get("isError")) and "not found" in error_text(result),
        error_text(result)[:80],
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
