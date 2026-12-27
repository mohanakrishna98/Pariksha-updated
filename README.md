# Pariksha Executor

Pariksha Executor is a Quart-based test execution service for API, load, UI, and UI/UX tests. It also supports Playwright page scanning, AI-assisted vision checks, OTP handoff flows, and Jira failure issue creation.

## Features

- API test execution with expected HTTP status validation
- Concurrent load testing
- Headless Chromium, Firefox, and WebKit UI tests
- Playwright page DNA/DOM scanning
- OpenAI, Anthropic, and Google Gemini vision integrations
- Jira issue creation for failed test runs
- BuildAI-compatible payload normalization
- Optional bearer/header authentication
- Multi-tenancy: organizations, workspaces, projects, releases, roles and invitations

## Requirements

- Python 3.10 or later
- Playwright browser binaries

## Setup

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install
```

## Environment Variables

| Variable | Purpose |
| --- | --- |
| `PORT` | HTTP port. Defaults to `10000`. |
| `EXECUTOR_SECRET` | Protects `/run-test`, `/execute-test`, and `/scan`. |
| `EXTERNAL_API_KEY` | API key for `/api/external/run`. Falls back to `EXECUTOR_SECRET`. |
| `DATABASE_URL` | PostgreSQL URL. Set together with `IDENTITY_JWT_SECRET` to turn on multi-tenancy. |
| `IDENTITY_JWT_SECRET` | Secret (32+ characters) shared with BuildAI's server to sign user tokens. |
| `TEST_UPLOAD_DIR` | With multi-tenancy, upload steps read only `<TEST_UPLOAD_DIR>/<organization id>/`. Defaults to `uploads`. |
| `OPENAI_API_KEY` | Enables OpenAI vision checks. |
| `ANTHROPIC_API_KEY` | Enables Anthropic/Claude vision checks. |
| `GEMINI_API_KEY` | Enables Google Gemini vision checks. |
| `OPENAI_MODEL` | Optional OpenAI model override. |
| `ANTHROPIC_MODEL` | Optional Anthropic model override. |
| `GEMINI_MODEL` | Optional Gemini model override. |
| `BUILD_AI_API_URL` | BuildAI API base URL for OTP flows. |
| `BUILD_AI_API_TOKEN` | BuildAI API token for OTP flows. |
| `BUILD_AI_TEST_RUN_URL` | BuildAI test-run endpoint used for OTP flows. |

Create a local `.env` or set variables for the current PowerShell session:

```powershell
$env:EXECUTOR_SECRET = "your-secret"
$env:OPENAI_API_KEY = "your-openai-key"
```

## Run the Service

```powershell
python app.py
```

The service listens on `http://localhost:10000` by default.

## API Endpoints

### Health check

```powershell
Invoke-RestMethod -Uri "http://localhost:10000/health"
```

### Execute a test

Send `X-API-Key` when `EXECUTOR_SECRET` is configured:

```powershell
$headers = @{ "X-API-Key" = "your-secret" }
$body = @{
    test_type = "api"
    steps = @(
        @{
            action = "api_request"
            method = "GET"
            url = "https://example.com"
            expected_status_code = 200
        }
    )
} | ConvertTo-Json -Depth 5

Invoke-RestMethod `
    -Uri "http://localhost:10000/run-test" `
    -Method Post `
    -Headers $headers `
    -ContentType "application/json" `
    -Body $body
```

Supported test types include:

- `api`: Executes HTTP steps
- `load`: Runs API steps concurrently
- `ui`, `ux`, or UI/UX test types: Runs Playwright UI steps

### Scan a page

```powershell
$headers = @{ "X-API-Key" = "your-secret" }
$body = @{ url = "https://example.com"; include_screenshot = $true } | ConvertTo-Json

Invoke-RestMethod `
    -Uri "http://localhost:10000/scan" `
    -Method Post `
    -Headers $headers `
    -ContentType "application/json" `
    -Body $body
```

### External execution

`POST /api/external/run` requires `X-API-KEY` and accepts BuildAI-style payloads:

```json
{
  "versionId": "version-123",
  "testCase": {
    "testType": "api",
    "steps": [
      {
        "action": "api_request",
        "method": "GET",
        "url": "https://example.com",
        "expectedStatusCode": 200
      }
    ]
  },
  "config": {}
}
```

Set `EXTERNAL_API_KEY` or `EXECUTOR_SECRET` to enable this route.

## Multi-tenancy

An organization has workspaces, a workspace has projects and members, and a project has releases.
Turn it on by setting both `DATABASE_URL` and `IDENTITY_JWT_SECRET`; tables are created at startup.
With neither set, the service behaves as before and `/api/v1` returns 503. Use PostgreSQL in
production: a SQLite file (`sqlite:///pariksha.db`, fine locally) is lost when most hosts redeploy.

### Identifying the user

BuildAI signs users in. Its **server** then sends a short-lived HS256 token with each request.
Never put the secret in browser code, and take the user from the session, not from request input.

```ts
import jwt from "jsonwebtoken";

const token = jwt.sign(
  { sub: user.id, email: user.email, email_verified: user.emailVerified, name: user.name },
  process.env.IDENTITY_JWT_SECRET!,
  { algorithm: "HS256", expiresIn: "5m" },
);
// headers: { Authorization: `Bearer ${token}` }
```

`email_verified` must be `true`, because invitations are matched by email address.

### Who can see what

- Outsiders get `404` for anything in another organization or in a workspace they were not added to.
- Each member has one role per organization. Only Admins manage members, roles, invitations and workspaces.
- Admins can open every workspace in their own organization. Everyone else must be added to a workspace.
- Whoever creates an organization becomes its Admin, and the last Admin cannot be removed or demoted.

Each organization gets its own copy of these roles. An Admin can edit all but Admin, and add more.

| Role | `projects` | `releases` | `test_runs` | `members` |
| --- | --- | --- | --- | --- |
| Admin | read_write | read_write | read_write | read_write |
| Project Manager | read_write | read_write | view | view |
| QA Manager | read_write | read_write | read_write | view |
| QA Lead | view | read_write | read_write | view |
| QA Analyst | view | view | read_write | view |

Access levels are `none`, `view` and `read_write`. Running a test or scan needs `test_runs: read_write`.

### Endpoints (under `/api/v1`)

| Path | Methods | Body |
| --- | --- | --- |
| `/me` | GET | |
| `/me/invitations` | GET | |
| `/me/invitations/{id}/accept` | POST | |
| `/me/invitations/{id}` | DELETE (decline) | |
| `/organizations` | GET, POST | `name` |
| `/organizations/{org}` | GET, PATCH | `name` |
| `/organizations/{org}/roles` | GET, POST | `name`, `permissions` |
| `/organizations/{org}/roles/{role}` | PATCH, DELETE | `name`, `permissions` |
| `/organizations/{org}/members` | GET | |
| `/organizations/{org}/members/{user}` | PATCH, DELETE | `roleId` |
| `/organizations/{org}/invitations` | GET, POST | `email`, `roleId`, `workspaceIds` |
| `/organizations/{org}/invitations/{id}` | DELETE | |
| `/organizations/{org}/workspaces` | GET, POST | `name` |
| `/workspaces/{ws}` | GET, PATCH, DELETE | `name` |
| `/workspaces/{ws}/members` | GET, POST | `userId` |
| `/workspaces/{ws}/members/{user}` | DELETE | |
| `/workspaces/{ws}/projects` | GET, POST | `name`, `description`, `status` |
| `/projects/{project}` | GET, PATCH, DELETE | `name`, `description`, `status` |
| `/projects/{project}/releases` | GET, POST | `name`, `description`, `status` |
| `/releases/{release}` | GET, PATCH, DELETE | `name`, `description`, `status` |

A project is `active` (default) or `archived`; a release is `draft` (default), `active` or `archived`.

Invitations last 7 days. No email is sent: show `/me/invitations` after sign-in, or send your own email.

### Running tests

`/run-test`, `/execute-test` and `/scan` then need the user token and a top-level `projectId`, as well as
`X-API-Key` if `EXECUTOR_SECRET` is set. A `runId` belongs to the first project that uses it.
`/api/external/run` still uses one key that belongs to no organization, so its runs cannot use OTP steps;
do not give that key to customers.

### Data stored in BuildAI

This service protects only what goes through it. For test cases, results and anything else in BuildAI's own
database, store the project ID from this API on each record and have BuildAI's server call
`GET /projects/{project}` with the user's token before reading or writing: a `404` means no access, and
`permissions` gives the allowed level.

## Tests

Run the test suite with unittest discovery:

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

## Production

An ASGI server such as Hypercorn can be used instead of the development entry point:

```powershell
hypercorn app:app --bind 0.0.0.0:10000
```

The tenancy tests use a temporary SQLite file. To run them on PostgreSQL, set `TEST_DATABASE_URL` to an empty
database; they delete everything in it.
