"""MCP write-tool boundary. Refund execution is deliberately disabled for now."""

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from refund.contracts import Identifier, RefundReceipt


def create_server() -> MCPServer:
    server = MCPServer("refund-payments")

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True))
    def create_refund(decision_id: Identifier) -> RefundReceipt:
        """Disabled until durable idempotency and authorization are implemented."""
        raise ToolError(
            "REFUNDS_DISABLED: milestone 1 does not execute refunds; no payment was changed"
        )

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
