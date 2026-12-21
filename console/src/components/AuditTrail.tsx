import type { Action, AuditEntry } from "../api";
import { formatTime, humanize, prettyJson } from "../format";

export function AuditTrail({ audit, actions }: { audit: AuditEntry[]; actions: Action[] }) {
  if (audit.length === 0) return null;
  const actionLabel = new Map(actions.map((a) => [a.id, `${humanize(a.kind)} on ${a.service}`]));
  return (
    <section aria-labelledby="audit">
      <h2 id="audit">Audit trail</h2>
      <table>
        <thead>
          <tr>
            <th scope="col">When</th>
            <th scope="col">Event</th>
            <th scope="col">By</th>
            <th scope="col">Action</th>
            <th scope="col">Detail</th>
          </tr>
        </thead>
        <tbody>
          {audit.map((entry) => (
            <tr key={entry.id}>
              <td>{formatTime(entry.at)}</td>
              <td>{entry.event}</td>
              <td>
                {entry.actor} <span className="muted">({entry.actor_kind})</span>
              </td>
              <td>{actionLabel.get(entry.action_id) ?? entry.action_id}</td>
              <td>
                {Object.keys(entry.detail).length > 0 && <pre>{prettyJson(entry.detail)}</pre>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
