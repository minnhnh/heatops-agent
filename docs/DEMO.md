# HeatOps demo guide

This guide prepares a short portfolio demonstration without Docker. The local runner calls the real FastAPI endpoints through HTTPX's in-process ASGI transport, uses an isolated in-memory SQLite database, and selects the deterministic mock provider. It makes no FortyGuard, Slack, or LLM network request. A new database is created for every scenario and disposed when that scenario ends, so there is no persistent demo data to delete.

## Run the mock scenarios

From the repository root in PowerShell 7, install the development dependencies once and run all scenarios:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python scripts/demo_mock.py --scenario all
```

You can run one scenario with `--scenario direct_success`, `async_success`, `timeout_once_then_success`, or `terminal_failure`. The input is based on [`n8n/samples/assessment-request.json`](../n8n/samples/assessment-request.json). The runner sets the provider and notification mode to `mock` and uses a demo-only internal token inside its own process, regardless of local `.env` values. Its output contains no credential.

| Scenario | Expected evidence |
| --- | --- |
| `direct_success` | One route submission; one completed read; `risk_level=extreme`; mock notification `sent` |
| `async_success` | One route submission; reads move from `processing` to `completed` with the same activity ID |
| `timeout_once_then_success` | Provider attempts reach 2 for environment, route submission, and route read; job still completes |
| `terminal_failure` | Environmental tool fails once; job ends `failed` without a route submission |

Every scenario repeats the same POST with the same idempotency key. The runner asserts that the duplicate returns the original job with `created=false`, leaves `job_count=1`, and adds no tool runs. Successful routed scenarios assert exactly one `temperature_routing_submit`; every read keeps that submission's activity ID. The risk result asserts the versioned rule set and a deterministic summary. For `direct_success`, the notification channel is requested as Slack but the mock transport records a local `sent` result.

The [mock results graphic](assets/mock-demo-results.svg) summarizes a local `--scenario all` run without per-run job IDs. It is suitable for a portfolio overview; use the live runner output to show individual assertions during the walkthrough. It does not represent an n8n execution.

The [two-minute mock API video](assets/heatops-mock-walkthrough.mp4) is a silent, animated walkthrough of the runner's verified results, including success, asynchronous reads, retries, failure, and duplicate protection. It is not a live screen recording. Its editable HyperFrames files are in [`video-source/`](video-source/).

The runner uses SQLAlchemy metadata to create its disposable SQLite schema. PostgreSQL migrations and concurrency are checked separately by GitHub Actions. This runner does **not** validate n8n import, webhook authentication, Docker Compose startup, or the live FortyGuard MCP service.

The no-Docker commands were verified from a fresh checkout on Python 3.13 on 2026-12-11. Creating the virtual environment took about 8 seconds; dependency installation plus all four scenarios took about 75 seconds with the machine's pip cache available. Ruff, formatting, mypy, and the full local test suite also passed (276 passed, 2 skipped). Download time can vary on a cold machine or slower connection.

## Two-to-four-minute walkthrough

1. **0:00–0:30 — Input and architecture.** Open the [README diagram](../README.md#use-case-and-architecture) and the sample JSON. Explain the webhook, API, database, planner, provider and poller roles.
2. **0:30–1:20 — Happy path.** Run `--scenario direct_success`. Point to `activity_id`, one route submission, `risk_level`, `ruleset_version`, and the mock notification status.
3. **1:20–2:10 — Asynchronous work and retry.** Run `--scenario async_success` and `--scenario timeout_once_then_success`. Show `processing` then `completed`, and provider attempt counts of 2 without another route submission.
4. **2:10–2:50 — Failure and duplicate protection.** Run `--scenario terminal_failure`. Show `final_status=failed`; then point to `duplicate_created=false` and `job_count=1` in every scenario.
5. **2:50–3:20 — Boundaries.** State that the local runner is a mock API demonstration. Show the [CI run](https://github.com/minnhnh/heatops-agent/actions) for PostgreSQL and secret scanning, then identify the pending live n8n/Compose check.

Do not show `.env`, credential editors, authentication headers, terminal history containing secrets, or raw provider payloads in screenshots or video. Use the runner's output and redacted UI views instead.

## When Docker is available

Follow the [Compose quickstart](../README.md#quickstart-docker-compose-mock-assessment), import and publish the four n8n workflows, then send the same [sample JSON](../n8n/samples/assessment-request.json) twice to the production webhook URL with the same `Idempotency-Key`. The first response should be HTTP `201`, the repeat HTTP `200`, and both should contain the same `job_id`. Check the n8n execution view and the API's persisted tool runs to confirm that the route was submitted once and later read by activity ID.

Use a new idempotency key for a new demonstration. This avoids deleting or resetting the Compose database. `docker compose down` stops the stack but keeps its volumes; do not use `docker compose down --volumes` as a routine demo reset because it removes the saved PostgreSQL and n8n data. A fresh Compose run, live webhook execution, n8n screenshots, and a screen-recorded webhook demo remain pending until Docker is available.
