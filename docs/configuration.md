---
description: LLM models, run options, settings.toml — every knob voicetest exposes.
---

# Configuration

## LLM models

Configure different models for each role using [LiteLLM format](https://docs.litellm.ai/docs/providers):

```python
from voicetest.models.test_case import RunOptions

options = RunOptions(
    agent_model="openai/gpt-4o-mini",
    simulator_model="gemini/gemini-1.5-flash",
    judge_model="anthropic/claude-3-haiku-20240307",
    max_turns=20,
)
```

Or run fully offline against a local model server. Any server LiteLLM supports works; this example uses llama.cpp's `llama-server`, which LiteLLM reaches through its `llamafile/` provider (set `LLAMAFILE_API_BASE` if it isn't on `http://127.0.0.1:8080/v1`):

```bash
llama-server -hf Qwen/Qwen2.5-7B-Instruct-GGUF:Q4_K_M --port 8080 --jinja
```

```python
options = RunOptions(
    agent_model="llamafile/qwen2.5-7b",
    simulator_model="llamafile/qwen2.5-7b",
    judge_model="llamafile/qwen2.5-7b",
)
```

In the shell:

```
> set agent_model gemini/gemini-1.5-flash
> set simulator_model llamafile/qwen2.5-7b
```

For guidance on which model to use for each role, see the [Models guide](models.md).

### Vertex AI

For Vertex AI models that aren't available in the default `us-central1` region, set the `VERTEXAI_LOCATION` environment variable:

```bash
export VERTEXAI_LOCATION=global  # needed for e.g. gemini-3.1-flash-lite-preview
```

See the [LiteLLM Vertex AI docs](https://docs.litellm.ai/docs/providers/vertex) for supported regions.

## Run options

| Option                    | Default      | Description                                              |
| ------------------------- | ------------ | -------------------------------------------------------- |
| `max_turns`               | `50`         | Maximum conversation turns                               |
| `turn_timeout_seconds`    | `60.0`       | Per-turn timeout (user sim + agent response)             |
| `no_cache`                | `false`      | Bypass LLM response cache                                |
| `audio_eval`              | `false`      | TTS/STT round-trip evaluation                            |
| `flow_judge`              | `false`      | Validate conversation flow                               |
| `streaming`               | `false`      | Stream tokens as LLM generates                           |
| `global_model_precedence` | `false`      | Global models override agent and test models             |
| `pattern_engine`          | `fnmatch`    | Pattern matching engine: `fnmatch` or `re2`              |
| `judge_input`             | `transcript` | Metric judge input: `transcript` or `events` (see below) |
| `start_speaker`           | unset        | Fallback opener: `agent` or `user` (see below)           |

### Who speaks first

A simulation opens with the first of these that is set:

1. The agent's override, set from "Speaks first" in the web UI's agent view and stored in the app database.
1. The agent template: Retell `start_speaker`, or VAPI `firstMessageMode` (`assistant-waits-for-user` means the user speaks first).
1. The global `start_speaker` run setting.
1. `agent`.

Replays of imported calls follow the recorded transcript's order instead.

### Judge input

`transcript` gives the metric judge role-prefixed text (`USER: ...`). Tool messages, timestamps, and metadata are dropped.

`events` gives the judge a chronological list of structured events, so it can tell speech apart from keypad input, tool activity, and node transitions, and cite timing when it is known. Each stored result records the `judge_input` it was judged with, the voicetest version that judged it, and, under `events`, the events themselves. The voicetest version identifies the judge prompt. DSPy, which formats the prompt, is pinned to a minor version (3.4.x); its patch releases are not expected to change prompt formatting.

| Field             | Description                                                                 |
| ----------------- | --------------------------------------------------------------------------- |
| `kind`            | `speech`, `keypad_input`, `tool_call`, `tool_result`, or `transition`       |
| `speaker`         | Who produced the event, when applicable (`user`, `assistant`)               |
| `start_offset_ms` | Milliseconds from conversation start; omitted when the source has no timing |
| `end_offset_ms`   | Milliseconds from conversation start; omitted for point events              |
| `content`         | Text, such as an utterance                                                  |
| `payload`         | Structured event data, such as `{"digits": "1"}` or a tool name and result  |
| `metadata`        | Source details that are not evidence in themselves                          |

Events are judged in start-offset order. Events with equal offsets keep their input order, and an event without an offset stays after the event before it. Missing timing is never filled in. Producers that bring in calls from another platform normalize them into these kinds before handing them to voicetest, either with `voicetest evaluate --events` or as `events` in `POST /api/evaluate`.

## Settings file

Settings are stored in `.voicetest/settings.toml`:

```toml
[models]
agent = "groq/llama-3.1-8b-instant"
simulator = "groq/llama-3.1-8b-instant"
judge = "groq/llama-3.1-8b-instant"

[run]
max_turns = 20
audio_eval = false
streaming = false

[audio]
tts_url = "http://localhost:8002/v1"
stt_url = "http://localhost:8001/v1"
tts_model = "kokoro"
stt_model = "Systran/faster-whisper-base.en"
voice = "af_heart"

[cache]
cache_backend = "disk"

[diagnosis]
score_tolerance = 0.1
max_calls = 50
write_skill_to_disk = false
```

| Section       | Keys                                                                                       | Notes                                                                                                                                                                           |
| ------------- | ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `[models]`    | `agent`, `simulator`, `judge`                                                              | LiteLLM strings; required for any non-local model                                                                                                                               |
| `[run]`       | `max_turns`, `audio_eval`, `streaming`, etc.                                               | Defaults for new runs; per-run overrides win                                                                                                                                    |
| `[audio]`     | `tts_url`, `stt_url`, `tts_model`, `stt_model`, `voice`                                    | Used by audio eval and live calls (local backend)                                                                                                                               |
| `[cache]`     | `cache_backend`, `s3_bucket`, `s3_prefix`, `s3_region`                                     | See [Features: LLM response cache](features.md#llm-response-cache)                                                                                                              |
| `[diagnosis]` | `score_tolerance` (0–1, default 0.1), `max_calls` (≥ 1, default 50), `write_skill_to_disk` | Largest score change counted as unchanged; most calls a fix loop or run diagnosis uses; write linked agents' improvement skills to disk. See [Fix loops](features.md#fix-loops) |

`voicetest settings` prints the active configuration; `voicetest settings --set <key>=<value>` updates it.

## Environment variables

| Variable                                 | Purpose                                                                    |
| ---------------------------------------- | -------------------------------------------------------------------------- |
| `GROQ_API_KEY`                           | Default LLM provider for the demo agent and quickstart                     |
| `OPENAI_API_KEY`                         | OpenAI models                                                              |
| `ANTHROPIC_API_KEY`                      | Anthropic Claude models                                                    |
| `VERTEXAI_LOCATION`                      | Override the Vertex AI region (default `us-central1`)                      |
| `VOICETEST_DB_PATH`                      | Override DuckDB storage location (default `.voicetest/data.duckdb`)        |
| `VOICETEST_SETTINGS_PATH`                | Override settings file location (default `.voicetest/settings.toml`)       |
| `VOICETEST_DATABASE_URL`                 | SQLAlchemy URL for storage (e.g. PostgreSQL); overrides the DuckDB default |
| `RETELL_API_KEY`                         | Retell platform integration                                                |
| `VAPI_API_KEY`                           | VAPI platform integration                                                  |
| `BLAND_API_KEY`                          | Bland platform integration                                                 |
| `TELNYX_API_KEY`                         | Telnyx platform integration                                                |
| `LIVEKIT_API_KEY` + `LIVEKIT_API_SECRET` | LiveKit platform integration                                               |
| `KOKORO_URL` / `WHISPER_URL`             | Default `[audio]` `tts_url` / `stt_url` when not set in settings           |

## Using Claude Code as your LLM backend

If you have [Claude Code](https://claude.ai/claude-code) installed, you can route LLM calls through your existing Claude subscription instead of configuring a separate API key. See [Claude Code Integration](claude-code.md).
