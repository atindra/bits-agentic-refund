"""Local A2A logistics smoke agent, using a real task and structured artifact."""

import argparse
import os

import uvicorn
from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, Part
from a2a.utils.errors import InvalidParamsError
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
from pydantic import ValidationError
from starlette.applications import Starlette

from refund.contracts import A2A_VERSION, LogisticsRequest
from refund.fixtures import check_demo_customer, get_customer_order, load_seed


class LogisticsExecutor(AgentExecutor):
    def __init__(self, customer_id: str):
        self.seed = load_seed()
        check_demo_customer(self.seed, customer_id)
        self.customer_id = customer_id

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.message is None:
            raise InvalidParamsError(message="A logistics request is required")

        task = new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.start_work()

        try:
            parts = context.message.parts
            if len(parts) != 1 or not parts[0].HasField("data"):
                raise ValueError("Expected one structured logistics request")
            request = LogisticsRequest.model_validate(MessageToDict(parts[0].data))
            get_customer_order(self.seed, self.customer_id, request.order_id)
            evidence = next(
                item for item in self.seed.logistics if item.order_id == request.order_id
            )
        except (ValidationError, ValueError, LookupError, StopIteration):
            message = updater.new_agent_message(
                [Part(text="Delivery evidence unavailable or not accessible")]
            )
            await updater.failed(message=message)
            return

        await updater.add_artifact(
            parts=[Part(data=ParseDict(evidence.model_dump(mode="json"), Value()))],
            name="delivery-evidence",
            last_chunk=True,
        )
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        if not context.task_id or not context.context_id:
            raise InvalidParamsError(message="A task ID and context ID are required")
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def create_app(base_url: str, customer_id: str) -> Starlette:
    card = AgentCard(
        name="Synthetic Logistics Partner",
        description="Reports synthetic delivery status and proof for authorized orders.",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(
                url=f"{base_url}/a2a/jsonrpc",
                protocol_binding="JSONRPC",
                protocol_version=A2A_VERSION,
            )
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["application/json"],
        default_output_modes=["application/json"],
        skills=[
            AgentSkill(
                id="delivery-evidence",
                name="Delivery evidence",
                description="Look up a shipment and return its status and recorded proof.",
                tags=["logistics", "delivery"],
                examples=['{"order_id": "O001"}'],
            )
        ],
    )
    handler = DefaultRequestHandler(
        agent_executor=LogisticsExecutor(customer_id),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    return Starlette(
        routes=[
            *create_agent_card_routes(card),
            *create_jsonrpc_routes(
                handler, rpc_url="/a2a/jsonrpc", enable_v0_3_compat=False
            ),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8003)
    args = parser.parse_args()
    base_url = f"http://127.0.0.1:{args.port}"
    app = create_app(base_url, os.environ["REFUND_CUSTOMER_ID"])
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
