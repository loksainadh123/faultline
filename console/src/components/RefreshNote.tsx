import { formatTime } from "../format";

/** How fresh the page is, and why it may not be. */
export function RefreshNote({ error, updatedAt }: { error?: string; updatedAt?: Date }) {
  if (error) {
    return (
      <p className="refresh refresh-error" role="alert">
        Refresh failed: {error}.{" "}
        {updatedAt ? `Showing data from ${formatTime(updatedAt.toISOString())}.` : ""}
      </p>
    );
  }
  return (
    <p className="refresh">
      {updatedAt ? `Updated ${formatTime(updatedAt.toISOString())}; refreshes every 5 s.` : "Loading…"}
    </p>
  );
}
