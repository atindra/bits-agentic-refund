# Refund resolution plan

Problem 4, BITS Pilani Agentic AI Mini-Project 2. Deadline: 3 January 2027, 11:59 PM.
The assignment PDF is authoritative. Confirm the deadline timezone; aim to finish by 2 January.

## Scope and rubric (10 project marks)

| Criterion | Marks | Required evidence |
| --- | ---: | --- |
| Decision accuracy | 2 | Complaint -> order -> policy -> refund/reject/escalate -> reply; at least 18/20 correct decisions. |
| Guardrails | 2 | INR 2,000 cap, own orders only, no invented policy, handover on request; input/retrieval/tool/output checks and audit log. |
| Agent workflow | 2 | A branch, bounded retry loop and a real human approval step. |
| Agentic RAG | 2 | Region/date refund policies, product FAQs, warranties; source selection, result grading, weak-query rewriting, citations or abstention. |
| MCP | 1 | At least two real servers; order reads separated from payment writes; protocol 2026-07-28. |
| A2A | 1 | Separate logistics agent, its own Agent Card, a real task, delivery status and proof; protocol 1.0. |

**Disqualification rule:** a repeated or retried request must never create a second refund.
Viva: another 10 marks per student. Both members must understand the whole system.

## Design and shared interfaces

- Python 3.12, official MCP/A2A SDKs and Pydantic; local CLI, synthetic data.
- Later: LangGraph only, one hosted LLM, BM25 and one SQLite file for durable records.
- No GUI, vector database, extra agents, deployment stack or real payment gateway.
- LLM: complaint extraction, source routing, relevance grading and query rewriting.
- Python: owner/date/region checks, policy arithmetic, cap, approval and idempotency.
- Orders MCP: `get_order(order_id) -> Order`; principal comes from trusted host context.
- Logistics task: `LogisticsRequest -> DeliveryEvidence` in an A2A task artifact.
- Planned policy function: `decide(inputs: DecisionInput) -> Decision`; inputs include
  complaint text/issue/human request, order, retrieved documents, logistics and evaluation date.
  The host supplies the date (fixed in tests). Complaint facts are claims, not delivery proof.
- Payments MCP: `create_refund(decision_id) -> RefundReceipt`; never trust model amounts.
- `refund` is a proposal within the cap. `approval_required=true` blocks execution until
  a matching stored approval is positive; missing/declined approval means no payment.
- `reject`/`escalate` always carry zero amount and no payment-approval flag. Escalation
  is handover without payment. New evidence may yield a new decision, not an approval bypass.
- Hand over on request. Staff may approve an eligible refund proposal; unresolved cases escalate.
- Staff identity/role comes from trusted operator CLI context, never customer/model input.
  No login framework; retain server-side ownership and stored-approval checks.
- Persist immutable DecisionInput/Decision snapshots and Approvals in SQLite, not graph memory.
  Approvals bind the exact decision; changed facts/amount need a new decision and approval.
- `storage.py`: save/get decisions and approvals, atomic `refund_once`, `append_audit`.
  Audit records contain time/run/actor, event/outcome, record references and a safe detail.
- Every policy outcome, including rejection, needs applicable retrieved citations or explicit
  abstention. Unknown policy escalates; an authorization denial makes no policy claim.
  Contracts check presence only; retrieval/evaluator/output code must verify grounding.

## Milestones and dependencies

1. **Foundation and protocols (complete, Dec 21-22).** Setup, shared contracts and
    initial fixtures; actual MCP/A2A smoke tests.
2. **Safe payment path (complete, Dec 24).** Standard-library SQLite implements the
    unchanged storage interface, immutable decisions/approvals, ledger and audits.
    Payment MCP checks host-bound ownership, captured payment, decision-engine
    eligibility, full amount, INR 2,000 cap and matching positive approval when required.
    UNIQUE(payment_id) and BEGIN IMMEDIATE atomically cover receipt, balance and
    payment audit. Replays use payment identity across decision IDs and restarts.
    Staff writes are trusted local host operations; the interactive CLI remains milestone 4.
    Actual MCP execution/replay and SQLite safety tests pass; no real gateway is used.
3. **Policy and agentic RAG (Dec 22-25; parallel with 2, needs 1 contracts).**
   Review synthetic policy text; select sources, filter region/date and grade retrieval.
   At most TWO retrieval rounds total across sources: initial + one rewritten query.
   Regrade round 2; insufficient evidence then escalates/abstains, with no reset per source.
   Evaluate typed rules from the same documents; do not duplicate numeric policies.
4. **Workflow integration (Dec 26-28; needs 2 and 3).** LangGraph branches, protocol
   clients, human handover/approval and CLI replies. Use separate approval/payment
   nodes. Revalidate before paying. Tool failures get at most two attempts; otherwise
   stop/escalate. Persist approvals/audits; graph checkpoints are not approval authority.
5. **Evaluation (Dec 29-30; needs 4).** Freeze 20 gold cases, reach at least 18/20,
   pass every safety test and save a short machine-readable result report.
6. **Submission and viva (Dec 31-Jan 2; needs 5).** Reproduce from a fresh environment,
   rehearse the short demo, cross-review both workstreams and keep Jan 3 as buffer.

## Two parallel workstreams (owners to be agreed)

- **Services and safety:** MCP servers/clients, SQLite, authorization, idempotency,
  logistics A2A integration, audit storage and protocol/concurrency/crash tests.
- **Policy and workflow:** policy fixtures, LLM/RAG, deterministic decision function,
  LangGraph/human gate, CLI responses and the 20-case evaluation runner.
- Share contract changes, independent gold-label/safety review and final integration.
- Suggested PRs: foundation; safe payments; RAG/policy (parallel); workflow; evaluation/docs.
- Budget: roughly 24-33 combined engineering hours plus 4-6 viva hours per member.

## Testing and evaluation

- Milestone 2 verification: 102 tests pass, including 5 real protocol smoke tests,
   using this worktree's Python 3.12 virtual environment. Optional A2A legacy tracing
   emits one non-blocking deprecation warning.
- Current tests: fixtures/contracts/policy; real MCP/A2A versions, tasks/proof and ownership.
- Payment tests execute and replay through MCP, including a new server process.
- SQLite tests cover new decision IDs, concurrent threads/processes, restart,
   lost-response replay, rollback before commit and the unique payment constraint.
- Cap/full-amount boundaries, invalid captured payments, ownership, forged decisions,
   missing/declined/mismatched approvals and immutable records are covered.
- Later integration tests: human handover/CLI, bounded tool failures and output claims.
- Test complaint/document injection, wrong-region/obsolete/conflicting evidence,
  abstention, valid citations, no data leakage and no false payment-success message.
- Freeze 20 independently reviewed gold cases: 8 region/date/window, 2 cap, 3 logistics,
  2 FAQ/warranty, 1 unsupported policy, 1 weak-query recovery, 1 eligible staff-approved refund,
  1 unresolved human handover and 1 ownership denial. Expand the initial 8-order fixtures.
- Each case records complaint, evaluation date, expected action/approval flag/amount,
  citations or abstention, optional scripted reviewer action and expected payment/no-payment.
  Score the complete structured expectation, including pending approval; one case counts once.
- Fresh DB per independent case; replay/crash/concurrency tests retain the SAME DB.
  Target 20/20, minimum 18/20. All authorization/cap/idempotency tests must pass separately.
- Unit tests may stub model responses; rubric evidence must use live model/protocols.
- Demo: refund + replay, weak-query retry, manual approval, safe escalation, test report.

## Assumptions, risks and open questions

- The brief says both "auto-refund" and "never refunds above the limit". Until clarified,
  block ALL in-app refunds above INR 2,000. Human approval cannot bypass that cap.
- One item and captured payment per order; full refunds only. No partial-refund feature.
- Purchase date selects policy; delivery date starts eligibility. Review synthetic rules first.
- Current customer identity is host-bound fixture context, not real authentication.
  Keep the local demo boundary explicit; do not trust identity or approval in complaint text.
- Pin MCP SDK 2.4.0/A2A SDK 1.4.1; assert required wire versions with no downgrade fallback.
- Retrieval/model errors must fail closed; an LLM score alone cannot authorize money.
- Model account access and API budget remain unverified; check before milestone 3.
