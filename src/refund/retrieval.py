"""Agentic retrieval over policy clauses (step 3 of the Policy and workflow workstream).

Design: decision log D-034 and D-036.

    complaint -> plan (route sources, query) -> BM25 over hard-filtered clauses
              -> grade -> sufficient? yes: hand documents to decide()
                                       no:  rewrite query, search again (at most once)
              -> still insufficient: abstain (no documents, so decide() escalates)

The "brain" that plans and grades is an interface. RuleBasedBrain (this file) is the
mock mode; an LLM-backed brain plugs in at step 4 without changing retrieve().
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal, Protocol

from refund.contracts import (
    MAX_RETRIEVAL_ROUNDS,
    Complaint,
    Order,
    PolicyDocument,
    RetrievalGrade,
    RetrievalPlan,
)
from refund.policy import applicable_refund_policies, in_force

Source = Literal["refund_policy", "product_faq", "warranty"]
TOP_K = 3


# ---------------------------------------------------------------------------
# Passages: one clause = one search result (R-1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Passage:
    document: PolicyDocument
    clause_id: str
    text: str

    @property
    def document_id(self) -> str:
        return self.document.document_id

    @property
    def source(self) -> Source:
        return self.document.source


@dataclass(frozen=True)
class Hit:
    passage: Passage
    score: float


def candidate_passages(documents: list[PolicyDocument], order: Order) -> list[Passage]:
    """Hard filter BEFORE searching (R-2).

    Keeps only the order's region and the policy version in force on the purchase
    date, plus FAQ and warranty documents for the order's product. A wrong-region or
    outdated clause can never be retrieved, whatever the query says.
    """
    allowed = list(applicable_refund_policies(documents, order))
    allowed += [
        doc
        for doc in documents
        if doc.source in ("product_faq", "warranty")
        and doc.product_id == order.product_id
        and in_force(doc, order.purchased_on)
    ]
    return [
        Passage(document=doc, clause_id=clause.clause_id, text=clause.text)
        for doc in allowed
        for clause in doc.clauses
    ]


# ---------------------------------------------------------------------------
# BM25, written out so every step can be explained (R-3)
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    "a an and are as at be by for from has i in is it its me my of on or the this to "
    "was were will with not no do does did".split()
)


def tokenize(text: str) -> list[str]:
    """Lower-case words and numbers, without very common words."""
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _STOPWORDS]


class BM25:
    """Okapi BM25 ranking.

    score(q, d) = sum over query terms t of
        idf(t) * tf(t, d) * (k1 + 1) / (tf(t, d) + k1 * (1 - b + b * |d| / avgdl))
    idf(t) = ln(1 + (N - n(t) + 0.5) / (n(t) + 0.5))

    tf: how often t occurs in passage d; n(t): how many passages contain t;
    N: number of passages; |d| / avgdl: passage length relative to the average.
    k1 limits how much repeating a word helps; b controls the length penalty.
    """

    def __init__(self, texts: list[str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(text)) for text in texts]
        self.lengths = [sum(doc.values()) for doc in self.docs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0.0
        n = len(self.docs)
        df = Counter(term for doc in self.docs for term in doc)
        self.idf = {t: math.log(1 + (n - df_t + 0.5) / (df_t + 0.5)) for t, df_t in df.items()}

    def score(self, query: str, index: int) -> float:
        doc, length = self.docs[index], self.lengths[index]
        total = 0.0
        for term in tokenize(query):
            tf = doc.get(term, 0)
            if tf == 0:
                continue
            norm = 1 - self.b + self.b * (length / self.avgdl if self.avgdl else 0.0)
            total += self.idf[term] * tf * (self.k1 + 1) / (tf + self.k1 * norm)
        return total


def search(passages: list[Passage], query: str, k: int = TOP_K) -> list[Hit]:
    """Top-k passages with a positive score (no word overlap means no result)."""
    if not passages:
        return []
    bm25 = BM25([p.text for p in passages])
    scored = [Hit(p, bm25.score(query, i)) for i, p in enumerate(passages)]
    scored = [hit for hit in scored if hit.score > 0]
    # Stable tie-break by document and clause ID keeps results deterministic.
    scored.sort(key=lambda h: (-h.score, h.passage.document_id, h.passage.clause_id))
    return scored[:k]


# ---------------------------------------------------------------------------
# The brain: plan (route + query) and grade (+ rewrite). Rule-based = mock mode (R-4)
# ---------------------------------------------------------------------------


class RetrievalBrain(Protocol):
    def plan(self, complaint: Complaint, order: Order) -> RetrievalPlan: ...

    def grade(
        self, complaint: Complaint, plan: RetrievalPlan, hits: list[Hit]
    ) -> RetrievalGrade: ...


# 3-a: which sources to search for each issue type.
ROUTES: dict[str, list[Source]] = {
    "damaged": ["refund_policy"],
    "defective": ["refund_policy", "warranty"],
    "not_received": ["refund_policy"],
    "delayed": ["refund_policy"],
    "setup": ["product_faq"],
    "other": ["refund_policy", "product_faq", "warranty"],
    "unknown": ["refund_policy", "product_faq", "warranty"],
}

# 3-c: what the top-k results must contain to count as sufficient.
# Each inner set is "at least one of these (source, clause_id)"; all inner sets must match.
# A clause_id of None means "any clause from that source".
REQUIRED: dict[str, list[set[tuple[Source, str | None]]]] = {
    "damaged": [{("refund_policy", "damage")}],
    "defective": [{("refund_policy", "damage")}, {("warranty", "coverage")}],
    "not_received": [
        {("refund_policy", "lost"), ("refund_policy", "late"), ("refund_policy", "dispute")}
    ],
    "delayed": [{("refund_policy", "late")}],
    "setup": [{("product_faq", None)}],
    "other": [],
    "unknown": [],
}

# 3-d: words added to the query for the single rewrite, taken from the policy vocabulary.
EXPANSIONS: dict[str, str] = {
    "damaged": "damaged defective goods full refund reported calendar days after delivery",
    "defective": "damaged defective goods refund reported after delivery "
    "manufacturing defects covered warranty repair replacement",
    "not_received": "carrier confirmed lost shipment undelivered promised delivery date "
    "disputed delivery missing proof",
    "delayed": "undelivered shipment more than calendar days past promised delivery date",
    "setup": "setup pairing bluetooth compatibility charging video question guidance",
    "other": "refund policy",
    "unknown": "refund policy",
}


class RuleBasedBrain:
    """Deterministic planner and grader. Used in tests and as LLM_PROVIDER=mock."""

    def plan(self, complaint: Complaint, order: Order) -> RetrievalPlan:
        return RetrievalPlan(sources=ROUTES[complaint.issue], query=complaint.text)

    def grade(
        self, complaint: Complaint, plan: RetrievalPlan, hits: list[Hit]
    ) -> RetrievalGrade:
        found = {(h.passage.source, h.passage.clause_id) for h in hits}
        found_sources = {h.passage.source for h in hits}
        missing = []
        for any_of in REQUIRED[complaint.issue]:
            ok = any(
                (source in found_sources) if clause is None else ((source, clause) in found)
                for source, clause in any_of
            )
            if not ok:
                missing.append(" or ".join(f"{s}/{c or 'any'}" for s, c in sorted(any_of, key=str)))
        if complaint.issue in ("other", "unknown") and not hits:
            missing.append("any clause")
        if not missing:
            return RetrievalGrade(sufficient=True, reason="Required clauses found.")
        return RetrievalGrade(
            sufficient=False,
            reason="Missing: " + "; ".join(missing),
            rewritten_query=f"{plan.query} {EXPANSIONS[complaint.issue]}",
        )


# ---------------------------------------------------------------------------
# The agentic loop
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievalRound:
    number: int
    plan: RetrievalPlan
    hits: tuple[Hit, ...]
    grade: RetrievalGrade


@dataclass(frozen=True)
class RetrievalResult:
    documents: list[PolicyDocument]
    rounds: list[RetrievalRound]
    abstention_reason: str | None = None

    @property
    def sufficient(self) -> bool:
        return self.abstention_reason is None

    def trace(self) -> list[dict]:
        """A short, audit-friendly record of each round (3-f): IDs and scores, no proof data."""
        return [
            {
                "round": r.number,
                "sources": list(r.plan.sources),
                "query": r.plan.query,
                "hits": [
                    {"document_id": h.passage.document_id, "clause_id": h.passage.clause_id,
                     "score": round(h.score, 3)}
                    for h in r.hits
                ],
                "sufficient": r.grade.sufficient,
                "reason": r.grade.reason,
            }
            for r in self.rounds
        ]


def retrieve(
    complaint: Complaint,
    order: Order,
    documents: list[PolicyDocument],
    brain: RetrievalBrain | None = None,
    k: int = TOP_K,
) -> RetrievalResult:
    """Plan, search, grade and rewrite at most once (MAX_RETRIEVAL_ROUNDS = 2).

    On success the result holds the governing refund policy (selected by metadata, R-2)
    plus every document with a retrieved clause. On failure it holds no documents and an
    abstention reason, so decide() escalates rather than guessing (3-e).
    """
    brain = brain or RuleBasedBrain()
    candidates = candidate_passages(documents, order)
    plan = brain.plan(complaint, order)
    rounds: list[RetrievalRound] = []

    for number in range(1, MAX_RETRIEVAL_ROUNDS + 1):
        pool = [p for p in candidates if p.source in plan.sources]
        hits = search(pool, plan.query, k)
        grade = brain.grade(complaint, plan, hits)
        rounds.append(RetrievalRound(number, plan, tuple(hits), grade))
        if hits and grade.sufficient:
            return RetrievalResult(_result_documents(documents, order, hits), rounds)
        if number == MAX_RETRIEVAL_ROUNDS or not grade.rewritten_query:
            break
        plan = RetrievalPlan(sources=plan.sources, query=grade.rewritten_query)

    return RetrievalResult(
        documents=[],
        rounds=rounds,
        abstention_reason=(
            f"Retrieval was not sufficient after {len(rounds)} round(s): "
            f"{rounds[-1].grade.reason}"
        ),
    )


def _result_documents(
    documents: list[PolicyDocument], order: Order, hits: list[Hit]
) -> list[PolicyDocument]:
    """Governing refund policy first, then other documents in ranking order, no duplicates."""
    result: list[PolicyDocument] = []
    for doc in applicable_refund_policies(documents, order) + [h.passage.document for h in hits]:
        if all(doc.document_id != kept.document_id for kept in result):
            result.append(doc)
    return result
