"""Deterministic refund decision engine.

Specification: docs/decision_table.md (approved 24 Dec 2026, decision log D-029).

The LLM never decides. It may extract the complaint and retrieve documents, but this
module turns typed policy clauses, order data and logistics evidence into a Decision.
Any combination the decision table does not cover is escalated to a person.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from refund.contracts import (
    MAX_REFUND_PAISE,
    Citation,
    Decision,
    DecisionInput,
    DeliveryEvidence,
    Order,
    PolicyClause,
    PolicyDocument,
)

Action = Literal["refund", "reject", "escalate"]


@dataclass(frozen=True)
class Outcome:
    """Intermediate result before the cap, human-request and amount rules are applied."""

    action: Action
    reason: str
    citations: tuple[Citation, ...] = ()
    abstention_reason: str | None = None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def decide(inputs: DecisionInput) -> Decision:
    """Apply docs/decision_table.md Parts A to C and return a validated Decision."""
    order = inputs.order

    # Part A, check 1: exactly one applicable refund policy.
    policies = applicable_refund_policies(inputs.policy_documents, order)
    if len(policies) != 1:
        outcome = _escalate_abstain(
            "No single applicable refund policy for this region and purchase date."
        )
    else:
        # Part A, check 2: eligibility from the issue type (Part B).
        outcome = _eligibility(inputs, policies[0])

    # Part A, check 3: the INR 2,000 cap (D-025). No payment above the cap, ever.
    if outcome.action == "refund" and order.paid_paise > MAX_REFUND_PAISE:
        outcome = Outcome(
            "escalate",
            "The order is eligible under the policy, but the amount is above the "
            "INR 2,000 limit, so it is handed to a person without payment.",
            outcome.citations,
        )
    # A zero-value order cannot be refunded; Decision would reject amount 0.
    if outcome.action == "refund" and order.paid_paise == 0:
        outcome = _escalate_abstain("The order has no captured amount to refund.")

    # Part A, check 4 and Part C: the customer asked for a person.
    approval_required = False
    if inputs.complaint.human_requested:
        if outcome.action == "refund":
            approval_required = True
            outcome = Outcome(
                "refund",
                outcome.reason
                + " The customer asked for a person, so this refund is a proposal "
                "that waits for staff approval.",
                outcome.citations,
            )
        elif outcome.action == "reject":
            outcome = Outcome(
                "escalate",
                "The customer asked for a person. Policy assessment: " + outcome.reason,
                outcome.citations,
                outcome.abstention_reason,
            )
        else:
            outcome = Outcome(
                "escalate",
                "The customer asked for a person. " + outcome.reason,
                outcome.citations,
                outcome.abstention_reason,
            )

    # Part A, check 5: the amount always comes from the order, never from the complaint.
    amount = order.paid_paise if outcome.action == "refund" else 0

    return Decision(
        decision_id=decision_id_for(inputs),
        customer_id=order.customer_id,
        order_id=order.order_id,
        payment_id=order.payment_id,
        action=outcome.action,
        amount_paise=amount,
        reason=outcome.reason,
        citations=list(outcome.citations),
        abstention_reason=outcome.abstention_reason,
        approval_required=approval_required,
    )


def decision_id_for(inputs: DecisionInput) -> str:
    """Deterministic ID (D-032, D-037): the same inputs always give the same ID.

    Any changed fact gives a new ID, so an approval can never be reused for a
    different decision. The hash covers the full order (including the amount), the
    complaint, the date, the evidence and the full content of every policy document,
    not just its ID, so an edited clause or a corrected amount also changes the ID.
    """
    payload = {
        "order": inputs.order.model_dump(mode="json"),
        "complaint": inputs.complaint.model_dump(mode="json"),
        "evaluation_date": inputs.evaluation_date.isoformat(),
        "documents": sorted(
            (doc.model_dump(mode="json") for doc in inputs.policy_documents),
            key=lambda d: json.dumps(d, sort_keys=True),
        ),
        "evidence": (
            inputs.evidence.model_dump(mode="json") if inputs.evidence is not None else None
        ),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return "DEC-" + digest[:16]


# ---------------------------------------------------------------------------
# Document selection
# ---------------------------------------------------------------------------


def _in_force(doc: PolicyDocument, on: date) -> bool:
    """effective_from is inclusive, effective_to is exclusive; None means still in force."""
    return doc.effective_from <= on and (doc.effective_to is None or on < doc.effective_to)


def applicable_refund_policies(
    documents: list[PolicyDocument], order: Order
) -> list[PolicyDocument]:
    """Refund policies for the order's region, selected by the PURCHASE date."""
    return [
        doc
        for doc in documents
        if doc.source == "refund_policy"
        and doc.region == order.region
        and _in_force(doc, order.purchased_on)
    ]


def _product_document(
    documents: list[PolicyDocument],
    source: Literal["product_faq", "warranty"],
    order: Order,
) -> PolicyDocument | None:
    """The single FAQ or warranty for the product, or None if absent or ambiguous."""
    matches = [
        doc
        for doc in documents
        if doc.source == source
        and doc.product_id == order.product_id
        and _in_force(doc, order.purchased_on)
    ]
    return matches[0] if len(matches) == 1 else None


def _clause(doc: PolicyDocument, clause_id: str) -> PolicyClause | None:
    return next((clause for clause in doc.clauses if clause.clause_id == clause_id), None)


def _cite(doc: PolicyDocument, clause: PolicyClause) -> Citation:
    return Citation(document_id=doc.document_id, clause_id=clause.clause_id)


def _escalate_abstain(reason: str) -> Outcome:
    return Outcome("escalate", reason, (), abstention_reason=reason)


# ---------------------------------------------------------------------------
# Part B: eligibility by issue type
# ---------------------------------------------------------------------------


def _eligibility(inputs: DecisionInput, policy: PolicyDocument) -> Outcome:
    issue = inputs.complaint.issue
    if issue in ("damaged", "defective"):
        return _damage_or_defect(inputs, policy)
    if issue == "not_received":
        return _not_received(inputs, policy)
    if issue == "delayed":
        return _delayed(inputs, policy)
    if issue == "setup":
        return _setup(inputs)
    # "other" and "unknown": no invented policy (Q6).
    return _escalate_abstain(
        "The complaint does not match a refund situation covered by the policy, "
        "so it is handed to a person."
    )


def _damage_or_defect(inputs: DecisionInput, policy: PolicyDocument) -> Outcome:
    evidence = inputs.evidence
    if evidence is None or evidence.status != "delivered" or evidence.delivered_on is None:
        return _escalate_abstain(
            "Delivery of the item cannot be verified, so the damage or defect claim "
            "is handed to a person."
        )
    damage = _clause(policy, "damage")
    if damage is None or damage.refund_window_days is None:
        return _escalate_abstain("The applicable policy has no damage or defect clause.")

    days = (inputs.evaluation_date - evidence.delivered_on).days
    if days < 0:
        return _escalate_abstain("The delivery date is after the evaluation date.")

    window = damage.refund_window_days
    if days <= window:
        return Outcome(
            "refund",
            f"Reported {days} day(s) after delivery, within the {window}-day refund "
            f"window of {policy.document_id}.",
            (_cite(policy, damage),),
        )

    # Outside the refund window.
    if inputs.complaint.issue == "damaged":
        # Q2: transit damage is not a manufacturing defect, so no warranty remedy.
        return Outcome(
            "reject",
            f"Reported {days} day(s) after delivery; the {window}-day refund window "
            f"of {policy.document_id} has passed.",
            (_cite(policy, damage),),
        )

    warranty = _product_document(inputs.policy_documents, "warranty", inputs.order)
    coverage = _clause(warranty, "coverage") if warranty is not None else None
    if warranty is not None and coverage is not None and coverage.warranty_days is not None:
        if days <= coverage.warranty_days:
            return Outcome(
                "reject",
                f"The {window}-day refund window has passed ({days} days), so no cash "
                f"refund. The defect is within the {coverage.warranty_days}-day "
                "warranty: repair or replacement is offered.",
                # Both claims are cited: the window comes from the refund policy,
                # the remedy from the warranty (D-037).
                (_cite(policy, damage), _cite(warranty, coverage)),
            )
        return Outcome(
            "reject",
            f"Both the {window}-day refund window and the {coverage.warranty_days}-day "
            f"warranty have passed ({days} days).",
            (_cite(policy, damage), _cite(warranty, coverage)),
        )
    # No warranty document retrieved: state only what the refund policy says.
    return Outcome(
        "reject",
        f"Reported {days} day(s) after delivery; the {window}-day refund window "
        f"of {policy.document_id} has passed.",
        (_cite(policy, damage),),
    )


def _not_received(inputs: DecisionInput, policy: PolicyDocument) -> Outcome:
    evidence = inputs.evidence
    if evidence is None:
        return _escalate_abstain(
            "Delivery evidence from the logistics partner is unavailable, so the case "
            "is handed to a person."
        )
    if evidence.status == "lost":
        lost = _clause(policy, "lost")
        if evidence.proof is not None and lost is not None and lost.lost_refund_allowed:
            return Outcome(
                "refund",
                f"The carrier confirmed the parcel lost (proof {evidence.proof.proof_id}).",
                (_cite(policy, lost),),
            )
        return _dispute(policy, "The parcel is reported lost without carrier proof.")
    if evidence.status == "in_transit":
        return _late(inputs, policy, evidence)
    # Delivered according to the carrier, but the customer says not received.
    if evidence.proof is None:
        return _dispute(policy, "The carrier marks the order delivered but has no proof.")
    return _dispute(
        policy,
        f"The carrier recorded delivery (proof {evidence.proof.proof_id}) but the "
        "customer disputes it.",
    )


def _delayed(inputs: DecisionInput, policy: PolicyDocument) -> Outcome:
    evidence = inputs.evidence
    if evidence is None:
        return _escalate_abstain(
            "Delivery evidence from the logistics partner is unavailable, so the case "
            "is handed to a person."
        )
    if evidence.status == "in_transit":
        return _late(inputs, policy, evidence)
    late = _clause(policy, "late")
    if evidence.status == "delivered" and late is not None:
        # Q3: the late rule covers only undelivered shipments.
        return Outcome(
            "reject",
            "The order has been delivered; the late-delivery rule applies only to "
            "shipments that have not arrived.",
            (_cite(policy, late),),
        )
    # Not in the decision table (for example "delayed" but carrier says lost).
    return _escalate_abstain(
        "This delivery situation is not covered by the decision table, so it is "
        "handed to a person."
    )


def _late(inputs: DecisionInput, policy: PolicyDocument, evidence: DeliveryEvidence) -> Outcome:
    late = _clause(policy, "late")
    if late is None or late.late_grace_days is None:
        return _escalate_abstain("The applicable policy has no late-delivery clause.")
    grace = late.late_grace_days
    days_late = (inputs.evaluation_date - evidence.promised_on).days
    if days_late > grace:
        return Outcome(
            "refund",
            f"The parcel is {days_late} day(s) past the promised date, more than the "
            f"{grace}-day grace period.",
            (_cite(policy, late),),
        )
    # Q4: reject for now, with the date the customer can reapply.
    reapply_on = evidence.promised_on + timedelta(days=grace + 1)
    return Outcome(
        "reject",
        f"The parcel is {max(days_late, 0)} day(s) past the promised date, within the "
        f"{grace}-day grace period. You can ask again from {reapply_on.isoformat()}.",
        (_cite(policy, late),),
    )


def _dispute(policy: PolicyDocument, detail: str) -> Outcome:
    dispute = _clause(policy, "dispute")
    if dispute is None:
        return _escalate_abstain(detail + " The policy has no dispute clause.")
    return Outcome(
        "escalate",
        detail + " Disputed deliveries need human review.",
        (_cite(policy, dispute),),
    )


def _setup(inputs: DecisionInput) -> Outcome:
    faq = _product_document(inputs.policy_documents, "product_faq", inputs.order)
    if faq is None or not faq.clauses:
        return _escalate_abstain("No product FAQ is available for this setup question.")
    clause = faq.clauses[0]
    return Outcome(
        "reject",
        "A setup or compatibility question is not a defect, so no cash refund. "
        f"Guidance: {clause.text}",
        (_cite(faq, clause),),
    )
