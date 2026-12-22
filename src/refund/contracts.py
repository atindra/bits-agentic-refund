"""Shared domain records. These are not replacements for the SDK wire types."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


MCP_VERSION = "2026-07-28"
A2A_VERSION = "1.0"
MAX_REFUND_PAISE = 200_000
MAX_RETRIEVAL_ROUNDS = 2  # Initial retrieval plus one rewritten query, across all sources.

Identifier = Annotated[str, Field(min_length=1, max_length=80)]
Paise = Annotated[int, Field(strict=True, ge=0)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Customer(Record):
    customer_id: Identifier
    name: str


class Order(Record):
    order_id: Identifier
    customer_id: Identifier
    payment_id: Identifier
    product_id: Identifier
    region: str
    purchased_on: date
    paid_paise: Paise
    currency: Literal["INR"] = "INR"


class Payment(Record):
    payment_id: Identifier
    order_id: Identifier
    captured_paise: Paise
    status: Literal["captured", "failed"]


class DeliveryProof(Record):
    proof_id: Identifier
    kind: Literal["otp", "signature", "carrier_record"]
    summary: str


class LogisticsRequest(Record):
    order_id: Identifier


class DeliveryEvidence(Record):
    order_id: Identifier
    shipment_id: Identifier
    status: Literal["delivered", "in_transit", "lost"]
    promised_on: date
    delivered_on: date | None = None
    proof: DeliveryProof | None = None
    checked_on: date

    @model_validator(mode="after")
    def check_delivery_date(self):
        if self.status == "delivered" and self.delivered_on is None:
            raise ValueError("Delivered shipments need a delivery date")
        if self.status != "delivered" and self.delivered_on is not None:
            raise ValueError("Undelivered shipments cannot have a delivery date")
        return self


class PolicyClause(Record):
    clause_id: Identifier
    text: str
    refund_window_days: Annotated[int, Field(ge=0)] | None = None
    late_grace_days: Annotated[int, Field(ge=0)] | None = None
    lost_refund_allowed: bool | None = None
    warranty_days: Annotated[int, Field(ge=0)] | None = None
    remedy: Literal["refund", "guidance", "repair_or_replace", "human_review"]


class PolicyDocument(Record):
    document_id: Identifier
    source: Literal["refund_policy", "product_faq", "warranty"]
    title: str
    region: str | None = None
    product_id: Identifier | None = None
    effective_from: date
    effective_to: date | None = None
    clauses: Annotated[list[PolicyClause], Field(min_length=1)]

    @model_validator(mode="after")
    def check_dates(self):
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to is exclusive and must follow effective_from")
        return self


class SeedData(Record):
    as_of: date
    customers: list[Customer]
    orders: list[Order]
    payments: list[Payment]
    logistics: list[DeliveryEvidence]


class Complaint(Record):
    order_id: Identifier
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    issue: Literal[
        "damaged", "defective", "not_received", "delayed", "setup", "other", "unknown"
    ] = "unknown"
    human_requested: bool = False
    # These are customer claims, not verified evidence. Identity stays in host context.


class Citation(Record):
    document_id: Identifier
    clause_id: Identifier


class RetrievalPlan(Record):
    sources: list[Literal["refund_policy", "product_faq", "warranty"]]
    query: str


class RetrievalGrade(Record):
    sufficient: bool
    reason: str
    rewritten_query: str | None = None


class DecisionInput(Record):
    order: Order
    complaint: Complaint
    policy_documents: list[PolicyDocument]
    evidence: DeliveryEvidence | None = None
    evaluation_date: date  # Supplied by the host/test clock, not the LLM.

    @model_validator(mode="after")
    def check_order_references(self):
        if self.complaint.order_id != self.order.order_id:
            raise ValueError("Complaint and order must refer to the same order")
        if self.evidence is not None and self.evidence.order_id != self.order.order_id:
            raise ValueError("Delivery evidence must belong to the same order")
        return self


class Decision(Record):
    decision_id: Identifier
    customer_id: Identifier
    order_id: Identifier
    payment_id: Identifier
    action: Literal["refund", "reject", "escalate"]
    amount_paise: Paise = 0
    reason: str
    citations: list[Citation] = Field(default_factory=list)
    abstention_reason: Annotated[str, Field(min_length=1)] | None = None
    # A refund is a proposal, not proof of payment; required approval gates execution.
    approval_required: bool = False

    @model_validator(mode="after")
    def check_refund(self):
        if self.action == "refund":
            if not 0 < self.amount_paise <= MAX_REFUND_PAISE:
                raise ValueError("Refund must be positive and no more than INR 2,000")
            if not self.citations:
                raise ValueError("Refund decisions need policy citations")
            if self.abstention_reason is not None:
                raise ValueError("An abstaining decision cannot propose a refund")
        else:
            if self.amount_paise != 0:
                raise ValueError("Only refund decisions can carry a payment amount")
            if self.approval_required:
                raise ValueError("Only a proposed refund can require payment approval")
            if not self.citations and not (self.abstention_reason or "").strip():
                raise ValueError("Non-refund outcomes need citations or explicit abstention")
        return self


class Approval(Record):
    decision_id: Identifier
    reviewer_id: Identifier  # Filled from trusted staff CLI context, never model output.
    approved: bool
    note: str


class AuditEvent(Record):
    occurred_at: datetime
    run_id: Identifier
    actor_id: Identifier
    event: str
    outcome: str
    order_id: Identifier | None = None
    decision_id: Identifier | None = None
    detail: str = ""  # Short explanation/source IDs; no credentials or private proof data.


class RefundRequest(Record):
    # The payment service will load the amount and owner from this stored decision.
    decision_id: Identifier


class RefundReceipt(Record):
    refund_id: Identifier
    payment_id: Identifier
    amount_paise: Annotated[int, Field(strict=True, gt=0, le=MAX_REFUND_PAISE)]
    replayed: bool
