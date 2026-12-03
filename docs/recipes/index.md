---
description: Task-oriented walkthroughs for the most common voicetest workflows — regression testing, importing call history, diagnosing failures in tests and production calls, and CI.
---

# Recipes

Task-oriented walkthroughs for the most common voicetest workflows. Each recipe assumes you already have voicetest installed and a passing test against the demo agent — see [Getting Started](../getting-started.md) if not.

| Recipe                                                              | Use when                                                                     |
| ------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| [Starter test suite](starter-test-suite.md)                         | You want a baseline battery (greeting, hangup, jailbreak, off-topic, abuse). |
| [Regression-test prompt changes](regression-test-prompt-changes.md) | You're about to edit a prompt and want to know what breaks before you ship.  |
| [Import call history as a regression suite](import-call-history.md) | You have production calls and want them as a replayable test set.            |
| [Diagnose and auto-fix a failing test](diagnose-failing-test.md)    | A test is red and you want voicetest to propose a prompt fix.                |
| [Diagnose and fix imported calls](diagnose-imported-calls.md)       | Production calls judged elsewhere are failing and you want a checked fix.    |
| [Run in GitHub Actions](ci-github-actions.md)                       | You want every push to fail loudly if the agent regresses.                   |
