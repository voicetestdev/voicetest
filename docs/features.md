---
description: Format conversion, platform integration, snippets, global metrics, diagnosis and fix loops, agent versions, audio evaluation, live audio testing, decomposition, caching, and transcript replay.
---

# Features

## Format conversion

voicetest converts between agent formats via its unified AgentGraph representation:

```
Retell CF ─────┐                   ┌───▶ Retell LLM
               │                   │
Retell LLM ────┼                   ├───▶ Retell CF
               │                   │
VAPI ──────────┼                   ├───▶ VAPI Assistant
               │                   │
Bland ─────────┼───▶ AgentGraph ───┼───▶ VAPI Squad
               │                   │
Telnyx ────────┤                   ├───▶ Bland
               │                   │
LiveKit ───────┤                   ├───▶ Telnyx
               │                   │
XLSForm ───────┤                   ├───▶ LiveKit
               │                   │
Custom ────────┘                   └───▶ Mermaid · Voicetest JSON
```

Import from any supported format, then export to any other:

```bash
# Convert a VAPI assistant to Retell Conversation Flow
voicetest export --agent vapi-assistant.json --format retell-cf > retell-cf-agent.json

# Convert a single-prompt Retell LLM agent to VAPI format
voicetest export --agent retell-llm-agent.json --format vapi-assistant > vapi-agent.json
```

Retell LLM support covers single-prompt agents: a general prompt and general tools. Retell has retired multi-prompt agents (Retell LLM with `states`); convert one in Retell with **Convert to conversation flow** and import the result. Exporting an agent with more than one conversation node to `retell-llm` fails; export it as `retell-cf` instead.

### LiveKit export

`--format livekit` writes a Python module of LiveKit agents, one per conversation node. `CONVERSION_WARNINGS` lists source settings the module doesn't reproduce, and `AGENT_CONFIG` carries them for your worker to apply.

The module runs as a LiveKit worker on its own: `python agent.py dev` locally, or `python agent.py start` in production. It reads `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET`, and takes the call's dynamic variables from the job metadata as `{"dynamic_variables": {...}}`. To run it inside your own worker instead, start a session with `AgentSession(userdata=new_call_state(dynamic_variables), ...)` and `await get_entry_agent(session)`.

| Variable                                                          | Purpose                                                                                            |
| ----------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `VOICETEST_LLM_URL`, `VOICETEST_LLM_MODEL`                        | OpenAI-compatible endpoint and model for the agent's turns. Defaults to OpenAI with `gpt-4o-mini`. |
| `VOICETEST_STT_URL`, `VOICETEST_STT_MODEL`                        | Speech-to-text endpoint and model. Defaults to OpenAI with `whisper-1`.                            |
| `VOICETEST_TTS_URL`, `VOICETEST_TTS_MODEL`, `VOICETEST_TTS_VOICE` | Text-to-speech endpoint, model and voice. Defaults to OpenAI with `tts-1` and `alloy`.             |
| `VOICETEST_{LLM,STT,TTS}_API_KEY`                                 | API key for a custom endpoint. Without a custom URL, the OpenAI plugin reads `OPENAI_API_KEY`.     |
| `VOICETEST_AGENT_NAME`                                            | Registers the worker under this name, so it only joins rooms it's explicitly dispatched to.        |
| `VOICETEST_WORKER_PORT`                                           | The worker's health-check port, 8081 by default.                                                   |

Custom tools send the same HTTP request Retell does, with a `call` object built from the LiveKit session: call ID, phone numbers and direction from the SIP participant, transcript, and dynamic variables. They retry up to the tool's `max_retry`, time out after `timeout_ms` per attempt, and record `success` or `failure` in the tool's status variable. Two more environment variables control them:

| Variable                         | Purpose                                                                                                                                                                                                                                                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VOICETEST_TOOL_URL_<TOOL_NAME>` | Overrides the tool's URL, for example `VOICETEST_TOOL_URL_LOOKUP_ORDER`.                                                                                                                                                                                                                                                  |
| `VOICETEST_TOOL_SIGNING_KEY`     | Signs each request with `X-Retell-Signature`, as Retell does, so endpoints that check it with `Retell.verify` accept the call. Retell signs with your Retell API key, so setting this puts that key on the LiveKit worker. A shared secret in the tool's headers, such as `Authorization: Bearer {{token}}`, avoids that. |

Static sentences are spoken with `session.say()`, which needs a text-to-speech model. Without one, the agent asks the LLM to repeat the sentence exactly, and logs a warning.

Transfers need a SIP caller: the agent transfers the call's SIP participant with a SIP REFER. On a call with no SIP participant, such as a browser or test call, the transfer fails and the node's transfer-failed edge is followed.

### LiveKit agents written in Python

A LiveKit agent can be imported from a single `.py` file or from a directory of modules. Voicetest reads the code without running it: every class that subclasses `Agent`, directly or through a shared base class, becomes a node. Instructions can come from string constants in other modules, tools are inherited from base classes, a tool that returns another agent becomes a transition, and the entry agent comes from `get_entry_agent()` or `session.start(agent=...)`. Hidden folders, virtualenvs, `__pycache__` and `node_modules` are skipped.

- **Upload:** in **Import**, choose several `.py` files or a whole folder. Over the API, send each module as a `files` part of `POST /agents/upload`, named by its path in the project.
- **Link:** give **Link to server file** (or `voicetest serve --agent`) a directory. Voicetest re-imports it whenever a module changes, and an open agent view reloads on its own. Linked directories are read-only in voicetest: edit the code itself.

## Platform integration

voicetest connects directly to voice platforms to import and push agent configurations.

| Platform | Import | Push | Sync | API Key Env Var                          |
| -------- | ------ | ---- | ---- | ---------------------------------------- |
| Retell   | ✓      | ✓    | ✓    | `RETELL_API_KEY`                         |
| VAPI     | ✓      | ✓    | ✓    | `VAPI_API_KEY`                           |
| Bland    | ✓      | ✓    |      | `BLAND_API_KEY`                          |
| Telnyx   | ✓      | ✓    | ✓    | `TELNYX_API_KEY`                         |
| LiveKit  | ✓      | ✓    | ✓    | `LIVEKIT_API_KEY` + `LIVEKIT_API_SECRET` |

In the Web UI, go to the "Platforms" tab to configure credentials, browse remote agents, import, push, and sync.

## Prompt snippets

Agent prompts often repeat text across nodes — sign-off phrases, compliance disclaimers, tone instructions, etc. **Snippets** are named, reusable text blocks defined at the agent level and referenced in prompts via `{%snippet_name%}`.

| Snippet Name | Text                                                             |
| ------------ | ---------------------------------------------------------------- |
| `sign_off`   | "Thank you for calling. Is there anything else I can help with?" |
| `hipaa_warn` | "I need to verify your identity before sharing medical info."    |

Use `{%name%}` (with percent signs) in any node prompt or general prompt:

```
Welcome the caller and introduce yourself.

{%hipaa_warn%}

When the conversation ends:
{%sign_off%}
```

Snippets are expanded **before** dynamic variables (`{{var}}`), so you can combine both:

```
Hello {{caller_name}}, {%greeting%}
```

Click **Analyze DRY** to scan all prompts for repeated or near-identical text. Exact matches can be auto-extracted into snippets; fuzzy matches (above 80%) are flagged for review.

![DRY Analysis Demo (light)](demos/dry-demo-light.gif)

When exporting, choose **Raw (.vt.json)** to preserve `{%snippet%}` references, or **Expanded** to resolve them to plain text for platform deployment.

## Global metrics

Global metrics are compliance-style checks that run on every test for an agent. Configure them in the "Metrics" tab in the Web UI.

Each agent has:

- **Pass threshold**: Default score (0-1) required for metrics to pass (default: 0.7)
- **Global metrics**: List of criteria evaluated on every test run

Each global metric has:

- **Name**: Display name (e.g., "HIPAA Compliance")
- **Criteria**: What the LLM judge evaluates (e.g., "Agent must verify patient identity before sharing medical information")
- **Threshold override**: Optional per-metric threshold (uses agent default if not set)
- **Enabled**: Toggle to skip without deleting

Example use cases:

- HIPAA compliance checks for healthcare agents
- PCI-DSS validation for payment processing
- Brand voice consistency across all conversations
- Safety guardrails and content policy adherence

## Diagnosis & findings

When a result fails — a simulated test, a live call, or an imported call judged elsewhere — voicetest can diagnose the root cause: where in the agent the fault sits and which transcript turns show it. Only failed metrics are diagnosed.

Every diagnosis is stored as a **finding**:

- **Root cause** — one or two sentences in plain English.
- **Anchors** — where the fault is: the general prompt, a node prompt, an edge condition, a global node's entry or go-back condition, a snippet, a missing edge, or a dynamic variable. An anchor whose node, edge or snippet no longer exists in the version you're looking at is shown as **stale**.
- **Evidence** — one row per failed metric and result, with the quoted turns. Quotes that don't appear in the turn they cite are dropped.
- **Status** — `open`, `fix_proposed`, `fixed`, `not_reproduced`, `false_positive` or `wont_fix`. A fix loop sets the first four; you set `false_positive` and `wont_fix`, and can reopen any finding.

A finding records the agent version and judge model it was diagnosed with. Dynamic variables can be blamed but never fixed, since their values come from the caller's own systems.

In the Runs tab, **Diagnose** is offered on any failing result, imported calls included. The diagnosis panel summarises the finding and links to it; **Start fix loop** (or **Diagnose & fix** in one step) starts a [fix loop](#fix-loops). Through the API, `POST /api/results/{id}/diagnose` diagnoses a stored result, and `POST /api/agents/{id}/diagnose` also takes a transcript with metric results from `/api/evaluate`.

### Diagnosing a whole run

**Diagnose failures (N)** on a run's header, `voicetest runs diagnose RUN_ID` or `POST /api/runs/{id}/diagnose` diagnoses every failing result in the run, up to `[diagnosis] max_calls`. Failures with the same root cause at the same place become one finding with an evidence row per result, or are added as evidence to a matching open finding. No fix is suggested until a fix loop starts. If a finding groups failures that turn out to have different causes, **split** it: the evidence rows you pick move to a new open finding.

### Findings tab

The agent's **Findings** tab lists its findings, with a count badge and a badge for open ones.

- **Summary cards** — total, open, fix proposed, fixed and not reproduced; click one to filter by it.
- **Group by** — no grouping, run, or node, chosen in the filters row.
- **Filters** — text, status, anchor kind, node, run and source (simulated, live, imported, replay). Filters are remembered per browser.
- **Table** — status pill, root cause, anchor chips (stale anchors styled as such) and an **Evidence: N** chip. **Select** mode changes the status of several findings at once.
- **Row actions** — **Retest** starts a fix loop, after confirming the evaluation set's size and an estimate of LLM calls; **Diagnose again**; **Open on plot**.

A finding's page (`#/agent/{id}/findings/{fid}`) shows its evidence quotes (withdrawn ones struck through), anchors, **Split**, the attempts timeline, and the guidelines used or proposed for it, which you can accept, reject or edit. A `not_reproduced` finding explains that the failure didn't recur in the baseline replay, and offers **Mark false positive** and **Won't fix**.

The CLI has the same triage: `voicetest findings list`, `findings show` and `findings set-status`. See the [CLI reference](cli.md#findings-and-fix-loops).

## Fix loops

A fix loop checks proposed fixes for a finding by replaying recorded calls. It runs on the server: start it with **Start fix loop** or **Diagnose & fix** on a failing result, **Retest** on a finding, `voicetest fix-loop AGENT --finding ID`, or `POST /api/agents/{id}/fix-loops`.

1. **Evaluation set** — the finding's calls (targets) plus, by default, the other calls in the same runs, sampled deterministically down to `[diagnosis] max_calls`. Calls with no metrics that can be judged again (rule metrics such as `includes:` or `pattern:`) are left out.
1. **Baseline** — every call is replayed against the agent's current version and judged. If every target metric passes, the verdict is `not_reproduced` and no fix is tried: voicetest's engine is not your production agent, so it only compares its own replays with each other.
1. **Attempts** — each attempt applies a fix to the base version as a `candidate` version, replays the same calls against it, and compares every metric on every call with its baseline replay. A metric **regressed** if it passed and now fails, or its score fell by more than the score tolerance (`[diagnosis] score_tolerance`, default 0.1); it **improved** the other way round; anything else is unchanged.
1. **Revise** — the next attempt sees every earlier attempt. The loop stops at `fixed`, at the iteration cap (default 3), when a revision would produce an agent it already tried, or when cancelled.

Each attempt gets a verdict:

| Verdict          | Meaning                                                                           |
| ---------------- | --------------------------------------------------------------------------------- |
| `regressed`      | A metric on any call in the evaluation set regressed. The attempt is rejected.    |
| `fixed`          | Every target metric now passes, with no regressions.                              |
| `improved`       | Some metric improved, on a target or any other call, but not every target passes. |
| `no_change`      | Nothing improved.                                                                 |
| `not_reproduced` | (Loop only.) The target failures passed in the baseline, so nothing was tried.    |

A replay follows the recorded user turns, so once the patched agent replies differently they may no longer fit. Each call records where its replay departed from the baseline; a regression on a call whose node path or tool calls diverged before the judged turn is reported but doesn't reject the attempt. Reworded replies alone don't count as divergence.

!!! note "Keep the LLM cache on"

    With the [response cache](#llm-response-cache) on, unchanged turns replay identically in the baseline and the attempt. With it off, every call is re-sampled and verdicts are noisier; the loop records this and the UI and CLI warn about it.

Nothing becomes current until you save it. **Save fix** (`POST /api/fix-attempts/{id}/save`, or `voicetest fix-loop --save` for a `fixed` attempt) makes the attempt the agent's new version and marks the finding `fixed` if its verdict was. If the agent changed since the attempt started, the changes are re-applied to the current version and the attempt is marked as needing a recheck; if they no longer apply, the save is refused (409) with the conflicting changes, and you can **Retest** on the current version.

### Attempts timeline

A finding's page shows each attempt: the changes applied and those skipped with their reason (text not found, found more than once, inside a snippet or a dynamic variable value, and so on), the verdict, token usage, and one row per call with its baseline and patched outcome, where it diverged, and links to both results. Compare baseline and patched runs here; there is no separate run comparison view. A warning shows when the loop ran with the cache off.

While a loop runs, a chip at the right end of the agent tabs shows its progress with **Cancel**; it is restored after a reload. Fix-loop baseline and attempt runs are hidden from the Runs list and count; open them from the finding's attempts, or list them with `voicetest runs list --include-fix-runs`.

### From the CLI

`voicetest diagnose` works on agent and test files without the database:

```bash
# Print the root cause, fault locations and proposed change
voicetest diagnose --agent agent.json --tests tests.json --test "Schedules an appointment"

# Run the fix loop over the results' calls, and write a fixed agent
voicetest diagnose --agent agent.json --tests tests.json --all \
  --auto-fix --max-iterations 5 --save fixed_agent.json
```

`--auto-fix` replays the failing test and the other tests as a baseline and checks each attempt against it, as above. `--save` writes the agent only when an attempt is `fixed`; `agent.json` is untouched.

For a full walkthrough, see the [Diagnose a failing test recipe](recipes/diagnose-failing-test.md); for production calls, see [Diagnose and fix imported calls](recipes/diagnose-imported-calls.md).

## Agent versions

Every change to a stored agent is saved as a numbered, immutable version: imports, edits in the UI or API, `agent update --model`, saved fixes, reverts, and migrations. Each records its origin (`import`, `edit`, `file`, `fix`, `revert`, `migration`), who made it (`ui`, `api` or `cli`) and, for a saved fix, the finding it fixed. Saving identical content creates no version. Runs record the version they ran against.

For an agent **linked to a file**, the file stays the source of truth. Each version keeps the file's exact bytes, edits made outside voicetest are recorded as `file` versions the next time the agent is loaded, and saves are written atomically. A save changes only the parts of the file you edited; everything else in it, including settings voicetest doesn't model, is left as it was. Linked files in a format voicetest can't write back (for example VAPI or LiveKit) are read-only.

The **History** view under the Agent tab (`#/agent/{id}/config/history`) lists versions (`v<number>`, origin, who made it, and the linked finding). Pick two to diff them (`#/agent/{id}/config/history/{a}..{b}`); the diff is also drawn on the plot. **Revert** makes an earlier version current again as a new `revert` version, restoring a linked file byte for byte; it is disabled, with the reason, for read-only linked agents. The **History** button shows the current version.

From the CLI: `voicetest agent versions`, `agent version`, `agent diff` and `agent revert`.

## Improvement skill & guidelines

Each agent has an **improvement skill**, an [Agent Skills](https://agentskills.io) skill that tells an LLM how to diagnose and fix this agent. It holds generic guidance and a summary of the agent (`SKILL.md`), the agent's accepted guidelines (`references/guidelines.md`), and notes written by people (`references/notes.md`). It is for improving the agent and is never given to the agent itself.

**Guidelines** are proposed when findings close: a false positive proposes a `judge_caution` for its metric, a saved fix a `fix_pattern` at the anchor it changed, a `not_reproduced` finding a `replay_gap`, and a regressing attempt an `avoid`. They are never accepted automatically. Active guidelines that match a failure's agent, metrics or nodes are given to later diagnoses and fixes, and each guideline reports how attempts that used it turned out.

The **Improvement skill** panel in the Findings tab renders the skill's files, edits the notes, exports the skill as a zip, and lists guidelines with their stats to accept, reject, retire or edit. From the CLI: `voicetest guidelines list|accept|retire` and `voicetest agent skill export`. With `[diagnosis] write_skill_to_disk`, a linked agent's skill is also written next to the file whenever it changes (`agent.improve/` for `agent.json`).

## Audio evaluation

Text-only evaluation has a blind spot: when an agent produces "415-555-1234", an LLM judge sees correct digits and passes. But TTS might speak it as "four hundred fifteen, five hundred fifty-five..." — which a caller can't use. Audio evaluation catches these issues by round-tripping agent messages through TTS/STT and judging what would actually be *heard*.

```
Conversation runs normally (text-only)
    ↓
Judges evaluate raw text → metric_results
    ↓
Agent messages → TTS → audio → STT → "heard" text
    ↓
Judges evaluate heard text → audio_metric_results
```

Both sets of results are stored. The original message text is preserved alongside what was heard, with a word-level diff shown in the UI.

Enable `audio_eval` in settings or toggle "Audio evaluation" in the Web UI. On-demand: click "Run audio eval" on any completed result.

Audio evaluation requires the TTS and STT services from `voicetest up`:

| Service   | URL                   | Description        |
| --------- | --------------------- | ------------------ |
| `whisper` | http://localhost:8001 | Faster Whisper STT |
| `kokoro`  | http://localhost:8002 | Kokoro TTS         |

## Live audio testing

[Audio evaluation](#audio-evaluation) round-trips a *simulated text* transcript through TTS/STT after the fact. Live audio testing runs the **whole test case over real WebRTC audio** instead: the agent runs its graph while a simulated caller — the same `UserSimulator` that drives text runs — plays the user over TTS/STT, so the conversation exercises the real STT → LLM → TTS pipeline with **no human on the line**.

An **observer** on each side transcribes what was actually *heard on the wire*, so every turn carries two texts:

- **`content`** — the intended text (the agent's LLM output, or the caller simulator's line).
- **`heard`** — the observer's STT transcription of the audio the other side actually received.

The pair is stored together with a word-level diff — surfacing the same class of defect audio evaluation catches (e.g. "415-555-1234" spoken as "four hundred fifteen…"), but from a genuine call rather than a reconstruction. Heard segments stream in as the call runs, each correlated to its turn regardless of how STT chunks the audio.

The completed call is saved as a `source_kind="live"` Result (see [Concepts: Runs and results](concepts.md#runs-and-results)), judged against the **test case's own metrics** on the transcript and against the **heard** text as audio metrics, plus the agent's [global metrics](#global-metrics). A failed audio metric fails the call. It renders in the runs UI alongside simulated and imported runs.

Start one from a test case via the API — `POST /agents/{id}/calls/start` with a `test_id`. Omitting `test_id` starts a call for a **human** caller to join from the browser instead. Live audio testing uses the same LiveKit, Whisper, and Kokoro services as audio evaluation, started by `voicetest up` (see the [CLI reference](cli.md)).

!!! note "Cascade today, speech-to-speech next"

    Observation derives `heard` from published audio independent of *how* either side produced it, so it already records the wire transcript for the cascade (STT → LLM → TTS) pipeline that ships today; a native speech-to-speech agent — one with no separable text "brain" — would need no observer change. Time-based audio metrics (latency-to-first-audio, dead-air, barge-in) and native speech-to-speech backends are designed-for but not yet built.

## Agent decomposition

Split a large agent into smaller, focused sub-agents:

```bash
voicetest decompose -a agent.json -o output/ [--num-agents N] [--model ID]
```

Three-phase LLM pipeline: **analyze** the graph → **refine** the decomposition plan → **build** sub-agent JSON files. Produces one `.json` file per sub-agent plus a `manifest.json` with handoff rules and sub-agent registry.

Options:

- `--num-agents N` — Target number of sub-agents (default: let the LLM decide)
- `--model ID` — LLM model override (defaults to judge model from settings)

## LLM response cache

DSPy LLM responses are cached to avoid redundant API calls. Default backend is local disk.

For shared caching across CI runners or team members, use the S3 backend:

```toml
# .voicetest/settings.toml
[cache]
cache_backend = "s3"
s3_bucket = "my-bucket"
s3_prefix = "dspy-cache/"
s3_region = "us-east-1"
```

Disable caching for a run with `no_cache = true` in run options or `--no-cache` on the CLI.

## Parallel test execution

Tests in a run execute one at a time by default. In the web UI, pick a level from the **Parallel** selector in the Tests tab's toolbar; it applies to Run All, Run Selected and Re-run, and is remembered per agent. Through the API, set `concurrency` in the run options to run up to 16 at once:

```bash
curl -X POST http://localhost:8000/api/agents/<agent-id>/runs \
  -H 'Content-Type: application/json' \
  -d '{"options": {"concurrency": 4}}'
```

The response's `concurrency` is the number actually used: never more than the run has tests. `POST /api/runs/{id}/replay` accepts the same `options`. Results keep their test order however they finish.

Parallel runs are bounded by your provider's rate limits, which are usually set per organization or project rather than per API key. Throttled calls retry with backoff, and if a provider reports its quota exhausted, queued tests are cancelled while the ones already running record their own error. Local models (MLX, or a local STT for audio evaluation) share one machine, so parallel tests mostly queue on the hardware.

## Stability checks

LLM conversations vary from run to run, so one pass or fail can be luck. A stability check runs each test several times in one run and reports how consistent the results are.

- **Web UI:** pick a count from the **Repeat** selector in the Tests tab's toolbar. It applies to Run All, Run Selected and each row's Run. Or open **Re-run** on a finished run and choose **Check stability**, which runs the run's tests, or only its failures, five times each.
- **Results:** the run shows a **Stability** table. For each test it gives passes out of completed repeats, a verdict, and each metric's mean score with its range. Verdicts are **Stable pass**, **Stable fail** or **Flaky**. Click a test to list only its repeats; each result is labelled `#2/5` and so on. Re-running a stability run repeats it the same number of times.
- **CLI:** `voicetest run --all --repeat 5` prints the same summary after the results. With `--json` or `--output` the report gains a `stability` list, and `--save-run` records which repeat each result was.
- **API:** set `repeat` (1–20) in the run options. `GET /api/runs/{id}` then includes `stability`, and each result has a `repeat_index`.

Repeats always bypass the [LLM response cache](#llm-response-cache), otherwise every repeat would return the cached first answer. Errored and cancelled repeats are counted but left out of the pass rate. Repeats share the run's **Parallel** setting.

```bash
curl -X POST http://localhost:8000/api/agents/<agent-id>/runs \
  -H 'Content-Type: application/json' \
  -d '{"test_ids": ["<test-id>"], "options": {"repeat": 5, "concurrency": 4}}'
```

## Transcript import & replay

Voicetest can ingest real production call transcripts as Runs, alongside the simulated runs the harness generates. Imported transcripts share the same storage and UI surfaces as simulated runs, and can be **replayed** against the agent's current graph to detect behavioral drift.

| Operation        | What it does                                                                                                                  | UI                                       | CLI                                                                                          | REST                                                              |
| ---------------- | ----------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------- | -------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| **Import calls** | Parse a platform-specific transcript dump and persist as a Run with `status="imported"` Results                               | "Import Calls…" button on the agent page | `voicetest import-call --agent <id> --transcript file.json`                                  | `POST /api/agents/{id}/import-call` (multipart)                   |
| **Judge calls**  | Attach metric results judged elsewhere to imported calls, making them `pass` or `fail`                                        | —                                        | `import-call --metrics m.json`, `voicetest results set-metrics <result-id> --metrics m.json` | `metrics` part of `import-call`, `POST /api/results/{id}/metrics` |
| **Replay**       | Drive a fresh conversation against the agent's current graph using a source Run's user turns as a script, then judge it again | "Replay" button on the run detail page   | `voicetest replay <run-id>`                                                                  | `POST /api/runs/{id}/replay`                                      |

### Supported formats

**Retell** — accepts the call object as returned by `GET /v2/get-call/{call_id}`, the post-call webhook envelope (`{"event": ..., "call": {...}}`), or arrays of either:

```json
{
  "call_id": "call_abc123",
  "transcript_object": [
    {"role": "agent", "content": "Hi, how can I help?"},
    {"role": "user", "content": "I need to cancel my order."}
  ],
  "duration_ms": 60000,
  "start_timestamp": 1700000000000,
  "end_timestamp": 1700000060000
}
```

The adapter maps Retell's `role: "agent"` → `role: "assistant"` (voicetest convention). Retell's List Calls (v3) omits transcripts, so import Get Call objects or `call_ended`/`call_analyzed` webhook payloads.

When a call has `transcript_with_tool_calls`, it is read instead of `transcript_object`:

| Entry                                       | Becomes                                                                                                                                  |
| ------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `agent` / `user` utterance                  | An assistant or user message, tagged with the node it was spoken in; consecutive utterances by the same speaker are merged               |
| `node_transition`                           | A transition message keeping `transition_type` (`normal`, `global`, `global_go_back`, `interrupt_go_back`); the result's `nodes_visited` |
| `tool_call_invocation` + `tool_call_result` | One tool message with the tool name, parsed arguments and result, paired by `tool_call_id`                                               |
| `dtmf`                                      | A user message `[DTMF 1]`                                                                                                                |
| `sms`                                       | A user message marked `sms`                                                                                                              |
| `injected`                                  | A system message                                                                                                                         |
| `transfer_target` utterance                 | A user message marked as the transfer target, which replays skip                                                                         |

Node IDs match the agent's because the Retell conversation-flow importer keeps Retell's node IDs. `retell_llm_dynamic_variables` become the result's dynamic variables, used when it is replayed; `call_id` is kept as `call_ref`, and `agent_version` and `collected_dynamic_variables` are kept in `source_metadata`.

### Judged imports

Pass `--metrics` (CLI) or a `metrics` file part (REST) holding metric results keyed by call ID:

```json
{
  "call_abc123": [
    {"metric": "Agent tells the caller when the refund will arrive", "passed": false, "score": 0.2, "threshold": 0.7, "reasoning": "No timeline given."}
  ]
}
```

Each metric needs `metric` and either `passed` or `score` with `threshold`. They are stored with `kind` `external`; `criterion`, the text used to judge it again on replay, defaults to the metric name. A call with metrics is `pass` or `fail`; one without stays `imported`. `POST /api/results/{id}/metrics` with `{"metrics": [...]}` replaces an existing result's metrics the same way.

Other platforms (VAPI, LiveKit, Telnyx, Bland) are **not yet supported** — `--format` is parameterized so adapters can be added without breaking changes.

### Data model

- **Imported run** — a `Run` whose `Result`s have `status="imported"`, `test_case_id=null`, `call_id=null`. Each Result holds one call's transcript.
- **Replay run** — a `Run` produced by replaying a source Run, with purpose `replay`. Each Result links to the result it replayed (`source_result_id`) and is judged with that result's metrics that can be judged again: LLM metrics, external metrics, and global metrics (with the criterion and threshold now in the agent's metrics settings). Rule metrics are not judged again. A replay with nothing to judge keeps `imported` for an imported source, else `pass`.

Both kinds render in the existing runs UI alongside simulated runs. The runs list shows an "imported" badge for runs whose Results are all imported.

### Replay semantics

`POST /api/runs/{id}/replay` starts the replay in the background and returns the new run's `id`, `agent_id`, `started_at`, `test_count` and `concurrency`; progress arrives over the run WebSocket like a test run. `voicetest replay` waits for it to finish. A call whose replay fails is recorded as an `error` result and the rest carry on. Audio evaluation is off for replays.

Simulated test results are rerun from their test case. For other results, `ScriptedUserSimulator` yields the source's recorded user turns in order, with the source's dynamic variables. The live agent's responses replace the recorded ones; the source's agent turns are not used. If the live agent diverges from the recorded conversation, the next recorded user turn may not fit perfectly — the replay continues anyway, since the conversation as a whole still produces a transcript you can judge.

Replay is **best-effort**: there is no LLM-based divergence handling in v1.

### Limitations

- Single-platform support (Retell only).
- No PII redaction at import time — clients with sensitive data should redact before ingesting.
- No diff view between source and replay yet; they're separate runs in the UI.
- No batch import via UI — large dumps are easier via CLI.

For the workflow walkthrough, see the [Import call history recipe](recipes/import-call-history.md).

## Web UI

`voicetest serve` starts a local server at [http://localhost:8000](http://localhost:8000) with visual surfaces for every feature on this page — graph visualization, test management, streaming transcripts, run history, findings and fix loops, agent version history, audio evaluation, and settings.

Each agent has the tabs **Agent**, **Tests**, **Metrics**, **Runs**, **Findings** and **Optimize**. The Agent, Tests and Findings tabs, and the history, run and finding pages, start with a toolbar row in the same place: what you're looking at on the left, actions on the right. On the Tests tab, **Filter tests** narrows the table by name as you type (**Esc** clears it), and the select-all checkbox selects only the matching tests.

The REST API lives at [http://localhost:8000/api](http://localhost:8000/api). Full API documentation: [voicetest.dev/api](https://voicetest.dev/api/).

Data is persisted to `.voicetest/data.duckdb` (override with `VOICETEST_DB_PATH`).
