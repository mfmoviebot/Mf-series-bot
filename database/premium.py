"""Firebase-backed premium subscription records.

Subscriptions are activated only by :func:`activate_subscription`, an explicit
administrative operation. Expiry values are UTC ISO-8601 timestamps.
"""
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


async def get_subscription(user_id):
    """Return the stored subscription record or ``None``."""
    return await store.get(f"subscriptions/{_id(user_id)}")


async def is_premium(user_id, *, at=None):
    """Whether a subscription exists, is active, and has not expired."""
    record = await get_subscription(user_id)
    if not isinstance(record, dict) or record.get("status") != "active":
        return False
    expires_at = record.get("expires_at")
    if not expires_at:
        return False
    try:
        expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        now = at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return expires > now
    except (TypeError, ValueError):
        return False


async def activate_subscription(user_id, *, expires_at, approved_by, payment_id=None):
    """Activate/extend a subscription through an explicit admin approval path.

    Re-activation extends from the later of now or the current future expiry.
    ``expires_at`` is the requested new expiry (UTC-aware datetime or ISO text).
    """
    uid, admin_id = _id(user_id), _id(approved_by)
    if isinstance(expires_at, datetime):
        if expires_at.tzinfo is None:
            raise ValueError("expires_at must be timezone-aware")
        expiry = expires_at.astimezone(timezone.utc)
    elif isinstance(expires_at, str):
        expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        expiry = expiry.astimezone(timezone.utc)
    else:
        raise ValueError("expires_at must be a timezone-aware datetime or ISO timestamp")
    now = datetime.now(timezone.utc)
    if expiry <= now:
        raise ValueError("expires_at must be in the future")
    pid = _id(payment_id) if payment_id is not None else None
    path = f"subscriptions/{uid}"
    def apply(current):
        current = dict(current or {})
        prior = current.get("expires_at")
        if prior:
            try:
                prior_dt = datetime.fromisoformat(prior.replace("Z", "+00:00"))
                if prior_dt > now and prior_dt > expiry:
                    final_expiry = prior_dt
                else:
                    final_expiry = expiry
            except (ValueError, TypeError):
                final_expiry = expiry
        else:
            final_expiry = expiry
        current.update({"user_id": uid, "status": "active", "expires_at": final_expiry.astimezone(timezone.utc).isoformat(), "approved_by": admin_id, "approved_at": utcnow()})
        if pid is not None:
            current["payment_id"] = pid
        return current
    return await store.transaction(path, apply)


async def deactivate_subscription(user_id, *, approved_by):
    """Deactivate a subscription explicitly and record the administering user."""
    uid, admin_id = _id(user_id), _id(approved_by)
    now = utcnow()
    def apply(current):
        if not isinstance(current, dict):
            return current
        current = dict(current)
        current.update({"status": "inactive", "deactivated_by": admin_id, "deactivated_at": now})
        return current
    return await store.transaction(f"subscriptions/{uid}", apply)
