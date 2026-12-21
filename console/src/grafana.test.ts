import { describe, expect, it } from "vitest";
import type { ToolCall } from "./api";
import { exploreLink } from "./grafana";

function call(name: string, output: unknown, changes: Partial<ToolCall> = {}): ToolCall {
  return {
    seq: 0,
    step: 0,
    name,
    arguments: {},
    tool_call_id: "tc_1",
    is_error: false,
    content: typeof output === "string" ? output : JSON.stringify(output),
    duration_ms: 10,
    injection_suspected: false,
    ...changes,
  };
}

function pane(link: string | undefined) {
  expect(link).toBeDefined();
  const url = new URL(link ?? "");
  expect(url.origin + url.pathname).toBe("http://localhost:3000/explore");
  return JSON.parse(url.searchParams.get("panes") ?? "").a;
}

describe("exploreLink", () => {
  it("reruns a metrics query over the same window", () => {
    const a = pane(
      exploreLink(
        call("query_metrics", {
          promql: 'sum(rate(http_server_requests_seconds_count{job="payment-service"}[1m]))',
          start: "2026-12-20T12:00:00Z",
          end: "2026-12-20T12:15:00Z",
        }),
      ),
    );
    expect(a.datasource).toBe("prometheus");
    expect(a.queries[0]).toMatchObject({
      refId: "A",
      datasource: { type: "prometheus", uid: "prometheus" },
      expr: 'sum(rate(http_server_requests_seconds_count{job="payment-service"}[1m]))',
    });
    expect(a.range).toEqual({
      from: String(Date.parse("2026-12-20T12:00:00Z")),
      to: String(Date.parse("2026-12-20T12:15:00Z")),
    });
  });

  it("reruns log and span searches", () => {
    const window = { start: "2026-12-20T12:00:00Z", end: "2026-12-20T12:15:00Z" };
    expect(pane(exploreLink(call("search_logs", { logql: '{service_name="x"}', ...window }))).queries[0]).toMatchObject({
      datasource: { uid: "loki" },
      expr: '{service_name="x"}',
    });
    expect(
      pane(exploreLink(call("find_slow_spans", { traceql: "{ duration > 1s }", ...window }))).queries[0],
    ).toMatchObject({ datasource: { uid: "tempo" }, queryType: "traceql", query: "{ duration > 1s }" });
  });

  it("opens a trace with a minute either side", () => {
    const a = pane(
      exploreLink(call("get_trace", { trace_id: "abc123", start: "2026-12-20T12:00:00Z", duration_ms: 500 })),
    );
    expect(a.queries[0]).toMatchObject({ queryType: "traceql", query: "abc123" });
    const start = Date.parse("2026-12-20T12:00:00Z");
    expect(a.range).toEqual({ from: String(start - 60_000), to: String(start + 500 + 60_000) });
  });

  it("gives no link when there is nothing to show or the output is not as expected", () => {
    const window = { start: "2026-12-20T12:00:00Z", end: "2026-12-20T12:15:00Z" };
    expect(exploreLink(call("get_service_topology", { nodes: {} }))).toBeUndefined();
    expect(exploreLink(call("query_metrics", "not json"))).toBeUndefined();
    expect(exploreLink(call("query_metrics", { promql: 42, ...window }))).toBeUndefined();
    expect(exploreLink(call("query_metrics", { promql: "up", start: "soon", end: "later" }))).toBeUndefined();
    expect(exploreLink(call("get_trace", { trace_id: "abc", start: "2026-12-20T12:00:00Z" }))).toBeUndefined();
    expect(exploreLink(call("query_metrics", { promql: "up", ...window }, { is_error: true }))).toBeUndefined();
  });
});
