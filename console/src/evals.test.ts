import { describe, expect, it } from "vitest";
import { type EvalResult, formatCount, median, summarize } from "./evals";

function result(changes: Partial<EvalResult>): EvalResult {
  return {
    run_id: "r1",
    scenario_id: "bad-deploy-npe",
    variant: "V3",
    repeat: 1,
    outcome: "diagnosed",
    error: null,
    root_cause_service: "payment-service",
    category: "bad_deploy",
    truth_service: "payment-service",
    truth_category: "bad_deploy",
    root_cause_correct: true,
    service_correct: true,
    category_correct: true,
    top2_correct: true,
    evidence_items: 3,
    evidence_unverified: 0,
    tool_calls: 6,
    estimated_cost_usd: 0.02,
    duration_s: 30,
    ...changes,
  };
}

describe("summarize", () => {
  it("counts each variant on its own", () => {
    const [v0, v3] = summarize([
      result({ variant: "V3" }),
      result({
        variant: "V3",
        root_cause_correct: false,
        category_correct: false,
        evidence_unverified: 1,
        duration_s: 50,
      }),
      result({ variant: "V0", outcome: "failed", root_cause_correct: false, estimated_cost_usd: null }),
    ]);
    expect(v0?.variant).toBe("V0");
    expect(v0?.noDiagnosis).toBe(1);
    // One run has no price, so no mean cost rather than a mean of the others.
    expect(v0?.meanCostUsd).toBeNull();
    expect(v3?.rootCause).toEqual({ k: 1, n: 2 });
    expect(v3?.service).toEqual({ k: 2, n: 2 });
    expect(v3?.unverifiedEvidence).toEqual({ k: 1, n: 6 });
    expect(v3?.medianSeconds).toBe(40);
    expect(v3?.meanCostUsd).toBeCloseTo(0.02);
  });

  it("formats counts and medians", () => {
    expect(formatCount({ k: 2, n: 3 })).toBe("2/3 (67%)");
    expect(formatCount({ k: 0, n: 0 })).toBe("–");
    expect(median([])).toBeNull();
    expect(median([3, 1, 2])).toBe(2);
  });
});
