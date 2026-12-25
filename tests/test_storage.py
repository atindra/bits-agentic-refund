"""Safety properties use real SQLite files, independent connections and processes."""

import multiprocessing
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from refund.contracts import Approval, AuditEvent, Complaint, DecisionInput
from refund.fixtures import load_policies, load_seed
from refund.policy import decide
from refund.storage import RefundError, SQLiteStorage


def store_decision(storage, order_id="O001", *, human=False, text="Damaged item", issue="damaged"):
    seed = load_seed()
    inputs = DecisionInput(
        order=next(o for o in seed.orders if o.order_id == order_id),
        complaint=Complaint(order_id=order_id, text=text, issue=issue, human_requested=human),
        policy_documents=load_policies(),
        evidence=next(e for e in seed.logistics if e.order_id == order_id),
        evaluation_date=seed.as_of,
    )
    decision = decide(inputs)
    storage.save_decision(inputs, decision)
    return inputs, decision


def execute(storage, decision, customer=None):
    return storage.refund_once(decision.decision_id,
                               customer_id=customer or decision.customer_id, run_id="test-run")


def ledger(path):
    with sqlite3.connect(path) as db:
        refunds = db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
        balance = db.execute("SELECT refunded_paise FROM payments WHERE payment_id='PAY001'").fetchone()[0]
        audits = db.execute("SELECT snapshot FROM audit_events").fetchall()
    return refunds, balance, [AuditEvent.model_validate_json(row[0]) for row in audits]


@pytest.fixture
def storage(tmp_path):
    return SQLiteStorage(tmp_path / "refunds.sqlite3")


def test_success_replay_new_decision_restart_and_lost_response(storage):
    _, decision = store_decision(storage)
    first = execute(storage, decision)  # Imagine the committed response was lost.
    assert first.amount_paise == 120_000 and not first.replayed
    replay = execute(storage, decision)
    assert replay.refund_id == first.refund_id and replay.replayed
    restarted = SQLiteStorage(storage.path)
    _, changed = store_decision(restarted, text="Retry with a different complaint")
    assert changed.decision_id != decision.decision_id
    assert execute(restarted, changed) == replay
    count, balance, audits = ledger(storage.path)
    assert (count, balance) == (1, 120_000)
    assert [a.outcome for a in audits] == ["created", "replayed", "replayed"]


def test_process_exits_after_commit_without_delivering_response(storage):
    _, decision = store_decision(storage)
    process = subprocess.run(
        [sys.executable, "-c", """
import os, sys
from refund.storage import SQLiteStorage
SQLiteStorage(sys.argv[1]).refund_once(
    sys.argv[2], customer_id='CU001', run_id='lost-response')
os._exit(0)  # The commit happened, but no receipt reaches the caller.
""", str(storage.path), decision.decision_id],
        capture_output=True, text=True, timeout=20, check=True,
    )
    assert process.stdout == ""
    restarted = SQLiteStorage(storage.path)
    replay = execute(restarted, decision)
    assert replay.replayed
    count, balance, audits = ledger(storage.path)
    assert (count, balance) == (1, 120_000)
    assert [a.outcome for a in audits] == ["created", "replayed"]
    assert audits[0].detail == replay.refund_id


def _process_refund(path, decision_id, barrier, results):
    storage = SQLiteStorage(path)
    barrier.wait(timeout=15)
    try:
        receipt = storage.refund_once(decision_id, customer_id="CU001", run_id="process")
        results.put((receipt.refund_id, receipt.replayed))
    except Exception as error:
        results.put(str(error))


def test_concurrent_processes_different_decisions(storage):
    _, first = store_decision(storage)
    _, second = store_decision(storage, text="Another request")
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(2), context.Queue()
    processes = [context.Process(target=_process_refund,
                                args=(storage.path, d.decision_id, barrier, results))
                 for d in (first, second)]
    try:
        for process in processes:
            process.start()
        answers = [results.get(timeout=20) for _ in processes]
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
        assert all(isinstance(answer, tuple) for answer in answers), answers
        assert answers[0][0] == answers[1][0]
        assert sorted(answer[1] for answer in answers) == [False, True]
        assert ledger(storage.path)[:2] == (1, 120_000)
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
        results.close()


def test_concurrent_threads(storage):
    _, decision = store_decision(storage)
    with ThreadPoolExecutor(max_workers=8) as pool:
        receipts = list(pool.map(lambda _: execute(storage, decision), range(8)))
    assert len({r.refund_id for r in receipts}) == 1
    assert sum(not r.replayed for r in receipts) == 1


def test_failure_before_commit_rolls_back_every_write(storage, monkeypatch):
    _, decision = store_decision(storage)
    original = storage._audit
    def fail(db, event):
        original(db, event)
        raise sqlite3.OperationalError("simulated failure before commit")
    monkeypatch.setattr(storage, "_audit", fail)
    with pytest.raises(sqlite3.OperationalError):
        execute(storage, decision)
    assert ledger(storage.path) == (0, 0, [])
    monkeypatch.setattr(storage, "_audit", original)
    assert not execute(storage, decision).replayed


@pytest.mark.parametrize("order_id,human,paid", [
    ("O002", False, True), ("O002", True, True),
    ("O003", False, False), ("O003", True, False),
    ("O005", False, False), ("O008", False, False),
])
def test_boundaries_and_non_refunds(storage, order_id, human, paid):
    _, decision = store_decision(storage, order_id, human=human)
    if paid:
        if human:
            storage.save_approval(Approval(decision_id=decision.decision_id,
                                           reviewer_id="staff", approved=True, note="Eligible"))
        assert execute(storage, decision).amount_paise == 200_000
    else:
        with pytest.raises(RefundError):
            execute(storage, decision)
        with pytest.raises(RefundError):
            storage.save_approval(Approval(decision_id=decision.decision_id,
                                           reviewer_id="staff", approved=True, note="Cannot override"))


@pytest.mark.parametrize("approved", [None, False, True])
def test_staff_approval(storage, approved):
    _, decision = store_decision(storage, human=True)
    if approved is not None:
        storage.save_approval(Approval(decision_id=decision.decision_id,
                                       reviewer_id="staff", approved=approved, note="Reviewed"))
    if approved:
        assert not execute(storage, decision).replayed
    else:
        with pytest.raises(RefundError, match="positive staff approval"):
            execute(storage, decision)
        assert ledger(storage.path)[:2] == (0, 0)


def test_approval_cannot_transfer_to_new_decision(storage):
    _, first = store_decision(storage, human=True)
    storage.save_approval(Approval(decision_id=first.decision_id, reviewer_id="staff",
                                   approved=True, note="Reviewed"))
    _, second = store_decision(storage, human=True, text="Changed facts")
    with pytest.raises(RefundError, match="positive staff approval"):
        execute(storage, second)
    execute(storage, first)
    with pytest.raises(RefundError, match="positive staff approval"):
        execute(storage, second)  # Existing receipt must not bypass the new approval gate.


def test_owner_denial_before_and_after_refund(storage):
    _, decision = store_decision(storage)
    for paid in (False, True):
        if paid:
            execute(storage, decision)
        for decision_id in (decision.decision_id, "missing"):
            assert storage.get_decision(decision_id, customer_id="CU002") is None
            assert storage.get_approval(decision_id, customer_id="CU002") is None
            with pytest.raises(RefundError, match="Decision not found or not accessible"):
                storage.refund_once(decision_id, customer_id="CU002", run_id="unauthorized")


@pytest.mark.parametrize("update", [
    {"amount_paise": 1}, {"approval_required": False}, {"citations": []},
    {"amount_paise": 200_001}, {"amount_paise": 0},
])
def test_forged_decision(storage, update):
    inputs, decision = store_decision(storage, human=True)
    forged = decision.model_copy(update=update)
    with pytest.raises((ValidationError, RefundError)):
        storage.save_decision(inputs, forged)
    # Execution must also fail closed if an invalid snapshot already exists on disk.
    with sqlite3.connect(storage.path) as db:
        db.execute("UPDATE decisions SET decision=? WHERE decision_id=?",
                   (forged.model_dump_json(), decision.decision_id))
    with pytest.raises((ValidationError, RefundError)):
        execute(storage, forged)
    assert ledger(storage.path)[:2] == (0, 0)


@pytest.mark.parametrize("change", [
    "UPDATE payments SET status='failed' WHERE payment_id='PAY001'",
    "UPDATE payments SET captured_paise=119999 WHERE payment_id='PAY001'",
    "DELETE FROM payments WHERE payment_id='PAY001'",
])
def test_invalid_captured_payment(storage, change):
    _, decision = store_decision(storage)
    with sqlite3.connect(storage.path) as db:
        db.execute(change)
    with pytest.raises(RefundError):
        execute(storage, decision)


def test_immutable_records_and_audit_roundtrip(storage):
    inputs, decision = store_decision(storage, human=True)
    assert storage.get_decision(decision.decision_id, customer_id="CU001") == (inputs, decision)
    storage.save_decision(inputs, decision)
    with pytest.raises(RefundError, match="Conflicting decision"):
        storage.save_decision(inputs, decision.model_copy(update={"reason": "Changed reason"}))
    approval = Approval(decision_id=decision.decision_id, reviewer_id="staff", approved=False, note="Declined")
    storage.save_approval(approval)
    assert storage.get_approval(decision.decision_id, customer_id="CU001") == approval
    storage.save_approval(approval)
    with pytest.raises(RefundError, match="Conflicting approval"):
        storage.save_approval(approval.model_copy(update={"approved": True}))
    event = AuditEvent(occurred_at=datetime.now(timezone.utc), run_id="workflow",
                       actor_id="staff", event="approval", outcome="declined")
    storage.append_audit(event)
    assert ledger(storage.path)[2] == [event]


def test_mismatched_order_and_decision_references(storage):
    inputs, decision = store_decision(storage)
    with pytest.raises(RefundError, match="references"):
        storage.save_decision(inputs, decision.model_copy(update={"customer_id": "CU002"}))
    changed = inputs.model_copy(update={"order": inputs.order.model_copy(update={"paid_paise": 1})})
    with pytest.raises(RefundError, match="trusted order"):
        storage.save_decision(changed, decision.model_copy(update={"decision_id": "changed"}))


@pytest.mark.parametrize("amount", [0, 1, 199_999, 200_000, 200_001])
def test_full_amount_boundaries_with_trusted_seed(tmp_path, amount):
    seed = load_seed()
    order = seed.orders[0].model_copy(update={"paid_paise": amount})
    payment = seed.payments[0].model_copy(update={"captured_paise": amount})
    seed = seed.model_copy(update={"orders": [order, *seed.orders[1:]],
                                   "payments": [payment, *seed.payments[1:]]})
    storage = SQLiteStorage(tmp_path / "boundaries.sqlite3", seed=seed)
    inputs = DecisionInput(order=order, complaint=Complaint(order_id="O001", text="Damaged", issue="damaged"),
                           policy_documents=load_policies(), evidence=seed.logistics[0],
                           evaluation_date=seed.as_of)
    decision = decide(inputs)
    storage.save_decision(inputs, decision)
    if 0 < amount <= 200_000:
        assert execute(storage, decision).amount_paise == amount
    else:
        with pytest.raises(RefundError):
            execute(storage, decision)
        assert ledger(storage.path)[:2] == (0, 0)


def test_unique_payment_constraint_prevents_second_receipt(storage):
    _, decision = store_decision(storage)
    execute(storage, decision)
    with sqlite3.connect(storage.path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute("INSERT INTO refunds VALUES (?, ?, ?, ?)",
                       ("second-refund", "PAY001", decision.decision_id, 120_000))
    assert ledger(storage.path)[:2] == (1, 120_000)


@pytest.mark.parametrize("declined", [False, True])
@pytest.mark.parametrize("automatic_saved_first", [False, True])
def test_human_review_cannot_be_bypassed_by_rephrasing(storage, declined, automatic_saved_first):
    if automatic_saved_first:
        _, automatic = store_decision(storage, text="Automatically eligible")
    _, human = store_decision(storage, human=True)
    if declined:
        storage.save_approval(Approval(decision_id=human.decision_id, reviewer_id="staff",
                                       approved=False, note="Declined"))
    if not automatic_saved_first:
        _, automatic = store_decision(storage, text="Rephrased without requesting a human")
    restarted = SQLiteStorage(storage.path)
    with pytest.raises(RefundError, match="positively staff-approved"):
        execute(restarted, automatic)
    assert ledger(storage.path)[:2] == (0, 0)
    _, reviewed = store_decision(restarted, human=True, text="New explicit staff review")
    restarted.save_approval(Approval(decision_id=reviewed.decision_id, reviewer_id="staff",
                                     approved=True, note="New evidence reviewed"))
    receipt = execute(restarted, reviewed)
    assert not receipt.replayed
    assert execute(SQLiteStorage(storage.path), reviewed).replayed
    assert ledger(storage.path)[:2] == (1, 120_000)


def test_human_review_gate_does_not_affect_other_payments(storage):
    store_decision(storage, human=True)
    _, other = store_decision(storage, "O004", issue="not_received")
    assert not execute(storage, other).replayed


def test_cross_customer_cannot_access_existing_approval(storage):
    _, decision = store_decision(storage, human=True)
    approval = Approval(decision_id=decision.decision_id, reviewer_id="private-staff",
                         approved=True, note="Private reviewer note")
    storage.save_approval(approval)
    assert storage.get_approval(decision.decision_id, customer_id="CU001") == approval
    assert storage.get_approval(decision.decision_id, customer_id="CU002") is None
    assert storage.get_approval("missing", customer_id="CU002") is None


def test_repeated_saves_after_restart_and_concurrently(storage):
    inputs, decision = store_decision(storage, human=True)
    approval = Approval(decision_id=decision.decision_id, reviewer_id="staff", approved=True, note="Reviewed")
    def save_again(_):
        restarted = SQLiteStorage(storage.path)
        restarted.save_decision(inputs, decision)
        restarted.save_approval(approval)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(save_again, range(4)))
    with sqlite3.connect(storage.path) as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1
    assert storage.get_decision(decision.decision_id, customer_id="CU001") == (inputs, decision)
    assert storage.get_approval(decision.decision_id, customer_id="CU001") == approval


@pytest.mark.parametrize("change", ["decision_id", "inputs"])
def test_stored_deterministic_id_is_checked_on_load_and_payment(storage, change):
    inputs, decision = store_decision(storage)
    if change == "decision_id":
        identifier = "arbitrary-decision-id"
        forged = decision.model_copy(update={"decision_id": identifier})
        with pytest.raises(RefundError, match="ID does not match"):
            storage.save_decision(inputs, forged)
        with sqlite3.connect(storage.path) as db:
            db.execute("UPDATE decisions SET decision_id=?, decision=?",
                       (identifier, forged.model_dump_json()))
    else:
        identifier = decision.decision_id
        changed = inputs.model_copy(update={"complaint": inputs.complaint.model_copy(update={"text": "Changed facts"})})
        with pytest.raises(RefundError, match="ID does not match"):
            storage.save_decision(changed, decision)
        with sqlite3.connect(storage.path) as db:
            db.execute("UPDATE decisions SET inputs=?", (changed.model_dump_json(),))
    with pytest.raises(RefundError, match="ID does not match"):
        storage.get_decision(identifier, customer_id="CU001")
    with pytest.raises(RefundError, match="ID does not match"):
        storage.refund_once(identifier, customer_id="CU001", run_id="forged")
    with pytest.raises(RefundError, match="ID does not match"):
        storage.save_approval(Approval(decision_id=identifier, reviewer_id="staff",
                                       approved=True, note="Cannot approve mismatched inputs"))
    assert storage.get_decision(identifier, customer_id="CU002") is None
    assert ledger(storage.path)[:2] == (0, 0)


def test_conflicting_input_snapshot_with_same_deterministic_id(storage):
    inputs, decision = store_decision(storage)
    # Engine IDs normalize document ordering; stored snapshots remain immutable.
    reordered = inputs.model_copy(update={"policy_documents": list(reversed(inputs.policy_documents))})
    assert decide(reordered).decision_id == decision.decision_id
    with pytest.raises(RefundError, match="Conflicting decision"):
        storage.save_decision(reordered, decision)


@pytest.mark.parametrize("update", [{"approved": False}, {"reviewer_id": "other-staff"}, {"note": "Changed note"}])
def test_conflicting_approval_snapshot_is_rejected_without_overwriting(storage, update):
    _, decision = store_decision(storage, human=True)
    approval = Approval(decision_id=decision.decision_id, reviewer_id="staff", approved=True, note="Reviewed")
    storage.save_approval(approval)
    with pytest.raises(RefundError, match="Conflicting approval"):
        storage.save_approval(approval.model_copy(update=update))
    assert storage.get_approval(decision.decision_id, customer_id="CU001") == approval


def test_process_termination_before_commit_rolls_back(storage):
    _, decision = store_decision(storage)
    process = subprocess.run(
        [sys.executable, "-c", """
import os, sys
from refund.storage import SQLiteStorage
storage = SQLiteStorage(sys.argv[1])
original = storage._audit
def terminate_before_commit(db, event):
    original(db, event)
    os._exit(23)  # Receipt, balance and audit were written but not committed.
storage._audit = terminate_before_commit
storage.refund_once(sys.argv[2], customer_id='CU001', run_id='terminated')
""", str(storage.path), decision.decision_id],
        capture_output=True, text=True, timeout=20,
    )
    assert process.returncode == 23, process.stderr
    restarted = SQLiteStorage(storage.path)
    assert ledger(storage.path) == (0, 0, [])
    assert not execute(restarted, decision).replayed
    assert ledger(storage.path)[:2] == (1, 120_000)


@pytest.mark.parametrize("subset", ["documents", "clauses", "reordered"])
def test_trusted_retrieval_subsets_can_pay_and_replay(storage, subset):
    inputs, _ = store_decision(storage)
    policy = next(doc for doc in inputs.policy_documents if doc.document_id == "SOUTH-2026-V2")
    if subset == "documents":
        documents = [policy]
    elif subset == "clauses":
        documents = [policy.model_copy(update={"clauses": [policy.clauses[0]]})]
    else:
        documents = [doc.model_copy(update={"clauses": list(reversed(doc.clauses))})
                     for doc in reversed(inputs.policy_documents)]
    inputs = inputs.model_copy(update={"policy_documents": documents})
    decision = decide(inputs)
    assert decision.action == "refund"
    storage.save_decision(inputs, decision)
    first = execute(storage, decision)
    restarted = SQLiteStorage(storage.path)
    assert restarted.get_decision(decision.decision_id, customer_id="CU001") == (inputs, decision)
    replay = execute(restarted, decision)
    assert replay.replayed and replay.refund_id == first.refund_id


@pytest.mark.parametrize("missing", ["documents", "damage_clause", "evidence"])
def test_missing_sources_still_abstain_without_being_filled(storage, missing):
    inputs, _ = store_decision(storage)
    if missing == "documents":
        inputs = inputs.model_copy(update={"policy_documents": []})
    elif missing == "damage_clause":
        policy = next(doc for doc in inputs.policy_documents if doc.document_id == "SOUTH-2026-V2")
        inputs = inputs.model_copy(update={"policy_documents": [policy.model_copy(
            update={"clauses": [clause for clause in policy.clauses if clause.clause_id != "damage"]})]})
    else:
        inputs = inputs.model_copy(update={"evidence": None})
    decision = decide(inputs)
    assert decision.action == "escalate" and decision.abstention_reason
    storage.save_decision(inputs, decision)
    with pytest.raises(RefundError):
        execute(storage, decision)
    assert ledger(storage.path) == (0, 0, [])


@pytest.mark.parametrize("update", [
    {"document_id": "invented-policy"}, {"source": "warranty"},
    {"title": "Forged title"}, {"region": "IN-NORTH"}, {"product_id": "USB-CABLE"},
    {"effective_from": date(2025, 1, 1)}, {"effective_to": date(2027, 1, 1)},
    {"refund_window_days": 365}, {"text": "A forged policy clause"},
    {"clause_id": "invented-clause"}, {"remedy": "guidance"},
    {"foreign_clause": True},
])
def test_forged_policy_rejected_on_save_and_payment(storage, update):
    inputs, _ = store_decision(storage, "O005")
    policy = next(doc for doc in inputs.policy_documents if doc.document_id == "SOUTH-2026-V1")
    if "foreign_clause" in update:
        foreign = next(doc for doc in inputs.policy_documents if doc.document_id == "SOUTH-2026-V2")
        policy = policy.model_copy(update={"clauses": [foreign.clauses[0]]})
    elif set(update) & {"refund_window_days", "text", "clause_id", "remedy"}:
        policy = policy.model_copy(update={"clauses": [policy.clauses[0].model_copy(update=update)]})
    else:
        policy = policy.model_copy(update=update)
    inputs = inputs.model_copy(update={"policy_documents": [policy]})
    decision = decide(inputs)
    if "refund_window_days" in update:
        assert decision.action == "refund"  # A forged window changes a real rejection into eligibility.
    with pytest.raises(RefundError, match="trusted documents"):
        storage.save_decision(inputs, decision)
    with sqlite3.connect(storage.path) as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        # Simulate a snapshot saved before source validation, with a valid ID/output.
        db.execute("INSERT INTO decisions VALUES (?, ?, ?, ?)",
                   (decision.decision_id, inputs.order.order_id,
                    inputs.model_dump_json(), decision.model_dump_json()))
    with pytest.raises(RefundError, match="trusted documents"):
        execute(SQLiteStorage(storage.path), decision)
    assert ledger(storage.path) == (0, 0, [])


@pytest.mark.parametrize("change", ["delivery_date", "promised_date", "checked_date", "shipment", "proof", "lost"])
@pytest.mark.parametrize("paid", [False, True])
def test_forged_evidence_rejected_on_save_payment_and_replay(storage, change, paid):
    inputs, original = store_decision(storage)
    if paid:
        execute(storage, original)
    before = ledger(storage.path)
    evidence = inputs.evidence
    updates = {
        "delivery_date": {"delivered_on": date(2026, 12, 20)},
        "promised_date": {"promised_on": date(2026, 12, 1)},
        "checked_date": {"checked_on": date(2026, 12, 20)},
        "shipment": {"shipment_id": "invented-shipment"},
        "proof": {"proof": evidence.proof.model_copy(update={"proof_id": "invented-proof"})},
        "lost": {"status": "lost", "delivered_on": None},
    }
    inputs = inputs.model_copy(update={"evidence": evidence.model_copy(update=updates[change])})
    if change == "lost":
        inputs = inputs.model_copy(update={"complaint": inputs.complaint.model_copy(update={"issue": "not_received"})})
    decision = decide(inputs)
    assert decision.action == "refund"
    with pytest.raises(RefundError, match="trusted logistics"):
        storage.save_decision(inputs, decision)
    with sqlite3.connect(storage.path) as db:
        db.execute("INSERT INTO decisions VALUES (?, ?, ?, ?)",
                   (decision.decision_id, inputs.order.order_id,
                    inputs.model_dump_json(), decision.model_dump_json()))
    with pytest.raises(RefundError, match="trusted logistics"):
        execute(SQLiteStorage(storage.path), decision)
    assert ledger(storage.path) == before


def test_evidence_requires_a_matching_trusted_seed_record(tmp_path):
    seed = load_seed()
    inputs = DecisionInput(order=seed.orders[0],
                           complaint=Complaint(order_id="O001", text="Damaged", issue="damaged"),
                           policy_documents=load_policies(), evidence=seed.logistics[0],
                           evaluation_date=seed.as_of)
    missing = SQLiteStorage(tmp_path / "missing.sqlite3", seed=seed.model_copy(update={"logistics": []}))
    with pytest.raises(RefundError, match="trusted logistics"):
        missing.save_decision(inputs, decide(inputs))
    assert ledger(missing.path) == (0, 0, [])
    # The existing trusted seed override remains usable by the host and tests.
    evidence = seed.logistics[0].model_copy(update={"checked_on": date(2026, 12, 20)})
    custom = SQLiteStorage(tmp_path / "custom.sqlite3", seed=seed.model_copy(
        update={"logistics": [evidence, *seed.logistics[1:]]}))
    inputs = inputs.model_copy(update={"evidence": evidence})
    decision = decide(inputs)
    custom.save_decision(inputs, decision)
    assert not execute(custom, decision).replayed
