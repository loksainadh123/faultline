import type { Alert } from "../api";
import { formatTime } from "../format";
import { StatusBadge } from "./StatusBadge";

export function AlertsTable({ alerts }: { alerts: Alert[] }) {
  return (
    <section aria-labelledby="alerts">
      <h2 id="alerts">Alerts</h2>
      <table>
        <thead>
          <tr>
            <th scope="col">Alert</th>
            <th scope="col">Service</th>
            <th scope="col">Severity</th>
            <th scope="col">Status</th>
            <th scope="col">Firing since</th>
          </tr>
        </thead>
        <tbody>
          {alerts.map((alert) => (
            <tr key={alert.fingerprint}>
              <td>
                {alert.name}
                {alert.annotations.summary && (
                  <div className="muted">{alert.annotations.summary}</div>
                )}
              </td>
              <td>{alert.service}</td>
              <td>{alert.labels.severity ? <StatusBadge status={alert.labels.severity} /> : "–"}</td>
              <td>
                <StatusBadge status={alert.status} />
              </td>
              <td>{formatTime(alert.starts_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
