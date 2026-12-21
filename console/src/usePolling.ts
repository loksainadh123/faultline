import { useCallback, useEffect, useState } from "react";

export interface Polled<T> {
  data: T | undefined;
  // The last refresh failed; data (if any) is from the refresh before.
  error: string | undefined;
  updatedAt: Date | undefined;
  refresh: () => void;
}

/**
 * Calls load now and again every intervalMs after each call finishes, so slow answers
 * never pile up. A failed call keeps the last good data and reports the error.
 * load must be stable (useCallback): a new function starts a new polling cycle.
 */
export function usePolling<T>(
  load: (signal: AbortSignal) => Promise<T>,
  intervalMs = 5000,
): Polled<T> {
  const [state, setState] = useState<Omit<Polled<T>, "refresh">>({
    data: undefined,
    error: undefined,
    updatedAt: undefined,
  });
  const [round, setRound] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async () => {
      try {
        const data = await load(controller.signal);
        if (!controller.signal.aborted) {
          setState({ data, error: undefined, updatedAt: new Date() });
        }
      } catch (e) {
        if (controller.signal.aborted) return;
        setState((previous) => ({ ...previous, error: e instanceof Error ? e.message : String(e) }));
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void run(), intervalMs);
    };
    void run();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [load, intervalMs, round]);

  const refresh = useCallback(() => setRound((r) => r + 1), []);
  return { ...state, refresh };
}
