import pytest
from pydantic import ValidationError

from refund.contracts import Decision, RefundReceipt, RefundRequest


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
