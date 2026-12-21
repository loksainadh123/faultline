import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { EvalReport } from "../evals";
import { ReportView } from "./EvalsPage";

const report: EvalReport = {
  created_at: "2026-12-20T21:23:27Z",
  git_commit: "11a9dcf",
  mode: "replay",
  provider: "gemini",
  model: "gemini-flash",
  undetected: [],
  results: [
    {
      run_id: "r1",
      scenario_id: "redis-down",
      variant: "V3",
      repeat: 1,
      outcome: "diagnosed",
      error: null,
      root_cause_service: "payment-service",
      category: "bad_deploy",
      truth_service: "redis",
      truth_category: "dependency_down",
      root_cause_correct: false,
      service_correct: false,
      category_correct: false,
      top2_correct: false,
      evidence_items: 2,
      evidence_unverified: 1,
      tool_calls: 5,
      estimated_cost_usd: 0.01,
      duration_s: 20,
    },
  ],
};

it("renders the variant table and the misses", () => {
  render(<ReportView report={report} />);
  const variants = screen.getByRole("table", { name: "Per variant" });
  const row = within(variants).getByRole("row", { name: /V3/ });
  expect(row.textContent).toContain("0/1 (0%)");
  expect(row.textContent).toContain("1/2 (50%)");
  const misses = screen.getByRole("table", { name: "Runs that missed the root cause (1)" });
  expect(misses.textContent).toContain("redis / dependency down");
});
