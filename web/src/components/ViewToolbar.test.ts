import { describe, it, expect, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import ViewToolbar from "./ViewToolbar.svelte";

const text = (value: string) => createRawSnippet(() => ({ render: () => `<span>${value}</span>` }));

describe("ViewToolbar", () => {
  afterEach(() => cleanup());

  it("puts leading content on the left and actions on the right", () => {
    const { container } = render(ViewToolbar, { props: { leading: text("Where"), actions: text("Do") } });

    expect(container.querySelector(".leading")?.textContent).toBe("Where");
    expect(container.querySelector(".actions")?.textContent).toBe("Do");
  });

  it("keeps its row without actions", () => {
    const { container } = render(ViewToolbar, { props: { leading: text("Only") } });

    expect(container.querySelector(".view-toolbar")).toBeTruthy();
    expect(container.querySelector(".actions")).toBeNull();
  });

  it("can stick to the top of a scrolling view", () => {
    const { container } = render(ViewToolbar, { props: { sticky: true } });

    expect(container.querySelector(".view-toolbar")?.classList).toContain("sticky");
  });
});
