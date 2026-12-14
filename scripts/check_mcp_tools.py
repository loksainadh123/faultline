"""Calls every MCP tool of the running mcp-observability server over HTTP.

Unit tests answer for Prometheus with canned data, so a renamed metric or label would
pass them. This runs each query_metrics template against the live stack, for every
service its description lists, and expects data back: a template that returns
nothing for a service it claims to cover is a bug (wrong name, wrong label, or a
wrong description). Run after some traffic, so every counter exists.

Usage: python3 scripts/check_mcp_tools.py http://127.0.0.1:8087/mcp
Standard library only. Exit status 1 if any check failed.
"""

import json
import re
import sys
import urllib.request
from typing import Any

TOOLS = {"get_service_topology", "query_metrics", "get_kafka_lag"}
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


def main(url: str) -> int:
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
        result = call(url, "query_metrics", {"template": template, "service": service, "minutes": 5})
        content = result.get("structuredContent") or {}
        detail = result["content"][0]["text"][:120] if result.get("isError") else ""
        check(
            f"query_metrics {template} for {service} returns data",
            not result.get("isError") and has_data(content.get("series", [])),
            detail,
        )

    for group in sorted(tools["get_kafka_lag"]["inputSchema"]["$defs"]["ConsumerGroup"]["enum"]):
        result = call(url, "get_kafka_lag", {"consumer_group": group, "minutes": 5})
        measures = {m["name"]: m for m in (result.get("structuredContent") or {}).get("measures", [])}
        members = [s["last"] for s in measures.get("members", {}).get("series", [])]
        check(f"get_kafka_lag {group}: one member connected", members == [1.0], str(members))
        check(
            f"get_kafka_lag {group}: lag reported",
            has_data(measures.get("total_lag", {}).get("series", [])),
        )

    rejected = call(url, "query_metrics", {"template": "up", "service": "order-service", "x": 1})
    texts = [block["text"] for block in rejected["content"]]
    check(
        "an undeclared argument is rejected with a tool_call_id",
        bool(rejected.get("isError")) and texts[-1].startswith("tool_call_id: tc_"),
        " | ".join(texts),
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
