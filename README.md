# HeatOps Agent

HeatOps Agent is an AI-assisted automation system for assessing operational heat risk from location, time, environmental data, and temperature-aware routing.

The project is currently under active development. The first implementation milestone provides a FastAPI service, local test tooling, and Docker Compose definitions for the API, PostgreSQL, and n8n.

## Local development

Python 3.12 or 3.13 is supported.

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

GitHub Actions runs Ruff, formatting, mypy, and unit/contract tests on Python 3.12 and 3.13. A separate job starts PostgreSQL 16, applies and checks Alembic migrations, then runs integration tests, including a concurrent idempotency check against PostgreSQL. Gitleaks scans committed files and history using `.gitleaks.toml`; its narrow allowlist covers only the internal Compose URL that otherwise looks like a generic API key.

The CI jobs force `TEMPERATURE_PROVIDER=mock` and `RUN_FORTYGUARD_LIVE_TESTS=0`. They require no FortyGuard key and make no paid provider requests. Local integration runs skip the PostgreSQL-specific test unless `TEST_POSTGRES_URL` points to a migrated PostgreSQL database. The workflow uses GitHub's pip download cache; it does not cache a virtual environment or credentials.

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m mypy src tests
.venv\Scripts\python -m pytest
```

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

## Docker Compose

Copy `.env.example` to `.env` and set `POSTGRES_PASSWORD`, `INTERNAL_API_TOKEN`, and `N8N_ENCRYPTION_KEY` to three different random values. Compose refuses to start when any of these is empty. For each value, generate 32 random bytes in PowerShell and paste the resulting hex string into `.env`:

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
