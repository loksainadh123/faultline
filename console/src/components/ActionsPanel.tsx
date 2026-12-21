import { useId, useState } from "react";
import { type Action, decide, OPERATOR_PATTERN } from "../api";
import { formatTime, prettyJson } from "../format";
import { StatusBadge } from "./StatusBadge";

const OPERATOR_KEY = "faultline.operator";

interface Props {
  actions: Action[];
  // Called after a decision is recorded, so the page shows the new state at once.
  onDecided: () => void;
}

export function ActionsPanel({ actions, onDecided }: Props) {
  const [operator, setOperator] = useState(() => localStorage.getItem(OPERATOR_KEY) ?? "");
  const nameId = useId();
  const open = actions.some((a) => a.status === "proposed");

  const changeOperator = (value: string) => {
    setOperator(value);
    localStorage.setItem(OPERATOR_KEY, value);
  };

  return (
    <section aria-labelledby="actions">
      <h2 id="actions">Remediation</h2>
      {actions.length === 0 ? (
        <p>No action proposed for this incident.</p>
      ) : (
        <>
          <p className="muted">
            Nothing runs until a person approves it. The executor (<code>make executor</code>)
            then runs an approved action within 5 minutes, or not at all.
          </p>
          {open && (
            <div className="field">
              <label htmlFor={nameId}>Your name</label>
              <input
                id={nameId}
                value={operator}
                onChange={(e) => changeOperator(e.target.value)}
                autoComplete="name"
                aria-describedby={`${nameId}-hint`}
              />
              <div id={`${nameId}-hint`} className="muted">
                Recorded with your decision. It is not a login: anyone who can open this page
                can decide.
              </div>
            </div>
          )}
          {actions.map((action) => (
            <ActionCard key={action.id} action={action} operator={operator} onDecided={onDecided} />
          ))}
        </>
      )}
    </section>
  );
}

interface CardProps {
  action: Action;
  operator: string;
  onDecided: () => void;
}

function ActionCard({ action, operator, onDecided }: CardProps) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const noteId = useId();
  const nameOk = OPERATOR_PATTERN.test(operator);
  const title =
    action.kind === "unset_flags"
      ? `Turn off feature flags on ${action.service}`
      : `Restart ${action.service}`;

  const submit = async (approve: boolean) => {
    setBusy(true);
    setError(undefined);
    try {
      await decide(action.id, approve, operator.trim(), note);
      onDecided();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <article className="action" aria-label={title}>
      <h3>
        {title} <StatusBadge status={action.status} />
      </h3>
      <p className="prose">{action.reason}</p>
      {action.kind === "unset_flags" && <pre>{prettyJson(action.flags)}</pre>}
      <dl className="facts">
        <dt>Proposed</dt>
        <dd>{formatTime(action.proposed_at)}</dd>
        {action.status === "proposed" && (
          <>
            <dt>Expires</dt>
            <dd>{formatTime(action.expires_at)}</dd>
          </>
        )}
        {action.decided_by && (
          <>
            <dt>Decided</dt>
            <dd>
              {formatTime(action.decided_at)} by {action.decided_by}
              {action.decision_note && <> · “{action.decision_note}”</>}
            </dd>
          </>
        )}
        {action.started_at && (
          <>
            <dt>Ran</dt>
            <dd>
              {formatTime(action.started_at)} to {formatTime(action.finished_at)}
            </dd>
          </>
        )}
        {action.result && (
          <>
            <dt>Result</dt>
            <dd>{action.result}</dd>
          </>
        )}
      </dl>
      {action.status === "proposed" && (
        <div className="decision">
          <div className="field">
            <label htmlFor={noteId}>Note (optional)</label>
            <input
              id={noteId}
              value={note}
              maxLength={500}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          {!nameOk && <p className="muted">Enter your name above to decide.</p>}
          <div className="buttons">
            <button type="button" disabled={!nameOk || busy} onClick={() => void submit(true)}>
              Approve
            </button>
            <button
              type="button"
              className="secondary"
              disabled={!nameOk || busy}
              onClick={() => void submit(false)}
            >
              Reject
            </button>
          </div>
          {error && (
            <p className="problem" role="alert">
              Not recorded: {error}
            </p>
          )}
        </div>
      )}
    </article>
  );
}
