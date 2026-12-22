"""Read the small, synthetic fixture files checked into this repository."""

from pathlib import Path

from pydantic import TypeAdapter

from refund.contracts import Order, PolicyDocument, SeedData


DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def load_seed() -> SeedData:
    return SeedData.model_validate_json((DATA_DIR / "seed.json").read_text())


def load_policies() -> list[PolicyDocument]:
    return TypeAdapter(list[PolicyDocument]).validate_json(
        (DATA_DIR / "policies.json").read_text()
    )


def get_customer_order(seed: SeedData, customer_id: str, order_id: str) -> Order:
    for order in seed.orders:
        if order.order_id == order_id and order.customer_id == customer_id:
            return order
    # Do not distinguish a missing order from somebody else's order.
    raise LookupError("Order not found or not accessible")


def check_demo_customer(seed: SeedData, customer_id: str) -> None:
    if not any(customer.customer_id == customer_id for customer in seed.customers):
        raise ValueError("A known demo customer must be set by the local host")
