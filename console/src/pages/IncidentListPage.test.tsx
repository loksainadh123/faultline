import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";
import { jsonResponse, summary } from "../test-fixtures";
import { IncidentListPage } from "./IncidentListPage";

it("lists incidents with severity, status and pending decisions", async () => {
  const fetch = vi.fn().mockResolvedValue(
    jsonResponse([
      summary({ proposed_actions: 2 }),
      summary({
        id: "44444444-4444-4444-4444-444444444444",
        title: "redis down",
        severity: "warning",
        status: "pending",
        root_cause_service: null,
        category: null,
      }),
    ]),
  );
  vi.stubGlobal("fetch", fetch);

  render(<IncidentListPage />, { wrapper: MemoryRouter });

  const link = await screen.findByRole("link", { name: "payment-service: error rate above 5%" });
  expect(link.getAttribute("href")).toBe("/incidents/11111111-1111-1111-1111-111111111111");
  expect(screen.getByText("critical")).toBeTruthy();
  expect(screen.getByText("needs human")).toBeTruthy();
  expect(screen.getByText("payment-service · dependency down")).toBeTruthy();
  expect(screen.getByText("2 actions")).toBeTruthy();
  expect(screen.getByText("warning")).toBeTruthy();
  expect(fetch).toHaveBeenCalledWith("/api/incidents?limit=100", expect.anything());
});

it("says when the agent cannot be reached", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
  render(<IncidentListPage />, { wrapper: MemoryRouter });
  expect((await screen.findByRole("alert")).textContent).toContain("Refresh failed: Failed to fetch");
});
