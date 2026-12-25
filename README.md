# Customer support refund resolution

BITS Pilani Agentic AI Mini-Project 2, Problem 4. Submission: 3 January 2027.

The planned assistant understands a complaint, checks the customer's order and
policy, asks a logistics agent for delivery evidence, and refunds, rejects or
hands the case to a person. See [PLAN.md](PLAN.md) for the rubric and remaining work.

## Current status: safe payment milestone complete

- Shared Pydantic contracts and synthetic customers, orders, payments and policies.
- Two real MCP subprocess servers: orders (read) and payments (write boundary).
- A separate A2A logistics process with an Agent Card and task-based evidence lookup.
- Live protocol smoke tests. No model API key or external service is needed.
- Standard-library SQLite storage for immutable decision inputs/results and staff
  approvals, refund receipts, payment balances and audit events.
- Actual payment execution with server-side ownership, captured-payment, eligibility,
  full-amount, cap and approval checks; durable replay across decision IDs and restarts.

`create_refund` executes a **synthetic local ledger refund**, not a real gateway
payment. Staff approval is a trusted local host operation; the workflow/approval CLI,
RAG and evaluation runner remain later milestones. Passing these tests does not
establish full rubric compliance.

## Install and test

Run from the repository root. Install [uv](https://docs.astral.sh/uv/) first.
Python 3.12 is selected by `.python-version`; uv can download it if necessary.

```sh
uv sync --locked
.venv/bin/python -m pytest -m smoke -v -s
.venv/bin/python -m pytest -q
```

The smoke tests start and stop both MCP servers and a localhost A2A server, using
isolated SQLite files. Payment tests execute, replay, restart and deny another customer.
A2A uses an available port. Test output shows the required versions and task IDs.
MCP calls use **2026-07-28** explicitly. A2A calls send **A2A-Version: 1.0**;
the tests inspect outgoing headers and reject legacy-version requests.
No protocol clients or network transports are mocked.
The pinned A2A SDK emits a non-blocking warning about its optional legacy tracing.

Direct virtual-environment commands also avoid a bug in older `uv run` versions
when a parent directory contains `:`. On Windows, use `.venv\Scripts\python.exe`.

To inspect the logistics Agent Card manually:

```sh
REFUND_CUSTOMER_ID=CU001 .venv/bin/python -m refund.logistics --port 8003
```

Open `http://127.0.0.1:8003/.well-known/agent-card.json`; stop with Ctrl-C.
The order server is runnable with the same environment variable and
`-m refund.mcp_orders`; the payment boundary uses `-m refund.mcp_payments`.
MCP servers speak JSON-RPC on stdin/stdout, not an interactive terminal interface.

The trusted payment launcher must set `REFUND_CUSTOMER_ID`; `REFUND_DB_PATH`
selects the durable SQLite file (default `runtime/refunds.sqlite3`, ignored by Git).
The host uses `SQLiteStorage(path).save_decision(inputs, decide(inputs))` before
calling `create_refund(decision_id)`. Staff alone call `save_approval(Approval(...))`,
with `reviewer_id` supplied by trusted operator context. There is no approval MCP
tool, login framework or customer-controlled approval flag. Host and server must
use the same database; initialization never resets an existing payment balance.

## Architecture and choices

```text
Planned CLI + LangGraph workflow + one hosted LLM
  |-- MCP stdio --> order server (read-only fixtures today)
  |-- MCP stdio --> payment server (safe local refund execution)
  |-- A2A HTTP  --> logistics agent (status/proof task artifact)
  |-- local BM25 retrieval --> policy / FAQ / warranty documents
  `-- SQLite --> decisions, approvals, refunds, balances and audit
```

Python keeps the project small. Official SDKs handle both protocols. Pydantic
validates shared records; money is integer paise. LangGraph will be the only
orchestration framework. BM25 avoids embeddings and a vector database. SQLite
persists decision inputs/results and approvals, and enforces one full refund
per payment with `UNIQUE(payment_id)` and `BEGIN IMMEDIATE`. Receipt creation,
balance update and payment audit commit together; failed transactions roll back.
Eligible replays return the original receipt with `replayed=true`; ownership and
any required approval are checked before replay. Lost responses can safely be retried.
LangGraph, the LLM SDK and BM25 dependencies will be added when those steps start.

`mcp==2.4.0` and `a2a-sdk==1.4.1` are pinned; `uv.lock` locks all dependencies.
Protocol references: [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28)
and [A2A 1.0](https://a2a-protocol.org/v1.0.0/specification/).

## Data and boundaries

- `src/refund/contracts.py`: domain records, limits and request/response shapes.
- `src/refund/storage.py`: unchanged shared interface plus concrete SQLite ledger.
- `src/refund/policy.py`: Chandra's deterministic decision engine, rechecked before payment.
- `data/seed.json`: four customers, eight orders/payments/shipments; fixed date 2026-12-21.
- `data/policies.json`: eight synthetic documents, not real retailer policies.
- `tests/`: contracts, fixtures, policy, SQLite safety and actual protocol tests;
  includes concurrency, restart, lost-response replay, rollback and amount boundaries.

Policy versions use purchase date and exclusive `effective_to` dates. Refund and
warranty windows count calendar days after delivery, including the last day.
Two synthetic Indian regions have old/new policies; two products have FAQs and
warranties. Amounts include the INR 2,000 and INR 2,000.01 boundary.

The decision engine takes `DecisionInput`, including complaint facts and a trusted
evaluation date. `action="refund"` means a proposed refund; `approval_required=true`
blocks payment until a matching positive approval is stored. `escalate` always means zero
payment and cannot be made payable by an approval alone. Unknown policy means
escalate/abstain, not a guessed rejection. Non-refund outcomes also need applicable
retrieved citations or an explicit abstention reason; schema checks only their presence.
The payment service rechecks decisions against their immutable inputs and trusted
order/payment records. Retrieved documents and logistics snapshots are host-supplied;
future retrieval/output checks must verify grounding. Staff identity comes from trusted
operator context, not a login system or a flag in customer/model input.

For smoke tests, the trusted local launcher binds a demo customer through
`REFUND_CUSTOMER_ID`. Order/logistics requests cannot choose their customer.
This is **not a login system**. Keep services local and retain server-side ownership
and stored-approval checks. Local database/host access is trusted; this is not a
production security boundary. There are no credentials
in the fixtures. Keep `.env` files and course PDFs/notebooks outside Git; `.gitignore`
covers them.
