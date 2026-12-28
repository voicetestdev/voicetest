---
description: What shipped in each voicetest release. User-facing changes, in reverse chronological order.
---

# Changelog

User-facing changes by release. For the full commit log, see the [GitHub releases](https://github.com/voicetestdev/voicetest/releases).

## v0.61 — Retell and LiveKit fidelity

- **The default model follows what you have.** With nothing configured, voicetest uses `claudecode/sonnet` when the Claude Code CLI is installed and the run isn't in CI (`CI` is unset). Otherwise it uses the first provider key that is set: `OPENAI_API_KEY` (`openai/gpt-mini-latest`), `ANTHROPIC_API_KEY` (`anthropic/claude-haiku-latest`), then `GROQ_API_KEY` (`groq/openai/gpt-oss-20b`). The old default, `groq/llama-3.1-8b-instant`, is no longer offered by Groq. If you relied on the default and have Claude Code installed, or more than one provider key set, runs may now use a different model; set `[models]` in Settings to pin one.
- **`voicetest run --model`** sets the agent, simulator and judge model for that run. Every run now prints the model it chose for each role and where it came from.
- When a run fails and the agent's or a test's own model needs an API key that isn't set, the error names the model and the key, and says how to run with another model.
- The bundled demo agents no longer name `gpt-4o` as their model, so `voicetest demo` runs on the default model.
- **Retell multi-prompt agents are no longer supported.** Retell has retired them in favor of Conversation Flow: no new ones can be created, and existing ones can't be edited after February 1, 2027. Importing a Retell LLM file with `states` now fails with a pointer to Retell's **Convert to conversation flow**; import the converted agent instead. Single-prompt Retell LLM agents are still supported.
- **Single-prompt Retell LLM agents save and export correctly.** The general prompt is stored once, as the general prompt, instead of also being copied into the agent's only node. Exporting no longer adds a `states` list, which Retell rejects on a single-prompt agent, and keeps `end_call` and `transfer_call` tools' types, transfer destinations and transfer options. Editing the condition on the edge to an end or transfer node, by hand or in a fix, now saves as that tool's description; before, saving the change was refused. `model_temperature` now round-trips. Exporting an agent with more than one conversation node to `retell-llm` fails with a message to use `retell-cf`.
- **End and transfer nodes speak the way Retell does.** A Retell Conversation Flow end or transfer node says its line before hanging up or transferring only when **Talk While Waiting** (`speak_during_execution`) is on; with it off, it now ends or transfers silently instead of speaking its instruction anyway. Saving keeps the setting and the instruction text, and giving a silent node a prompt turns the setting on.
- **Static sentences are said word for word.** Nodes whose instruction is a Retell **Static Sentence** (`static_text`) now say that text exactly, with dynamic variables filled in, instead of having the model rephrase it, and saving keeps the instruction type. Before, every instruction was treated and saved as a prompt.
- **The bundled demo agents are Retell Conversation Flow agents.** Ending and transferring the call are global nodes, reachable from every conversation node, instead of an edge from each one, and both say a line first. Each agent's opening line is now part of its first node's prompt.
- The healthcare demo agent knows its office hours and next week's open appointment times, so its office hours and scheduling tests can pass. The greeting test no longer fails on the goodbye said when the call ends. Three demo tests are new: rescheduling an appointment, a caller with urgent symptoms, and a request for a Sunday appointment.
- In generated LiveKit agents, end and transfer nodes with nothing to say still record that the call reached them.
- **Generated LiveKit agents call conversation tools.** Custom tools the model calls mid-conversation, such as a single-prompt Retell agent's tools, were left out of LiveKit exports without a warning. They're now tools the model can call: each sends the configured HTTP request, fills in `const` arguments, stores response variables and gives the response to the model. Retell Conversation Flow tools still run only from function nodes, as in Retell.
- **Generated LiveKit agents fill in dynamic variables where Retell does.** Edge, global-node and tool descriptions, parameter descriptions, headers and query parameters get current `{{variable}}` values. Descriptions and instructions refresh when a node starts and after a tool sets new values. Before, descriptions reached the model with `{{...}}` still in them, and query parameters were sent unfilled.
- **Generated LiveKit tool calls match Retell's.** Set `VOICETEST_TOOL_SIGNING_KEY` to sign each request with `X-Retell-Signature` the way Retell does, so endpoints that check it accept the call unchanged. The `call` object now carries the call type, direction, phone numbers, start time, a structured transcript, and the call's starting and collected dynamic variables, instead of only the call ID, variables and plain transcript. Requests retry up to the tool's `max_retry`, each attempt times out after `timeout_ms` (default 120 seconds, as in Retell, instead of 30), and the tool's status variable records `success` or `failure`. Responses that aren't JSON are accepted, and GET and DELETE requests send no body. Retell Conversation Flow import and export keep `max_retry` and `execution_status_variable`.
- **Generated LiveKit agents say static sentences word for word**, with `session.say()`, instead of handing them to the model as a prompt to reword.
- **Retell global nodes with equation conditions import.** A Retell Conversation Flow global node whose condition was written as a typed prompt, equation, or equation-plus-prompt condition failed the whole import; only plain-text conditions worked. All forms now import and save back in the same form, and equation go-back conditions keep their equations instead of becoming empty prompts. In simulation and in generated LiveKit agents, a global node's equations, and equation go-backs, are checked on every turn and take priority over the model's choice, as in Retell; a global node with only equations is no longer offered to the model as a choice.
- **Retell node types voicetest doesn't support are kept intact.** SMS, press-digit, code, MCP, agent-swap, component, bridge-transfer and similar nodes were imported as conversation nodes with an empty prompt, without a warning. Importing now logs a warning, a subagent node becomes a conversation node and the others are passed through in simulation, following their edges (an SMS node follows its success edge). Saving writes each one back exactly as imported, and LiveKit export lists them in `CONVERSION_WARNINGS`.
- **Equation variables keep their braces through a Retell round trip.** Importing stripped the braces from both sides of an equation, and saving back to Retell wrote them without the braces Retell uses to mark variables, so `{{stated_dob}} == {{patient_dob}}` came back as a comparison of plain text. Stripping the right side also meant a plain value that happened to match a variable name was read as that variable. Both sides now keep their braces on export, the right side is kept as written, and the simulator and LiveKit export read `{{name}}` on the right as a variable; an unset one matches only `!=` and `not_contains`.
- **Global nodes respect `cool_down`.** A Retell global node with `cool_down: N` can't be entered again until N node transitions have passed since it was last entered. The simulator and the LiveKit export both honour it, and import and export keep it, along with the node's fine-tuning examples, which were dropped before.
- The web server no longer fails requests at random with DuckDB's "connection is busy" error when several run at once. Query results were read after the database lock was released, so two requests could use the connection together; the background check for changed linked agents made this more frequent.
- **Rule checks look only at what the agent said.** `includes`, `excludes` and `patterns` matched the whole transcript, so a caller saying a forbidden word failed an `excludes` rule, and a caller saying a required word passed an `includes` rule. Caller lines and tool lines are now left out.
- **Talk to Agent** stays disabled until voicetest has checked that LiveKit is reachable. Clicking it during that check did nothing.
- **LiveKit agents import from a directory of Python modules.** Upload several `.py` files or a whole folder in **Import** (or send them as `files` to `POST /agents/upload`), or link a directory with **Link to server file** or `voicetest serve --agent`. Agent classes are found across modules, including ones that subclass a shared base class; instructions can be string constants from other modules; tools are inherited from base classes; and the entry agent can come from `session.start(agent=...)` as well as `get_entry_agent()`. A linked directory is re-imported whenever a module changes, and an open agent view reloads on its own. Before, only a single file could be imported, and the import page didn't accept `.py` files. ([#92](https://github.com/voicetestdev/voicetest/issues/92))
- **Exported LiveKit agents run as workers.** `python agent.py dev` (or `start`) now runs the exported file as a LiveKit worker that takes dynamic variables from the job metadata and its speech-to-text, model and text-to-speech endpoints from `VOICETEST_{LLM,STT,TTS}_*` environment variables. See [LiveKit export](features.md#livekit-export).
- `voicetest up` no longer starts an unused Ollama container. The integration tests use a scripted model where they only need replies, and a llama.cpp server where they need a real model; an end-to-end test now runs an exported LiveKit agent on a real LiveKit server.
- Importing a single-prompt Retell LLM agent keeps each custom tool's URL and request settings (method, headers, query parameters, timeout, response variables and the rest), and exporting writes them back. They were dropped before.
- The stability table shows how many repeats passed each metric, including rule metrics that have no score.
- A fix attempt's calls table names every call by its test; calls that weren't fix targets showed a shortened result ID. The attempt's tolerance shows as `0.1` instead of `0.10000000149011612`, and usage shows "tokens not reported" for models that don't report token counts, such as the Claude Code backend, instead of "0 tokens".

## v0.60 — Stability checks

- **Every agent tab starts with the same toolbar**, at the same height and position, so switching tabs no longer moves the page. Headings that only repeated the tab name are gone. The Tests toolbar filters tests by name as you type (**Esc** clears it, and select-all picks only the matching tests), and its buttons are grouped into run settings, running and managing. Back links on run, finding and history pages share one style. **Metrics** now comes after **Tests** in the tab order. The Runs, Metrics and Optimize tabs have no toolbar, so their content starts right under the tabs. The Runs list's **Show fix runs** toggle is removed: fix-loop runs open from their finding, and `voicetest runs list --include-fix-runs` still lists them.
- The status strip above the agent tabs is gone. The current version shows on the Agent tab's **History** button, running fix loops sit at the right end of the tab bar, and the judge model appears in the diagnosis model box, where it applies. Switching tabs no longer redraws them, and the selected tab no longer shifts its neighbours when it turns bold.
- **Stability checks.** Run each test several times in one run and see whether it passes consistently: a **Repeat** selector on the Tests tab, **Check stability** in a run's Re-run menu, `voicetest run --repeat N`, and `repeat` in the API's run options. The run shows each test's passes out of its repeats, a Stable pass / Stable fail / Flaky verdict and the spread of each metric's score. Repeats bypass the LLM cache. Asking for the same test twice in one run now runs it once instead of leaving a result stuck as running.

## v0.59 — Diagnose and fix

- **The agent list updates itself.** Agents created, renamed or deleted through the REST API appear in the web UI's sidebar without reloading, over a new `/api/agents/ws` WebSocket that sends `agents_changed`.
- Live transcripts in run results, chats and calls stay scrolled to the newest message until you scroll up, and follow again once you scroll back to the bottom. Calls didn't auto-scroll before.
- **Run settings apply to web UI runs.** Max turns, turn timeout, flow judge, streaming, audio eval, pattern engine, verbose and test-model precedence from Settings were ignored for runs started in the web UI, which always used the built-in defaults (for example 50 max turns). Any run option a request doesn't set now comes from Settings.
- The light/dark slider in the sidebar is replaced by a **Theme** choice under Settings → Appearance: Light, Dark or System. System follows the operating system's setting live and is the default; an earlier Light or Dark choice is kept.
- **Agent and test models now win over global models by default.** An agent's own model and a test's `llm_model` are used when set, and the global models in Settings fill in when they aren't. The old `test_model_precedence` setting is replaced by `global_model_precedence` (default off); turn it on — "Use these models even when an agent or test sets its own" in Settings — to restore the previous behavior. Text chats and live calls now follow the same rule. An existing `test_model_precedence` line in `settings.toml` is ignored.
- The agent view's Model row shows the agent's own model (editable), whether it's in use, and the global or default model actually used, struck through when it isn't.
- **Start a run while another is going.** The Tests tab's Run All, Run Selected and per-test Run buttons, and the Parallel picker, no longer lock while a run is in progress. The new run opens in the Runs tab; earlier runs keep going and show their progress in the runs list.
- Creating an agent from a file that isn't valid JSON reports "Invalid JSON: …" again; the message had been replaced by the bare parser error.
- Chat replies stream into the chat view again; every streamed token failed with a TypeError and the chat showed an error instead.
- The terminal UI (`voicetest run -i` / `voicetest tui`) no longer crashes when it lists tests, and results attach to the right test.
- Replays, fix-loop attempts and other conversation runs now pick the agent model the same way test runs do: the agent's own model wins unless global precedence is on, and the default model is used when nothing is configured.
- The MLX text-to-speech backend works with livekit-agents 1.x; it had failed every synthesis. MLX speech-to-text accepts a single audio frame and deletes its temporary WAV files.
- `GET /api/calls/{id}` returns an empty transcript instead of a 500 error for calls with no stored transcript.
- A newly created run reports `started_at` as an ISO string, the same as every other run response.
- Coverage no longer records an empty edge id for transitions that have no id.
- `voicetest smoke-test --model` uses that model for the agent, simulator and judge even when the demo agent or test names its own, and prints the error when the run fails.
- Model selection now happens in one place for every path: runs, replays, the fix loop, chat, live and simulated calls, diagnosis, decomposition and the CLI. Models set on `RunOptions` (or a CLI `--model` flag) are overrides for that run and win over agent, test and global models. `voicetest chat` now uses the agent's own model when it has one, and simulated calls use the test's `llm_model`.
- WebSockets for runs, calls and chats now connect to the port the web UI is served from. Previously they always used port 8000, so live updates didn't work when `voicetest serve` ran on another port.
- **The storage database URL is now read from `VOICETEST_DATABASE_URL` instead of `DATABASE_URL`.** voicetest no longer picks up a `DATABASE_URL` set by another app in the same environment and runs its migrations against that database. If you store data in PostgreSQL, rename the variable before upgrading, or voicetest will fall back to the local DuckDB file. See [Configuration](configuration.md#environment-variables).
- **PostgreSQL URLs with a driver, such as `postgresql+psycopg://`, are now recognised as PostgreSQL.** Previously they were treated like the local DuckDB file and every request shared one database session, so concurrent writes could fail.
- **Retell conversation flow exports use Retell's `model_config`.** Exports and pushes to Retell now send `model_config` (`type`, `primary.model`, `temperature`) in place of `model_choice` and `model_temperature`, which Retell's API and SDK no longer accept; older files with `model_choice` are converted on export. Imports keep a flow's `model_config`. With no model set, exports use `gpt-4.1` instead of `gpt-4o`, which Retell no longer offers.
- **Conversation nodes only move to transitions the model was offered.** If the model names a node that isn't one of the current node's transitions, global nodes or go-back targets, the conversation stays on the current node and a warning is logged. Previously it moved to any node in the graph, and could also take an equation transition whose condition was false.
- Global nodes whose IDs contain uppercase letters can now be entered from conversation nodes.
- **Scrolling over the agent graph scrolls the page instead of zooming.** Hold ⌘ (Ctrl on Windows and Linux) while scrolling, or pinch on a trackpad, to zoom; a hint appears if you scroll without it. The graph can no longer be zoomed out past the level that shows all of it, or dragged out of its frame, and the zoom buttons zoom around the centre of the frame. The node and edge key now opens from a **Legend** button.
- **Every change to an agent is saved as a numbered version.** Creating, uploading or importing an agent, editing prompts, conditions, snippets, global node settings or metadata, changing the default model, replacing the whole graph, saving a fix and `voicetest migrate-node-types` each record one version with where it came from (`import`, `edit`, `file`, `fix`, `revert`, `migration`) and who made it (`api` or `cli`). A save that changes nothing records no version. Version list items carry the `finding_id` of the fix attempt that produced them, if any. List them with `GET /api/agents/{id}/versions` or `voicetest agent versions AGENT_ID`, view one with `GET /api/agent-versions/{id}` or `voicetest agent version VERSION_ID`, and compare two with `GET /api/agents/{id}/versions/{a}/diff/{b}` or `voicetest agent diff AGENT_ID A B`.
- **Revert an agent to an earlier version** with `POST /api/agent-versions/{id}/revert` or `voicetest agent revert VERSION_ID`. The old content becomes a new version; for a linked agent the file is restored byte for byte.
- **Edits made to a linked agent file outside voicetest are kept in its history.** When the file changes on disk, the next load records it as a `file` version before anything else is saved on top of it.
- **Saving to a linked agent file is atomic.** voicetest writes a temporary file next to it and swaps it in, keeping the file's permissions, and refuses the save if the file changed on disk meanwhile (409) or if a change wouldn't survive exporting and re-importing the file (400). If voicetest crashes between writing the file and recording the version, the next load records the file as a `file` version.
- **Saving to a linked agent file changes only what you edited.** voicetest applies the edit to the file as it is, so settings voicetest doesn't model (voice and call settings, knowledge bases, PII settings, tool URLs and headers, transfer options, node positions and so on) and the file's layout (a dashboard export's outer agent object, indentation) are kept. A save is refused if re-importing the result would differ from the edited agent in anything beyond the edit. Changing the model of a linked Retell or Telnyx agent now writes that model to the file.
- **Linked agents whose format voicetest can't write back are read-only.** Saving to a linked agent file with no JSON exporter for its format (for example VAPI, LiveKit or XLSForm files, or files in voicetest's own graph format) returns 400 with the reason, instead of failing partway. The format is detected from the file's contents. Edit the file directly.
- `PUT /api/agents/{id}` with `graph_json` or `default_model`, and `voicetest agent update --model`, now apply to the agent's current graph (for a linked agent, the file) instead of a stored copy that could be out of date. Pass `base_version_id` to have the request refused with 409 if the agent changed since that version. Invalid graphs return 400 instead of 404.
- Opening an agent whose stored graph predates the `node_type` field now fills it in and records a `migration` version, instead of returning 400 until `voicetest migrate-node-types` is run.
- Versions saved from the web UI are now recorded as created by `ui` instead of `api`; the UI identifies itself with an `X-Voicetest-Client: ui` header.
- **Runs record what they ran against.** Each run stores the agent version it used, a hash of the agent's metrics configuration, and its purpose (`test`, `import`, `live` or `replay`; existing runs are backfilled where their results show it). Live calls and chats record the version when they start. `voicetest run --save-run` records the version only when the agent file matches one of the agent's versions. Results store the dynamic variables they ran with.
- **Retell imports keep node transitions, tool calls and dynamic variables.** When a call includes `transcript_with_tool_calls`, each message records the node it was spoken in and the result its `nodes_visited`, transitions keep their `transition_type` (`normal`, `global`, `global_go_back`, `interrupt_go_back`), tool calls become tool messages paired with their results, DTMF and SMS become user turns, and injected messages become system messages. `retell_llm_dynamic_variables` are used when the call is replayed. Results store the Retell `call_id` as `call_ref`, and `agent_version` and `collected_dynamic_variables` in `source_metadata`. Calls with only `transcript_object` import as before.
- **Import calls with their judgements.** `import-call` takes a metrics file keyed by call ID (`--metrics` in the CLI, a `metrics` file part in REST); those calls become `pass` or `fail` with metrics of kind `external`. `POST /api/results/{id}/metrics` and `voicetest results set-metrics RESULT_ID --metrics FILE` replace a result's metrics the same way. A score, threshold or confidence that isn't a number, or a `passed` that isn't true or false, is rejected with 400. See [Features: Judged imports](features.md#judged-imports).
- **Replays link to what they replayed.** Each replayed result records the result it came from, runs with that result's dynamic variables, and has `source_kind` `replay`. A replay that fails partway is marked complete instead of being reported as orphaned.
- **Replays are judged and run in the background.** `POST /api/runs/{id}/replay` now returns at once with the new run's `id`, `agent_id`, `started_at`, `test_count` and `concurrency` instead of the finished run; results fill in over the run WebSocket like a test run, and the **Replay** button opens the new run while it fills. Each replay is judged with the source result's metrics that can be judged again (LLM, external and global metrics, global ones with the criterion and threshold now configured); a replay with nothing to judge stays `imported` for an imported source, or `pass`. Simulated test results are rerun from their test case. A call whose replay fails becomes an `error` result and the others carry on, where `voicetest replay` previously stopped at the first failure. Audio evaluation is off for replays.
- **Diagnosis sees the whole agent.** The graph given to the diagnosis model now includes global node conditions, go-back conditions, snippets, edge descriptions and condition types, shows prompts raw with their `{{variables}}`, and joins OR equations with OR. Evidence is a list of quotes, each with the turn it came from.
- **Diagnosis can blame a dynamic variable.** The diagnosis now sees the failing call's dynamic variable values in their own section, marked as supplied by the caller at runtime and as `static` (the same in every result of the run) or `generated` (varies), and can attribute a failure to one with a `dynamic_variable` anchor. Such locations are diagnose-only: a change anchored to a dynamic variable is skipped as `external`, and a change whose original text is found only inside a variable's value is skipped as `inside_dynamic_variable`, since those values come from the caller's own systems. Results also store `dynamic_variables_hash`, a hash of their dynamic variable values, so a score change caused by different injected content can be told apart from an agent change.
- **Fault locations and fix changes say where they apply with a nested `anchor`.** Diagnosis responses, `apply-fix` and `revise-fix` responses and `voicetest diagnose --json` now give each fault location and change an `anchor` object with a `kind` (`general_prompt`, `node_prompt`, `edge_condition`, `global_entry`, `go_back`, `snippet`, `missing_edge` or `dynamic_variable`) and the IDs it needs (`node_id`, `edge_id`, `target_node_id`, `go_back_id`, `snippet_name`, `variable_name`). The flat `location_type`, `node_id`, `transition_target_id`, `edge_id`, `go_back_id` and `snippet_name` fields, and the location types `transition` and `missing_transition`, are no longer returned. They are deprecated as input: `POST /api/results/{id}/apply-fix`, `POST /api/results/{id}/revise-fix` and `POST /api/agents/{id}/save-fix` still accept them for one more release and convert them to an anchor, where a `transition_target_id` without an `edge_id` names the first edge to that target. These three endpoints now send a `Deprecation` header. The CLI prints locations by their anchor label, such as `[edge e1]` or `[node billing]`.
- **Diagnoses are stored as findings.** `POST /api/agents/{id}/diagnose` diagnoses a stored result (`result_id`) or a transcript with judged metric results from `/api/evaluate` (plus optional `nodes_visited`, `scenario`, `dynamic_variables` and `model`), without a test case. An inline transcript is first stored as an imported result in a new `import` run. Only failed metrics are diagnosed, and a request with none returns 400. Every diagnosis is stored as an `open` finding with its root cause, the agent version and judge model, anchors to where the fault is, and one evidence row per failed metric holding the quoted turns. Quotes that don't appear in the turn they cite, after normalising whitespace and quote characters, are dropped and logged. The response has the `finding`, the `diagnosis`, the suggested `fix` and the LLM `usage`.
- `POST /api/results/{id}/diagnose` now also stores a finding and returns it with `finding_id` next to the existing `diagnosis` and `fix`. It also diagnoses imported results judged outside voicetest, which no longer need a test case, and passes the judge only the failed metrics.
- **List and triage findings** with `GET /api/agents/{id}/findings` (filter by `status`, `node_id`, `run_id`, `source_kind` and `anchor_kind`), `GET /api/findings/{id}` (`version_id` resolves its anchors against another version; an anchor whose node, edge or snippet is gone shows as `stale`), `PATCH /api/findings/{id}` and `PATCH /api/agents/{id}/findings` for several at once. A person can mark findings `false_positive` or `wont_fix` and reopen them; `fix_proposed`, `fixed` and `not_reproduced` are set by fix loops. In the CLI: `voicetest findings list AGENT`, `voicetest findings show FINDING_ID` and `voicetest findings set-status STATUS FINDING_ID...`, where `AGENT` is an agent ID or name.
- **Diagnose a whole run at once** with `POST /api/runs/{id}/diagnose` (optional `model` and `max_calls`) or `voicetest runs diagnose RUN_ID` (`--model`, `--max-calls`). Every failing result, up to `[diagnosis] max_calls`, is diagnosed without suggesting a fix. Failures pointing at the same node (or, with no node, the same anchor kind) are grouped, and one judge call per group splits them by root cause and matches them against the agent's open findings there: failures with the same root cause become one finding with an evidence row per result and metric, or are added as evidence to the matching open finding. The response lists the findings, which results were merged where (`merges`, with `created: false` for a merge into an existing finding), the results left out over the cap, any that failed to diagnose, and the LLM usage. A fix is suggested when a fix loop starts for the finding.
- **Split a finding** with `POST /api/findings/{id}/split` and `evidence_ids`: those evidence rows move to a new `open` finding with the same anchors (optionally a new `root_cause`). At least one row must stay.
- `voicetest diagnose --test NAME` exits with an error when that test isn't failing, instead of diagnosing a different test.
- `POST /api/results/{id}/diagnose` returns 400 for results that didn't fail.
- **Suggested fixes now change only the text they quote.** Applying a fix replaces each change's original text inside the prompt or condition instead of overwriting the whole field with the replacement, so a one-sentence fix no longer wipes out the rest of a prompt. A change whose original text isn't found, appears more than once, sits inside a snippet, or only matches the rendered text with variables filled in is skipped and reported with its reason; text that matches only after collapsing whitespace is applied and marked as such. Fixes can now also change global node entry conditions, go-back conditions and snippet bodies.
- **Fix attempts are judged metric by metric.** The deprecated `POST /api/results/{id}/apply-fix` endpoint compares every metric of the original result with the rerun instead of averaging scores, and gives each attempt a verdict: `fixed`, `improved`, `no_change`, or `regressed` when a metric that passed now fails or any score drops by more than 0.1. The response lists `changes_skipped`, per-metric `outcomes` and the `verdict`.
- **Revising a fix sees every previous attempt.** Revision is given the agent's unpatched graph, the diagnosis's fault locations, and each earlier attempt's applied and skipped changes and per-metric outcomes, and proposes a complete set of changes against the unpatched graph. `revise-fix` accepts an `attempts` list; `previous_changes` and `new_metric_results` still work.
- **Fix loops run on the server.** `POST /api/agents/{id}/fix-loops` takes a `finding_id`, or a `diagnose` request like `POST /api/agents/{id}/diagnose`, plus `max_iterations` (default 3), `score_tolerance` and `max_calls` (default from `[diagnosis]` settings), `include_other_calls`, `result_ids` to narrow the other calls checked, and `save_on_fixed`. It returns the queued loop and runs in the background. The loop replays the finding's calls, and by default other calls from the same runs with metrics that can be judged again (sampled to `max_calls`, with the left-out calls listed), against the agent's current version as a baseline. If every target metric passes in that baseline the verdict is `not_reproduced` and no fix is tried. Otherwise each attempt applies a fix to that version as a `candidate` version, replays the same calls against it, and compares each metric with its baseline replay. Revisions see every earlier attempt; a fix that would produce the same agent as an earlier one is re-asked once, then the loop stops. A replay that errors is retried once; a regression on a call whose replay took a different node path or tool calls from its baseline before the judged turn is reported but doesn't reject the attempt (reworded replies alone don't excuse a regression). If saving a fixed attempt fails, for example because a linked file is read-only, the loop still finishes as `fixed` without a saved version. Baseline and attempt replays are stored as runs with purpose `fix_baseline` and `fix_attempt` and the version they ran against. A target metric that can't be judged again (an `includes:` or `pattern:` rule) returns 400. `dry_run: true` returns the evaluation set, its size and an estimate of LLM calls without running anything.
- `GET /api/fix-loops/{id}` returns the loop with its finding, baseline run, evaluation set, whether the LLM cache was on (`cache_enabled`; with it off every call is re-sampled and verdicts are noisier), token usage, and each attempt's changes, candidate version, run, per-call outcomes with where the replay diverged, verdict and usage. `GET /api/agents/{id}/fix-loops?status=running` lists loops, `DELETE /api/fix-loops/{id}` cancels one before its next replay (the `cancelling` status is stored, so it holds across processes), and a loop whose process stopped shows as `error` once its heartbeat is stale. Progress arrives as `fix_loop_updated` events on the agent runs WebSocket.
- **Save a checked fix** with `POST /api/fix-attempts/{id}/save`. It becomes the agent's new current version (origin `fix`, linked to the attempt) and marks the finding `fixed` if the attempt's verdict was `fixed`. If the agent changed since the attempt's base version, the changes are re-applied to the current version and the attempt is marked `needs_recheck`; if they no longer apply, the save returns 409 with the changes that conflict. A finding moves to `fix_proposed` once its first attempt is checked, and to `not_reproduced` when the baseline passes.
- **`voicetest fix-loop AGENT --finding ID`** runs a fix loop in the foreground (`--max-iterations`, `--save` to make a fixed attempt current; Ctrl-C cancels). It opens the database directly, so it can't run while `voicetest serve` holds the DuckDB file.
- **`voicetest diagnose --auto-fix` uses the same fix loop.** It first replays the failing test and the other tests in the results as a baseline, then checks each attempt against it, so a fix is no longer compared with the original run's scores; previously only the failed metrics were compared with every rerun metric, overstating improvement. `--save` writes the agent only when an attempt is `fixed`. The JSON output keeps `fix_attempts[].test_passed` and adds the loop's `verdict`, `stop_reason` and `evaluation_set`, and per attempt the `verdict`, `outcomes` and per-call `calls`.
- **A run can't be deleted while a fix loop uses it.** `DELETE /api/runs/{id}` returns 400, and `voicetest runs delete` exits with an error, while the run or a fix run replayed from it is active or a running fix loop draws on it.
- A run or replay that stops partway, for example when the server shuts down, now marks its unfinished results as `error` instead of leaving them `running`.
- **Fix-loop runs are hidden from run lists.** `GET /api/agents/{id}/runs` and `GET /api/agents/{id}/runs/count` leave out runs with purpose `fix_baseline` or `fix_attempt` unless `include_fix_runs=true`; `voicetest runs list` shows them with `--include-fix-runs`, and the Runs tab with **Show fix runs**.
- **Each agent has an improvement skill**, an [Agent Skills](https://agentskills.io) skill telling an LLM how to diagnose and fix this agent: `SKILL.md` with generic guidance and a short summary of the agent, `references/guidelines.md` with the agent's accepted guidelines grouped by scope, and `references/notes.md` with notes written by people. It is only for improving the agent and is never given to the agent itself. Get it with `GET /api/agents/{id}/skill`, download it as a zip with `GET /api/agents/{id}/skill/export` or `voicetest agent skill export AGENT [-o PATH]`, and replace the notes with `PUT /api/agents/{id}/skill/notes`. Every change to the rendered skill is a new numbered skill revision (two renders at once never get the same number); findings and fix attempts record the revision they used. With `[diagnosis] write_skill_to_disk`, the skill of an agent linked to a file is also written next to the file whenever it changes, to a directory named after the file with `.improve` in place of its extension (`agent.improve/` for `agent.json`).
- **Guidelines are proposed when findings close.** Marking a finding `false_positive` proposes a `judge_caution` guideline for its metric, with clearer wording for the metric; a finding fixed by a saved attempt proposes a `fix_pattern` at the anchor that was changed; `not_reproduced` proposes a `replay_gap`; and attempts that regressed propose `avoid` at the anchors they changed. Each guideline has a scope (the agent, a metric or an anchor), a cue, an action written without quoting transcripts, and the findings and attempts it came from. A finding that matches a live guideline of the same kind and scope adds evidence to it instead. Guidelines are never accepted automatically: list them with `GET /api/agents/{id}/guidelines` or `voicetest guidelines list AGENT`, accept, reject or retire them with `PATCH /api/agents/{id}/guidelines` or `voicetest guidelines accept|retire ID...`, reword them with `PATCH /api/guidelines/{id}`, and propose again from a closed finding with `POST /api/agents/{id}/guidelines`. Reopening a finding withdraws the evidence it gave, and a guideline left with none is retired.
- **Diagnosis and fix prompts use matching guidelines.** A diagnosis gets the agent's active guidelines scoped to the whole agent, to its failed metrics, or to nodes the call visited; suggesting and revising a fix also get those anchored where the finding is. Matching guidelines that are only proposed are logged with the finding or attempt without being used, and each guideline reports how the attempts that used it (and those it only matched) turned out: verdicts, regressions and iterations until `fixed`.
- **New `[diagnosis]` settings**: `score_tolerance` (0 to 1, default 0.1), `max_calls` (at least 1, default 50) and `write_skill_to_disk` (default false), editable in the Settings view, which rejects out-of-range values. They configure fix loops and run diagnosis. See [Configuration](configuration.md#settings-file).
- **The Runs view's auto-fix runs on the server.** The client-side **Auto Fix** loop and its **Apply & Test** / **Try Again** steps are replaced by server fix loops: **Diagnose** is offered on any failing result, imported calls included, the diagnosis panel summarises the stored finding and links to it, **Start fix loop** and **Diagnose & fix** start a fix loop, and the run header has **Diagnose failures (N)**.
- **Findings tab.** Each agent has a **Findings** tab with count and open badges, summary cards (total, open, fix proposed, fixed, not reproduced) that filter the list, views by finding, run or node, a filter bar remembered per browser, bulk status changes in **Select** mode, and per-finding **Retest** (confirming the evaluation set size and estimated LLM calls), **Diagnose again** and **Open on plot**. A finding's page at `#/agent/{id}/findings/{fid}` shows its evidence, anchors, **Split**, the attempts timeline with per-call baseline and patched outcomes, guidelines used and proposed, and **Save fix**. The tab also has an **Improvement skill** panel for the skill's files, notes, zip export and guidelines.
- **History view.** **History** under the Agent tab (`#/agent/{id}/config/history`) lists the agent's versions with origin, author and linked finding, diffs any two (also drawn on the plot) and reverts; **Revert** is disabled, with the reason, for read-only linked agents. A strip above the agent tabs shows the current version, the judge model and a running fix loop with **Cancel**, restored after a reload.
- **The agent graph plot draws global nodes and edge kinds.** Each global node gets a dashed edge from a global entry marker and dashed go-back edges, nodes are outlined by type and edges coloured by kind, with a legend. A **Fit** button next to the zoom controls fits large flows into view, and a graph mermaid can't draw shows an error with **Try again** instead of an empty panel. The plot comes from the new `GET /api/agents/{id}/plot?version=`, which returns the mermaid text with the agent graph node and edge ID behind each drawn element; `POST /api/agents/export` with `mermaid` is unchanged.
- **Plot overlays: coverage, findings and diff.** Toggle them from the legend. Coverage counts the tests and calls of the plotted version that reached each node and edge, findings counts open findings on each and marks anchors that no longer resolve, and diff highlights what changed between two versions. Coverage and finding counts come from the new `GET /api/agents/{id}/coverage?version=`.
- The web UI now requires mermaid 11.17.0 or later.
- **`PUT /api/agents/{id}/prompts` takes an `anchor`** naming what to edit (`general_prompt`, `node_prompt`, `edge_condition`, `global_entry`, `go_back` or `snippet`), so global entry conditions, go-back conditions and snippet bodies can be edited through it. An edge anchor names the edge by `edge_id`, or by `node_id` and `target_node_id` for the first edge between them. The flat `node_id`, `transition_target_id` and `edge_id` fields are deprecated: they still work for one more release, and requests using them get a `Deprecation` header. Anchors that can't be edited (`missing_edge`, `dynamic_variable`) or lack a required ID return 400; anchors pointing at something the agent doesn't have return 404. The web UI sends anchors, and edits an edge by its ID.
- **Every edge has an ID.** Edges imported from Retell conversation flows keep their Retell IDs through export; other edges get a stable generated ID. `PUT /api/agents/{id}/prompts` accepts `edge_id` to edit one of several edges between the same two nodes.
- Metric results record their `kind` (`llm`, `global`, `rule` or `external` for `/api/evaluate`), a stable `key`, and the `criterion` used to judge them.

## v0.58 — Parallel runs in the UI

- **Choose how many tests run at once from the Tests tab.** The **Parallel** selector next to **Run All** sets concurrency (1, 2, 4, 8 or 16) for Run All, Run Selected and Re-run, and is remembered per agent in your browser. While a parallel run is in progress the Runs tab shows how many tests are running at a time. See [Features: Parallel test execution](features.md#parallel-test-execution).
- **Run a single test from its row.** Each test has its own **Run** button. Run as call, Edit and Delete moved into a **⋯** menu, and clicking a test's name opens it for editing.
- The Tests tab header, with the run buttons, stays in view while you scroll the test list.
- Sorting the test list by a column is remembered across page reloads.
- Long test prompts are clamped to two lines, with the full prompt on hover.
- **Live calls use your `[audio]` settings.** The STT and TTS URLs in settings now apply to live calls as well as audio eval. Previously live calls read only the `WHISPER_URL` and `KOKORO_URL` environment variables. See [Configuration](configuration.md).
- New `[audio]` keys: `stt_model`, `tts_model` and `voice`. When `tts_url` and `stt_url` aren't set, they default from `KOKORO_URL` and `WHISPER_URL`, so those variables now apply to audio eval too.
- **Audio eval transcribes with `Systran/faster-whisper-base.en`**, matching live calls and the bundled whisper service. It previously used `faster-whisper-small`. Set `stt_model` to keep the old model.
- The live-call workers take their audio configuration as `--audio-settings` JSON, replacing `--whisper-url` and `--kokoro-url`.

## v0.57 — Dynamic variables everywhere

- **Dynamic variables resolve in every prompt the model sees.** `{{var}}` placeholders and `{%snippet%}` references are now filled in extraction field descriptions, transition conditions and descriptions, global node conditions and go-back conditions, not just node and general prompts.
- Values pulled out by an extract node apply to later prompts in the same conversation, and no longer leak into other runs of the same test case.
- **Expanded export resolves snippets in all of those fields.** Previously snippet references outside the node and general prompts were exported unresolved, with the snippet definitions removed.
- The variable picker shown before a chat or call lists variables used anywhere in the agent, including inside extraction descriptions, transition conditions and snippets.

## v0.56 — Live and parallel runs

- **The Runs tab updates live.** Runs started from the API, the CLI or another tab appear without a reload, along with their status changes and elapsed times.
- **The back button steps through the app.** Each view, run and result you open adds a browser history entry, so Back returns to where you were. Starting a run adds a single entry. Links to a deleted agent or run fall back to the import page or the runs list.
- Run dates no longer show as "now" in time zones behind UTC.
- REST: WebSocket `/api/agents/{id}/runs/ws` pushes `run_updated` and `run_deleted` events.
- **Run tests in parallel.** Set `options.concurrency` (1–16) when starting a run or a replay through the API. See [Features: Parallel test execution](features.md#parallel-test-execution).
- LLM calls are now async rather than holding a thread each, so parallel tests aren't limited by the machine's thread pool.
- **One-time cache reset.** Async calls use different cache keys, so completions cached by earlier versions are fetched from the provider again once after upgrading. This includes shared S3 caches. Claude Code (`claudecode/...`) caches are unaffected.

## v0.54 — Full run history

- **All runs are reachable.** The Runs tab badge shows the agent's total run count instead of stopping at 50, and **Show older runs** at the bottom of the list loads the next 50 in place.
- Agent and simulator replies no longer appear as raw JSON (`{"message": "..."}`) in transcripts.
- REST: `GET /api/agents/{id}/runs/count`, and an `offset` parameter on `GET /api/agents/{id}/runs`.

## v0.53 — User-first simulations

- **Choose who speaks first.** Simulations can open with the user instead of the agent. The opener comes from the agent page's **Speaks first** toggle, then the agent template (Retell `start_speaker`, VAPI `firstMessageMode`), then the global `start_speaker` setting, and otherwise defaults to the agent. See [Configuration: Who speaks first](configuration.md#who-speaks-first).
- Replays follow the speaking order of the recorded call.
- The VAPI importer and exporter round-trip `firstMessageMode`.
- Redesigned agent page header: one row of actions, and a settings table that shows each setting's effective value and where it comes from.
- REST: `PUT /api/agents/{id}/start-speaker`.

## v0.52 — Event-based judging

- **Structured judge input.** Set `judge_input = "events"` to give metric judges a timeline of speech, keypad input, tool activity, and node transitions, with timing when known, instead of a plain transcript. See [Configuration: Judge input](configuration.md#judge-input).
- Each result records the judge input and voicetest version it was judged with.
- DSPy is pinned to 3.4.x so judge prompt formatting stays stable.

## v0.51

- Dependency upgrades.
- When an LLM response fails to parse, the retry asks the model again instead of replaying the cached response.

## v0.50 — Live calls

- **Hear what the caller heard.** Live calls over LiveKit record both what the agent meant to say and what was heard on the line, by transcribing the agent's own audio. Audio metrics judge the heard text. See [Features: Live audio testing](features.md#live-audio-testing).
- Results record where they came from: `simulated`, `live`, or `imported`.
- The live-call stack (LiveKit, faster-whisper, Kokoro, Ollama) runs locally with no external API keys.
- Agents whose linked source file was moved or deleted still open, and can be deleted.

## v0.49 — Cancel feedback

- Cancelling a run or a test is acknowledged right away in the Web UI.
- Tests cancelled before they start are recorded with a new `cancelled` status.

## v0.48 — Retell API v3

- Retell call import and agent listing use Retell's current API endpoints.

## v0.47 — Function nodes

- **Function nodes.** Retell `function` (tool-call) nodes import, export, and run. The tool itself is not executed yet: the engine logs a warning and continues.
- Retell `branch` nodes now route as logic nodes; previously they were treated as conversation nodes.
- Equation transitions on conversation nodes are evaluated deterministically instead of by the LLM.

## v0.46

- Fixed the LiveKit status endpoint returning a 500 error.

## v0.45

- Editing tweaks in the Tests and Runs views.
- Transient Claude Code passthrough errors (5xx responses) are retried.

## v0.44

- Internal refactor with no behavior changes. The Python `generic_tests` factories were replaced by the [starter test suite recipe](recipes/starter-test-suite.md).

## v0.43

- Fixed `POST /api/evaluate` ignoring the configured judge model and falling back to the Groq default.

## v0.42 — Docs overhaul

- New docs: [Recipes](recipes/index.md), a [models guide](models.md), and this changelog.
- Fixed a crash when opening a run that was still in progress when the server stopped.

## v0.41 — Import transcripts

- **Transcript import & replay.** New `voicetest import-call` command ingests Retell call dumps as Runs; `voicetest replay <run-id>` drives the recorded user turns against the agent's current graph. See the [Import call history recipe](recipes/import-call-history.md).
- New `ScriptedUserSimulator` for replay drives conversations from a fixed user-turn script.
- REST endpoints: `POST /api/agents/{id}/import-call`, `POST /api/runs/{id}/replay`.

## v0.40 — Timeout retries

- **Per-exception retry caps.** Timeouts now retry at most 2 times (vs. the default 8), bounding worst-case wallclock. Other failure classes (rate limits, connection errors) keep the higher cap.
- `subprocess.TimeoutExpired` from the Claude Code passthrough is now translated to `litellm.Timeout` so the standard retry path handles it.
- Default Claude Code subprocess timeout raised to 600s.

## v0.39

- Bug fix for a graph traversal edge case (`None` error in node resolution).

## v0.38 — Runs UI reorganization

- Runs list and run detail are now distinct views in the Web UI.
- Cleaner navigation when comparing multiple runs.

## v0.37

- Dynamic favicon based on test run status.
- DuckDB concurrency fix for parallel test execution.
- `voicetest up` now uses `uvx` for ephemeral tool runs.
- Pre-release versions are no longer auto-installed.

## v0.36

- Web UI styling moved into shared modules; spinner added for long-running operations.
- Additional DuckDB concurrency hardening.

## v0.35 — Interface cleanup, OOC errors

- Out-of-context (quota exhausted) errors are caught and surfaced as `status="error"` results with clear messages instead of stacktraces.
- General Web UI interface cleanup.

## v0.34 — Global nodes

- **Global nodes.** Nodes can be marked reachable from any conversation node via `global_node_setting`, with `go_back_conditions` for resumable interrupts. The engine maintains an originator stack to support stacked global flows.
- Round-trip fidelity for global nodes through the Retell CF importer/exporter.
- See [Concepts: Global nodes](concepts.md#global-nodes) and the [Five Node Types blog post](https://voicetest.dev/blog/node-types-global-interrupts-voicetest-graph-ir/).

## v0.33

- New graph-generation utilities (`gengraph`).
- Snippet detection improvements: file paths and RDBMS connection strings are now special-cased rather than flagged as duplicate text.

## v0.32

- Split-and-clean refactor: the IR layer is now cleanly separated from importers and exporters.

## v0.31 — Extract nodes

- **Extract nodes.** New node type that runs an LLM extraction over the conversation, populates dynamic variables, then routes via equation transitions. See [Concepts: Node types](concepts.md#node-types).

## v0.30 — Cache layer

- DSPy LLM response cache with disk and S3 backends. See [Features: LLM response cache](features.md#llm-response-cache).
- `--no-cache` CLI flag and `no_cache` run option for cache-bypass on demand.
