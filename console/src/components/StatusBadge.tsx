import { humanize } from "../format";

// The text carries the meaning; the colour (styles.css) only repeats it.
export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge badge-${status}`}>{humanize(status)}</span>;
}
