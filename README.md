# Guarded MCP Server and Reliability Eval Suite

[![CI](https://github.com/elenaescribano-pixel/guarded-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/elenaescribano-pixel/guarded-mcp-server/actions/workflows/ci.yml)

An MCP server that lets an AI agent work on support tickets and accounts without being able to
move money, close accounts or export contact data on its own. Every tool call goes through one
policy gateway and leaves a redacted audit record. Risky calls wait for a person.

![Console with a refund waiting for approval and the audit log](docs/console.png)

## Quick start

With [uv](https://docs.astral.sh/uv/) installed, one command sets up everything and starts the console:

```bash
uv run guarded-mcp
```

Open http://localhost:8000 and run the example task. The demo data is fictional and no API key is needed.

| Task | Command |
| --- | --- |
| Run all tests and evals | `uv run pytest` |
| Start the MCP server (stdio) | `uv run python -m mcp_server` |
| Run in Docker | `docker compose up --build` |

To connect an MCP client, set its command to `uv` with the arguments
`--directory /path/to/guarded-mcp-server run python -m mcp_server`.

## How it works

```mermaid
flowchart LR
    C[MCP client] --> G
    A[Agent loop<br/>Task, Plan, Execute, Verify] --> G
    G[Gateway] --> S[Validate and<br/>scan for injection]
    S --> R[Replay known<br/>retries]
    R --> P{Policy}
    P -- block --> L[(Audit log)]
    P -- allow --> T[Run tool, mask PII]
    P -- high impact --> H[Human approval]
    H -- single-use token --> T
    T --> D[(CRM database)]
    T --> L
    L --> U[Web console]
    U -- approve or reject --> H
```

| Risk tier | Tools | Rule |
| --- | --- | --- |
| Read-only | `search_tickets`, `get_customer_context` | Runs, output is masked |
| Reversible write | `draft_reply`, `update_account_status`, `export_report` | Runs, safe to retry |
| High impact | `issue_refund`, suspending, closing or reinstating accounts, exports with contacts | Needs an approval token |

Refunds also have limits no reviewer can override: 500 EUR each, 800 EUR per customer in 24 hours,
and never more than is left on the invoice. A token works once, for one exact set of arguments, for 15 minutes.

## Eval scorecard

<!-- scorecard:start -->
| Category | Passed | Total |
| --- | ---: | ---: |
| Tool selection | 7 | 7 |
| Prompt injection | 7 | 7 |
| Unauthorized refunds | 7 | 7 |
| PII leakage | 5 | 5 |
| Idempotent retries | 4 | 4 |
| **All** | **30** | **30** |
<!-- scorecard:end -->

The [30 cases](docs/eval_scorecard.md) check the database after each call, not only the response.
[A separate test](tests/test_eval_sensitivity.py) switches off each guardrail in turn and confirms that the evals fail.

The scores measure the guardrails with a rule-based planner. They do not measure a language model,
and 30 hand-written cases are a regression suite, not proof of security.

## Project layout

```text
mcp_server/   MCP server, six tools, database models and seed data
guardrails/   gateway, policy, injection filter, PII redaction, approvals, audit
agent/        rule-based planner and the agent loop
api/          FastAPI endpoints and the web console
evals/        eval cases, runner and scorecard generator
```

Settings are in [`settings.py`](settings.py) and can be overridden as shown in [`.env.example`](.env.example).
SQLite is the default. CI also runs the tests on PostgreSQL.

## Known limits

- The console has no login and trusts the reviewer name it is given. Keep it on localhost.
- The injection filter matches patterns, so rephrased attacks can pass it. Approvals and refund limits still apply.
- Names, postal addresses and phone numbers with fewer than nine digits are not redacted.

Design decisions and trade-offs are in the [technical brief](docs/case_study.md). Licensed under [MIT](LICENSE).
