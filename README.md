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
