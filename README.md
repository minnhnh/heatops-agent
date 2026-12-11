# HeatOps Agent

[![CI](https://github.com/minnhnh/heatops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/minnhnh/heatops-agent/actions/workflows/ci.yml)

HeatOps Agent turns a JSON request for outdoor work into a traceable heat-risk assessment. An n8n webhook accepts the request, FastAPI records an idempotent job, a provider supplies environmental data and optional temperature-aware routing, and a deterministic engine produces a risk level and summary. A mock provider makes the full API flow reproducible without external credentials.

This portfolio project demonstrates API and webhook integration, JSON contracts, asynchronous workflow orchestration, an MCP adapter for FortyGuard, and constrained agent planning. The planner currently uses a deterministic fallback; no live LLM adapter is configured. The n8n exports are provided, but live import and end-to-end n8n execution still need verification on a machine with Docker.

## Use case and architecture

A field operations coordinator needs to assess a scheduled outdoor task before dispatch. They submit a location, time, duration, and optional destination. HeatOps records the request once, collects conditions, tracks any asynchronous route activity by its existing activity ID, evaluates versioned demo thresholds, and returns a readable explanation. The same idempotency key and payload reuse the original job instead of submitting another route.

```mermaid
flowchart LR
    Caller["Caller: JSON request"] --> Webhook["n8n webhook"]
    Webhook --> API["FastAPI assessment API"]
    API <--> DB[(PostgreSQL)]
    API --> Planner["Agent planner and tool policy"]
    Planner --> Provider["Mock provider or FortyGuard MCP adapter"]
    Provider --> FortyGuard["FortyGuard MCP tools, when enabled"]
    Pollers["n8n scheduled pollers"] --> API
    API --> Risk["Versioned risk rules and summary"]
    API --> Notification["Mock or Slack notification"]
```

| Component | Role |
| --- | --- |
| FastAPI, Pydantic | Typed HTTP endpoints and strict JSON validation |
| SQLAlchemy, Alembic, PostgreSQL | Job state, tool-run audit trail, uniqueness constraints, migrations |
| n8n | Authenticated webhook, asynchronous polling, finalization, notification |
| MCP adapter | `env_params`, `temperature_routing`, and `temperature_routing_read` operations for FortyGuard |
| Agent planner and policy | Versioned tool plan, allowlist, structured-output validation, safe fallback |
| Pytest, Ruff, mypy, GitHub Actions, Gitleaks | Automated quality and secret checks |

## Demo without Docker

Install the Python development dependencies and run the isolated mock demo:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python scripts/demo_mock.py --scenario all
```

The runner uses the real API handlers with an in-process HTTP client and a fresh in-memory SQLite database for each scenario. It demonstrates a completed assessment, asynchronous processing, retry after a transient timeout, terminal failure, mock notification, and duplicate-request protection without reading or changing a persistent demo database. It does not execute n8n. See the [demo guide](docs/DEMO.md) for expected output and a short walkthrough.

![Summary of four isolated mock API demo scenarios](docs/assets/mock-demo-results.svg)

The graphic summarizes an actual `--scenario all` run. It omits per-run job IDs and credentials; it is a results visualization, not an n8n screenshot. Live n8n screenshots remain pending Docker-based verification.

[Watch the two-minute mock API walkthrough](docs/assets/heatops-mock-walkthrough.mp4). This silent, animated walkthrough is based on the runner's verified output; it is not a recording of a live n8n execution. The editable [video source](docs/video-source/) is included.

## Quickstart: Docker Compose mock assessment

Prerequisites: Docker with Compose and PowerShell 7. The first image download may take longer than the commands below. Run these from the repository root. The mock mode needs no FortyGuard key or paid API call.

```powershell
git clone https://github.com/minnhnh/heatops-agent.git
cd heatops-agent
Copy-Item .env.example .env
[Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
```

Run the final command three times and paste the **three different** values into `POSTGRES_PASSWORD`, `INTERNAL_API_TOKEN`, and `N8N_ENCRYPTION_KEY` in the local `.env`. Keep `TEMPERATURE_PROVIDER=mock`, `MOCK_PROVIDER_SCENARIO=direct_success`, and `NOTIFICATION_MODE=mock`. Do not commit `.env`.

```powershell
docker compose up -d --build
docker compose run --rm api python -m alembic upgrade head
curl.exe --fail http://127.0.0.1:8000/health/ready
```

Submit the [sample JSON request](n8n/samples/assessment-request.json), read the existing route activity once, then evaluate and summarize the job. The request includes an origin, scheduled time, 120-minute outdoor task, and destination:

```json
{"location":{"latitude":33.4484,"longitude":-112.074},"scheduled_at":"2027-01-15T14:00:00Z","activity_type":"outdoor_maintenance","duration_minutes":120,"routing":{"enabled":true,"destination":{"latitude":33.502,"longitude":-112.03}}}
```

The file also includes a reference temperature for optional live-provider experiments. PowerShell masks the internal token while you enter the value from `.env`; the token is not written to a script or printed in the response.

```powershell
$body = Get-Content n8n/samples/assessment-request.json -Raw
$key = "demo-" + [guid]::NewGuid().ToString("N")
$created = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/assessments -Headers @{ "Idempotency-Key" = $key } -ContentType application/json -Body $body
$created | ConvertTo-Json

$token = Read-Host "INTERNAL_API_TOKEN from local .env" -MaskInput
$internalHeaders = @{ "X-Internal-Token" = $token }
$jobUrl = "http://127.0.0.1:8000/api/v1/assessments/$($created.job_id)"
$poll = Invoke-RestMethod -Method Post -Uri "$jobUrl/poll" -Headers $internalHeaders
$poll | Select-Object activity_id, activity_status, status
$evaluated = Invoke-RestMethod -Method Post -Uri "$jobUrl/evaluate" -Headers $internalHeaders
$finished = Invoke-RestMethod -Method Post -Uri "$jobUrl/summarize" -Headers $internalHeaders
$finished | Select-Object job_id, status, risk_level, summary

$duplicate = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/assessments -Headers @{ "Idempotency-Key" = $key } -ContentType application/json -Body $body
$duplicate | ConvertTo-Json
```

With the default mock scenario, the create response has this shape (the UUID changes on each run):

```json
{"job_id":"<UUID>","status":"waiting_external","created":true}
```

The poll response includes `activity_id` and `activity_status: "completed"`; the final job has `status: "completed"`, `risk_level: "extreme"`, a `risk_result` with `ruleset_version: "demo-2026-12-01"`, and a summary. The repeated POST returns the same `job_id` with `created: false`. For an asynchronous example, set `MOCK_PROVIDER_SCENARIO=async_success` before starting Compose and poll again while `activity_status` is `processing`.

The equivalent curl request for a new assessment is:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/assessments -H "Content-Type: application/json" -H "Idempotency-Key: curl-demo-001" --data-binary "@n8n/samples/assessment-request.json"
```

To exercise the webhook, import the four [n8n workflow exports](n8n/workflows) into `http://127.0.0.1:5678`, attach a Header Auth credential with header name `X-HeatOps-Webhook-Secret` to the webhook and a separate Header Auth credential with header name `X-Internal-Token` to every internal HTTP Request node, then publish the workflows. Send the same sample JSON to the webhook's production URL with its secret header and a stable `Idempotency-Key`. The sections below describe each workflow and its failure mapping. The API endpoints are covered by integration tests; live Compose and n8n execution remain to be checked.

## Local development

Python 3.12 or 3.13 is supported.

Use the Compose quickstart for assessment requests. Starting only Uvicorn without a migrated PostgreSQL database supports liveness checks but not persistence-backed assessments.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m uvicorn heatops.main:app --reload
```

The liveness endpoint is available at `http://127.0.0.1:8000/health/live`.

Every HTTP response includes an `X-Correlation-ID` header. Supply a safe ID using the same request header to trace a request across structured JSON logs; otherwise the API generates one. Application logs redact recognized authorization fields, API keys, tokens, email addresses, and webhook URLs.

Mock mode doesn't require an external API key. Setting `TEMPERATURE_PROVIDER=fortyguard` without `FORTYGUARD_API_KEY` fails application configuration validation immediately.

## Observability and reliability

`GET /health/live` checks the API process; `GET /health/ready` runs a bounded, three-second database query and returns `503` when the database is unavailable. `GET /api/v1/internal/metrics` requires `X-Internal-Token` and reports job/tool-run counts, cumulative provider retries and average tool latency from persisted records. It exposes no request or response payloads. JSON logs carry a request `correlation_id` and, for assessment, provider and notification events, the relevant `job_id`, `tool_run_id` or `notification_id`. Use the job ID returned by the webhook to follow work across later poller requests. Provider retry logs include the attempt, safe error code, planned delay and cumulative latency.

## FortyGuard MCP provider

Set `TEMPERATURE_PROVIDER=fortyguard` and `FORTYGUARD_API_KEY` in a local `.env` or a secret manager. `FORTYGUARD_MCP_URL` defaults to FortyGuard's documented remote MCP endpoint. The adapter sends the key only as an `Authorization: Bearer` header and keeps upstream error bodies out of application error messages. Startup validates configuration without making a network call. A read-only MCP tool-catalog check is available at `GET /health/provider` with `X-Internal-Token`; it returns `503` for connection, credential, or catalog failures. The credential-gated integration test uses the same probe.

To run the read-only live connection test explicitly, set `RUN_FORTYGUARD_LIVE_TESTS=1` in the shell and run `pytest tests/integration/test_fortyguard_connection.py`. Normal test runs do not contact FortyGuard, even when `.env` contains a key.

FortyGuard's `env_params` tool requires a reference temperature. Real-provider assessment requests must include `reference_temperature_c` in °C; mock requests may omit it. The adapter resolves the location's time zone, requests the local hour containing `scheduled_at`, and normalizes the result time to UTC. It requests apparent temperature and humidity, and leaves air temperature, wind speed, and WBGT unset because those values are not established by this MCP response. Wet-bulb temperature is not WBGT. The risk engine uses apparent temperature when WBGT is absent. Supply a defensible reference temperature for the place and hour; a guessed value can distort the result.

The existing `n8n/samples/assessment-request.json` uses a January 2027 date for mock demonstrations. FortyGuard's published API quickstart says future dates are unsupported as of December 2026, so use a supported past or present date for a live run. Routing availability also depends on account plan, geographic coverage and thermal-data window. A new activity can briefly return 404 when read; the job stays waiting during a five-minute visibility window, then fails if it is still unavailable. If a route submit times out after it may have been accepted, the adapter stops automatic retries to avoid creating a duplicate paid analysis. A completed live MCP route response was checked: the adapter selects the GeoJSON Feature marked `properties.selected=true`, converts `distance_km` to metres and `duration_min` to seconds, and maps `properties.thermal.mean_c` and `peak_c` to the normalized route result. Processing and failed statuses are covered by deterministic tests; they have not been observed live. Unknown layouts return `FG_SHAPE`.

## Database and migrations

Persistence uses SQLAlchemy's async API. PostgreSQL is the runtime database; the test suite also exercises the repositories and migrations against isolated SQLite databases.

The initial migration creates:

- `assessment_jobs`, with a database-level unique idempotency key
- `tool_runs`, including indexes for job and external activity lookups
- `notifications`, for delivery attempts independent from assessment execution

Later migrations add a unique index that prevents concurrent route reads for the same job. Apply `alembic upgrade head` before running the updated API against an existing database.

With the Compose stack, apply all migrations from the API container:

```powershell
docker compose run --rm api python -m alembic upgrade head
```

For a locally running PostgreSQL instance, set `DATABASE_URL` to a URL reachable from the host before invoking Alembic:

```powershell
$env:DATABASE_URL = "postgresql+asyncpg://heatops:your-password@127.0.0.1:5432/heatops"
.venv\Scripts\python -m alembic upgrade head
.venv\Scripts\python -m alembic check
```

Create future schema revisions only after changing the SQLAlchemy models:

```powershell
.venv\Scripts\python -m alembic revision --autogenerate -m "describe the schema change"
```

## Assessment job lifecycle

Existing jobs can change status only through the state machine and job service. The main successful paths are:

```text
queued -> planning -> executing -> evaluating -> summarizing -> completed
                            |                         |
                            v                         v
                     waiting_external            notifying -> completed
                            |
                            +------> evaluating
```

Every non-terminal state may transition to `failed`. Both `completed` and `failed` are terminal and reject further transitions. State-changing service operations lock the selected row, commit successful changes, and roll back invalid or failed operations.

## Assessment API

Create an assessment with a required idempotency key:

```http
POST /api/v1/assessments
Idempotency-Key: one-stable-key-per-logical-request
Content-Type: application/json
```

A new request returns HTTP `201` with `created: true` and starts provider execution. Assessments without routing move to `evaluating` after environmental data is stored. Routed assessments submit one external activity and move to `waiting_external`. Repeating the same normalized payload and key returns the original job with HTTP `200` and `created: false`. Reusing the key for a different payload returns HTTP `409`; concurrent duplicates are also constrained at the database level.

Read the public job representation with:

```http
GET /api/v1/assessments/{job_id}
```

Trusted workflow pollers can list jobs by status and pagination:

```http
GET /api/v1/internal/assessments?status=waiting_external&limit=100&offset=0
X-Internal-Token: <INTERNAL_API_TOKEN>
```

Configure `INTERNAL_API_TOKEN` through the environment or secret manager. The internal endpoint returns HTTP `503` when authentication is not configured and HTTP `401` for a missing or invalid token.

Read a routed assessment's existing activity with the same internal token:

```http
POST /api/v1/assessments/{job_id}/poll
X-Internal-Token: <INTERNAL_API_TOKEN>
```

The poll endpoint never submits a new route. A `processing` result leaves the job in `waiting_external`; `completed` advances it to `evaluating`; terminal provider failures move both the tool run and job to `failed`. A partial unique database index permits only one active route read per job, so an overlapping poll returns `409` and the next scheduler tick can retry. A read left `running` after a worker stops is marked failed and released after ten minutes; this lease is longer than the configured MCP read timeout and bounded provider retries.

Each provider operation is recorded in `tool_runs` before the outbound call, with redacted request/response payloads, cumulative latency, attempt count, and activity ID. Non-null operation keys are unique per job, so environment fetch and route submission cannot be duplicated. Retryable timeout, rate-limit, and temporary errors use bounded exponential backoff controlled by `PROVIDER_MAX_ATTEMPTS` and `PROVIDER_RETRY_BASE_SECONDS`; validation and authentication errors are not retried.

## Temperature provider contract

Business services depend only on the `TemperatureProvider` protocol and normalized domain models. Provider adapters implement three operations:

- `get_environment` returns apparent temperature and humidity; observed air temperature, wind, and WBGT remain optional when the upstream tool does not provide them.
- `create_route` submits one asynchronous temperature-aware route and returns its activity ID.
- `read_route` reads that existing activity as `processing`, `completed`, or `failed` without submitting it again.

Raw provider payloads are rejected by the normalized schemas. Adapters must map upstream failures into validation, authentication, rate-limit, temporary, or terminal provider errors; the categories expose whether a bounded retry is allowed.

The provider registry resolves the implementation selected by `TEMPERATURE_PROVIDER`. Mock and FortyGuard implementations can therefore be exchanged without changing orchestration or risk code. Reusable contract tests verify every registered implementation against the same behavior.

## Mock provider scenarios

The built-in mock provider is deterministic, keeps state inside each provider instance, and never makes a network request. Select its behavior with `MOCK_PROVIDER_SCENARIO`:

- `direct_success` completes route reads immediately.
- `async_success` returns `processing` for the configured number of reads, then `completed`.
- `timeout_once_then_success` raises one retryable timeout per operation, then succeeds.
- `terminal_failure` raises or returns a non-retryable upstream failure.
- `invalid_credentials` raises an authentication error for every operation.

Set `MOCK_PROVIDER_PROCESSING_POLLS` from `1` to `100` to control how many route reads remain in `processing` for asynchronous scenarios. These controls make local demos and failure-path tests reproducible without external credentials or internet access.

## Agent planning and policy

Before provider execution, the planner stores a redacted, versioned decision on the assessment job. The policy permits `env_params` for every job and `temperature_routing` only when routing is enabled with a validated destination, in that order. It rejects unknown, duplicate, unnecessary, or excess tool calls. The route submission also retains its database uniqueness guard.

`AgentPlanner` accepts an optional structured JSON model adapter. Its response must pass the Pydantic schema and policy; malformed output, unsafe proposals, and model outages use the deterministic fallback. No live LLM adapter is configured yet, so local runs use that fallback. The prompt contains only normalized routing intent, not raw user text.

## Risk evaluation

`config/risk-thresholds.yaml` is a versioned, JSON-compatible YAML ruleset. These are demo operational thresholds, not medical advice or a substitute for local safety policy. The engine uses WBGT when present, otherwise feels-like temperature; route maximum and long exposure can raise the level. Each result stores reasons, recommended actions, and `ruleset_version`.

After environmental data has been fetched (and an optional route has completed), trusted workflow callers can persist the deterministic risk result:

```http
POST /api/v1/assessments/{job_id}/evaluate
X-Internal-Token: <INTERNAL_API_TOKEN>
```

Evaluation moves the job from `evaluating` to `summarizing`. The result can be read with the existing GET endpoint; repeated evaluation returns HTTP `409`.

## Summary generation

After evaluation, trusted callers can run `POST /api/v1/assessments/{job_id}/summarize` with `X-Internal-Token`. The summary includes the fixed risk level, reasons, actions, provider source and condition time. An optional structured model may select a verified reason or action sentence to emphasize; invented text is discarded. If the model is unavailable or times out, the deterministic template is used. Jobs without notification finish as `completed`; jobs requesting notification move to `notifying` for the later workflow. A live LLM adapter has not yet been configured.

## Quality checks

GitHub Actions runs Ruff, formatting, mypy, unit/contract tests, and the isolated mock demo on Python 3.12 and 3.13. A separate job starts PostgreSQL 16, applies and checks Alembic migrations, then runs integration tests, including a concurrent idempotency check against PostgreSQL. Gitleaks scans committed files and history using `.gitleaks.toml`; its narrow allowlist covers only the internal Compose URL that otherwise looks like a generic API key.

The CI jobs force `TEMPERATURE_PROVIDER=mock` and `RUN_FORTYGUARD_LIVE_TESTS=0`. They require no FortyGuard key and make no paid provider requests. Local integration runs skip the PostgreSQL-specific test unless `TEST_POSTGRES_URL` points to a migrated PostgreSQL database. The workflow uses GitHub's pip download cache; it does not cache a virtual environment or credentials.

The test strategy has four layers: unit tests for schema validation, planner policy, risk rules and error paths; a reusable contract suite for provider implementations; API and repository integration tests for lifecycle, concurrency, retry and notification behavior; and PostgreSQL migration/integration checks in CI. Workflow-export tests validate n8n JSON structure and response mapping. The live FortyGuard connection test is explicitly gated and is excluded from normal CI.

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m mypy src tests scripts
.venv\Scripts\python -m pytest
```

## Current limits and next steps

- The mock provider stores route activities in one API process; restarting the process clears that mock state. PostgreSQL still retains the job and tool-run history. Use the mock flow as a local demonstration, not a durable external provider.
- The planner and summarizer have structured model interfaces, but no live LLM adapter is configured. Deterministic fallback is the current behavior.
- The n8n exports have automated structure tests, but import, scheduling and webhook execution have not yet been verified against a running n8n instance. Docker is unavailable in the current development environment; live n8n screenshots and a screen-recorded webhook demo are pending that check.
- The local Compose stack is bound to loopback. Public deployment needs authentication, ingress limits and HTTPS as described in [Security notes](#security-notes).

Next, run the four n8n workflows end to end, capture redacted screenshots and a short demo, exercise the failure and duplicate-webhook paths, and validate the complete setup from a fresh clone. The risk thresholds are **demo operational thresholds only**; they are not medical advice or a substitute for local safety policy.

## n8n assessment webhook

Import `n8n/workflows/assessment-webhook.json` into n8n. Before activating it, create a **Header Auth** credential on the `Receive Assessment` Webhook node with header name `X-HeatOps-Webhook-Secret` and a long random value, then select that credential on the node. Store the value outside the workflow export. The n8n [Webhook node supports Header Auth](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/) and production URLs become available when the workflow is published. The export is inactive so the credential can be configured first.

Send `n8n/samples/assessment-request.json` to the production webhook URL with both `X-HeatOps-Webhook-Secret` and a stable `Idempotency-Key`. Reuse the same key for the same logical request; n8n forwards it to the API, which returns the existing job on repeats. Missing keys and malformed bodies receive HTTP `400`; backend 4xx responses retain their status and safe error code; backend 5xx or connection errors receive HTTP `502`. n8n's [HTTP Request response options](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest/) provide status and body for this mapping.

The workflow uses `http://api:8000` inside the Compose network. Live import and end-to-end execution still need Docker/n8n; JSON structure and the sample payload are validated by the test suite.

## n8n async poller

Import `n8n/workflows/async-poller.json`. Create a **Header Auth** credential in n8n with header name `X-Internal-Token` and the same value as `INTERNAL_API_TOKEN` in the API environment, then select it on every HTTP Request node. Publish the workflow after binding the credential. The [Schedule Trigger](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.scheduletrigger/) runs every minute and lists at most 25 `waiting_external` jobs per tick.

The poller calls only `/poll` for an existing job, leaves `processing` jobs for the next tick, and calls `/evaluate` then `/summarize` when the route completes. Failed route activities invoke `/notify` for jobs that requested Slack alerts. This poller intentionally lists only `waiting_external` jobs. This export has no secret values or bound credentials. Live n8n import, scheduling and end-to-end execution have not yet been verified because Docker is unavailable locally.

## Notification and direct finalization

The notification MVP uses Slack Incoming Webhooks. `NOTIFICATION_MODE=mock` is the default and requires no Slack credential; `POST /api/v1/assessments/{job_id}/notify` records a mock delivery with a traceable message ID. To send to Slack, set `NOTIFICATION_MODE=slack` and `SLACK_WEBHOOK_URL` outside source control. Slack's [Incoming Webhook API](https://api.slack.com/messaging/webhooks) sends JSON text to a channel-bound secret URL and normally returns `200 ok`, without a message ID. The notification record stores each attempt, success/failure and provider ID when available. Temporary failures retry on later poller ticks, up to three attempts; a permanently failed notification does not erase the assessment result.

Import `n8n/workflows/notification-poller.json` and `n8n/workflows/direct-finalizer.json`. Bind the same `X-Internal-Token` Header Auth credential to every HTTP Request node. The notification workflow checks `notifying` jobs and failed jobs eligible for an error alert, then calls `/notify`. The direct finalizer moves `evaluating` jobs through `/evaluate` and `/summarize`, and resumes jobs left in `summarizing`. Both exports are inactive and contain no credentials. The notification and finalizer workflows still require live Docker/n8n validation.

## Docker Compose details

The quickstart above creates `.env` and applies migrations. Keep an existing local `.env` when returning to this section. Compose refuses to start when `POSTGRES_PASSWORD`, `INTERNAL_API_TOKEN`, or `N8N_ENCRYPTION_KEY` is empty. Generate 32 random bytes for each value in PowerShell:

```powershell
[Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
```

Use a hex password so it can be placed in the Compose database URL without URL escaping. Then run:

```powershell
docker compose up --build
```

Services:

- FastAPI: `http://localhost:8000`
- n8n: `http://localhost:5678`
- PostgreSQL: `localhost:5432`

On first launch, n8n asks you to create the local instance owner account. The Compose ports bind to `127.0.0.1`; do not change that or expose the development stack publicly without adding production-grade security.

## Security notes

The API rejects POST, PUT, and PATCH bodies above 64 KiB, including streamed requests. Application logs redact recognized authorization headers, API keys, webhook URLs, and email addresses. `.env` and temporary files are excluded from Git and the Docker build context. The API container runs as an unprivileged `heatops` user. The n8n workflow exports are inactive and contain no bound credentials; configure the webhook Header Auth and internal API Header Auth credentials in n8n before publishing them.

The development stack has no distributed rate limiter or authentication on the public assessment create/read endpoints. Its ports are bound to loopback. Before exposing it outside your machine, put the API and n8n behind HTTPS with authentication, request rate limits, and a body limit at the ingress; do not use a job UUID as an authorization secret. Rotate any placeholder values in an existing local `.env` before starting Compose. The API body limit does not constrain requests that stop at n8n, so the public webhook ingress needs its own limit.

The installed Python environment was checked with `pip-audit` on 2026-12-10 after upgrading the development versions of pip and pytest; it reported no known vulnerabilities in the audited packages. Repeat the check with `.venv\Scripts\python -m pip_audit --local`. The local `heatops-agent` package has no PyPI entry and was skipped by the advisory lookup. This is a point-in-time check, not a source-code audit or a scan of the PostgreSQL and n8n Docker images. Docker is unavailable locally, so image scanning, n8n's own [security audit](https://docs.n8n.io/hosting/securing/security-audit/), and a live webhook authentication check remain to be done when the stack can run.
