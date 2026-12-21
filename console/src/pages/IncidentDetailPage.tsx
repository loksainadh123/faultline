import { useCallback } from "react";
import { Link, useParams } from "react-router";
import { getIncident } from "../api";
import { ActionsPanel } from "../components/ActionsPanel";
import { AlertsTable } from "../components/AlertsTable";
import { AuditTrail } from "../components/AuditTrail";
import { DiagnosisView } from "../components/DiagnosisView";
import { RefreshNote } from "../components/RefreshNote";
import { StatusBadge } from "../components/StatusBadge";
import { Timeline } from "../components/Timeline";
import { formatTime } from "../format";
import { usePolling } from "../usePolling";

export function IncidentDetailPage() {
  const { id = "" } = useParams();
  // Keyed by id: another incident starts with an empty page, not the last one's data.
  return <IncidentDetail key={id} id={id} />;
}

function IncidentDetail({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => getIncident(id, signal), [id]);
  const { data: incident, error, updatedAt, refresh } = usePolling(load);
  const latest = incident?.investigations.at(-1);

  return (
    <>
      <p>
        <Link to="/">← All incidents</Link>
      </p>
      {incident ? (
        <>
          <h1>{incident.title}</h1>
          <p>
            <StatusBadge status={incident.status} /> · started {formatTime(incident.created_at)}
            {incident.resolved_at && <> · resolved {formatTime(incident.resolved_at)}</>}
          </p>
          <RefreshNote error={error} updatedAt={updatedAt} />
          <AlertsTable alerts={incident.alerts} />
          {latest?.diagnosis && (
            <DiagnosisView diagnosis={latest.diagnosis} toolCalls={latest.tool_calls} />
          )}
          {incident.investigations.length === 0 && (
            <p>Not investigated yet: the agent waits 30 s for related alerts first.</p>
          )}
          <ActionsPanel actions={incident.actions} onDecided={refresh} />
          {incident.investigations.map((investigation) => (
            <Timeline key={investigation.id} investigation={investigation} />
          ))}
          <AuditTrail audit={incident.audit} actions={incident.actions} />
        </>
      ) : (
        <RefreshNote error={error} updatedAt={updatedAt} />
      )}
    </>
  );
}
