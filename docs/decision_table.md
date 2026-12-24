# Decision table for `decide()`

Owner: G. Chandramouli (Policy and workflow workstream)
Status: approved by Chandramouli on 24 Dec 2026; **awaiting review by Atindra**
Implements: `decide(inputs: DecisionInput) -> Decision` in `src/refund/policy.py`
Data: `data/policies.json`, `data/seed.json` (fixed date 2026-12-21)
Decision log references: D-005, D-024, D-025, D-029

This table is the specification for the decision code and the source of the gold cases.
The decision is made in Python from typed policy clauses; the LLM never decides (D-005).

## Definitions

- **Applicable refund policy:** the `refund_policy` document whose `region` equals the order's
  region and whose `effective_from <= purchased_on < effective_to` (`effective_to` is exclusive;
  a missing `effective_to` means "still in force"). The **purchase date** selects the version.
- **Days since delivery:** `evaluation_date - delivered_on`, in whole calendar days.
  "Within N days, including day N" means `days <= N`.
- **Days late:** `evaluation_date - promised_on`, in whole calendar days. "More than 7 days past
  the promised date" means `days_late > late_grace_days`.
- **Amount:** always the full `paid_paise` of the order (full refunds only, D-024).
  Never an amount taken from the complaint text or from model output.
- **Cap:** `MAX_REFUND_PAISE = 200_000` (INR 2,000). No refund above it, even with human
  approval (D-025).
- **evaluation_date:** supplied by the host or the test clock, never by the LLM.

## Part A: Order of checks (first match decides)

| # | Check | Result |
|---|---|---|
| 0 | *(before `decide()`, in the Orders MCP server)* The order belongs to the host-bound customer | Otherwise "Order not found or not accessible"; no decision is made |
| 1 | Exactly one applicable refund policy among the retrieved documents | None or several: **escalate**, abstention "no single applicable policy" |
| 2 | Eligibility from the issue type (Part B) | refund / reject / escalate |
| 3 | Outcome is refund and `paid_paise > 200_000` | **escalate**, amount 0, reason "above the INR 2,000 limit", with the eligibility citation |
| 4 | Customer asked for a human (`human_requested = true`) | See Part C |
| 5 | Outcome is refund | amount = `paid_paise`, `approval_required = false` (automatic refund) |

## Part B: Eligibility by issue type

| Issue | Delivery evidence | Condition | Outcome | Citation |
|---|---|---|---|---|
| damaged | delivered | days since delivery <= `refund_window_days` | **refund** | policy `damage` |
| damaged | delivered | days > window | **reject** (refund window has passed; transit damage is not a warranty defect) | policy `damage` |
| defective | delivered | days <= `refund_window_days` | **refund** | policy `damage` |
| defective | delivered | days > window and days <= `warranty_days` | **reject** the cash refund; offer repair or replacement | `warranty` `coverage` |
| defective | delivered | days > window and days > `warranty_days` | **reject** | policy `damage` and `warranty` `coverage` |
| damaged / defective | not delivered, or no evidence | — | **escalate** (receipt cannot be verified) | abstention |
| not_received | `lost`, with carrier proof | — | **refund** | policy `lost` |
| not_received | `in_transit` | days late > `late_grace_days` | **refund** | policy `late` |
| not_received | `in_transit` | days late <= `late_grace_days` | **reject for now**; tell the customer they can reapply from `promised_on + late_grace_days + 1` | policy `late` |
| not_received | `delivered`, with proof | customer disputes the delivery | **escalate** | policy `dispute` |
| not_received | `delivered`, no proof | — | **escalate** | policy `dispute` |
| not_received | no evidence (logistics agent failed or unavailable) | — | **escalate** | abstention |
| delayed | `in_transit` | same as not_received / `in_transit` | same | policy `late` |
| delayed | `delivered` (arrived late) | — | **reject** (the late rule covers only undelivered shipments) | policy `late` |
| setup | any | FAQ exists for the product | **reject** the cash refund; give the FAQ guidance | FAQ clause |
| other / unknown | any | — | **escalate** (no invented policy) | abstention |

Notes:
- A damage complaint on an order delivered **without proof** is treated as a normal damage case:
  the missing-proof rule applies to not-received disputes only (Q5).
- Complaint text is a customer **claim**. Delivery status and dates always come from the
  logistics evidence (A2A), never from the complaint.

## Part C: Customer asks for a human (Q1, option b)

A human request always results in a handover. In addition:

| Outcome from Parts A and B | `human_requested = true` result |
|---|---|
| refund, within the cap | **refund proposal** with `approval_required = true`: staff approve or decline; no payment until a matching positive approval is stored |
| refund, above the cap | **escalate**, amount 0 (the cap still applies, D-025) |
| reject | **escalate** (handover, no payment) |
| escalate | **escalate** |

## Part D: Check against the seed orders (evaluation date 2026-12-21)

| Order | Customer | Complaint | Rule applied | Expected outcome |
|---|---|---|---|---|
| O001 | CU001 | damaged | IN-SOUTH v2, 5 days <= 14 | **refund 120,000 paise** (INR 1,200) |
| O002 | CU002 | damaged | IN-NORTH v2, 7 days <= 10; 200,000 <= cap | **refund 200,000 paise** (INR 2,000) |
| O003 | CU001 | damaged | eligible (4 days <= 14) but 200,001 > cap | **escalate**, 0 |
| O004 | CU001 | not_received | lost, carrier proof LOSS004 | **refund 89,900 paise** (INR 899) |
| O005 | CU003 | damaged | purchased 25 Nov, so IN-SOUTH **v1**; 8 days > 7 | **reject** |
| O006 | CU003 | not_received | in transit, 9 days late > 7 | **refund 59,900 paise** (INR 599) |
| O007 | CU004 | defective | IN-SOUTH v1, 230 days > 7; within 365-day warranty | **reject** cash refund; repair or replacement |
| O008 | CU004 | not_received | delivered, no proof | **escalate** |

## Decisions behind this table (D-029)

| Question | Decision |
|---|---|
| Q1 Human requested | (b) Always hand over; an eligible refund within the cap becomes a proposal with `approval_required = true` |
| Q2 Damaged vs defective outside the window | Agreed: warranty covers manufacturing defects only, not transit damage |
| Q3 Delivered late | Reject, citing the late clause |
| Q4 In transit, not yet 7 days late | Reject for now, with the date the customer can reapply |
| Q5 Damage claim, delivered without proof | Normal damage case |
| Q6 Unknown or other issue | Escalate with abstention |
