// Eval reports (evals/reports/*.json, written by `make eval-live` / `make eval-replay`)
// and the per-variant counts the evals page shows. The fields are a subset of
// evals/src/evals/scoring.py's Result; EVALS.md adds confidence intervals.

export interface EvalResult {
  run_id: string;
  scenario_id: string;
  variant: string;
  repeat: number;
  outcome: string;
  error: string | null;
  root_cause_service: string | null;
  category: string | null;
  truth_service: string;
  truth_category: string;
  root_cause_correct: boolean;
  service_correct: boolean;
  category_correct: boolean;
  top2_correct: boolean;
  evidence_items: number;
  evidence_unverified: number;
  tool_calls: number;
  estimated_cost_usd: number | null;
  duration_s: number;
}

export interface EvalReport {
  created_at: string;
  git_commit: string;
  mode: "live" | "replay";
  provider: string;
  model: string;
  results: EvalResult[];
  undetected: string[];
}

export interface Count {
  k: number;
  n: number;
}

export interface VariantSummary {
  variant: string;
  runs: number;
  noDiagnosis: number;
  rootCause: Count;
  service: Count;
  category: Count;
  top2: Count;
  unverifiedEvidence: Count;
  medianSeconds: number | null;
  meanToolCalls: number | null;
  // Only when every run has a price: a mean over some runs would mislead.
  meanCostUsd: number | null;
}

export function summarize(results: EvalResult[]): VariantSummary[] {
  const variants = [...new Set(results.map((r) => r.variant))].sort();
  return variants.map((variant) => {
    const runs = results.filter((r) => r.variant === variant);
    const count = (test: (r: EvalResult) => boolean): Count => ({
      k: runs.filter(test).length,
      n: runs.length,
    });
    const costs = runs.flatMap((r) => (r.estimated_cost_usd == null ? [] : [r.estimated_cost_usd]));
    return {
      variant,
      runs: runs.length,
      noDiagnosis: runs.filter((r) => r.outcome !== "diagnosed").length,
      rootCause: count((r) => r.root_cause_correct),
      service: count((r) => r.service_correct),
      category: count((r) => r.category_correct),
      top2: count((r) => r.top2_correct),
      unverifiedEvidence: {
        k: sum(runs.map((r) => r.evidence_unverified)),
        n: sum(runs.map((r) => r.evidence_items)),
      },
      medianSeconds: median(runs.map((r) => r.duration_s)),
      meanToolCalls: runs.length ? sum(runs.map((r) => r.tool_calls)) / runs.length : null,
      meanCostUsd: runs.length && costs.length === runs.length ? sum(costs) / costs.length : null,
    };
  });
}

export function formatCount({ k, n }: Count): string {
  return n === 0 ? "–" : `${k}/${n} (${Math.round((100 * k) / n)}%)`;
}

function sum(values: number[]): number {
  return values.reduce((total, v) => total + v, 0);
}

export function median(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  const upper = sorted[middle] ?? 0;
  return sorted.length % 2 ? upper : ((sorted[middle - 1] ?? 0) + upper) / 2;
}
