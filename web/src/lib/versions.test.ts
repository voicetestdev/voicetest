import { describe, it, expect } from "vitest";
import { orderedPair, readOnlyReason } from "./versions";
import type { AgentVersion } from "./types";

describe("readOnlyReason", () => {
  const exporters = [
    { id: "retell-cf", ext: "json" },
    { id: "livekit", ext: "py" },
  ];

  it("is null for database agents and writable linked files", () => {
    expect(readOnlyReason({ source_path: null }, { source_type: "custom" }, exporters)).toBeNull();
    expect(readOnlyReason({ source_path: "a.json" }, { source_type: "retell" }, exporters)).toBeNull();
  });

  it("explains why a linked file without a JSON exporter is read-only", () => {
    expect(readOnlyReason({ source_path: "a.py" }, { source_type: "livekit" }, exporters)).toContain(
      "no JSON exporter",
    );
    expect(readOnlyReason({ source_path: "a.x" }, { source_type: "vapi" }, exporters)).toContain("vapi");
  });
});

describe("orderedPair", () => {
  it("puts the older version first", () => {
    const versions = [
      { id: "v2", number: 2 },
      { id: "v1", number: 1 },
    ] as AgentVersion[];

    expect(orderedPair(versions, "v2", "v1")).toEqual({ from: "v1", to: "v2" });
  });
});
