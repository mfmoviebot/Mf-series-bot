"""Firebase-backed payment submissions and administrative review."""
from datetime import datetime, timezone
import re

from database.firebase import FirebaseStore

store = FirebaseStore()
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def _id(value):
    result = str(value)
    if not _SAFE_ID.fullmatch(result):
        raise ValueError("ID must contain only letters, digits, '_' or '-' (max 128)")
    return result


async def submit_payment(transaction_id, user_id, *, amount, currency, proof=None, plan_id=None):
    """Create a pending payment once; repeated transaction IDs are rejected."""
    tid, uid = _id(transaction_id), _id(user_id)
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        raise ValueError("amount must be a positive number")
    if not isinstance(currency, str) or not currency.strip():
        raise ValueError("currency is required")
    record = {"transaction_id": tid, "user_id": uid, "amount": amount, "currency": currency.strip().upper(), "status": "pending", "submitted_at": utcnow()}
    if plan_id is not None:
        record["plan_id"] = _id(plan_id)
    if proof is not None:
        if not isinstance(proof, str) or len(proof) > 2048:
            raise ValueError("proof must be text of at most 2048 characters")
        record["proof"] = proof
    created = False
    def create(current):
        nonlocal created
        created = current is None
        if current is not None:
            return current
        return record
    result = await store.transaction(f"payments/{tid}", create)
    if not created:
        raise ValueError("transaction ID has already been submitted")
    return result


async def get_payment(transaction_id):
    return await store.get(f"payments/{_id(transaction_id)}")


async def review_payment(transaction_id, *, approved, reviewed_by, note=None):
    """Atomically approve/reject a pending payment; repeated review is rejected.

    Approval records a decision only. The caller must separately invoke the
    explicit premium.activate_subscription admin path to activate access.
    """
    tid, admin_id = _id(transaction_id), _id(reviewed_by)
    if not isinstance(approved, bool):
        raise ValueError("approved must be a boolean")
    if note is not None and (not isinstance(note, str) or len(note) > 2048):
        raise ValueError("note must be text of at most 2048 characters")
    now = utcnow()
    decision = "approved" if approved else "rejected"
    def apply(current):
        if not isinstance(current, dict):
            return current
        if current.get("status") != "pending":
            return current
        current = dict(current)
        current.update({"status": decision, "reviewed_by": admin_id, "reviewed_at": now})
        if note is not None:
            current["review_note"] = note
        return current
    updated = await store.transaction(f"payments/{tid}", apply)
    if not isinstance(updated, dict):
        raise ValueError("payment does not exist")
    if updated.get("status") != decision or updated.get("reviewed_by") != admin_id:
        raise ValueError("payment is no longer pending")
    return updated


async def list_payments(*, status=None):
    """Return payment records keyed by transaction ID, optionally filtered."""
    if status is not None and status not in {"pending", "approved", "rejected"}:
        raise ValueError("invalid payment status")
    records = await store.get("payments") or {}
    if not isinstance(records, dict):
        return {}
    return {key: value for key, value in records.items() if isinstance(value, dict) and (status is None or value.get("status") == status)}
