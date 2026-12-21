import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { usePolling } from "./usePolling";

it("polls again after each answer and keeps the last data when one fails", async () => {
  vi.useFakeTimers();
  try {
    const load = vi
      .fn<(signal: AbortSignal) => Promise<number>>()
      .mockResolvedValueOnce(1)
      .mockRejectedValueOnce(new Error("agent down"))
      .mockResolvedValueOnce(3);
    const { result, unmount } = renderHook(() => usePolling(load, 5000));

    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(result.current).toMatchObject({ data: 1, error: undefined });

    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(result.current).toMatchObject({ data: 1, error: "agent down" });

    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(result.current).toMatchObject({ data: 3, error: undefined });

    unmount();
    // Unmounted: the pending timer is cleared and nothing else is loaded.
    await act(() => vi.advanceTimersByTimeAsync(20000));
    expect(load).toHaveBeenCalledTimes(3);
  } finally {
    vi.useRealTimers();
  }
});
