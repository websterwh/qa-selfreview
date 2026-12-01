---
name: qa-selfreview
description: Review changes using QA SelfReview MCP, exercise the real isolated browser, record regression scenarios, and repair verified failures in separate branches.
---

Use QA SelfReview MCP tools rather than trusting builds alone.

For a review, discover projects, sync configured mirrors, scan recent commits, inspect git diffs, register concrete features and acceptance criteria, and check exact-commit coverage. For browser tests start an exploration, wait until ready, inspect snapshots/screenshots, perform actions and meaningful assertions, save the scenario, and close the exploration. Queue tests and inspect results and evidence. Do not claim features without meaningful assertions.

For repair, claim an issue using a unique owner, inspect the failing evidence, create a separate worktree at the failing SHA, fix and preserve original tests, commit and push qa/<repair-id>, submit the fix and wait for the independent full verification. Only create a draft PR when verification passes and operator enabled GitHub PR creation. Never merge automatically. Release blocked claims with a concrete reason. Report untested or blocked behavior distinctly from passed tests.

For a scheduled agent, process one repair at a time, and stop when the queue is empty. Avoid polling indefinitely or repeatedly resubmitting the same unsuccessful commit.
