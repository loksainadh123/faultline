const timeFormat = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

/** A timestamp from the API, in the reader's local time zone. */
export function formatTime(iso: string | null | undefined): string {
  return iso ? timeFormat.format(new Date(iso)) : "–";
}

export function formatPercent(fraction: number | null | undefined): string {
  return fraction == null ? "–" : `${Math.round(fraction * 100)}%`;
}

export function formatSeconds(seconds: number | null | undefined): string {
  return seconds == null ? "–" : `${seconds.toFixed(1)} s`;
}

/** Model and API labels such as "needs_human" read better as "needs human". */
export function humanize(value: string): string {
  return value.replaceAll("_", " ");
}

export function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}
