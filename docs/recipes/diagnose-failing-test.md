---
description: Use voicetest diagnose to find where a failing test goes wrong, check proposed prompt fixes against replays, save the fix as a version, and revert it.
---

# Diagnose and auto-fix a failing test

**The problem:** A test failed. The judge says "Agent did not confirm the appointment time" but the transcript looks reasonable to you. You don't know which prompt to edit, and rewriting half the graph by hand is exhausting.

**The flow:**

1. Diagnose the failure: voicetest finds where in the agent the fault is and stores it as a finding
1. Run a fix loop: voicetest proposes a change and checks it by replaying the test and its neighbours
1. Save the fix as a new agent version
1. Revert if it turns out badly

## One-shot diagnose

The simplest case — you have the agent and tests on disk and want a single proposed fix:

```bash
voicetest diagnose \
  --agent agent.json \
  --tests tests.json \
  --test "Schedules an appointment"
```

Voicetest analyzes the agent graph, the failing transcript, and the failed metrics, then prints:

- **Root cause** — one-line summary in plain English
- **Evidence** — the quoted turns that show the failure
- **Fault locations** — where it believes the fault is, by anchor label, such as `[node billing]` or `[edge e1]`
- **Suggested fix** — each change as a diff of the text it replaces

You decide whether to apply it. Pass `--results results.json` to diagnose a previous run instead of rerunning the tests.

## Auto-fix loop

`--auto-fix` runs the fix loop: it checks each proposed change by replaying the tests before trusting it.

```bash
voicetest diagnose \
  --agent agent.json \
  --tests tests.json \
  --all \
  --auto-fix \
  --max-iterations 5 \
  --save fixed_agent.json
```

1. Replay the failing test and the other tests in the results against the unchanged agent. This is the **baseline**. If the failing test passes now, the verdict is `not_reproduced` and nothing is tried.
1. Apply the proposed change to a copy of the graph, replay the same tests against it, and compare every metric with its baseline.
1. Give the attempt a verdict: `regressed` if any metric that passed now fails or any score drops by more than the tolerance (`[diagnosis] score_tolerance`, default 0.1), `fixed` if every failed metric passes, `improved` if something got better, else `no_change`.
1. Stop at `fixed`; otherwise revise, with every earlier attempt in view, until `--max-iterations`.

`--save fixed_agent.json` writes the agent only when an attempt is `fixed`. The original `agent.json` is untouched. The command exits 1 unless a fix was found, so it can gate a script.

With `--json`, the output has the `diagnosis`, the loop's `verdict`, `stop_reason` and `evaluation_set`, and `fix_attempts`. Each attempt keeps `test_passed` and adds its `verdict`, per-metric `outcomes` and per-call `calls`.

!!! tip "Cap iterations defensively"

    Auto-fix can get stuck in a local optimum (the prompt keeps changing but the test keeps failing for the same underlying reason — usually a graph-level issue, not a prompt issue). Cap at 3–5 iterations and review by hand if it doesn't converge.

## In the web UI

The browser keeps every diagnosis and attempt, so it's easier to inspect:

1. Open the failed result in the Runs tab and click **Diagnose**. The panel summarises the finding and links to it. To diagnose every failure in a run at once, click **Diagnose failures (N)** on the run header.
1. Click **Start fix loop** (or **Retest** on the finding in the Findings tab) to start a fix loop on the server. A chip at the right end of the agent tabs shows its progress, with **Cancel**.
1. Open the finding to follow the attempts timeline: the changes applied and skipped, the verdict, and per test the baseline and patched outcome with links to both results.
1. Click **Save fix** on the attempt you want. It becomes the agent's new current version. If the agent changed in the meantime and the changes no longer apply, the save is refused with the conflicting changes; **Retest** on the current version.

If the finding was a judge mistake, mark it **false positive**: voicetest proposes a guideline so later diagnoses are more careful with that metric.

## Revert a fix

Every save is a version. Open **History** under the Agent tab to see them, diff any two, and **Revert** to an earlier one, which becomes a new version. From the CLI:

```bash
voicetest agent versions <agent-id>
voicetest agent diff <agent-id> <from-version-id> <to-version-id>
voicetest agent revert <version-id>
```

To run a fix loop for a stored finding from the CLI, stop `voicetest serve` (the CLI opens the database directly) and run `voicetest fix-loop <agent> --finding <finding-id> --save`.

## What diagnose is good at

- **Single-node prompt errors** — "the verification node skips DOB confirmation when the user says they don't remember" → a clean prompt rewrite usually fixes it.
- **Tone misalignment** — judge says "agent was too curt"; diagnose proposes a softer instruction.
- **Missing edge cases** — "agent handled cancellation but didn't offer a refund window" → the proposed prompt adds the missing instruction.

## What diagnose is not good at

- **Graph-structure problems** — if the issue is that the wrong node is being reached at all, no prompt edit will fix it. Diagnose will keep proposing tweaks at the wrong node and they'll all underperform.
- **Multi-node interactions** — when the bug is "node A and node B have contradicting instructions," diagnose typically only edits one and the contradiction persists.
- **Test-case bugs** — if the user_prompt or metrics are wrong, every prompt change will fail and auto-fix burns iterations chasing a moving target.

When you spot one of these, fall back to manual editing. The diagnosis output still tells you *where* the problem is, even when it can't fix it.

## Related

- [Regression-test prompt changes](regression-test-prompt-changes.md) — when you've made the fix, validate it across the whole suite
- [Diagnose and fix imported calls](diagnose-imported-calls.md) — the same loop for production calls judged elsewhere
- [Features: Diagnosis & findings](../features.md#diagnosis-findings) and [Fix loops](../features.md#fix-loops) — full reference
- [CLI Reference: findings and fix loops](../cli.md#findings-and-fix-loops) — every command
