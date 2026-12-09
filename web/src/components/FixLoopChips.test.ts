import { describe, it, expect, afterEach, vi } from "vitest";
import { render, screen, cleanup, fireEvent } from "@testing-library/svelte";

const apiMock = vi.hoisted(() => ({ cancelFixLoop: vi.fn(() => Promise.resolve()) }));
vi.mock("../lib/api", () => ({ api: apiMock }));

import FixLoopChips from "./FixLoopChips.svelte";
import { activeFixLoops } from "../lib/stores";

function loop(status: string) {
  return {
    type: "fix_loop_updated",
    fix_loop_id: "loop-1",
    finding_id: "f1",
    agent_id: "agent-1",
    status,
    attempts: 1,
    max_iterations: 3,
  } as never;
}

describe("FixLoopChips", () => {
  afterEach(() => {
    cleanup();
    activeFixLoops.set({});
  });

  it("renders nothing without a running loop", () => {
    render(FixLoopChips);

    expect(screen.queryByTestId("fix-loop-chip")).toBeNull();
  });

  it("shows a running loop's progress and cancels it", async () => {
    activeFixLoops.set({ "loop-1": loop("running") });
    render(FixLoopChips);

    expect(screen.getByTestId("fix-loop-chip").textContent).toContain("Fixing · iteration 1/3");
    await fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(apiMock.cancelFixLoop).toHaveBeenCalledWith("loop-1");
    expect(screen.getByTestId("fix-loop-chip").textContent).toContain("Cancelling…");
  });
});
