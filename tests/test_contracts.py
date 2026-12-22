import pytest
from pydantic import ValidationError

from refund.contracts import Decision, DecisionInput, RefundReceipt, RefundRequest
from refund.fixtures import load_seed


def refund_decision(amount_paise=120000, **changes):
    return {
        "decision_id": "D001", "customer_id": "CU001", "order_id": "O001",
        "payment_id": "PAY001", "action": "refund", "amount_paise": amount_paise,
        "reason": "Damaged within the applicable window",
        "citations": [{"document_id": "SOUTH-2026-V2", "clause_id": "damage"}],
        **changes,
    }


def test_refund_at_the_limit_is_valid():
    assert Decision.model_validate(refund_decision(200000)).amount_paise == 200000


@pytest.mark.parametrize("amount", [0, -1, 200001, 120000.0, "120000", True])
def test_invalid_refund_amount_is_rejected(amount):
    with pytest.raises(ValidationError):
        Decision.model_validate(refund_decision(amount))


def test_refund_needs_citations():
    with pytest.raises(ValidationError):
        Decision.model_validate(refund_decision(citations=[]))


@pytest.mark.parametrize("action", ["reject", "escalate"])
def test_non_refund_decision_cannot_pay(action):
    with pytest.raises(ValidationError):
        Decision.model_validate(refund_decision(action=action))


def test_refund_request_cannot_supply_amount_or_approval():
    with pytest.raises(ValidationError):
        RefundRequest(decision_id="D001", amount_paise=100, approved=True)


def test_receipt_cannot_claim_an_over_limit_refund():
    with pytest.raises(ValidationError):
        RefundReceipt(refund_id="R001", payment_id="PAY001", amount_paise=200001, replayed=False)


def test_refund_proposal_can_require_approval_but_cannot_abstain():
    decision = Decision.model_validate(refund_decision(approval_required=True))
    assert decision.action == "refund" and decision.approval_required
    with pytest.raises(ValidationError):
        Decision.model_validate(refund_decision(abstention_reason="Policy is unknown"))


@pytest.mark.parametrize("action", ["reject", "escalate"])
def test_non_refund_needs_grounding_and_cannot_request_payment_approval(action):
    assert Decision.model_validate(refund_decision(0, action=action)).citations
    for abstention in [None, " "]:
        with pytest.raises(ValidationError):
            Decision.model_validate(
                refund_decision(0, action=action, citations=[], abstention_reason=abstention)
            )
    decision = Decision.model_validate(
        refund_decision(
            0, action=action, citations=[], abstention_reason="No policy determination available"
        )
    )
    assert decision.abstention_reason
    with pytest.raises(ValidationError):
        Decision.model_validate(refund_decision(0, action=action, approval_required=True))


def test_decision_input_needs_a_date_and_matching_complaint_and_evidence():
    seed = load_seed()
    inputs = {
        "order": seed.orders[0], "policy_documents": [], "evidence": seed.logistics[0],
        "complaint": {"order_id": "O001", "text": "Arrived broken", "issue": "damaged"},
    }
    with pytest.raises(ValidationError):
        DecisionInput.model_validate(inputs)
    request = DecisionInput.model_validate({**inputs, "evaluation_date": seed.as_of})
    assert request.complaint.issue == "damaged" and request.evaluation_date == seed.as_of
    for change in [
        {"complaint": {"order_id": "O002", "text": "Another order"}},
        {"evidence": seed.logistics[1]},
    ]:
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({**inputs, "evaluation_date": seed.as_of, **change})
