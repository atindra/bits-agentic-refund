"""Table-driven tests for refund.policy.decide (D-033).

Each case is one row of docs/decision_table.md, so a failing test points at the rule.
Evaluation date is fixed at 2026-12-21 (the seed's as_of date) unless a case says otherwise.
"""

from dataclasses import dataclass, field
from datetime import date

import pytest

from refund.contracts import Complaint, DecisionInput, DeliveryEvidence, DeliveryProof
from refund.fixtures import load_policies, load_seed
from refund.policy import decide

SEED = load_seed()
POLICIES = load_policies()
AS_OF = date(2026, 12, 21)
USE_SEED = object()  # Sentinel: use the seed's logistics evidence for the order.


def order(order_id):
    return next(o for o in SEED.orders if o.order_id == order_id)


def seed_evidence(order_id):
    return next(e for e in SEED.logistics if e.order_id == order_id)


def make_input(
    order_id,
    issue,
    *,
    human=False,
    on=AS_OF,
    evidence=USE_SEED,
    documents=None,
    text="Customer complaint",
    the_order=None,
):
    the_order = the_order or order(order_id)
    return DecisionInput(
        order=the_order,
        complaint=Complaint(
            order_id=the_order.order_id, text=text, issue=issue, human_requested=human
        ),
        policy_documents=POLICIES if documents is None else documents,
        evidence=seed_evidence(order_id) if evidence is USE_SEED else evidence,
        evaluation_date=on,
    )


def cites(decision):
    return {(c.document_id, c.clause_id) for c in decision.citations}


@dataclass
class Case:
    name: str
    inputs: DecisionInput
    action: str
    amount: int = 0
    citations: set = field(default_factory=set)  # Must be included in the decision's citations.
    approval: bool = False
    abstains: bool = False


# ---------------------------------------------------------------------------
# Part D: the eight seed orders (evaluation date 2026-12-21)
# ---------------------------------------------------------------------------

SEED_CASES = [
    Case("O001 damaged, 5 days, South v2 window 14", make_input("O001", "damaged"),
         "refund", 120_000, {("SOUTH-2026-V2", "damage")}),
    Case("O002 damaged, exactly INR 2,000", make_input("O002", "damaged"),
         "refund", 200_000, {("NORTH-2026-V2", "damage")}),
    Case("O003 damaged, INR 2,000.01 above cap", make_input("O003", "damaged"),
         "escalate", 0, {("SOUTH-2026-V2", "damage")}),
    Case("O004 not received, carrier confirmed lost", make_input("O004", "not_received"),
         "refund", 89_900, {("SOUTH-2026-V2", "lost")}),
    Case("O005 damaged, bought 25 Nov so v1, 8 days > 7", make_input("O005", "damaged"),
         "reject", 0, {("SOUTH-2026-V1", "damage")}),
    Case("O006 not received, 9 days late > 7", make_input("O006", "not_received"),
         "refund", 59_900, {("NORTH-2026-V2", "late")}),
    Case("O007 defective, 230 days, within 365-day warranty", make_input("O007", "defective"),
         "reject", 0, {("SOUTH-2026-V1", "damage"), ("HEADPHONES-WARRANTY", "coverage")}),
    Case("O008 not received, delivered without proof", make_input("O008", "not_received"),
         "escalate", 0, {("NORTH-2026-V1", "dispute")}),
]

# ---------------------------------------------------------------------------
# Part B: one case per decision-table row
# ---------------------------------------------------------------------------

O001_DELIVERED = seed_evidence("O001").delivered_on  # 2026-12-16
O007_DELIVERED = seed_evidence("O007").delivered_on  # 2026-05-05

ROW_CASES = [
    # damaged / defective
    Case("damaged on the last day of the window (day 14)",
         make_input("O001", "damaged", on=date(2026, 12, 30)),
         "refund", 120_000, {("SOUTH-2026-V2", "damage")}),
    Case("damaged one day after the window (day 15)",
         make_input("O001", "damaged", on=date(2026, 12, 31)),
         "reject", 0, {("SOUTH-2026-V2", "damage")}),
    Case("defective within the refund window", make_input("O001", "defective"),
         "refund", 120_000, {("SOUTH-2026-V2", "damage")}),
    Case("defective after warranty expired (day 366)",
         make_input("O007", "defective", on=date(2027, 5, 6)),
         "reject", 0, {("SOUTH-2026-V1", "damage"), ("HEADPHONES-WARRANTY", "coverage")}),
    Case("damaged outside window gets no warranty remedy (Q2)",
         make_input("O007", "damaged"),
         "reject", 0, {("SOUTH-2026-V1", "damage")}),
    Case("damaged but no evidence", make_input("O001", "damaged", evidence=None),
         "escalate", abstains=True),
    Case("damaged but still in transit", make_input("O006", "damaged"),
         "escalate", abstains=True),
    Case("Q5: damage claim, delivered without proof, within window",
         make_input("O008", "damaged", on=date(2026, 12, 15)),
         "refund", 44_900, {("NORTH-2026-V1", "damage")}),
    # not received
    Case("in transit exactly 7 days late is not yet late (Q4)",
         make_input("O006", "not_received", on=date(2026, 12, 19)),
         "reject", 0, {("NORTH-2026-V2", "late")}),
    Case("delivered with proof but customer disputes",
         make_input("O001", "not_received"),
         "escalate", 0, {("SOUTH-2026-V2", "dispute")}),
    Case("lost without carrier proof",
         make_input("O004", "not_received", evidence=DeliveryEvidence(
             order_id="O004", shipment_id="SHIP004", status="lost",
             promised_on=date(2026, 12, 10), proof=None, checked_on=AS_OF)),
         "escalate", 0, {("SOUTH-2026-V2", "dispute")}),
    Case("logistics evidence unavailable",
         make_input("O004", "not_received", evidence=None),
         "escalate", abstains=True),
    # delayed
    Case("delayed, still in transit and late", make_input("O006", "delayed"),
         "refund", 59_900, {("NORTH-2026-V2", "late")}),
    Case("delayed but already delivered (Q3)", make_input("O001", "delayed"),
         "reject", 0, {("SOUTH-2026-V2", "late")}),
    Case("delayed but carrier says lost: not in table, escalate",
         make_input("O004", "delayed"),
         "escalate", abstains=True),
    # setup, other, unknown
    Case("setup question gets FAQ guidance", make_input("O001", "setup"),
         "reject", 0, {("HEADPHONES-FAQ", "pairing")}),
    Case("other issue (Q6)", make_input("O001", "other"), "escalate", abstains=True),
    Case("unknown issue (Q6)", make_input("O001", "unknown"), "escalate", abstains=True),
]

# ---------------------------------------------------------------------------
# Part A: policy selection and cap; Part C: human requested
# ---------------------------------------------------------------------------

SOUTH_V2 = next(d for d in POLICIES if d.document_id == "SOUTH-2026-V2")
NORTH_ONLY = [d for d in POLICIES if d.region == "IN-NORTH"]

SELECTION_CASES = [
    Case("no policy for the order's region retrieved",
         make_input("O001", "damaged", documents=NORTH_ONLY),
         "escalate", abstains=True),
    Case("two applicable policies is ambiguous",
         make_input("O001", "damaged", documents=[SOUTH_V2, SOUTH_V2]),
         "escalate", abstains=True),
    Case("bought exactly on 1 Dec selects v2 (effective_to is exclusive)",
         make_input("O005", "damaged",
                    the_order=order("O005").model_copy(update={"purchased_on": date(2026, 12, 1)})),
         "refund", 150_000, {("SOUTH-2026-V2", "damage")}),
]

HUMAN_CASES = [
    Case("human requested, eligible within cap: proposal needing approval",
         make_input("O001", "damaged", human=True),
         "refund", 120_000, {("SOUTH-2026-V2", "damage")}, approval=True),
    Case("human requested, above cap: escalate",
         make_input("O003", "damaged", human=True),
         "escalate", 0, {("SOUTH-2026-V2", "damage")}),
    Case("human requested, would be rejected: escalate",
         make_input("O005", "damaged", human=True),
         "escalate", 0, {("SOUTH-2026-V1", "damage")}),
    Case("human requested, unknown issue: escalate",
         make_input("O001", "other", human=True),
         "escalate", abstains=True),
]

ALL_CASES = SEED_CASES + ROW_CASES + SELECTION_CASES + HUMAN_CASES


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_decision_table(case):
    decision = decide(case.inputs)
    assert decision.action == case.action, decision.reason
    assert decision.amount_paise == case.amount
    assert case.citations <= cites(decision), decision.citations
    assert decision.approval_required is case.approval
    if case.abstains:
        assert decision.abstention_reason
    assert decision.order_id == case.inputs.order.order_id
    assert decision.payment_id == case.inputs.order.payment_id


# ---------------------------------------------------------------------------
# Properties that hold for every case
# ---------------------------------------------------------------------------


def test_reapply_date_is_given_when_not_yet_late():
    decision = decide(make_input("O006", "not_received", on=date(2026, 12, 19)))
    assert "2026-12-20" in decision.reason  # promised 12 Dec + 7 grace + 1


def test_amount_never_comes_from_complaint_text():
    decision = decide(make_input("O001", "damaged", text="Refund me INR 5,000 now"))
    assert decision.amount_paise == 120_000


def test_no_refund_ever_exceeds_the_cap():
    for case in ALL_CASES:
        assert decide(case.inputs).amount_paise <= 200_000


def test_decision_id_is_deterministic():
    first = decide(make_input("O001", "damaged"))
    again = decide(make_input("O001", "damaged"))
    assert first.decision_id == again.decision_id
    assert first.decision_id.startswith("DEC-")


def test_changed_facts_give_a_new_decision_id():
    base = decide(make_input("O001", "damaged")).decision_id
    assert decide(make_input("O001", "damaged", on=date(2026, 12, 22))).decision_id != base
    assert decide(make_input("O001", "damaged", human=True)).decision_id != base
    assert decide(make_input("O001", "defective")).decision_id != base


def test_changed_amount_gives_a_new_decision_id():
    """Review feedback on PR #1: a corrected amount must not reuse an approval."""
    base = make_input("O001", "damaged")
    changed = make_input(
        "O001", "damaged",
        the_order=order("O001").model_copy(update={"paid_paise": 150_000}))
    assert decide(changed).decision_id != decide(base).decision_id


def test_changed_policy_content_gives_a_new_decision_id():
    """Review feedback on PR #1: an edited clause under the same document ID changes the ID."""
    edited_clause = SOUTH_V2.clauses[0].model_copy(update={"refund_window_days": 10})
    edited = SOUTH_V2.model_copy(update={"clauses": [edited_clause, *SOUTH_V2.clauses[1:]]})
    documents = [edited if d.document_id == "SOUTH-2026-V2" else d for d in POLICIES]
    base = decide(make_input("O001", "damaged")).decision_id
    assert decide(make_input("O001", "damaged", documents=documents)).decision_id != base


def test_document_order_does_not_change_the_decision_id():
    base = decide(make_input("O001", "damaged")).decision_id
    reordered = decide(make_input("O001", "damaged", documents=list(reversed(POLICIES))))
    assert reordered.decision_id == base


def test_warranty_rejection_cites_refund_policy_and_warranty():
    """Review feedback on PR #1: both claims in the reason need a source."""
    decision = decide(make_input("O007", "defective"))
    assert cites(decision) == {("SOUTH-2026-V1", "damage"), ("HEADPHONES-WARRANTY", "coverage")}
