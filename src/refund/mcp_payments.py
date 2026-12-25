"""MCP write boundary: identity and database path come from the trusted host."""

import os
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from refund.contracts import AuditEvent, Identifier, RefundReceipt
from refund.fixtures import check_demo_customer, load_seed
from refund.storage import RefundError, SQLiteStorage, Storage


def create_server(customer_id: str, storage: Storage) -> MCPServer:
    check_demo_customer(load_seed(), customer_id)
    server = MCPServer("refund-payments")

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True))
    def create_refund(decision_id: Identifier) -> RefundReceipt:
        """Execute a stored eligible refund once, or return its original receipt."""
        run_id = "RUN-" + uuid4().hex
        try:
            return storage.refund_once(decision_id, customer_id=customer_id, run_id=run_id)
        except RefundError as error:
            try:
                storage.append_audit(AuditEvent(
                    occurred_at=datetime.now(timezone.utc), run_id=run_id,
                    actor_id=customer_id, event="refund", outcome="denied", detail=str(error),
                ))
            except sqlite3.Error:
                raise ToolError("Refund storage unavailable; retry the same decision") from None
            raise ToolError(str(error)) from error
        except sqlite3.Error:
            # A failed response is not proof that a commit did not happen. Replay is safe.
            raise ToolError("Refund storage unavailable; retry the same decision") from None

    return server


def main() -> None:
    customer_id = os.environ["REFUND_CUSTOMER_ID"]
    storage = SQLiteStorage(os.environ.get("REFUND_DB_PATH", "runtime/refunds.sqlite3"))
    create_server(customer_id, storage).run(transport="stdio")


if __name__ == "__main__":
    main()
