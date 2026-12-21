import { Link } from "react-router";
import { listIncidents } from "../api";
import { RefreshNote } from "../components/RefreshNote";
import { StatusBadge } from "../components/StatusBadge";
import { formatTime, humanize } from "../format";
import { usePolling } from "../usePolling";

export function IncidentListPage() {
  const { data, error, updatedAt } = usePolling(listIncidents);

  return (
    <>
      <h1>Incidents</h1>
      <RefreshNote error={error} updatedAt={updatedAt} />
      {data && data.length === 0 && <p>No incidents yet. They appear when an alert fires.</p>}
      {data && data.length > 0 && (
        <table>
          <caption className="visually-hidden">Incidents, newest first</caption>
          <thead>
            <tr>
              <th scope="col">Started</th>
              <th scope="col">Severity</th>
              <th scope="col">Status</th>
              <th scope="col">Incident</th>
              <th scope="col">Root cause</th>
              <th scope="col">Waiting for a decision</th>
            </tr>
          </thead>
          <tbody>
            {data.map((incident) => (
              <tr key={incident.id}>
                <td>{formatTime(incident.created_at)}</td>
                <td>{incident.severity ? <StatusBadge status={incident.severity} /> : "–"}</td>
                <td>
                  <StatusBadge status={incident.status} />
                  {incident.resolved_at && <span className="muted"> (resolved)</span>}
                </td>
                <td>
                  <Link to={`/incidents/${incident.id}`}>{incident.title}</Link>
                  <div className="muted">{incident.services.join(", ")}</div>
                </td>
                <td>
                  {incident.root_cause_service
                    ? `${incident.root_cause_service} · ${humanize(incident.category ?? "")}`
                    : "–"}
                </td>
                <td>
                  {incident.proposed_actions > 0 ? (
                    <strong>
                      {incident.proposed_actions} action{incident.proposed_actions > 1 ? "s" : ""}
                    </strong>
                  ) : (
                    "–"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
