import { describe, it, expect } from "vitest";
import type { GlobalMetric, MetricsConfig, MetricResult, Settings, AgentGraph, Message } from "./types";
import {
  nextExpectedRole,
  graphFingerprint,
  displayRole,
  resolveStartSpeaker,
  resolveStartSpeakerWithSource,
  startSpeakerOverrideFor,
  describeStartSpeaker,
  agentModelStatus,
  shortPath,
  describeSourceFormat,
} from "./types";

describe("types", () => {
  describe("GlobalMetric", () => {
    it("should allow creating a minimal global metric", () => {
      const metric: GlobalMetric = {
        name: "HIPAA Compliance",
        criteria: "Agent must verify patient identity",
        enabled: true,
      };

      expect(metric.name).toBe("HIPAA Compliance");
      expect(metric.criteria).toBe("Agent must verify patient identity");
      expect(metric.enabled).toBe(true);
      expect(metric.threshold).toBeUndefined();
    });

    it("should allow creating a global metric with threshold override", () => {
      const metric: GlobalMetric = {
        name: "Strict Check",
        criteria: "Must pass with high confidence",
        threshold: 0.9,
        enabled: true,
      };

      expect(metric.threshold).toBe(0.9);
    });

    it("should allow null threshold", () => {
      const metric: GlobalMetric = {
        name: "Default Threshold",
        criteria: "Uses agent default",
        threshold: null,
        enabled: true,
      };

      expect(metric.threshold).toBeNull();
    });

    it("should allow disabled metrics", () => {
      const metric: GlobalMetric = {
        name: "Disabled Metric",
        criteria: "Should not run",
        enabled: false,
      };

      expect(metric.enabled).toBe(false);
    });
  });

  describe("MetricsConfig", () => {
    it("should allow creating an empty config with default threshold", () => {
      const config: MetricsConfig = {
        threshold: 0.7,
        global_metrics: [],
      };

      expect(config.threshold).toBe(0.7);
      expect(config.global_metrics).toHaveLength(0);
    });

    it("should allow creating a config with multiple global metrics", () => {
      const config: MetricsConfig = {
        threshold: 0.8,
        global_metrics: [
          {
            name: "HIPAA",
            criteria: "Check HIPAA compliance",
            enabled: true,
          },
          {
            name: "PCI",
            criteria: "Check PCI compliance",
            threshold: 0.95,
            enabled: true,
          },
          {
            name: "Disabled",
            criteria: "This is disabled",
            enabled: false,
          },
        ],
      };

      expect(config.threshold).toBe(0.8);
      expect(config.global_metrics).toHaveLength(3);
      expect(config.global_metrics[0].name).toBe("HIPAA");
      expect(config.global_metrics[1].threshold).toBe(0.95);
      expect(config.global_metrics[2].enabled).toBe(false);
    });
  });

  describe("MetricResult", () => {
    it("should allow creating a result with score and threshold", () => {
      const result: MetricResult = {
        metric: "Agent greeted user",
        passed: true,
        reasoning: "The agent said hello",
        score: 0.95,
        threshold: 0.7,
        confidence: 0.9,
      };

      expect(result.score).toBe(0.95);
      expect(result.threshold).toBe(0.7);
      expect(result.passed).toBe(true);
    });

    it("should allow creating a result without score (backwards compatible)", () => {
      const result: MetricResult = {
        metric: "Legacy metric",
        passed: false,
        reasoning: "Did not pass",
      };

      expect(result.score).toBeUndefined();
      expect(result.threshold).toBeUndefined();
      expect(result.confidence).toBeUndefined();
    });

    it("should correctly represent a failing metric", () => {
      const result: MetricResult = {
        metric: "Check compliance",
        passed: false,
        reasoning: "Score below threshold",
        score: 0.5,
        threshold: 0.7,
      };

      expect(result.passed).toBe(false);
      expect(result.score).toBeLessThan(result.threshold!);
    });
  });

  describe("Settings", () => {
    it("should allow creating settings with null models", () => {
      const settings: Settings = {
        models: {
          agent: null,
          simulator: null,
          judge: null,
        },
        run: {
          max_turns: 20,
          verbose: false,
          flow_judge: false,
          streaming: false,
          global_model_precedence: false,
          audio_eval: false,
        },
        audio: {
          tts_url: "http://localhost:8002/v1",
          stt_url: "http://localhost:8001/v1",
        },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      };

      expect(settings.models.agent).toBeNull();
      expect(settings.models.simulator).toBeNull();
      expect(settings.models.judge).toBeNull();
    });

    it("should allow creating settings with explicit model values", () => {
      const settings: Settings = {
        models: {
          agent: "openai/gpt-4o",
          simulator: "anthropic/claude-3-haiku",
          judge: "groq/llama-3.1-8b-instant",
        },
        run: {
          max_turns: 10,
          verbose: true,
          flow_judge: true,
          streaming: true,
          global_model_precedence: false,
          audio_eval: false,
        },
        audio: {
          tts_url: "http://localhost:8002/v1",
          stt_url: "http://localhost:8001/v1",
        },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      };

      expect(settings.models.agent).toBe("openai/gpt-4o");
      expect(settings.models.simulator).toBe("anthropic/claude-3-haiku");
      expect(settings.models.judge).toBe("groq/llama-3.1-8b-instant");
    });

    it("should support global_model_precedence toggle", () => {
      const settingsOff: Settings = {
        models: { agent: null, simulator: null, judge: null },
        run: {
          max_turns: 20,
          verbose: false,
          flow_judge: false,
          streaming: false,
          global_model_precedence: false,
          audio_eval: false,
        },
        audio: {
          tts_url: "http://localhost:8002/v1",
          stt_url: "http://localhost:8001/v1",
        },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      };

      const settingsOn: Settings = {
        models: { agent: null, simulator: null, judge: null },
        run: {
          max_turns: 20,
          verbose: false,
          flow_judge: false,
          streaming: false,
          global_model_precedence: true,
          audio_eval: false,
        },
        audio: {
          tts_url: "http://localhost:8002/v1",
          stt_url: "http://localhost:8001/v1",
        },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      };

      expect(settingsOff.run.global_model_precedence).toBe(false);
      expect(settingsOn.run.global_model_precedence).toBe(true);
    });

    it("should allow mixed null and explicit model values", () => {
      const settings: Settings = {
        models: {
          agent: "openai/gpt-4o",
          simulator: null,
          judge: "groq/llama-3.1-8b-instant",
        },
        run: {
          max_turns: 20,
          verbose: false,
          flow_judge: false,
          streaming: false,
          global_model_precedence: false,
          audio_eval: false,
        },
        audio: {
          tts_url: "http://localhost:8002/v1",
          stt_url: "http://localhost:8001/v1",
        },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      };

      expect(settings.models.agent).toBe("openai/gpt-4o");
      expect(settings.models.simulator).toBeNull();
      expect(settings.models.judge).toBe("groq/llama-3.1-8b-instant");
    });
  });

  describe("resolveStartSpeaker", () => {
    it("prefers the agent override", () => {
      expect(resolveStartSpeaker("user", "agent", "agent")).toBe("user");
    });

    it("falls back to the template", () => {
      expect(resolveStartSpeaker(null, "user", "agent")).toBe("user");
    });

    it("falls back to the global default when the template is unset", () => {
      expect(resolveStartSpeaker(null, undefined, "user")).toBe("user");
    });

    it("defaults to agent when nothing is set", () => {
      expect(resolveStartSpeaker(null, null, null)).toBe("agent");
    });

    it("ignores unrecognized values", () => {
      expect(resolveStartSpeaker("bogus", "user")).toBe("user");
    });

    it("reports which layer supplied the speaker", () => {
      expect(resolveStartSpeakerWithSource("user", "agent")).toEqual({ speaker: "user", source: "override" });
      expect(resolveStartSpeakerWithSource(null, "user")).toEqual({ speaker: "user", source: "template" });
      expect(resolveStartSpeakerWithSource(null, null, "user")).toEqual({ speaker: "user", source: "global" });
      expect(resolveStartSpeakerWithSource()).toEqual({ speaker: "agent", source: "default" });
    });
  });

  describe("startSpeakerOverrideFor", () => {
    it("clears the override when selecting the inherited speaker", () => {
      expect(startSpeakerOverrideFor("agent", "agent")).toBeNull();
    });

    it("overrides when selecting the other speaker", () => {
      expect(startSpeakerOverrideFor("user", "agent")).toBe("user");
    });
  });

  describe("describeStartSpeaker", () => {
    it("names the inherited source without an override", () => {
      expect(describeStartSpeaker(null, { speaker: "user", source: "template" })).toBe("from template");
      expect(describeStartSpeaker(null, { speaker: "user", source: "global" })).toBe("from global setting");
      expect(describeStartSpeaker(null, { speaker: "agent", source: "default" })).toBe("default");
    });

    it("shows what an override hides", () => {
      expect(describeStartSpeaker("user", { speaker: "agent", source: "template" })).toBe(
        "overridden · template says agent",
      );
      expect(describeStartSpeaker("user", { speaker: "agent", source: "default" })).toBe(
        "overridden · default is agent",
      );
    });
  });

  describe("agentModelStatus", () => {
    it("uses the agent's own model with nothing to compare", () => {
      expect(agentModelStatus({ agent: "a/m", global: null, effective: "a/m", source: "agent" })).toEqual({
        agentInUse: true,
        note: "in use",
        other: null,
        mentionsSettings: false,
      });
    });

    it("shows the global model it beats, struck out", () => {
      expect(agentModelStatus({ agent: "a/m", global: "g/m", effective: "a/m", source: "agent" })).toEqual({
        agentInUse: true,
        note: "in use, takes precedence over global setting",
        other: { model: "g/m", inUse: false },
        mentionsSettings: true,
      });
    });

    it("does not compare against an identical global model", () => {
      expect(agentModelStatus({ agent: "a/m", global: "a/m", effective: "a/m", source: "agent" }).other).toBeNull();
    });

    it("explains when global precedence overrides the agent's model", () => {
      expect(agentModelStatus({ agent: "a/m", global: "g/m", effective: "g/m", source: "global" })).toEqual({
        agentInUse: false,
        note: "overridden because global models take precedence",
        other: { model: "g/m", inUse: true },
        mentionsSettings: true,
      });
    });

    it("falls back to the global setting or the default", () => {
      expect(agentModelStatus({ agent: null, global: "g/m", effective: "g/m", source: "global" }).note).toBe(
        "using global setting",
      );
      expect(agentModelStatus({ agent: null, global: null, effective: "d/m", source: "default" })).toEqual({
        agentInUse: false,
        note: "using default",
        other: { model: "d/m", inUse: true },
        mentionsSettings: false,
      });
    });
  });

  describe("describeSourceFormat", () => {
    const importers = ["retell", "retell-llm", "agentgraph"];

    it("names a known importer format", () => {
      expect(describeSourceFormat("retell-llm", importers)).toEqual({ format: "Retell LLM", label: null });
    });

    it("treats an unknown source type as a labelled voicetest graph", () => {
      expect(describeSourceFormat("scienceworld", importers)).toEqual({
        format: "voicetest graph",
        label: "scienceworld",
      });
    });

    it("trusts the source type until importers are known", () => {
      expect(describeSourceFormat("retell", null)).toEqual({ format: "Retell", label: null });
    });
  });

  describe("shortPath", () => {
    it("keeps the last two segments", () => {
      expect(shortPath("/Users/kg/test-data/agent.json")).toBe("…/test-data/agent.json");
    });

    it("leaves short paths alone", () => {
      expect(shortPath("data/agent.json")).toBe("data/agent.json");
    });
  });

  describe("nextExpectedRole", () => {
    function msg(role: Message["role"], content = ""): Message {
      return { role, content, metadata: {} };
    }

    it("returns 'user' for empty transcript when start_speaker is unset", () => {
      expect(nextExpectedRole([])).toBe("user");
    });

    it("respects start_speaker='agent' for the opener", () => {
      expect(nextExpectedRole([], "agent")).toBe("assistant");
    });

    it("respects start_speaker='user' for the opener", () => {
      expect(nextExpectedRole([], "user")).toBe("user");
    });

    it("uses start_speaker even when only routing/tool messages exist", () => {
      const transcript: Message[] = [msg("tool", "Transitioned to greeting")];
      expect(nextExpectedRole(transcript, "agent")).toBe("assistant");
    });

    it("ignores start_speaker once the conversation has begun", () => {
      const transcript: Message[] = [msg("user", "hi")];
      expect(nextExpectedRole(transcript, "agent")).toBe("assistant");
    });

    it("returns 'assistant' after a user message", () => {
      expect(nextExpectedRole([msg("user", "hi")])).toBe("assistant");
    });

    it("returns 'user' after an assistant message", () => {
      expect(nextExpectedRole([msg("user", "hi"), msg("assistant", "hello")])).toBe("user");
    });

    it("returns 'assistant' when last non-tool message is user", () => {
      const transcript: Message[] = [
        msg("user", "hi"),
        msg("assistant", "hello"),
        msg("tool", "Transitioned to billing"),
        msg("user", "I need help with my bill"),
      ];
      expect(nextExpectedRole(transcript)).toBe("assistant");
    });

    it("returns 'user' when last non-tool message is assistant", () => {
      const transcript: Message[] = [
        msg("user", "hi"),
        msg("assistant", "hello"),
        msg("tool", "Transitioned to billing"),
        msg("assistant", "How can I help with billing?"),
      ];
      expect(nextExpectedRole(transcript)).toBe("user");
    });

    it("returns 'user' when transcript ends with tool messages after assistant", () => {
      const transcript: Message[] = [
        msg("user", "hi"),
        msg("assistant", "Let me transfer you"),
        msg("tool", "Transitioned to support"),
        msg("tool", "Transitioned to billing"),
      ];
      expect(nextExpectedRole(transcript)).toBe("user");
    });

    it("returns 'assistant' when transcript ends with tool messages after user", () => {
      const transcript: Message[] = [
        msg("user", "hi"),
        msg("tool", "Transitioned to greeting"),
      ];
      expect(nextExpectedRole(transcript)).toBe("assistant");
    });
  });

  describe("AgentGraph", () => {
    it("should allow creating an agent graph without default_model", () => {
      const graph: AgentGraph = {
        nodes: {
          greeting: {
            id: "greeting",
            state_prompt: "Greet the user",
            tools: [],
            transitions: [],
            metadata: {},
          },
        },
        entry_node_id: "greeting",
        source_type: "test",
        source_metadata: {},
      };

      expect(graph.default_model).toBeUndefined();
    });

    it("should allow creating an agent graph with null default_model", () => {
      const graph: AgentGraph = {
        nodes: {
          greeting: {
            id: "greeting",
            state_prompt: "Greet the user",
            tools: [],
            transitions: [],
            metadata: {},
          },
        },
        entry_node_id: "greeting",
        source_type: "test",
        source_metadata: {},
        default_model: null,
      };

      expect(graph.default_model).toBeNull();
    });

    it("should allow creating an agent graph with explicit default_model", () => {
      const graph: AgentGraph = {
        nodes: {
          greeting: {
            id: "greeting",
            state_prompt: "Greet the user",
            tools: [],
            transitions: [],
            metadata: {},
          },
        },
        entry_node_id: "greeting",
        source_type: "retell-llm",
        source_metadata: { llm_id: "abc123" },
        default_model: "openai/gpt-4o",
      };

      expect(graph.default_model).toBe("openai/gpt-4o");
      expect(graph.source_type).toBe("retell-llm");
    });
  });

  describe("graphFingerprint", () => {
    function makeGraph(overrides: Partial<AgentGraph> = {}): AgentGraph {
      return {
        nodes: {
          greeting: {
            id: "greeting",
            state_prompt: "Hello there",
            tools: [],
            transitions: [
              { target_node_id: "billing", condition: { type: "llm_prompt", value: "wants billing" } },
            ],
            metadata: {},
          },
        },
        entry_node_id: "greeting",
        source_type: "test",
        source_metadata: {},
        ...overrides,
      };
    }

    it("returns the same fingerprint for identical graphs", () => {
      expect(graphFingerprint(makeGraph())).toBe(graphFingerprint(makeGraph()));
    });

    it("changes when a node prompt changes", () => {
      const before = graphFingerprint(makeGraph());
      const after = graphFingerprint(
        makeGraph({
          nodes: {
            greeting: {
              id: "greeting",
              state_prompt: "Hi, updated prompt",
              tools: [],
              transitions: [
                { target_node_id: "billing", condition: { type: "llm_prompt", value: "wants billing" } },
              ],
              metadata: {},
            },
          },
        }),
      );
      expect(before).not.toBe(after);
    });

    it("changes when general_prompt changes", () => {
      const before = graphFingerprint(makeGraph({ source_metadata: { general_prompt: "v1" } }));
      const after = graphFingerprint(makeGraph({ source_metadata: { general_prompt: "v2" } }));
      expect(before).not.toBe(after);
    });

    it("changes when a transition condition changes", () => {
      const before = graphFingerprint(makeGraph());
      const after = graphFingerprint(
        makeGraph({
          nodes: {
            greeting: {
              id: "greeting",
              state_prompt: "Hello there",
              tools: [],
              transitions: [
                { target_node_id: "billing", condition: { type: "llm_prompt", value: "needs invoice" } },
              ],
              metadata: {},
            },
          },
        }),
      );
      expect(before).not.toBe(after);
    });

    it("changes when entry_node_id changes", () => {
      const before = graphFingerprint(makeGraph());
      const after = graphFingerprint(makeGraph({ entry_node_id: "billing" }));
      expect(before).not.toBe(after);
    });
  });

  describe("displayRole", () => {
    it("maps assistant to agent", () => {
      expect(displayRole("assistant")).toBe("agent");
    });

    it("passes other roles through unchanged", () => {
      expect(displayRole("user")).toBe("user");
      expect(displayRole("tool")).toBe("tool");
      expect(displayRole("system")).toBe("system");
    });
  });
});
