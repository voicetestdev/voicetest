import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { api, configureApi } from "./api";
import type { MetricsConfig } from "./types";

describe("api", () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    global.fetch = vi.fn();
    configureApi({ baseUrl: "/api", getHeaders: undefined });
  });

  afterEach(() => {
    global.fetch = originalFetch;
  });

  describe("getMetricsConfig", () => {
    it("should fetch metrics config for an agent", async () => {
      const mockConfig: MetricsConfig = {
        threshold: 0.8,
        global_metrics: [
          {
            name: "HIPAA",
            criteria: "Check compliance",
            enabled: true,
          },
        ],
      };

      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        text: () => Promise.resolve(JSON.stringify(mockConfig)),
      });

      const result = await api.getMetricsConfig("agent-123");

      expect(global.fetch).toHaveBeenCalledWith("/api/agents/agent-123/metrics-config", { headers: {} });
      expect(result).toEqual(mockConfig);
    });

    it("should throw on error response", async () => {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: false,
        statusText: "Not Found",
        text: () => Promise.resolve("Agent not found"),
      });

      await expect(api.getMetricsConfig("nonexistent")).rejects.toThrow("Agent not found");
    });
  });

  describe("updateMetricsConfig", () => {
    it("should update metrics config for an agent", async () => {
      const inputConfig: MetricsConfig = {
        threshold: 0.9,
        global_metrics: [
          {
            name: "PCI",
            criteria: "Check PCI compliance",
            threshold: 0.95,
            enabled: true,
          },
        ],
      };

      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        text: () => Promise.resolve(JSON.stringify(inputConfig)),
      });

      const result = await api.updateMetricsConfig("agent-456", inputConfig);

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/agent-456/metrics-config",
        expect.objectContaining({
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(inputConfig),
        })
      );
      expect(result).toEqual(inputConfig);
    });

    it("should throw on error response", async () => {
      const config: MetricsConfig = {
        threshold: 0.7,
        global_metrics: [],
      };

      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: false,
        statusText: "Bad Request",
        text: () => Promise.resolve("Invalid threshold"),
      });

      await expect(api.updateMetricsConfig("agent-123", config)).rejects.toThrow("Invalid threshold");
    });
  });

  describe("deleteRun", () => {
    it("should delete a run", async () => {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        text: () => Promise.resolve(JSON.stringify({ status: "deleted", id: "run-123" })),
      });

      const result = await api.deleteRun("run-123");

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/runs/run-123",
        expect.objectContaining({ method: "DELETE", headers: {} })
      );
      expect(result).toEqual({ status: "deleted", id: "run-123" });
    });

    it("should throw on error response", async () => {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: false,
        statusText: "Not Found",
        text: () => Promise.resolve("Run not found"),
      });

      await expect(api.deleteRun("nonexistent")).rejects.toThrow("Run not found");
    });

    it("should throw when deleting active run", async () => {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: false,
        statusText: "Bad Request",
        text: () => Promise.resolve("Cannot delete an active run"),
      });

      await expect(api.deleteRun("active-run")).rejects.toThrow("Cannot delete an active run");
    });
  });

  describe("fix loops", () => {
    function respond(body: unknown) {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        text: () => Promise.resolve(JSON.stringify(body)),
      });
    }

    it("estimates a fix loop with a dry run", async () => {
      respond({ dry_run: true, calls: 2, estimated_llm_calls: 10 });

      await api.estimateFixLoop("a1", { finding_id: "f1", max_iterations: 2 });

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/fix-loops",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ finding_id: "f1", max_iterations: 2, dry_run: true }),
        }),
      );
    });

    it("lists running loops by repeated status", async () => {
      respond([]);

      await api.listFixLoops("a1", ["queued", "running"]);

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/fix-loops?status=queued&status=running",
        { headers: {} },
      );
    });

    it("cancels a loop with DELETE and saves an attempt with POST", async () => {
      respond({});
      respond({});

      await api.cancelFixLoop("l1");
      await api.saveFixAttempt("x1");

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/fix-loops/l1",
        expect.objectContaining({ method: "DELETE" }),
      );
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/fix-attempts/x1/save",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });

  describe("findings", () => {
    function respond(body: unknown) {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        text: () => Promise.resolve(JSON.stringify(body)),
      });
    }

    it("lists findings with repeated status and other filters", async () => {
      respond([]);

      await api.listFindings("a1", { status: ["open", "wont_fix"], node_id: "greeting" });

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/findings?status=open&status=wont_fix&node_id=greeting",
        { headers: {} },
      );
    });

    it("lists findings without a query when unfiltered", async () => {
      respond([]);

      await api.listFindings("a1");

      expect(global.fetch).toHaveBeenCalledWith("/api/agents/a1/findings", { headers: {} });
    });

    it("sets the status of several findings with PATCH", async () => {
      respond([]);

      await api.setFindingsStatus("a1", ["f1", "f2"], "wont_fix");

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/findings",
        expect.objectContaining({
          method: "PATCH",
          body: JSON.stringify({ finding_ids: ["f1", "f2"], status: "wont_fix" }),
        }),
      );
    });

    it("diagnoses an inline transcript for an agent", async () => {
      respond({});

      await api.diagnoseAgentCall("a1", { result_id: "r1", model: "j/m" });

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/diagnose",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ result_id: "r1", model: "j/m" }),
        }),
      );
    });
  });
  describe("run diagnosis, guidelines and skill", () => {
    function respond(body: unknown) {
      (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        text: () => Promise.resolve(JSON.stringify(body)),
      });
    }

    it("diagnoses a run and splits a finding with POST", async () => {
      respond({});
      respond({});

      await api.diagnoseRun("r1", { max_calls: 5 });
      await api.splitFinding("f1", ["e1"]);

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/runs/r1/diagnose",
        expect.objectContaining({ method: "POST", body: JSON.stringify({ max_calls: 5 }) }),
      );
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/findings/f1/split",
        expect.objectContaining({ method: "POST", body: JSON.stringify({ evidence_ids: ["e1"] }) }),
      );
    });

    it("lists guidelines by status and decides on several with PATCH", async () => {
      respond([]);
      respond([]);

      await api.listGuidelines("a1", ["proposed", "active"]);
      await api.decideGuidelines("a1", ["g1", "g2"], "accept");

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/guidelines?status=proposed&status=active",
        { headers: {} },
      );
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/guidelines",
        expect.objectContaining({
          method: "PATCH",
          body: JSON.stringify({ guideline_ids: ["g1", "g2"], decision: "accept" }),
        }),
      );
    });

    it("edits a guideline, replaces skill notes and links the export", async () => {
      respond({});
      respond({});

      await api.editGuideline("g1", { action: "Check the edge first." });
      await api.setSkillNotes("a1", "Owned by Sam.");

      expect(global.fetch).toHaveBeenCalledWith(
        "/api/guidelines/g1",
        expect.objectContaining({
          method: "PATCH",
          body: JSON.stringify({ action: "Check the edge first." }),
        }),
      );
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/agents/a1/skill/notes",
        expect.objectContaining({ method: "PUT", body: JSON.stringify({ notes: "Owned by Sam." }) }),
      );
      expect(api.skillExportUrl("a1")).toBe("/api/agents/a1/skill/export");
    });
  });
});

describe("api client identity and plot", () => {
  const originalFetch = global.fetch;

  function respond(body: unknown) {
    (global.fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      status: 200,
      headers: new Headers(),
      text: () => Promise.resolve(JSON.stringify(body)),
    });
  }

  beforeEach(() => {
    global.fetch = vi.fn();
  });

  afterEach(() => {
    global.fetch = originalFetch;
    configureApi({ baseUrl: "/api", client: undefined, getHeaders: undefined });
  });

  it("names the client in a header on every request when configured", async () => {
    configureApi({ baseUrl: "/api", client: "ui", getHeaders: () => ({ Authorization: "t" }) });
    respond({});

    await api.updatePrompt("a1", { kind: "general_prompt" }, "x");

    const init = (global.fetch as ReturnType<typeof vi.fn>).mock.calls[0][1];
    expect(init.headers).toMatchObject({ "X-Voicetest-Client": "ui", Authorization: "t" });
  });

  it("sends no client header unless configured", async () => {
    configureApi({ baseUrl: "/api", getHeaders: undefined });
    respond([]);

    await api.listAgentVersions("a1");

    expect(global.fetch).toHaveBeenCalledWith("/api/agents/a1/versions", { headers: {} });
  });

  it("fetches the plot and coverage of a version", async () => {
    configureApi({ baseUrl: "/api", getHeaders: undefined });
    respond({});
    respond({});

    await api.getAgentPlot("a1", "v 2");
    await api.getAgentCoverage("a1");

    const urls = (global.fetch as ReturnType<typeof vi.fn>).mock.calls.map((c) => c[0]);
    expect(urls).toEqual(["/api/agents/a1/plot?version=v%202", "/api/agents/a1/coverage"]);
  });
});
