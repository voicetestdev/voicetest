---
description: Import production Retell calls with judgements made elsewhere, diagnose the failures into findings, check a fix by replaying the calls, save it as a version, and revert if needed.
---

# Diagnose and fix imported calls

**The problem:** You judge production calls outside voicetest — with your own LLM judge, `/api/evaluate`, or a QA team — and some fail. You want to know which prompt is at fault and whether a change fixes those calls without breaking the others, using the real calls rather than synthetic tests.

**The flow:**

1. Export the calls from Retell, with your judgements in a metrics file
1. Import them with `import-call --metrics`
1. Diagnose the failures into findings
1. Run a fix loop that replays the calls against each proposed change
1. Save the fix as a new agent version, and revert it if needed

The agent must already be in voicetest, imported from the same Retell conversation flow so its node IDs match the calls.

## 1. Export the calls and their judgements

Fetch each call with Retell's `GET /v2/get-call/{call_id}`, or keep the `call_ended`/`call_analyzed` webhook payloads, and save them as a JSON array. Calls that include `transcript_with_tool_calls` record which node each turn was spoken in, which gives the diagnosis much more to go on. See [Import call history](import-call-history.md#1-pull-a-batch-of-calls) for pulling a batch.

Write the judgements to a second file, keyed by Retell `call_id`:

```json
{
  "call_abc123": [
    {"metric": "Agent tells the caller when the refund will arrive", "passed": false, "score": 0.2, "threshold": 0.7, "reasoning": "No timeline given."}
  ],
  "call_def456": [
    {"metric": "Agent tells the caller when the refund will arrive", "passed": true, "score": 0.9, "threshold": 0.7}
  ]
}
```

Each metric needs `metric` and either `passed` or `score` with `threshold`. The `metric` text is also the criterion used to judge the call again when it is replayed, so write it as a criterion; set `criterion` explicitly if your metric names are short labels. Include passing calls too: they become the other calls a fix is checked against.

## 2. Import with metrics

```bash
voicetest import-call \
  --agent <agent-id> \
  --transcript calls.json \
  --metrics metrics.json
# Imported 120 conversation(s) into run <run-id>
```

Calls with metrics become `pass` or `fail` results; calls without stay `imported`. To judge a call after importing it, use `voicetest results set-metrics <result-id> --metrics metrics.json` with a JSON list of metrics. Through REST, send the metrics file as the `metrics` part of `POST /api/agents/{id}/import-call`.

!!! warning "Redact PII before ingest"

    Voicetest does not redact transcripts at import time. Redact the export *before* running `import-call`.

## 3. Diagnose the failures

=== "Web UI"

    Open the imported run in the Runs tab. Click **Diagnose** on one failing call, or **Diagnose failures (N)** on the run header to diagnose them all. Then open the **Findings** tab.

=== "CLI"

    ```bash
    voicetest runs diagnose <run-id>
    # Diagnosed 14 failing result(s)
    # New finding <finding-id>: 9 result(s) - Refund node never states the processing time
    # New finding <finding-id>: 5 result(s) - ...

    voicetest findings list <agent>
    voicetest findings show <finding-id>
    ```

Failures with the same root cause at the same place are merged into one finding, with an evidence row per call; failures matching an open finding are added to it. At most `[diagnosis] max_calls` (default 50) failures are diagnosed per request; pass `--max-calls` to change it.

Read the evidence before fixing anything. If the judge was wrong, mark the finding a false positive (**Mark false positive**, or `voicetest findings set-status false_positive <finding-id>`); voicetest proposes a guideline so later diagnoses treat that metric with more care. If a finding mixes two problems, **Split** it.

## 4. Run a fix loop

Click **Retest** on the finding (or **Start fix loop** on the diagnosed call). The confirmation shows how many calls will be replayed and an estimate of LLM calls. The loop runs on the server:

1. It replays the failing calls and the other judged calls from the same run against the agent's current version, using each call's recorded user turns and dynamic variables, and judges them again. This **baseline** is what fixes are compared with, never the production judgement.
1. If the failures don't reproduce in the baseline, the finding becomes `not_reproduced` and no fix is tried. This usually means the failure depends on something the replay doesn't capture, such as tool results or timing.
1. Otherwise each attempt patches a candidate version, replays the same calls, and gets a verdict: `fixed`, `improved`, `no_change`, or `regressed` if any call got worse.

Follow it in the finding's attempts timeline: changes applied and skipped, the verdict, and for each call the baseline and patched outcome, where the replay diverged, and links to both results.

!!! note "Replays drift"

    A replay follows the caller's recorded words, so once the patched agent says something different, later caller turns may not fit. Checks are most reliable for failures early in a call. A regression on a call whose node path or tool calls diverged before the judged turn is shown but doesn't reject the attempt; reworded replies alone don't excuse a regression.

From the CLI, with `voicetest serve` stopped:

```bash
voicetest fix-loop <agent> --finding <finding-id> --max-iterations 3
```

## 5. Save, and revert if needed

Click **Save fix** on the attempt you want, or pass `--save` to `voicetest fix-loop` to save a `fixed` attempt. It becomes the agent's new current version and the finding is marked `fixed`. Nothing is pushed to Retell: export the agent or use `voicetest platform push` when you're ready.

If the fix turns out badly, open **History** under the Agent tab, diff the versions, and **Revert**:

```bash
voicetest agent versions <agent-id>
voicetest agent diff <agent-id> <from-version-id> <to-version-id>
voicetest agent revert <version-id>
```

Reverting adds a new version with the old content; nothing is deleted.

## Related

- [Import call history](import-call-history.md) — pulling calls from Retell and replaying them
- [Diagnose a failing test](diagnose-failing-test.md) — the same loop for synthetic tests
- [Features: Judged imports](../features.md#judged-imports), [Diagnosis & findings](../features.md#diagnosis-findings) and [Fix loops](../features.md#fix-loops) — full reference
