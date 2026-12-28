---
description: Every voicetest CLI command — testing, agent management and versions, run history, imported calls, findings and fix loops, snippets, exports, platform integration, and infrastructure.
---

# CLI Reference

## Testing

```bash
# Run tests against an agent definition
voicetest run --agent agent.json --tests tests.json --all

# Apply a stored agent's global metrics and save the run to its history
voicetest run --agent agent.json --tests tests.json --all --agent-id <agent-id> --save-run

# Skip the LLM response cache
voicetest run --agent agent.json --tests tests.json --all --no-cache

# Run each test 5 times and report how stable the results are
voicetest run --agent agent.json --tests tests.json --all --repeat 5

# Chat with an agent interactively
voicetest chat -a agent.json --model openai/gpt-4o --var name=Jane --var account=12345

# Evaluate a transcript against metrics (no simulation)
voicetest evaluate -t transcript.json -m "Agent was polite" -m "Agent resolved the issue"

# Evaluate a structured event timeline (speech, keypad, tool, transition events)
voicetest evaluate -e events.json -m "Caller pressed 1 for billing"

# Diagnose test failures and check fixes against replays of the results
voicetest diagnose -a agent.json -t tests.json
voicetest diagnose -a agent.json -t tests.json --auto-fix --save fixed_agent.json

# Decompose an agent into sub-agents
voicetest decompose -a agent.json -o output/ [--num-agents N] [--model ID]
```

## Agent management

| Command                                                                    | Description                                         |
| -------------------------------------------------------------------------- | --------------------------------------------------- |
| `voicetest agent list`                                                     | List agents in the database                         |
| `voicetest agent create -a agent.json --name "My Agent"`                   | Create an agent from a definition file              |
| `voicetest agent get <agent-id>`                                           | Get agent details                                   |
| `voicetest agent update <agent-id> --name "Renamed" --model openai/gpt-4o` | Update agent properties                             |
| `voicetest agent delete <agent-id>`                                        | Delete an agent                                     |
| `voicetest agent graph <agent-id>`                                         | Display agent graph structure                       |
| `voicetest agent versions <agent-id>`                                      | List the agent's versions, newest first             |
| `voicetest agent version <version-id>`                                     | Show one version, including its graph               |
| `voicetest agent diff <agent-id> <from-version-id> <to-version-id>`        | Show what changed between two versions              |
| `voicetest agent revert <version-id>`                                      | Make an earlier version current again, as a new one |
| `voicetest agent skill export <agent> [-o skill.zip]`                      | Export the agent's improvement skill as a zip       |

`agent update --model` changes the agent's current graph, so it records a version (for a linked agent, it writes the file). See [Features: Agent versions](features.md#agent-versions).

## Test case management

| Command                                         | Description                  |
| ----------------------------------------------- | ---------------------------- |
| `voicetest test list <agent-id>`                | List test cases for an agent |
| `voicetest test create <agent-id> -f test.json` | Create a test case from JSON |
| `voicetest test link <agent-id> tests.json`     | Link external test file      |
| `voicetest test unlink <agent-id> tests.json`   | Unlink external test file    |
| `voicetest test export <agent-id>`              | Export test cases            |

## Run history

| Command                                                         | Description                                                                       |
| --------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| `voicetest runs list <agent-id> [-n 20]`                        | List past runs                                                                    |
| `voicetest runs list <agent-id> --include-fix-runs`             | Also list fix-loop baseline and attempt runs, hidden by default                   |
| `voicetest runs get <run-id>`                                   | View run details with results                                                     |
| `voicetest runs delete <run-id>`                                | Delete a run                                                                      |
| `voicetest runs diagnose <run-id> [--model ID] [--max-calls N]` | Diagnose every failing result into findings (default cap `[diagnosis] max_calls`) |

## Imported calls

```bash
# Import calls from a Retell export as a run
voicetest import-call --agent <agent-id> --transcript calls.json

# Import with metric results judged elsewhere, keyed by call ID; those calls become pass or fail
voicetest import-call --agent <agent-id> --transcript calls.json --metrics metrics.json

# Replace one result's metrics with externally judged ones (a JSON list)
voicetest results set-metrics <result-id> --metrics metrics.json

# Replay a run against the agent's current graph, judging each call again
voicetest replay <run-id>
```

See [Features: Judged imports](features.md#judged-imports) for the metrics file format.

## Findings and fix loops

`<agent>` is an agent ID or name.

| Command                                                         | Description                                           |
| --------------------------------------------------------------- | ----------------------------------------------------- |
| `voicetest findings list <agent>`                               | List findings, newest first                           |
| `voicetest findings show <finding-id> [--version <version-id>]` | Show a finding with its anchors and evidence          |
| `voicetest findings set-status <status> <finding-id>...`        | Set `open` (reopen), `false_positive` or `wont_fix`   |
| `voicetest fix-loop <agent> --finding <finding-id>`             | Run a fix loop in the foreground; Ctrl-C cancels      |
| `voicetest guidelines list <agent> [--status proposed]`         | List guidelines with their outcomes                   |
| `voicetest guidelines accept <guideline-id>...`                 | Accept proposed guidelines into the improvement skill |
| `voicetest guidelines retire <guideline-id>...`                 | Retire guidelines, or reject proposed ones            |

`findings list` filters with `--status` (repeatable), `--node`, `--run`, `--source` (`simulated`, `live`, `imported`, `replay`) and `--anchor-kind`. `findings show --version` resolves anchors against another version, marking those that no longer exist as stale.

`fix-loop` takes `--max-iterations` (1–10) and `--save` to make a `fixed` attempt the agent's current version, and exits 1 unless the verdict is `fixed`. It opens the database directly, so it can't run while `voicetest serve` holds the DuckDB file: stop the server, or start the loop from the web UI. See [Features: Fix loops](features.md#fix-loops).

`voicetest diagnose` (under [Testing](#testing)) works on files instead of the database. With `--json` it prints the `diagnosis`; with `--auto-fix` it adds the loop's `verdict`, `stop_reason` and `evaluation_set`, and `fix_attempts`, each with `test_passed`, `verdict`, per-metric `outcomes` and per-call `calls`. It exits 1 unless `--auto-fix` found a `fixed` attempt, and `--save` writes only a fixed agent.

## Snippets

```bash
# Analyze agent prompts for repeated text
voicetest snippet analyze --agent agent.json

# List defined snippets
voicetest snippet list --agent agent.json

# Create or update a snippet
voicetest snippet set --agent agent.json greeting "Hello, how can I help?"

# Apply snippets to prompts
voicetest snippet apply --agent agent.json --snippets '[{"name": "greeting", "text": "Hello!"}]'
```

## Export

```bash
voicetest export --agent agent.json --format mermaid         # Diagram
voicetest export --agent agent.json --format livekit         # Python code
voicetest export --agent agent.json --format retell-llm      # Retell LLM JSON (single-prompt agents)
voicetest export --agent agent.json --format retell-cf       # Retell Conversation Flow JSON
voicetest export --agent agent.json --format vapi-assistant  # VAPI Assistant JSON
voicetest export --agent agent.json --format vapi-squad      # VAPI Squad JSON
voicetest export --agent agent.json --format bland           # Bland AI JSON
voicetest export --agent agent.json --format telnyx          # Telnyx AI JSON
voicetest export --agent agent.json --format voicetest       # Voicetest JSON (.vt.json)
```

## Settings and platforms

```bash
# Show current settings
voicetest settings

# Set a configuration value
voicetest settings --set models.agent=openai/gpt-4o

# List available platforms with configuration status
voicetest platforms

# Configure platform credentials
voicetest platform configure retell --api-key sk-xxx

# List agents on a remote platform
voicetest platform list-agents retell

# Import an agent from a platform
voicetest platform import retell <agent-id> -o imported.json

# Push a local agent to a platform
voicetest platform push retell -a agent.json
```

## Import formats

```bash
# List available importers
voicetest importers
```

## JSON output

All commands support `--json` for machine-parseable output (progress goes to stderr):

```bash
voicetest --json agent list
voicetest --json run -a agent.json -t tests.json --all
voicetest --json snippet analyze --agent agent.json
```

## Server and infrastructure

```bash
# Start REST API server with Web UI
voicetest serve

# Start infrastructure (LiveKit, Whisper, Kokoro) + backend for live calls
voicetest up

# Stop infrastructure services
voicetest down
```

| Service   | URL                   | Description                              |
| --------- | --------------------- | ---------------------------------------- |
| `livekit` | ws://localhost:7880   | LiveKit server for real-time voice calls |
| `whisper` | http://localhost:8001 | Faster Whisper STT server                |
| `kokoro`  | http://localhost:8002 | Kokoro TTS server                        |
