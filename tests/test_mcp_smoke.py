"""Official SDK clients talking to two actual stdio subprocess servers."""

import asyncio
import sys

import pytest
from mcp import Client, MCPError, StdioServerParameters
from mcp.types import DiscoverResult

from refund.contracts import MCP_VERSION, Order, RefundRequest
from refund.fixtures import load_seed


pytestmark = pytest.mark.smoke


@pytest.mark.parametrize("server_name", ["orders", "payments"])
async def test_mcp_version_and_tool_round_trip(server_name):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", f"refund.mcp_{server_name}"],
        env={"REFUND_CUSTOMER_ID": "CU001"},
    )
    async with asyncio.timeout(30):
        async with Client(params, mode=MCP_VERSION, read_timeout_seconds=10) as client:
            # Explicit modern mode, followed by actual server discovery. No auto fallback.
            discovery = await client.session.send_discover(MCP_VERSION)
            assert MCP_VERSION in discovery["supportedVersions"]
            client.session.adopt(DiscoverResult.model_validate(discovery))
            assert client.protocol_version == MCP_VERSION
            assert client.session.initialize_result is None
            assert client.server_info.name == f"refund-{server_name}"

            tools = (await client.list_tools()).tools
            if server_name == "orders":
                assert [tool.name for tool in tools] == ["get_order"]
                assert tools[0].annotations.read_only_hint is True
                assert "customer_id" not in tools[0].input_schema["properties"]
                result = await client.call_tool("get_order", {"order_id": "O001"})
                assert not result.is_error
                assert Order.model_validate(result.structured_content) == load_seed().orders[0]

                errors = []
                for order_id in ["O002", "DOES-NOT-EXIST"]:
                    denied = await client.call_tool("get_order", {"order_id": order_id})
                    assert denied.is_error
                    errors.append(denied.content[0].text)
                assert errors[0] == errors[1]
                assert "not accessible" in errors[0]
            else:
                assert [tool.name for tool in tools] == ["create_refund"]
                assert tools[0].annotations.read_only_hint is False
                request = RefundRequest(decision_id="smoke-no-authorized-decision")
                for _ in range(2):
                    result = await client.call_tool("create_refund", request.model_dump())
                    assert result.is_error
                    assert "REFUNDS_DISABLED" in result.content[0].text

            with pytest.raises(MCPError) as error:
                await client.session.send_discover("1900-01-01")
            assert error.value.code == -32022  # UnsupportedProtocolVersionError.
            assert client.protocol_version == MCP_VERSION

    print(f"MCP {MCP_VERSION}: {server_name} discovery and tool calls passed")
