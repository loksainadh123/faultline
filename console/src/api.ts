// The agent's HTTP API, as the console uses it. The shapes mirror what
// agent/src/incident_agent/store.py returns; times are ISO 8601 strings in UTC.

export const API_BASE = "/api";

// Decisions must carry this header. A page on another origin can only send it after
// a CORS preflight, which neither the agent nor the dev server ever approves.
export const CONSOLE_HEADER = "X-Faultline-Console";

// The same rule the agent applies (app.py, Decision.operator).
export const OPERATOR_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/;

export type IncidentStatus = "pending" | "investigating" | "diagnosed" | "needs_human" | "failed";

export type ActionStatus =
  | "proposed"
  | "approved"
  | "rejected"
  | "expired"
  | "running"
  | "succeeded"
  | "failed";

export interface IncidentSummary {
  id: string;
  title: string;
  status: IncidentStatus;
  created_at: string;
  resolved_at: string | null;
  services: string[];
  severity: string | null;
  root_cause_service: string | null;
  category: string | null;
  confidence: number | null;
  proposed_actions: number;
}

export interface Alert {
  fingerprint: string;
  name: string;
  service: string;
  status: "firing" | "resolved";
  labels: Record<string, string>;
  annotations: Record<string, string>;
  starts_at: string;
  ends_at: string | null;
  received_at: string;
}

export interface Step {
  step: number;
  stop: string;
  input_tokens: number;
  output_tokens: number;
  text: string;
  tool_calls: string[];
  duration_ms: number;
  final_turn: boolean;
}

export interface ToolCall {
  seq: number;
  step: number;
  name: string;
  arguments: Record<string, unknown>;
  tool_call_id: string;
  is_error: boolean;
  content: string;
  duration_ms: number;
  injection_suspected: boolean;
}

export interface Evidence {
  tool_call_id: string;
  observation: string;
  quotes: string[];
  verified: boolean;
  problem: string | null;
}

export interface Diagnosis {
  root_cause_service: string;
  category: string;
  confidence: number;
  submitted_confidence: number;
  summary: string;
  suggested_action: string;
  needs_human: boolean;
  // A second candidate, never the same as the root cause (agent/src/incident_agent/diagnosis.py).
  alternative: { service: string; category: string } | null;
  evidence: Evidence[];
  verified_fraction: number;
}

export interface Investigation {
  id: string;
  provider: string;
  model: string;
  outcome: string;
  error: string | null;
  budget_exhausted: string | null;
  repairs: number;
  input_tokens: number;
  output_tokens: number;
  started_at: string;
  duration_s: number;
  steps: Step[];
  tool_calls: ToolCall[];
  diagnosis: Diagnosis | null;
}

export interface Action {
  id: string;
  incident_id: string;
  investigation_id: string;
  seq: number;
  kind: "unset_flags" | "restart_service";
  service: string;
  flags: Record<string, unknown>;
  reason: string;
  status: ActionStatus;
  proposed_at: string;
  expires_at: string;
  decided_at: string | null;
  decided_by: string | null;
  decision_note: string | null;
  started_at: string | null;
  finished_at: string | null;
  result: string | null;
}

export interface AuditEntry {
  id: number;
  at: string;
  action_id: string;
  event: string;
  actor_kind: "agent" | "operator" | "executor";
  actor: string;
  detail: Record<string, unknown>;
}

export interface Incident {
  id: string;
  title: string;
  status: IncidentStatus;
  created_at: string;
  last_alert_at: string;
  resolved_at: string | null;
  alerts: Alert[];
  investigations: Investigation[];
  actions: Action[];
  audit: AuditEntry[];
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(API_BASE + path, init);
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response));
  }
  return (await response.json()) as T;
}

// FastAPI puts the reason in "detail": a string for our own errors, a list of
// problems when the body failed validation.
async function errorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      return body.detail
        .map((d: { msg?: unknown }) => (typeof d.msg === "string" ? d.msg : "invalid"))
        .join("; ");
    }
  } catch {
    // Not JSON: fall back to the status line.
  }
  return `${response.status} ${response.statusText}`.trim();
}

export function listIncidents(signal?: AbortSignal): Promise<IncidentSummary[]> {
  return request("/incidents?limit=100", { signal });
}

export function getIncident(id: string, signal?: AbortSignal): Promise<Incident> {
  return request(`/incidents/${encodeURIComponent(id)}`, { signal });
}

export function decide(
  actionId: string,
  approve: boolean,
  operator: string,
  note: string,
): Promise<Action> {
  return request(`/actions/${encodeURIComponent(actionId)}/${approve ? "approve" : "reject"}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", [CONSOLE_HEADER]: "1" },
    body: JSON.stringify({ operator, note }),
  });
}
