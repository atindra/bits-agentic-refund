"""Official SDK clients talking to two actual stdio subprocess servers."""

import asyncio
import sqlite3
import sys

import pytest
from mcp import Client, MCPError, StdioServerParameters
from mcp.types import DiscoverResult

from refund.contracts import MCP_VERSION, Approval, AuditEvent, Complaint, DecisionInput, Order, RefundReceipt, RefundRequest
from refund.fixtures import load_policies, load_seed
from refund.policy import decide
from refund.storage import SQLiteStorage


pytestmark = pytest.mark.smoke


@pytest.mark.parametrize("server_name", ["orders", "payments"])
async def test_mcp_version_and_tool_round_trip(server_name, tmp_path):
    path = tmp_path / "refunds.sqlite3"
    storage = SQLiteStorage(path)
    seed = load_seed()
    inputs = DecisionInput(order=seed.orders[0],
                           complaint=Complaint(order_id="O001", text="Damaged", issue="damaged"),
                           policy_documents=load_policies(), evidence=seed.logistics[0],
                           evaluation_date=seed.as_of)
    decision = decide(inputs)
    storage.save_decision(inputs, decision)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", f"refund.mcp_{server_name}"],
        env={"REFUND_CUSTOMER_ID": "CU001", "REFUND_DB_PATH": str(path)},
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
                assert tools[0].annotations.idempotent_hint is True
                assert set(tools[0].input_schema["properties"]) == {"decision_id"}
                request = RefundRequest(decision_id=decision.decision_id)
                receipts = []
                for replayed in (False, True):
                    result = await client.call_tool("create_refund", request.model_dump())
                    assert not result.is_error
                    receipt = RefundReceipt.model_validate(result.structured_content)
                    assert receipt.replayed is replayed
                    assert receipt.amount_paise == 120_000
                    receipts.append(receipt)
                assert receipts[0].refund_id == receipts[1].refund_id
                result = await client.call_tool("create_refund", {"decision_id": "missing"})
                assert result.is_error and "not accessible" in result.content[0].text

            with pytest.raises(MCPError) as error:
                await client.session.send_discover("1900-01-01")
            assert error.value.code == -32022  # UnsupportedProtocolVersionError.
            assert client.protocol_version == MCP_VERSION

    if server_name == "payments":
        # New subprocess, same database: restart must retain the original receipt.
        async with asyncio.timeout(30):
            async with Client(params, mode=MCP_VERSION, read_timeout_seconds=10) as client:
                result = await client.call_tool("create_refund", request.model_dump())
                assert not result.is_error
                assert RefundReceipt.model_validate(result.structured_content) == receipts[1]
        unauthorized_params = StdioServerParameters(
            command=sys.executable, args=["-m", "refund.mcp_payments"],
            env={"REFUND_CUSTOMER_ID": "CU002", "REFUND_DB_PATH": str(path)},
        )
        async with asyncio.timeout(30):
            async with Client(unauthorized_params, mode=MCP_VERSION, read_timeout_seconds=10) as client:
                errors = []
                for decision_id in (decision.decision_id, "missing"):
                    result = await client.call_tool("create_refund", {"decision_id": decision_id})
                    assert result.is_error
                    errors.append(result.content[0].text)
                assert errors[0] == errors[1]

        with sqlite3.connect(path) as db:
            audits = [AuditEvent.model_validate_json(row[0]) for row in
                      db.execute("SELECT snapshot FROM audit_events ORDER BY audit_id")]
        denied = [event for event in audits if event.outcome == "denied"]
        assert len(denied) == 3
        assert [event.actor_id for event in denied] == ["CU001", "CU002", "CU002"]
        assert all(event.detail == "Decision not found or not accessible" for event in denied)
        assert all(event.order_id is None and event.decision_id is None for event in denied)
        assert len({event.run_id for event in denied}) == 3

    print(f"MCP {MCP_VERSION}: {server_name} discovery and tool calls passed")


@pytest.mark.parametrize("approved", [None, False, True])
async def test_mcp_enforces_payment_human_review_and_audits_denials(tmp_path, approved):
    path = tmp_path / "approvals.sqlite3"
    storage = SQLiteStorage(path)
    seed = load_seed()
    inputs = DecisionInput(
        order=seed.orders[0], complaint=Complaint(order_id="O001", text="Staff review requested",
                                                issue="damaged", human_requested=True),
        policy_documents=load_policies(), evidence=seed.logistics[0], evaluation_date=seed.as_of,
    )
    decision = decide(inputs)
    storage.save_decision(inputs, decision)
    if approved is not None:
        storage.save_approval(Approval(decision_id=decision.decision_id, reviewer_id="staff",
                                       approved=approved, note="Reviewed"))
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "refund.mcp_payments"],
        env={"REFUND_CUSTOMER_ID": "CU001", "REFUND_DB_PATH": str(path)},
    )
    async with asyncio.timeout(30):
        async with Client(params, mode=MCP_VERSION, read_timeout_seconds=10) as client:
            if not approved:
                denied = await client.call_tool("create_refund", {"decision_id": decision.decision_id})
                assert denied.is_error
                assert "Matching positive staff approval required" in denied.content[0].text
                automatic_inputs = inputs.model_copy(update={"complaint": inputs.complaint.model_copy(
                    update={"text": "Rephrased automatic complaint", "human_requested": False})})
                automatic = decide(automatic_inputs)
                storage.save_decision(automatic_inputs, automatic)
                denied = await client.call_tool("create_refund", {"decision_id": automatic.decision_id})
                assert denied.is_error
                assert "positively staff-approved decision" in denied.content[0].text
                with sqlite3.connect(path) as db:
                    assert db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0
                    assert db.execute("SELECT refunded_paise FROM payments WHERE payment_id='PAY001'").fetchone()[0] == 0
                reviewed_inputs = inputs.model_copy(update={"complaint": inputs.complaint.model_copy(
                    update={"text": "New eligible decision for explicit staff approval"})})
                decision = decide(reviewed_inputs)
                storage.save_decision(reviewed_inputs, decision)
                storage.save_approval(Approval(decision_id=decision.decision_id, reviewer_id="staff",
                                               approved=True, note="New review approved"))
            receipts = []
            for replayed in (False, True):
                result = await client.call_tool("create_refund", {"decision_id": decision.decision_id})
                assert not result.is_error
                receipt = RefundReceipt.model_validate(result.structured_content)
                assert receipt.replayed is replayed
                receipts.append(receipt)
            assert receipts[0].refund_id == receipts[1].refund_id
    with sqlite3.connect(path) as db:
        audits = [AuditEvent.model_validate_json(row[0]) for row in
                  db.execute("SELECT snapshot FROM audit_events ORDER BY audit_id")]
    assert [event.outcome for event in audits] == (["denied", "denied"] if not approved else []) + ["created", "replayed"]
    assert all(event.actor_id == "CU001" and event.event == "refund" for event in audits)
    if not approved:
        assert audits[0].detail == "Matching positive staff approval required"
        assert audits[1].detail == "Payment requires a new positively staff-approved decision"
