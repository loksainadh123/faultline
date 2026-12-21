import type { Investigation, ToolCall } from "../api";
import { formatSeconds, formatTime, humanize, prettyJson } from "../format";
import { exploreLink } from "../grafana";

/** Every model step and the tool calls it made, in order. */
export function Timeline({ investigation }: { investigation: Investigation }) {
  const byStep = new Map<number, ToolCall[]>();
  for (const call of investigation.tool_calls) {
    byStep.set(call.step, [...(byStep.get(call.step) ?? []), call]);
  }
  return (
    <section aria-labelledby={`timeline-${investigation.id}`}>
      <h2 id={`timeline-${investigation.id}`}>Investigation</h2>
      <p className="muted">
        {investigation.provider}/{investigation.model} · started{" "}
        {formatTime(investigation.started_at)} · {formatSeconds(investigation.duration_s)} ·{" "}
        {investigation.input_tokens + investigation.output_tokens} tokens · outcome{" "}
        {humanize(investigation.outcome)}
        {investigation.repairs > 0 && ` · ${investigation.repairs} answer repair(s)`}
      </p>
      {investigation.error && (
        <p className="problem" role="note">
          {investigation.error}
        </p>
      )}
      {investigation.budget_exhausted && (
        <p className="problem">Stopped by its budget: {investigation.budget_exhausted}</p>
      )}
      <ol className="timeline">
        {investigation.steps.map((step) => {
          const calls = byStep.get(step.step) ?? [];
          // The answer (submit_diagnosis) is not a tool the agent runs, so it has no record.
          const unrecorded = step.tool_calls.filter((name) => !calls.some((c) => c.name === name));
          return (
            <li key={step.step}>
              <div className="step-head">
                Step {step.step + 1} · {step.input_tokens + step.output_tokens} tokens ·{" "}
                {Math.round(step.duration_ms)} ms
              </div>
              {step.text && <p className="prose">{step.text}</p>}
              {calls.map((call) => (
                <ToolCallDetails key={call.tool_call_id} call={call} />
              ))}
              {unrecorded.map((name) => (
                <div key={name} className="tool-name">
                  {name === "submit_diagnosis" ? "submit_diagnosis: the diagnosis above" : name}
                </div>
              ))}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function ToolCallDetails({ call }: { call: ToolCall }) {
  const grafana = exploreLink(call);
  return (
    <details id={call.tool_call_id} className="tool-call">
      <summary>
        <span className="tool-name">{call.name}</span> · {Math.round(call.duration_ms)} ms
        {call.is_error && <span className="check bad"> error</span>}
        {call.injection_suspected && (
          <span className="check bad"> looks like a prompt injection</span>
        )}
      </summary>
      <div className="muted">
        {call.tool_call_id}
        {grafana && (
          <>
            {" · "}
            <a href={grafana} target="_blank" rel="noreferrer">
              Open in Grafana Explore (sign-in needed)
            </a>
          </>
        )}
      </div>
      <h4>Arguments</h4>
      <pre>{prettyJson(call.arguments)}</pre>
      <h4>Output</h4>
      {/* Tool output is untrusted data: React renders it as text, never as HTML. */}
      <pre>{call.content}</pre>
    </details>
  );
}
