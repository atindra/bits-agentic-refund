# Refund resolution plan

Problem 4, BITS Pilani Agentic AI Mini-Project 2. Deadline: 3 January 2027, 11:59 PM.
The assignment PDF is authoritative. Lectures guide choices, not extra features.
Confirm the deadline timezone. Aim to finish by 2 January.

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
- Later: LangGraph only, one hosted LLM, local BM25, SQLite for refunds/audit.
- No GUI, vector database, extra agents, deployment stack or real payment gateway.
- LLM: complaint extraction, source routing, relevance grading and query rewriting.
- Python: owner/date/region checks, policy arithmetic, cap, approval and idempotency.
- `contracts.py` defines orders, payments, evidence, clauses, retrieval and decisions.
- Orders MCP: `get_order(order_id) -> Order`; principal comes from trusted host context.
- Logistics task: `LogisticsRequest -> DeliveryEvidence` in an A2A task artifact.
- Planned policy function: `decide(order, clauses, evidence) -> Decision`.
- Payments MCP: `create_refund(decision_id) -> RefundReceipt`; never trust model amounts.
- Human approval references an immutable decision; verify staff identity outside the LLM.
- A receipt's `replayed` flag describes a previous refund, not another payment.

## Milestones and dependencies

1. **Foundation and protocols (current milestone, Dec 21-22).** Project setup,
   contracts, initial fixtures, two MCP servers and A2A Card/task smoke tests.
   Verify real stdio/HTTP calls at the exact versions. Payment execution stays disabled.
2. **Safe payment path (Dec 22-25; needs 1).** Add trusted demo credential resolution,
   server-side ownership, stored decisions, approval references and SQLite refund ledger.
   Use one full refund per captured payment. UNIQUE(payment_id) and a transaction
   cover receipt creation, balance update and payment audit event atomically.
   Replays use payment identity, not conversation IDs. Enable the tool only after safety tests pass.
3. **Policy and agentic RAG (Dec 22-25; parallel with 2, needs 1 contracts).**
   Review synthetic policy text, retrieve clauses with region/date filters, choose
   sources, grade relevance/coverage, rewrite once and cite or abstain.
   Evaluate typed rules from those same documents; do not duplicate numeric policies.
4. **Workflow integration (Dec 26-28; needs 2 and 3).** LangGraph branches, protocol
   clients, human handover/approval and CLI replies. Use separate approval/payment
   nodes. Revalidate before paying. Audit failures, decisions and approval actions.
5. **Evaluation (Dec 29-30; needs 4).** Freeze 20 gold cases, reach at least 18/20,
   pass every safety test and save a short machine-readable result report.
6. **Submission and viva (Dec 31-Jan 2; needs 5).** Reproduce from a fresh environment,
   rehearse the short demo, cross-review both workstreams and keep Jan 3 as buffer.

## Two parallel workstreams (owners to be agreed)

- **Services and safety:** MCP servers/clients, SQLite, authorization, idempotency,
  logistics A2A integration, audit storage and protocol/concurrency/crash tests.
- **Policy and workflow:** policy fixtures, LLM/RAG, deterministic decision function,
  LangGraph/human gate, CLI responses and the 20-case evaluation runner.
- Share foundation work, contract changes, gold-label review and final integration.
- Keep common contracts small. Review each other's safety rules and expected decisions.
- Suggested PRs: foundation; safe payments; RAG/policy (parallel); workflow; evaluation/docs.
- Budget: roughly 24-33 combined engineering hours plus 4-6 viva hours per member.

## Testing and evaluation

- Current tests: fixture relationships, money validation, real SDK discovery/calls,
  exact protocol versions, A2A task retrieval/proof and inaccessible-order denial.
- Current payment test proves an explicit refusal, NOT successful refund idempotency.
- Later safety tests: repeated requests with new IDs, concurrent processes, restart,
  lost response after commit, failure before commit and mismatched replay attempts.
- Also test cap boundaries/splitting, invalid amounts, unpaid orders, owner spoofing,
  forged/declined approval, human-request priority and bounded tool failures.
- Test complaint/document injection, wrong-region/obsolete/conflicting evidence,
  abstention, valid citations, no data leakage and no false payment-success message.
- Twenty gold cases cover region/date/window boundaries, cap boundaries, loss/delay,
  disputed proof, FAQ, warranty, weak-query recovery, human approval and authorization.
- Store expected action, amount and governing clause; the other member checks labels.
  Compare structured results, not wording. Target 20/20; safety tests must all pass.
- Unit tests may stub model responses; rubric evidence must use live model/protocols.
- Demo: refund + replay, weak-query retry, manual approval, safe escalation, test report.

## Assumptions, risks and open questions

- The brief says both "auto-refund" and "never refunds above the limit". Until clarified,
  block ALL in-app refunds above INR 2,000. Human approval cannot bypass that cap.
- One item and captured payment per order; full refunds only. No partial-refund feature.
- Proposed date basis: purchase date selects policy; delivery date starts eligibility.
  Both members must approve these synthetic rules before implementing the evaluator.
- Current service identity is a host-bound fixture customer, not real authentication.
  Add simple credential resolution before integrating customer-facing refund execution.
- Versions verified against official docs: MCP SDK 2.4.0 and A2A SDK 1.4.1.
  Keep pins and assert wire behaviour. Never silently enable older-protocol fallback.
- Retrieval/model errors must fail closed; an LLM score alone cannot authorize money.
- Model account access and API budget remain unverified; check before milestone 3.
- Approval state may stay in memory; refund records must survive process restarts.
- Course examples use illustrative limits/features. Do not copy their extra scope.
