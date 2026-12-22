import pytest

from refund.fixtures import load_policies, load_seed


@pytest.mark.parametrize(
    "collection, field",
    [("customers", "customer_id"), ("orders", "order_id"),
     ("payments", "payment_id"), ("logistics", "shipment_id")],
)
def test_fixture_ids_are_unique(collection, field):
    records = getattr(load_seed(), collection)
    ids = [getattr(record, field) for record in records]
    assert len(ids) == len(set(ids))


def test_seed_relationships_and_dates():
    seed = load_seed()
    customers = {item.customer_id for item in seed.customers}
    payments = {item.payment_id: item for item in seed.payments}
    shipments = {item.order_id: item for item in seed.logistics}
    assert len(seed.customers) == 4 and len(seed.orders) == 8
    assert len(seed.payments) == len(seed.logistics) == len(seed.orders)
    assert len(shipments) == len(seed.logistics)
    for order in seed.orders:
        assert order.customer_id in customers
        payment = payments[order.payment_id]
        assert payment.order_id == order.order_id
        assert payment.captured_paise == order.paid_paise
        assert payment.status == "captured"
        shipment = shipments[order.order_id]
        assert order.purchased_on <= shipment.promised_on <= seed.as_of
        assert shipment.checked_on == seed.as_of
        if shipment.delivered_on:
            assert order.purchased_on <= shipment.delivered_on <= seed.as_of


def test_policy_sources_and_unique_citations():
    policies = load_policies()
    assert len(policies) == 8
    assert len({doc.document_id for doc in policies}) == len(policies)
    assert {doc.source for doc in policies} == {"refund_policy", "product_faq", "warranty"}
    for doc in policies:
        assert len({clause.clause_id for clause in doc.clauses}) == len(doc.clauses)
        for clause in doc.clauses:
            if clause.refund_window_days is not None:
                assert str(clause.refund_window_days) in clause.text
            if clause.warranty_days is not None:
                assert str(clause.warranty_days) in clause.text


def test_each_seed_order_has_one_applicable_policy_faq_and_warranty():
    policies = load_policies()
    for order in load_seed().orders:
        applicable = [
            doc for doc in policies
            if (doc.region is None or doc.region == order.region)
            and (doc.product_id is None or doc.product_id == order.product_id)
            and doc.effective_from <= order.purchased_on
            and (doc.effective_to is None or order.purchased_on < doc.effective_to)
        ]
        assert sorted(doc.source for doc in applicable) == [
            "product_faq", "refund_policy", "warranty"
        ]
