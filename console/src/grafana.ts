import type { ToolCall } from "./api";

// Grafana as Compose publishes it (127.0.0.1:3000). "localhost", the address the
// README gives, so a Grafana sign-in made there applies to these links too.
export const GRAFANA_URL = "http://localhost:3000";

// The fixed datasource UIDs from infra/grafana/provisioning/datasources.
type Datasource = "prometheus" | "loki" | "tempo";

/**
 * A Grafana Explore link that reruns what a tool call looked at: the same PromQL,
 * LogQL or TraceQL over the same time window, or the same trace. Built from the
 * tool's output, which records the exact query and window it used; undefined for
 * tools with nothing to show in Grafana, and for output that is cut or malformed.
 * Explore needs a Grafana sign-in: the anonymous Viewer role can only open dashboards.
 */
export function exploreLink(call: ToolCall): string | undefined {
  if (call.is_error) return undefined;
  const output = parse(call.content);
  if (!output) return undefined;
  switch (call.name) {
    case "query_metrics":
      return pane("prometheus", { expr: output.promql }, output.start, output.end);
    case "search_logs":
      return pane("loki", { expr: output.logql }, output.start, output.end);
    case "find_slow_spans":
      return pane("tempo", { queryType: "traceql", query: output.traceql }, output.start, output.end);
    case "get_trace":
      return traceLink(output);
    default:
      return undefined;
  }
}

function traceLink(output: Record<string, unknown>): string | undefined {
  const start = time(output.start);
  const duration = output.duration_ms;
  if (start === undefined || typeof duration !== "number") return undefined;
  // A minute either side, so the spans' logs and metrics around them are in range too.
  return url("tempo", { queryType: "traceql", query: output.trace_id }, start - 60_000, start + duration + 60_000);
}

function pane(
  datasource: Datasource,
  query: Record<string, unknown>,
  start: unknown,
  end: unknown,
): string | undefined {
  const from = time(start);
  const to = time(end);
  return from === undefined || to === undefined ? undefined : url(datasource, query, from, to);
}

function url(
  datasource: Datasource,
  query: Record<string, unknown>,
  from: number,
  to: number,
): string | undefined {
  // Every query field is a string the tool wrote; anything else means a different
  // shape than expected, so no link rather than a broken one.
  if (!Object.values(query).every((v) => typeof v === "string" && v.length > 0)) return undefined;
  const panes = {
    a: {
      datasource,
      queries: [{ refId: "A", datasource: { type: datasource, uid: datasource }, ...query }],
      range: { from: String(from), to: String(to) },
    },
  };
  const link = new URL("/explore", GRAFANA_URL);
  link.searchParams.set("schemaVersion", "1");
  link.searchParams.set("panes", JSON.stringify(panes));
  link.searchParams.set("orgId", "1");
  return link.toString();
}

function parse(content: string): Record<string, unknown> | undefined {
  try {
    const value: unknown = JSON.parse(content);
    return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : undefined;
  } catch {
    return undefined;
  }
}

function time(value: unknown): number | undefined {
  if (typeof value !== "string") return undefined;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : undefined;
}
