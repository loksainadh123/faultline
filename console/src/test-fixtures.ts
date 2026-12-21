// Small API objects for tests, shaped like the agent's real answers.
import type { Action, Incident, IncidentSummary, Investigation } from "./api";

export function summary(changes: Partial<IncidentSummary> = {}): IncidentSummary {
  return {
    id: "11111111-1111-1111-1111-111111111111",
    title: "payment-service: error rate above 5%",
    status: "needs_human",
    created_at: "2026-12-20T12:00:00Z",
    resolved_at: null,
    services: ["payment-service"],
    severity: "critical",
    root_cause_service: "payment-service",
    category: "dependency_down",
    confidence: 0.4,
    proposed_actions: 0,
    ...changes,
  };
}

export function action(changes: Partial<Action> = {}): Action {
  return {
    id: "22222222-2222-2222-2222-222222222222",
    incident_id: "11111111-1111-1111-1111-111111111111",
    investigation_id: "33333333-3333-3333-3333-333333333333",
    seq: 0,
    kind: "unset_flags",
    service: "payment-service",
    flags: { slow_mode: true },
    reason: "Turn off the feature flags set on payment-service (slow_mode=true).",
    status: "proposed",
    proposed_at: "2026-12-20T12:01:00Z",
    expires_at: "2026-12-20T12:31:00Z",
    decided_at: null,
    decided_by: null,
    decision_note: null,
    started_at: null,
    finished_at: null,
    result: null,
    ...changes,
  };
}

export function investigation(changes: Partial<Investigation> = {}): Investigation {
  return {
    id: "33333333-3333-3333-3333-333333333333",
    provider: "fake",
    model: "smoke-script",
    outcome: "diagnosed",
    error: null,
    budget_exhausted: null,
    repairs: 0,
    input_tokens: 200,
    output_tokens: 40,
    started_at: "2026-12-20T12:00:30Z",
    duration_s: 1.5,
    steps: [
      {
        step: 0,
        stop: "tool_calls",
        input_tokens: 100,
        output_tokens: 20,
        text: "Checking the topology first.",
        tool_calls: ["get_service_topology"],
        duration_ms: 3,
        final_turn: false,
      },
      {
        step: 1,
        stop: "tool_calls",
        input_tokens: 100,
        output_tokens: 20,
        text: "",
        tool_calls: ["submit_diagnosis"],
        duration_ms: 2,
        final_turn: false,
      },
    ],
    tool_calls: [
      {
        seq: 0,
        step: 0,
        name: "get_service_topology",
        arguments: {},
        tool_call_id: "tc_0000000000000001",
        is_error: false,
        content: '{"nodes": {"payment-service": {}}}',
        duration_ms: 24,
        injection_suspected: false,
      },
    ],
    diagnosis: {
      root_cause_service: "payment-service",
      category: "dependency_down",
      confidence: 0.4,
      submitted_confidence: 0.8,
      summary: "Payments fail because the provider is unreachable.",
      suggested_action: "Check the provider.",
      needs_human: true,
      alternative: null,
      evidence: [
        {
          tool_call_id: "tc_0000000000000001",
          observation: "The topology lists payment-service.",
          quotes: ["payment-service"],
          verified: true,
          problem: null,
        },
      ],
      verified_fraction: 1,
    },
    ...changes,
  };
}

export function incident(changes: Partial<Incident> = {}): Incident {
  return {
    id: "11111111-1111-1111-1111-111111111111",
    title: "payment-service: error rate above 5%",
    status: "needs_human",
    created_at: "2026-12-20T12:00:00Z",
    last_alert_at: "2026-12-20T12:00:00Z",
    resolved_at: null,
    alerts: [],
    investigations: [investigation()],
    actions: [action()],
    audit: [],
    ...changes,
  };
}

/** A fetch stand-in that answers with this status and JSON body. */
export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
