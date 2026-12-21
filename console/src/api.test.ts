import { describe, expect, it, vi } from "vitest";
import { ApiError, decide, getIncident } from "./api";
import { action, jsonResponse } from "./test-fixtures";

describe("api", () => {
  it("sends a decision with the console header and the operator's name", async () => {
    const fetch = vi.fn().mockResolvedValue(jsonResponse(action({ status: "approved" })));
    vi.stubGlobal("fetch", fetch);

    const decided = await decide("a-1", true, "sam", "looks right");

    expect(decided.status).toBe("approved");
    const [url, init] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/actions/a-1/approve");
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "X-Faultline-Console": "1" });
    expect(JSON.parse(init.body as string)).toEqual({ operator: "sam", note: "looks right" });
  });

  it("rejects to the reject endpoint", async () => {
    const fetch = vi.fn().mockResolvedValue(jsonResponse(action({ status: "rejected" })));
    vi.stubGlobal("fetch", fetch);
    await decide("a-1", false, "sam", "");
    expect(fetch.mock.calls[0]?.[0]).toBe("/api/actions/a-1/reject");
  });

  it("turns the agent's error detail into the error message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "the action is expired" }, 409)));
    const failure = decide("a-1", true, "sam", "");
    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toMatchObject({ status: 409, message: "the action is expired" });
  });

  it("joins validation problems, and falls back to the status line", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: [{ msg: "bad operator" }, { msg: "bad note" }] }, 422)),
    );
    await expect(decide("a-1", true, "!", "")).rejects.toThrow("bad operator; bad note");

    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("oops", { status: 502, statusText: "Bad Gateway" })));
    await expect(getIncident("i-1")).rejects.toThrow("502 Bad Gateway");
  });
});
