"""Official SDK discovery, SendMessage and GetTask over real localhost HTTP."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value

from refund.contracts import A2A_VERSION, DeliveryEvidence, LogisticsRequest
from refund.fixtures import load_seed


pytestmark = pytest.mark.smoke


def logistics_message(payload: dict) -> SendMessageRequest:
    return SendMessageRequest(
        message=Message(
            role=Role.ROLE_USER,
            message_id=str(uuid4()),
            parts=[Part(data=ParseDict(payload, Value()))],
        )
    )


async def test_a2a_card_task_and_delivery_proof(logistics_url):
    sent_requests = []

    async def record_request(request):
        if request.method == "POST":
            sent_requests.append(
                (request.headers.get("A2A-Version"), json.loads(request.content)["method"])
            )

    async with asyncio.timeout(30):
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=10,
            headers={"A2A-Version": A2A_VERSION},
            event_hooks={"request": [record_request]},
        ) as http:
            card = await A2ACardResolver(http, logistics_url).get_agent_card()
            assert card.name == "Synthetic Logistics Partner"
            assert len(card.supported_interfaces) == 1
            interface = card.supported_interfaces[0]
            assert interface.protocol_version == A2A_VERSION
            assert interface.protocol_binding == "JSONRPC"
            assert interface.url == f"{logistics_url}/a2a/jsonrpc"
            assert [skill.id for skill in card.skills] == ["delivery-evidence"]

            config = ClientConfig(
                streaming=False, supported_protocol_bindings=["JSONRPC"], httpx_client=http
            )
            async with await create_client(card, client_config=config) as client:
                for order_id in ["O001", "O004"]:
                    payload = LogisticsRequest(order_id=order_id).model_dump()
                    chunks = [
                        chunk async for chunk in client.send_message(logistics_message(payload))
                    ]
                    assert len(chunks) == 1 and chunks[0].HasField("task")
                    task = chunks[0].task
                    assert task.id and task.context_id
                    assert task.status.state == TaskState.TASK_STATE_COMPLETED

                    stored = await client.get_task(GetTaskRequest(id=task.id))
                    assert stored.id == task.id
                    assert stored.status.state == TaskState.TASK_STATE_COMPLETED
                    assert len(stored.artifacts) == 1
                    artifact = stored.artifacts[0]
                    assert artifact.name == "delivery-evidence"
                    assert len(artifact.parts) == 1 and artifact.parts[0].HasField("data")
                    evidence = DeliveryEvidence.model_validate(
                        MessageToDict(artifact.parts[0].data)
                    )
                    expected = next(
                        item for item in load_seed().logistics if item.order_id == order_id
                    )
                    assert evidence == expected
                    assert evidence.proof is not None
                    print(
                        f"A2A {A2A_VERSION}: task {task.id}, "
                        f"{evidence.status}, {evidence.proof.proof_id}"
                    )

    assert sent_requests == [
        (A2A_VERSION, "SendMessage"), (A2A_VERSION, "GetTask"),
        (A2A_VERSION, "SendMessage"), (A2A_VERSION, "GetTask"),
    ]


async def test_a2a_denies_inaccessible_and_malformed_requests(logistics_url):
    async with asyncio.timeout(30):
        async with httpx.AsyncClient(
            trust_env=False, timeout=10, headers={"A2A-Version": A2A_VERSION}
        ) as http:
            card = await A2ACardResolver(http, logistics_url).get_agent_card()
            config = ClientConfig(streaming=False, httpx_client=http)
            async with await create_client(card, client_config=config) as client:
                for payload in [
                    {"order_id": "O002"},
                    {"order_id": "DOES-NOT-EXIST"},
                    {"order_id": "O002", "customer_id": "CU002"},
                    {"unexpected": "field"},
                ]:
                    chunks = [
                        chunk async for chunk in client.send_message(logistics_message(payload))
                    ]
                    assert len(chunks) == 1 and chunks[0].HasField("task")
                    task = chunks[0].task
                    assert task.status.state == TaskState.TASK_STATE_FAILED
                    assert not task.artifacts
                    assert task.status.message.parts[0].text == (
                        "Delivery evidence unavailable or not accessible"
                    )


async def test_a2a_rejects_legacy_protocol(logistics_url):
    # This negative test intentionally sends 0.3; successful calls above must use 1.0.
    async with httpx.AsyncClient(trust_env=False, timeout=10) as http:
        response = await http.post(
            f"{logistics_url}/a2a/jsonrpc",
            headers={"A2A-Version": "0.3"},
            json={
                "jsonrpc": "2.0", "id": "wrong-version",
                "method": "GetTask", "params": {"id": "none"},
            },
        )
        body = response.json()
        assert "result" not in body
        assert "version" in body["error"]["message"].lower()
