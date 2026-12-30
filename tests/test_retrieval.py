"""Tests for refund.retrieval (step 3, D-034, D-036).

Covers the hard filter, BM25, routing, grading, the one-rewrite limit, abstention,
and retrieval feeding decide() end to end for all eight seed orders.
"""

from datetime import date

import pytest

from refund.contracts import (
    MAX_RETRIEVAL_ROUNDS,
    Complaint,
    DecisionInput,
    RetrievalGrade,
    RetrievalPlan,
)
from refund.fixtures import load_policies, load_seed
from refund.policy import decide
from refund.retrieval import (
    BM25,
    RuleBasedBrain,
    candidate_passages,
    retrieve,
    search,
    tokenize,
)

SEED = load_seed()
POLICIES = load_policies()
AS_OF = date(2026, 12, 21)
ORDERS = {o.order_id: o for o in SEED.orders}
EVIDENCE = {e.order_id: e for e in SEED.logistics}


def complaint(order_id, issue, text, human=False):
    return Complaint(order_id=order_id, text=text, issue=issue, human_requested=human)


def doc_ids(result):
    return [d.document_id for d in result.documents]


# ---------------------------------------------------------------------------
# Hard filter (R-2)
# ---------------------------------------------------------------------------


def test_hard_filter_keeps_only_region_version_and_product():
    passages = candidate_passages(POLICIES, ORDERS["O001"])  # IN-SOUTH, bought 10 Dec, headphones
    assert {p.document_id for p in passages} == {
        "SOUTH-2026-V2", "HEADPHONES-FAQ", "HEADPHONES-WARRANTY"
    }


def test_hard_filter_uses_purchase_date_for_version():
    passages = candidate_passages(POLICIES, ORDERS["O005"])  # bought 25 Nov
    assert "SOUTH-2026-V1" in {p.document_id for p in passages}
    assert "SOUTH-2026-V2" not in {p.document_id for p in passages}


def test_wrong_region_can_never_be_retrieved_even_if_query_names_it():
    c = complaint("O001", "damaged", "NORTH-2026-V2 says 10 days, damaged goods refund")
    result = retrieve(c, ORDERS["O001"], POLICIES)
    hit_docs = {h["document_id"] for r in result.trace() for h in r["hits"]}
    assert all(d.startswith(("SOUTH-2026-V2", "HEADPHONES")) for d in hit_docs)


# ---------------------------------------------------------------------------
# BM25 (R-3)
# ---------------------------------------------------------------------------


def test_tokenize_lowercases_and_drops_common_words():
    assert tokenize("The Parcel was LOST in 2026!") == ["parcel", "lost", "2026"]


def test_bm25_ranks_matching_passage_first_and_ignores_no_overlap():
    bm25 = BM25(["lost shipment refund", "pairing bluetooth headphones", "late delivery"])
    scores = [bm25.score("lost shipment", i) for i in range(3)]
    assert scores[0] > 0 and scores[1] == 0 and scores[2] == 0


def test_search_returns_at_most_k_positive_hits():
    passages = candidate_passages(POLICIES, ORDERS["O001"])
    hits = search(passages, "damaged defective delivery refund shipment", k=3)
    assert 0 < len(hits) <= 3
    assert all(h.score > 0 for h in hits)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


# ---------------------------------------------------------------------------
# Routing and grading (3-a, 3-c)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "issue, sources",
    [
        ("damaged", ["refund_policy"]),
        ("defective", ["refund_policy", "warranty"]),
        ("not_received", ["refund_policy"]),
        ("delayed", ["refund_policy"]),
        ("setup", ["product_faq"]),
        ("unknown", ["refund_policy", "product_faq", "warranty"]),
    ],
)
def test_routing_by_issue(issue, sources):
    plan = RuleBasedBrain().plan(complaint("O001", issue, "text"), ORDERS["O001"])
    assert plan.sources == sources


def test_grade_insufficient_gives_reason_and_rewrite():
    grade = RuleBasedBrain().grade(
        complaint("O001", "damaged", "broken"),
        RetrievalPlan(sources=["refund_policy"], query="broken"),
        [],
    )
    assert not grade.sufficient
    assert "damage" in grade.reason
    assert grade.rewritten_query.startswith("broken ")


# ---------------------------------------------------------------------------
# The agentic loop (3-d, 3-e, 3-f)
# ---------------------------------------------------------------------------


def test_good_query_is_sufficient_in_one_round():
    c = complaint("O001", "damaged", "The goods arrived damaged, I want a full refund")
    result = retrieve(c, ORDERS["O001"], POLICIES)
    assert result.sufficient and len(result.rounds) == 1
    assert doc_ids(result)[0] == "SOUTH-2026-V2"


def test_weak_query_is_rewritten_once_then_sufficient():
    c = complaint("O001", "damaged", "My headphones arrived broken")
    result = retrieve(c, ORDERS["O001"], POLICIES)
    assert len(result.rounds) == 2
    assert not result.rounds[0].grade.sufficient
    assert result.rounds[1].plan.query.startswith("My headphones arrived broken ")
    assert result.sufficient


class NeverSatisfied:
    """A brain that always asks for another rewrite, to prove the loop is bounded."""

    def __init__(self):
        self.grades = 0

    def plan(self, complaint, order):
        return RetrievalPlan(sources=["refund_policy"], query=complaint.text)

    def grade(self, complaint, plan, hits):
        self.grades += 1
        return RetrievalGrade(sufficient=False, reason="never enough", rewritten_query="again")


def test_loop_stops_at_max_rounds_and_abstains():
    brain = NeverSatisfied()
    c = complaint("O001", "damaged", "damaged")
    result = retrieve(c, ORDERS["O001"], POLICIES, brain=brain)
    assert brain.grades == MAX_RETRIEVAL_ROUNDS == 2
    assert not result.sufficient
    assert result.documents == []
    assert "2 round(s)" in result.abstention_reason


def test_abstention_makes_decide_escalate():
    c = complaint("O001", "damaged", "damaged")
    result = retrieve(c, ORDERS["O001"], POLICIES, brain=NeverSatisfied())
    decision = decide(DecisionInput(
        order=ORDERS["O001"], complaint=c, policy_documents=result.documents,
        evidence=EVIDENCE["O001"], evaluation_date=AS_OF))
    assert decision.action == "escalate" and decision.amount_paise == 0


@pytest.mark.parametrize(
    "rewritten_query, expected_rounds",
    [(None, 1), ("zzzxxyy", MAX_RETRIEVAL_ROUNDS)],
)
def test_empty_hits_override_sufficient_grade_and_escalate(
    rewritten_query, expected_rounds
):
    class IncorrectlySatisfied(RuleBasedBrain):
        def grade(self, complaint, plan, hits):
            assert hits == []
            return RetrievalGrade(
                sufficient=True,
                reason="Incorrectly claims sufficient evidence.",
                rewritten_query=rewritten_query,
            )

    c = complaint("O001", "damaged", "zzzxxyy")
    result = retrieve(c, ORDERS["O001"], POLICIES, brain=IncorrectlySatisfied())
    assert len(result.rounds) == expected_rounds
    assert all(not r.hits and r.grade.sufficient for r in result.rounds)
    assert not result.sufficient
    assert result.documents == []
    assert result.abstention_reason

    decision = decide(DecisionInput(
        order=ORDERS["O001"], complaint=c, policy_documents=result.documents,
        evidence=EVIDENCE["O001"], evaluation_date=AS_OF))
    assert decision.action == "escalate" and decision.amount_paise == 0
    assert decision.abstention_reason


def test_trace_records_every_round_without_document_text():
    c = complaint("O001", "damaged", "My headphones arrived broken")
    trace = retrieve(c, ORDERS["O001"], POLICIES).trace()
    assert [r["round"] for r in trace] == [1, 2]
    assert set(trace[0]) == {"round", "sources", "query", "hits", "sufficient", "reason"}


def test_defective_retrieves_both_policy_and_warranty():
    c = complaint("O007", "defective", "Left earcup stopped working, looks like a defect")
    result = retrieve(c, ORDERS["O007"], POLICIES)
    assert {"SOUTH-2026-V1", "HEADPHONES-WARRANTY"} <= set(doc_ids(result))


def test_setup_result_includes_governing_policy_and_faq():
    c = complaint("O001", "setup", "How do I pair these with my phone via bluetooth?")
    result = retrieve(c, ORDERS["O001"], POLICIES)
    assert doc_ids(result) == ["SOUTH-2026-V2", "HEADPHONES-FAQ"]


# ---------------------------------------------------------------------------
# End to end: realistic complaint text -> retrieve() -> decide()
# Same expected outcomes as docs/decision_table.md Part D.
# ---------------------------------------------------------------------------

END_TO_END = [
    ("O001", "damaged", "My headphones arrived broken", "refund", 120_000),
    ("O002", "damaged", "Item was damaged on delivery", "refund", 200_000),
    ("O003", "damaged", "Headphones are damaged", "escalate", 0),
    ("O004", "not_received", "My parcel never arrived", "refund", 89_900),
    ("O005", "damaged", "Box was crushed and the headphones are damaged", "reject", 0),
    ("O006", "not_received", "Still waiting for my cable, it is very late", "refund", 59_900),
    ("O007", "defective", "Left earcup stopped working, looks like a defect", "reject", 0),
    ("O008", "not_received", "I never received the cable", "escalate", 0),
]


@pytest.mark.parametrize("order_id, issue, text, action, amount", END_TO_END,
                         ids=[c[0] for c in END_TO_END])
def test_retrieval_then_decide(order_id, issue, text, action, amount):
    c = complaint(order_id, issue, text)
    result = retrieve(c, ORDERS[order_id], POLICIES)
    assert result.sufficient
    decision = decide(DecisionInput(
        order=ORDERS[order_id], complaint=c, policy_documents=result.documents,
        evidence=EVIDENCE[order_id], evaluation_date=AS_OF))
    assert (decision.action, decision.amount_paise) == (action, amount), decision.reason
