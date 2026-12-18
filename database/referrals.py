"""Firebase-backed referral attribution with one-time, atomic assignment."""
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


async def attribute_referral(referrer_id, referred_user_id):
    """Attribute a new referred user exactly once and increment referrer count.

    Returns the attribution record. Raises ValueError for self-referral or when
    the referred user already has an attribution. The per-user transaction
    prevents duplicate/concurrent claims; the referrer count is independently
    updated using a transaction to avoid lost increments.
    """
    referrer, referred = _id(referrer_id), _id(referred_user_id)
    if referrer == referred:
        raise ValueError("self-referrals are not allowed")
    record = {"referrer_id": referrer, "referred_user_id": referred, "created_at": utcnow()}
    created = False
    def claim(current):
        nonlocal created
        created = current is None
        if current is not None:
            return current
        return record
    result = await store.transaction(f"referrals/by_referred/{referred}", claim)
    if not created:
        raise ValueError("referred user already has a referral attribution")
    def increment(current):
        if current is None:
            return {"referrer_id": referrer, "count": 1, "updated_at": utcnow()}
        current = dict(current)
        current["referrer_id"] = referrer
        current["count"] = int(current.get("count", 0)) + 1
        current["updated_at"] = utcnow()
        return current
    try:
        await store.transaction(f"referrals/by_referrer/{referrer}", increment)
    except Exception:
        # Do not leave an attribution claiming success without its aggregate.
        def rollback(current):
            if isinstance(current, dict) and current.get("referrer_id") == referrer:
                return None
            return current
        await store.transaction(f"referrals/by_referred/{referred}", rollback)
        raise
    return result


async def get_referrer(referred_user_id):
    """Return attribution for a referred user, if present."""
    return await store.get(f"referrals/by_referred/{_id(referred_user_id)}")


async def get_referral_count(referrer_id):
    """Return the current referred-user count for a referrer."""
    record = await store.get(f"referrals/by_referrer/{_id(referrer_id)}")
    return int(record.get("count", 0)) if isinstance(record, dict) else 0
