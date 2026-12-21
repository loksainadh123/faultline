import type { Diagnosis, ToolCall } from "../api";
import { formatPercent, humanize } from "../format";
import { exploreLink } from "../grafana";

interface Props {
  diagnosis: Diagnosis;
  // The investigation's tool calls, to link each piece of evidence into Grafana.
  toolCalls: ToolCall[];
}

export function DiagnosisView({ diagnosis, toolCalls }: Props) {
  const links = new Map(toolCalls.map((call) => [call.tool_call_id, exploreLink(call)]));
  const lowered = diagnosis.confidence < diagnosis.submitted_confidence;
  return (
    <section aria-labelledby="diagnosis">
      <h2 id="diagnosis">Diagnosis</h2>
      <dl className="facts">
        <dt>Root cause</dt>
        <dd>
          <strong>{diagnosis.root_cause_service}</strong> · {humanize(diagnosis.category)}
        </dd>
        <dt>Confidence</dt>
        <dd>
          {formatPercent(diagnosis.confidence)}
          {lowered && (
            <span className="muted">
              {" "}
              (the model said {formatPercent(diagnosis.submitted_confidence)}; lowered because
              not all evidence checked out)
            </span>
          )}
        </dd>
        {diagnosis.alternative && (
          <>
            <dt>Second guess</dt>
            <dd>
              <strong>{diagnosis.alternative.service}</strong> ·{" "}
              {humanize(diagnosis.alternative.category)}
            </dd>
          </>
        )}
        <dt>Needs a human</dt>
        <dd>{diagnosis.needs_human ? "Yes" : "No"}</dd>
      </dl>
      <p className="prose">{diagnosis.summary}</p>
      <p className="prose">
        <span className="label">The model's suggestion (advice only, never run): </span>
        {diagnosis.suggested_action}
      </p>

      <h3>Evidence ({formatPercent(diagnosis.verified_fraction)} verified)</h3>
      <ul className="evidence">
        {diagnosis.evidence.map((item, i) => (
          <li key={i}>
            <span className={item.verified ? "check ok" : "check bad"}>
              {item.verified ? "Verified" : "Not verified"}
            </span>{" "}
            {item.observation}
            {item.problem && <div className="problem">{item.problem}</div>}
            {item.quotes.length > 0 && (
              <ul className="quotes">
                {item.quotes.map((quote, j) => (
                  <li key={j}>
                    <q>{quote}</q>
                  </li>
                ))}
              </ul>
            )}
            <a href={`#${item.tool_call_id}`} onClick={() => openToolCall(item.tool_call_id)}>
              From tool call {item.tool_call_id}
            </a>
            {links.get(item.tool_call_id) && (
              <>
                {" · "}
                <a href={links.get(item.tool_call_id)} target="_blank" rel="noreferrer">
                  Open in Grafana Explore (sign-in needed)
                </a>
              </>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

// The tool call is a closed <details> in the timeline below: open it before the
// browser scrolls there, so the reader lands on its output, not on a summary line.
function openToolCall(id: string): void {
  const target = document.getElementById(id);
  if (target instanceof HTMLDetailsElement) target.open = true;
}
