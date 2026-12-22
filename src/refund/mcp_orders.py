"""Read-only MCP smoke service. The local host binds one demo customer."""

import os

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from refund.contracts import Identifier, Order
from refund.fixtures import check_demo_customer, get_customer_order, load_seed


def create_server(customer_id: str) -> MCPServer:
    seed = load_seed()
    check_demo_customer(seed, customer_id)
    server = MCPServer("refund-orders")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True))
    def get_order(order_id: Identifier) -> Order:
        """Fetch an order belonging to the host-bound customer."""
        try:
            return get_customer_order(seed, customer_id, order_id)
        except LookupError as error:
            raise ToolError(str(error)) from error

    return server


def main() -> None:
    # No default identity: launching without an explicit host binding must fail.
    create_server(os.environ["REFUND_CUSTOMER_ID"]).run(transport="stdio")


if __name__ == "__main__":
    main()
