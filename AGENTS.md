# Gajae / QA SelfReview agent operating procedure

This repository implements a standalone QA supervisor. The coding agent is responsible for source edits in the target repository; the supervisor executes and records tests independently.

## Review new changes
1. Call qa_projects, qa_sync (if configured), qa_scan_commits and qa_coverage.
2. Review commit diffs in your own target checkout. Treat unmapped changes and untested features as explicit gaps. Use qa_register_feature for new behaviors and qa_commit_status for exact-SHA coverage. Never mark a broad feature verified from an unrelated smoke test.
3. Use qa_explore_start and poll qa_explore_status. Navigate using qa_explore_step, capture screenshots and record concrete assertions. Save meaningful reproducible scenarios using qa_explore_save, then close the exploration before queuing tests.
4. Run selected tests for iteration; run full tests before claiming broad verification. Use qa_run_status and evidence. Never equate a successful build with feature correctness.

## Repair
1. Call qa_claim_repair with a unique agent identifier. If none are queued, stop.
2. Read the failing run and reproduce. Create a separate worktree at failing_sha. Do not modify main or the QA supervisor's mirror.
3. Make the smallest appropriate source change; preserve original assertions and add regression tests. Commit and push a branch named qa/<repair-id>.
4. Call qa_submit_repair with the claim owner and remote branch ref or SHA. Poll the returned run; the supervisor reconciles the repair state.
5. If verified, call qa_create_pr only when GitHub PR creation was explicitly configured. Otherwise report the branch and test evidence. Do not merge without authorization.
6. If blocked, qa_release_repair with the reason. If verification failed, claim again and diagnose rather than repeatedly submitting the same SHA.

Use this procedure as the prompt for Gajae's existing scheduled automation feature. A durable repair queue does not itself invoke an AI model. The host must schedule an agent with target-repository write permissions and the MCP tools.
