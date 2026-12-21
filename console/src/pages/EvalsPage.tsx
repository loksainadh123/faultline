import { useEffect, useId, useState } from "react";
import { type EvalReport, formatCount, summarize } from "../evals";
import { formatSeconds, formatTime, humanize } from "../format";

// Bundled when the console is built, each report in its own chunk, loaded only when
// picked. Names start with a UTC timestamp, so sorting them puts the newest first.
const REPORTS = import.meta.glob<EvalReport>("../../../evals/reports/*.json", {
  import: "default",
});
const NAMES = Object.keys(REPORTS).sort().reverse();

export function EvalsPage() {
  const [chosen, setChosen] = useState(NAMES[0]);
  const [loaded, setLoaded] = useState<{ name: string; report: EvalReport }>();
  const [error, setError] = useState<{ name: string; message: string }>();
  const pickerId = useId();

  useEffect(() => {
    if (!chosen) return;
    let current = true;
    REPORTS[chosen]?.()
      .then((report) => {
        if (current) setLoaded({ name: chosen, report });
      })
      .catch((e: unknown) => {
        if (current) setError({ name: chosen, message: e instanceof Error ? e.message : String(e) });
      });
    return () => {
      current = false;
    };
  }, [chosen]);

  // Only the chosen report: a slow load must not show under another report's name.
  const report = loaded && loaded.name === chosen ? loaded.report : undefined;
  return (
    <>
      <h1>Evals</h1>
      {NAMES.length === 0 ? (
        <p>
          No eval reports yet. Run <code>make eval-replay</code> to make one.
        </p>
      ) : (
        <div className="field">
          <label htmlFor={pickerId}>Report</label>
          <select id={pickerId} value={chosen} onChange={(e) => setChosen(e.target.value)}>
            {NAMES.map((name) => (
              <option key={name} value={name}>
                {fileName(name)}
              </option>
            ))}
          </select>
        </div>
      )}
      {error && error.name === chosen && (
        <p className="problem" role="alert">
          Could not load the report: {error.message}
        </p>
      )}
      {report && <ReportView report={report} />}
    </>
  );
}

export function ReportView({ report }: { report: EvalReport }) {
  const summaries = summarize(report.results);
  const misses = report.results.filter((r) => !r.root_cause_correct);
  return (
    <>
      <p className="muted">
        {report.mode} run · {report.provider}/{report.model} · {formatTime(report.created_at)} ·
        commit {report.git_commit} · {report.results.length} runs. Confidence intervals are in{" "}
        <code>EVALS.md</code>.
      </p>
      <table>
        <caption>Per variant</caption>
        <thead>
          <tr>
            <th scope="col">Variant</th>
            <th scope="col">Root cause</th>
            <th scope="col">Service</th>
            <th scope="col">Category</th>
            <th scope="col">Top-2</th>
            <th scope="col">Hallucinated evidence</th>
            <th scope="col">No diagnosis</th>
            <th scope="col">Median time</th>
            <th scope="col">Tool calls</th>
            <th scope="col">Est. cost</th>
          </tr>
        </thead>
        <tbody>
          {summaries.map((s) => (
            <tr key={s.variant}>
              <th scope="row">{s.variant}</th>
              <td>{formatCount(s.rootCause)}</td>
              <td>{formatCount(s.service)}</td>
              <td>{formatCount(s.category)}</td>
              <td>{formatCount(s.top2)}</td>
              <td>{formatCount(s.unverifiedEvidence)}</td>
              <td>{s.noDiagnosis}</td>
              <td>{formatSeconds(s.medianSeconds)}</td>
              <td>{s.meanToolCalls == null ? "–" : s.meanToolCalls.toFixed(1)}</td>
              <td>{s.meanCostUsd == null ? "–" : `$${s.meanCostUsd.toFixed(4)}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table>
        <caption>Runs that missed the root cause ({misses.length})</caption>
        <thead>
          <tr>
            <th scope="col">Scenario</th>
            <th scope="col">Variant</th>
            <th scope="col">Answer</th>
            <th scope="col">Truth</th>
          </tr>
        </thead>
        <tbody>
          {misses.map((r) => (
            <tr key={`${r.run_id}-${r.variant}-${r.repeat}`}>
              <td>{r.scenario_id}</td>
              <td>{r.variant}</td>
              <td>
                {r.root_cause_service
                  ? `${r.root_cause_service} / ${humanize(r.category ?? "")}`
                  : (r.error ?? "no diagnosis")}
              </td>
              <td>
                {r.truth_service} / {humanize(r.truth_category)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {report.undetected.length > 0 && (
        <p>
          Not counted: {report.undetected.length} fault(s) raised no alert in time, so the
          agent was never asked.
        </p>
      )}
    </>
  );
}

function fileName(path: string): string {
  return path.split("/").at(-1) ?? path;
}
