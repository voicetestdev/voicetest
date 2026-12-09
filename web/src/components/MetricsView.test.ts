import { describe, it, expect, afterEach, vi } from "vitest";
import { render, screen, cleanup, waitFor } from "@testing-library/svelte";

const apiMock = vi.hoisted(() => ({
  getMetricsConfig: vi.fn(),
  updateMetricsConfig: vi.fn(),
}));
vi.mock("../lib/api", () => ({ api: apiMock }));

import MetricsView from "./MetricsView.svelte";
import { currentAgentId } from "../lib/stores";

describe("MetricsView", () => {
  afterEach(() => {
    cleanup();
    currentAgentId.set(null);
  });

  it("shows no loading text, and reopens with the last settings while refreshing", async () => {
    apiMock.getMetricsConfig.mockResolvedValueOnce({ threshold: 0.8, global_metrics: [] });
    currentAgentId.set("agent-metrics");
    render(MetricsView);

    expect(screen.queryByText(/Loading/)).toBeNull();
    await waitFor(() => expect((screen.getByLabelText("Default Threshold") as HTMLInputElement).value).toBe("0.8"));
    cleanup();

    apiMock.getMetricsConfig.mockReturnValueOnce(new Promise(() => {}));
    render(MetricsView);

    expect((screen.getByLabelText("Default Threshold") as HTMLInputElement).value).toBe("0.8");
  });
});
