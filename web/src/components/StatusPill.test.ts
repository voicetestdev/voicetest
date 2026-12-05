import { describe, it, expect, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/svelte";
import { readFileSync } from "fs";
import { resolve } from "path";
import StatusPill from "./StatusPill.svelte";
import { STATUS_TOKENS, statusToken } from "../lib/status";
import type { StatusDomain } from "../lib/status";

const appSource = readFileSync(resolve(process.cwd(), "src/App.svelte"), "utf8");

const EXPECTED: Record<StatusDomain, string[]> = {
  finding: ["open", "fix_proposed", "fixed", "not_reproduced", "false_positive", "wont_fix"],
  verdict: ["fixed", "improved", "no_change", "regressed", "not_reproduced"],
  outcome: ["improved", "unchanged", "regressed", "error", "not_rejudgeable"],
  result: ["pass", "fail", "error", "imported", "running", "cancelled"],
};

describe("StatusPill", () => {
  afterEach(() => cleanup());

  it("covers every finding status, verdict, metric outcome and result status", () => {
    for (const [domain, statuses] of Object.entries(EXPECTED)) {
      expect(Object.keys(STATUS_TOKENS[domain as StatusDomain]).sort()).toEqual([...statuses].sort());
    }
  });

  it("defines a light and a dark colour for every status token", () => {
    const tokens = new Set(
      Object.values(STATUS_TOKENS).flatMap((domain) => Object.values(domain).map((t) => t.token)),
    );
    tokens.add("unknown");
    for (const token of tokens) {
      const definitions = appSource.match(new RegExp(`--status-${token}:`, "g")) ?? [];
      expect(definitions, token).toHaveLength(2);
    }
  });

  it.each(Object.entries(EXPECTED).flatMap(([domain, statuses]) => statuses.map((s) => [domain, s])))(
    "%s %s shows a dot, an icon and a text label",
    (domain, status) => {
      const { container } = render(StatusPill, { domain: domain as StatusDomain, status });
      const pill = container.querySelector(".status-pill")!;

      expect(pill.querySelector(".dot")).toBeTruthy();
      expect(pill.querySelector("svg")).toBeTruthy();
      expect(pill.querySelector(".label")?.textContent).toBe(statusToken(domain as StatusDomain, status).label);
      expect(pill.getAttribute("style")).toContain(`var(--status-${pill.getAttribute("data-token")})`);
    },
  );

  it("falls back to a neutral pill with the raw status as its label", () => {
    const { container } = render(StatusPill, { domain: "finding", status: "under_review" });

    expect(container.querySelector(".label")?.textContent).toBe("under review");
    expect(container.querySelector(".status-pill")?.getAttribute("data-token")).toBe("unknown");
  });

  it("accepts a custom label", () => {
    const { container } = render(StatusPill, { domain: "result", status: "fail", label: "2 failed" });

    expect(container.querySelector(".label")?.textContent).toBe("2 failed");
  });
});
