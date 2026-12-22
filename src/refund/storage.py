"""Shared storage interface only. SQLite implementation belongs to milestone 2."""

from typing import Protocol

from refund.contracts import Approval, AuditEvent, Decision, DecisionInput, RefundReceipt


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
