"""Small durable SQLite ledger; staff writes are trusted local host operations."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from refund.contracts import (
    MAX_REFUND_PAISE, Approval, AuditEvent, Decision, DecisionInput, RefundReceipt,
    SeedData,
)
from refund.fixtures import load_policies, load_seed
from refund.policy import decide, decision_id_for


class Storage(Protocol):
    """Customer IDs come from trusted server context; staff writes come from the CLI."""

    def save_decision(self, inputs: DecisionInput, decision: Decision) -> None:
        """Insert immutable input/output snapshots; reject mismatched IDs or overwrites."""
        ...

    def get_decision(
        self, decision_id: str, *, customer_id: str
    ) -> tuple[DecisionInput, Decision] | None:
        """Load only an owned decision and its inputs; hide missing/inaccessible records."""
        ...

    def save_approval(self, approval: Approval) -> None:
        """Insert one immutable staff decision for a stored approval-required refund."""
        ...

    def get_approval(self, decision_id: str, *, customer_id: str) -> Approval | None:
        """Load the approval only after checking ownership of the stored decision."""
        ...

    def refund_once(
        self, decision_id: str, *, customer_id: str, run_id: str
    ) -> RefundReceipt:
        """Check owner, eligibility, cap and any required positive approval; pay or replay.

        One SQLite transaction covers the refund, balance and payment audit event.
        Uniqueness is by payment ID, including across different decision/run IDs.
        """
        ...

    def append_audit(self, event: AuditEvent) -> None:
        """Record other workflow/tool events; payment auditing belongs in refund_once."""
        ...


class RefundError(ValueError):
    """Safe, customer-visible refusal (never includes another customer's records)."""


class SQLiteStorage:
    def __init__(self, path: str | Path, *, seed: SeedData | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        seed = seed if seed is not None else load_seed()
        self._policies = {doc.document_id: doc for doc in load_policies()}
        self._logistics = {evidence.order_id: evidence for evidence in seed.logistics}
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL,
                    snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payments (
                    payment_id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE,
                    captured_paise INTEGER NOT NULL CHECK(captured_paise >= 0),
                    status TEXT NOT NULL CHECK(status IN ('captured', 'failed')),
                    refunded_paise INTEGER NOT NULL DEFAULT 0
                        CHECK(refunded_paise >= 0 AND refunded_paise <= captured_paise),
                    FOREIGN KEY(order_id) REFERENCES orders(order_id)
                );
                CREATE TABLE IF NOT EXISTS decisions (
                    decision_id TEXT PRIMARY KEY, order_id TEXT NOT NULL,
                    inputs TEXT NOT NULL, decision TEXT NOT NULL,
                    FOREIGN KEY(order_id) REFERENCES orders(order_id)
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    decision_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
                    FOREIGN KEY(decision_id) REFERENCES decisions(decision_id)
                );
                CREATE TABLE IF NOT EXISTS refunds (
                    refund_id TEXT PRIMARY KEY, payment_id TEXT NOT NULL UNIQUE,
                    decision_id TEXT NOT NULL,
                    amount_paise INTEGER NOT NULL CHECK(amount_paise > 0 AND amount_paise <= 200000),
                    FOREIGN KEY(payment_id) REFERENCES payments(payment_id),
                    FOREIGN KEY(decision_id) REFERENCES decisions(decision_id)
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    audit_id INTEGER PRIMARY KEY, snapshot TEXT NOT NULL
                );
            """)
            for order in seed.orders:
                db.execute("INSERT OR IGNORE INTO orders VALUES (?, ?, ?)",
                           (order.order_id, order.customer_id, order.model_dump_json()))
            for payment in seed.payments:
                db.execute("INSERT OR IGNORE INTO payments VALUES (?, ?, ?, ?, 0)",
                           (payment.payment_id, payment.order_id,
                            payment.captured_paise, payment.status))

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        return db

    def _validate_sources(self, inputs: DecisionInput) -> None:
        # Retrieval may return only some documents/clauses, in any order. Do not
        # fill missing sources: the engine must still abstain when facts are absent.
        for doc in inputs.policy_documents:
            trusted = self._policies.get(doc.document_id)
            if (trusted is None
                    or doc.model_dump(exclude={"clauses"}) != trusted.model_dump(exclude={"clauses"})
                    or any(clause not in trusted.clauses for clause in doc.clauses)):
                raise RefundError("Decision policy does not match the trusted documents")
        if (inputs.evidence is not None
                and inputs.evidence != self._logistics.get(inputs.order.order_id)):
            raise RefundError("Decision evidence does not match the trusted logistics record")

    def save_decision(self, inputs: DecisionInput, decision: Decision) -> None:
        # Round-trip validation also rejects unchecked model_copy/model_construct values.
        inputs = DecisionInput.model_validate_json(inputs.model_dump_json())
        decision = Decision.model_validate_json(decision.model_dump_json())
        order = inputs.order
        if (decision.customer_id, decision.order_id, decision.payment_id) != (
            order.customer_id, order.order_id, order.payment_id
        ):
            raise RefundError("Decision references do not match its order")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT snapshot FROM orders WHERE order_id = ?",
                             (order.order_id,)).fetchone()
            if row is None or row["snapshot"] != order.model_dump_json():
                raise RefundError("Decision order does not match the trusted order")
            if decision.decision_id != decision_id_for(inputs):
                raise RefundError("Decision ID does not match its inputs")
            self._validate_sources(inputs)
            snapshots = (inputs.model_dump_json(), decision.model_dump_json())
            prior = db.execute("SELECT inputs, decision FROM decisions WHERE decision_id = ?",
                               (decision.decision_id,)).fetchone()
            if prior is not None:
                if (prior["inputs"], prior["decision"]) != snapshots:
                    raise RefundError("Conflicting decision snapshots")
                return
            db.execute("INSERT INTO decisions VALUES (?, ?, ?, ?)",
                       (decision.decision_id, order.order_id,
                         *snapshots))

    @staticmethod
    def _owned_decision(db, decision_id, customer_id):
        row = db.execute("""SELECT d.inputs, d.decision FROM decisions d
                            JOIN orders o ON o.order_id = d.order_id
                            WHERE d.decision_id = ? AND o.customer_id = ?""",
                         (decision_id, customer_id)).fetchone()
        if row is None:
            return None
        inputs = DecisionInput.model_validate_json(row["inputs"])
        decision = Decision.model_validate_json(row["decision"])
        if decision.decision_id != decision_id or decision_id != decision_id_for(inputs):
            raise RefundError("Decision ID does not match its inputs")
        return inputs, decision

    def get_decision(self, decision_id: str, *, customer_id: str):
        with closing(self._connect()) as db:
            return self._owned_decision(db, decision_id, customer_id)

    def save_approval(self, approval: Approval) -> None:
        approval = Approval.model_validate_json(approval.model_dump_json())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT inputs, decision FROM decisions WHERE decision_id = ?",
                             (approval.decision_id,)).fetchone()
            if row is None:
                raise RefundError("No approval-required refund decision")
            decision = Decision.model_validate_json(row["decision"])
            inputs = DecisionInput.model_validate_json(row["inputs"])
            if (decision.decision_id != approval.decision_id
                    or decision.decision_id != decision_id_for(inputs)):
                raise RefundError("Decision ID does not match its inputs")
            if decision.action != "refund" or not decision.approval_required:
                raise RefundError("No approval-required refund decision")
            snapshot = approval.model_dump_json()
            prior = db.execute("SELECT snapshot FROM approvals WHERE decision_id = ?",
                               (approval.decision_id,)).fetchone()
            if prior is not None:
                if prior["snapshot"] != snapshot:
                    raise RefundError("Conflicting approval snapshot")
                return
            db.execute("INSERT INTO approvals VALUES (?, ?)",
                       (approval.decision_id, snapshot))

    def get_approval(self, decision_id: str, *, customer_id: str):
        with closing(self._connect()) as db:
            if self._owned_decision(db, decision_id, customer_id) is None:
                return None
            row = db.execute("SELECT snapshot FROM approvals WHERE decision_id = ?",
                             (decision_id,)).fetchone()
            return Approval.model_validate_json(row["snapshot"]) if row else None

    @staticmethod
    def _audit(db, event: AuditEvent) -> None:
        db.execute("INSERT INTO audit_events(snapshot) VALUES (?)",
                   (event.model_dump_json(),))

    def append_audit(self, event: AuditEvent) -> None:
        event = AuditEvent.model_validate_json(event.model_dump_json())
        with closing(self._connect()) as db, db:
            self._audit(db, event)

    def refund_once(self, decision_id: str, *, customer_id: str,
                    run_id: str) -> RefundReceipt:
        with closing(self._connect()) as db, db:
            # Serialize the check-and-write across connections/processes, not just threads.
            db.execute("BEGIN IMMEDIATE")
            owned = self._owned_decision(db, decision_id, customer_id)
            if owned is None:
                raise RefundError("Decision not found or not accessible")
            inputs, decision = owned
            self._validate_sources(inputs)
            order = inputs.order
            trusted = db.execute("SELECT snapshot FROM orders WHERE order_id = ?",
                                 (order.order_id,)).fetchone()
            expected = decide(inputs)
            fields = ("customer_id", "order_id", "payment_id", "action",
                      "amount_paise", "approval_required", "citations", "abstention_reason")
            if (trusted["snapshot"] != order.model_dump_json()
                    or order.customer_id != customer_id
                    or any(getattr(decision, f) != getattr(expected, f) for f in fields)):
                raise RefundError("Stored decision failed eligibility validation")
            payment = db.execute("SELECT * FROM payments WHERE payment_id = ?",
                                 (decision.payment_id,)).fetchone()
            if (payment is None or payment["order_id"] != order.order_id
                    or payment["status"] != "captured"):
                raise RefundError("No valid captured payment")
            if (decision.action != "refund"
                    or not 0 < decision.amount_paise <= MAX_REFUND_PAISE
                    or decision.amount_paise != order.paid_paise
                    or decision.amount_paise != payment["captured_paise"]):
                raise RefundError("Refund must be eligible, full, and within INR 2,000")
            if decision.approval_required:
                row = db.execute("SELECT snapshot FROM approvals WHERE decision_id = ?",
                                 (decision_id,)).fetchone()
                approval = Approval.model_validate_json(row["snapshot"]) if row else None
                if approval is None or approval.decision_id != decision_id or not approval.approved:
                    raise RefundError("Matching positive staff approval required")
            else:
                # A new complaint/decision ID cannot erase a payment's human-review gate.
                # Orders and payments are one-to-one; use the trusted order relationship.
                history = db.execute("""SELECT d.decision, a.snapshot AS approval
                                        FROM decisions d LEFT JOIN approvals a
                                        ON a.decision_id = d.decision_id
                                        WHERE d.order_id = ? AND d.decision_id != ?""",
                                     (order.order_id, decision_id)).fetchall()
                for row in history:
                    earlier = Decision.model_validate_json(row["decision"])
                    if earlier.payment_id != decision.payment_id or not earlier.approval_required:
                        continue
                    approval = (Approval.model_validate_json(row["approval"])
                                if row["approval"] else None)
                    if (approval is None or approval.decision_id != earlier.decision_id
                            or not approval.approved):
                        raise RefundError("Payment requires a new positively staff-approved decision")
            prior = db.execute("SELECT * FROM refunds WHERE payment_id = ?",
                               (decision.payment_id,)).fetchone()
            replayed = prior is not None
            if prior:
                if prior["amount_paise"] != decision.amount_paise:
                    raise RefundError("Replay amount does not match the original refund")
                receipt = RefundReceipt(refund_id=prior["refund_id"],
                                        payment_id=prior["payment_id"],
                                        amount_paise=prior["amount_paise"], replayed=True)
            else:
                if payment["refunded_paise"] != 0:
                    raise RefundError("Payment balance is already refunded")
                receipt = RefundReceipt(refund_id="REF-" + uuid4().hex,
                                        payment_id=decision.payment_id,
                                        amount_paise=decision.amount_paise, replayed=False)
                db.execute("INSERT INTO refunds VALUES (?, ?, ?, ?)",
                           (receipt.refund_id, receipt.payment_id, decision_id, receipt.amount_paise))
                db.execute("UPDATE payments SET refunded_paise = ? WHERE payment_id = ?",
                           (receipt.amount_paise, receipt.payment_id))
            self._audit(db, AuditEvent(
                occurred_at=datetime.now(timezone.utc), run_id=run_id,
                actor_id=customer_id, event="refund", outcome="replayed" if replayed else "created",
                order_id=order.order_id, decision_id=decision_id, detail=receipt.refund_id,
            ))
            return receipt
