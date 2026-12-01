# QA SelfReview

Standalone, repository-agnostic QA supervisor for Gajae and other MCP clients. A working QA supervisor with an expanding Gajae regression profile. The host harness supplies the coding agent.

## What works by design
- Scan first-parent Git commits and map changed paths to configured features.
- Queue full, selected or changed-feature runs; persist jobs/results in SQLite.
- Run configured commands against a disposable clone checked out to the exact SHA.
- Launch a configured loopback test service and execute real Chromium Playwright scenarios with screenshots, console/network diagnostics and traces.
- Track failing tests, descendant fix commits and same-test verification.
- Expose coverage, history and evidence via MCP. No tool permits an agent to set a test result manually.

## Start locally (Linux)
Use a managed remote for automatic fetches or clone the source project separately and keep that checkout updated. Install its required build tools. Then:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
python -m playwright install --with-deps chromium
cp config.example.json config.json
# Edit repo path, setup and tests for your machine.
export QA_TOKEN="$(openssl rand -hex 32)"
qa-selfreview --transport http
```

MCP endpoint: `http://127.0.0.1:8765/mcp`. Set the client to **Streamable HTTP** with header `Authorization: Bearer <QA_TOKEN>`. If Gajae runs in Docker, use the supervisor's private network hostname instead of loopback. Do not expose the endpoint to the public Internet; use TLS if crossing machines. Alternatively configure an MCP stdio server with executable `qa-selfreview` and args `--config /absolute/config.json --data /absolute/data`. Use only one supervisor per ledger. HTTP mode continues queued work between agent sessions; stdio ends with the client.

## Docker
Copy config.example.json to config.json. Set QA_REPOS to the host directory containing your source checkout(s) and QA_TOKEN to a random 32+ character secret, then run `docker compose up -d --build`. The default port is published only to loopback. Put Gajae and the supervisor on a shared private Docker network for container-to-container access. The volume persists the ledger and evidence. The Docker image includes Python, Chromium, Git, Node 22 and Rust 1.85.1. Gajae's remaining native dependencies may require a derived image. Its integration has not yet been validated end to end.

## Browser scenario example

Add a service object and browser test to a project after configuring an isolated app's own paths and environment:
```json
{
  "service": {
    "argv": ["npm", "run", "preview", "--", "--host", "127.0.0.1", "--port", "4173"],
    "url": "http://127.0.0.1:4173/",
    "ready_timeout": 120
  },
  "tests": [
    {
      "id": "home",
      "feature": "ui",
      "kind": "browser",
      "steps": [
        {"action": "goto", "path": "/"},
        {"action": "visible", "selector": "main"}
      ]
    }
  ]
}
```
This is a generic frontend example, not a Gajae server configuration. For Gajae, start a dedicated isolated server with its own database, workspace, auth and browser profile. Never point mutating tests at the production instance. Supported steps: goto, reload, click, fill, press, visible, hidden, text, count. Each scenario must include an assertion. Browser traffic is restricted to the configured loopback origin by default; external OIDC/provider testing is not implemented. Use test accounts and fake data: logs and traces can contain sensitive information.

## Agent workflow
1. Call qa_projects and qa_scan_commits; inspect unmapped files and coverage.
2. Call qa_run_tests (full, selected, or recent with a base ref) and poll qa_run_status.
3. Inspect qa_evidence; record failures using qa_report_issue.
4. Use the coding agent in a separate worktree to reproduce/fix, add regression tests and commit changes; update the supervisor's trusted configuration if necessary.
5. Call qa_link_fix, run tests at the fix SHA, then qa_verify_fix. Verification requires a passing run and identical failing test definition. It does not mean every possible behavior was tested.
6. Query qa_issues, qa_history and qa_coverage. Coverage is SHA-specific; new commits default to untested.

The supervisor intentionally does not edit or merge production code, accept arbitrary shell strings, fetch private credentials, or allow an agent to rewrite the ledger. Tests/config/source repositories must still be trusted: their executable code runs as the supervisor OS user inside the deployment boundary. Use a dedicated non-root container or VM, no Docker socket, no production secrets or writable source mounts, and network/resource restrictions appropriate to your threat model. This is not a sandbox for hostile commits.

## Remaining work
- Expand and verify the Gajae-specific messaging, queueing, compaction, browser, auth and provider test suite.
- Test mock model registration and actual Gajae SDK requests, including tool calls.
- Host-specific scheduling of coding agents and notifications; the supervisor already supports a durable repair queue and gated draft PRs.
- Stronger per-run security isolation, resource limits, and real OIDC/provider test fixtures.
- Complete real Gajae integration validation.

## Development
```sh
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p browser_smoke.py -v
```

## Gajae profile

Copy profiles/gajae.json to config.json for a profile using the actual isolated launcher and full verify command. The image includes Rust 1.85.1. The profile is not yet validated end to end against Gajae. With allow_generated_browser_tests enabled, qa_add_browser_test appends new browser scenarios; existing definitions cannot be overwritten via MCP.

## Dashboard and scheduled reviews

Open the same HTTP server at / (not /mcp) in your browser. Use username qa and the QA_TOKEN as the password. The read-only dashboard shows feature status, issues, commits and downloadable evidence. Use a trusted private connection or TLS.

Set schedule_interval_seconds (minimum effective interval 60 seconds) on a configured project to automatically queue a review when its configured Git ref changes. Set schedule_mode to recent to target changed features, or leave it unset for full tests. Local checkouts must be updated externally; configured managed mirrors fetch automatically. Schedules are disabled by default, and do not automatically fix or merge commits.

## Managed mirrors and repair queue

The Gajae profile now uses a managed public GitHub mirror under the data volume. Call qa_sync to fetch; when schedule_interval_seconds is set, scheduled checks fetch automatically. Set nightly_utc_hour (0–23 UTC) for a daily full test run. A local checkout remains supported by omitting remote. The agent can use its own writable clone to fix code and push a qa/ branch, then submit that branch SHA after syncing. Enable auto_queue_repairs to create repair tasks automatically for actual failed test cases. Agents claim tasks with qa_claim_repair, inspect evidence, fix and commit externally, then qa_submit_repair; the supervisor queues a full run and reconciles verification automatically. Claims expire after one hour and can be released. A configured github_pr object (repository, base, branch_prefix) and QA_GITHUB_TOKEN in the supervisor environment enable qa_create_pr for verified repairs, creating draft PRs only. No automatic merge. The token is not passed to test processes. Do not mount untrusted repositories or configure hostile remotes. External coding agents must be scheduled by the host harness; this service does not independently call a model.

## Interactive browser and mock provider

Call qa_explore_start then poll qa_explore_status. Use qa_explore_step for individual navigation, clicks, inputs and assertions, qa_explore_screenshot for a visual screenshot, and qa_explore_save to promote the recorded sequence into a regression scenario. Close when done; sessions expire automatically and are intentionally not durable across supervisor restarts. The same runner lock prevents exploration and automated tests from fighting over service ports. The Gajae profile includes basic mode-switch/reload, responsive shell and ACP route cases. These selectors are based on source inspection, not a completed Gajae integration run.

The local mock provider supports OpenAI Chat Completions (streaming and non-streaming), model listing, deterministic normal/second responses, slow requests ([QA_SLOW]) and injected failures ([QA_ERROR]). The Gajae profile seeds a candidate models.yml into temporary HOME; select QA Mock in the isolated instance. Actual SDK compatibility, provider selection and realistic tool calls still need integration verification. No real provider tokens are used by the mock.

## Real Gajae integration CI

The Gajae real browser integration workflow builds the supervisor image, fetches Gajae into a disposable mirror, launches the isolated app, runs six real browser scenarios, and uploads evidence. It is also manually runnable. This workflow is independent of the unit/browser-fixture CI. Managed mirror users can omit QA_REPOS; local checkout users can still mount their source directory. The repair queue is also visible in the dashboard. No production credentials are required for the integration workflow.

## Cancellation and evidence retention

Use qa_cancel_run to cancel queued jobs or stop a running command at a safe boundary. Browser actions finish their bounded steps before cancellation. Set top-level evidence_retention_days for optional cleanup of old terminal-run files; ledger rows and issue/fix evidence are retained.

## Feature registry and exact commit review

Enable allow_generated_features to let a reviewing agent append feature definitions and explicit acceptance criteria. qa_register_feature creates a new feature; qa_definitions lists all feature/test definitions; qa_commit_status reports affected features, unmatched paths, exact-SHA test counts and run history. Broad feature paths and passing test cases are not proof of unregistered behaviors. The Gajae profile now explicitly lists queued messages, Chat/Code switching, /btw, compaction, file mentions, /tree, OIDC logout and sidebar sizing as acceptance gaps until meaningful tests are registered and pass.

## Optional automatic Gajae repair dispatch using API keys

Create a dedicated revocable API key in Gajae Settings and set QA_GAJAE_API_KEY in the supervisor environment. No OIDC login, session cookie or bearer token is required by this adapter. Configure the project's gajae_dispatch object, for example:

```json
{"enabled": true, "url": "http://gajae:3001", "project_path": "/workspace/gajae-code-app", "model": "your-provider/your-model"}
```

Use the actual private URL and project path as seen by Gajae. Configure the QA MCP server in Gajae first. The dispatcher calls POST /api/gjc/jobs with X-API-Key, records the returned job ID, and prevents duplicate dispatch while a repair is unresolved. Failed or uncertain dispatches require inspection before qa_reset_dispatch; never reset while the original Gajae job is active. The agent still needs permission to edit and push its isolated branch. This is opt-in and has not been tested against your live installation. Use a separate API key from QA_TOKEN. Production API keys are never intended for isolated browser regression tests; OIDC behavior itself requires a separate test fixture.

## Gajae browser startup

The Gajae profile builds the actual frontend and serves its compiled assets using the isolated Gajae backend on IPv4 loopback port 3101. This avoids Vite HMR and localhost IPv4/IPv6 ambiguity. The upstream isolated-environment helper keeps the database, workspaces, browser cache and mock model config under disposable HOME. Startup failures block all dependent browser tests instead of generating bogus repair jobs.
