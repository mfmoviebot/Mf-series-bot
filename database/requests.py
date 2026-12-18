"""Bounded Firebase-backed user media-request workflow."""
from datetime import datetime, timezone
import re

from database.firebase import FirebaseStore

store = FirebaseStore()
STATUSES = frozenset({"pending", "approved", "rejected", "fulfilled"})
MAX_TEXT_LENGTH = 1000
MAX_NOTE_LENGTH = 500
MAX_LIST_LIMIT = 100
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _identifier(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def _request_id(value):
    if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
        raise ValueError("request_id must be a valid Firebase key")
    return value


async def create_request(user_id, text):
    """Create a pending request and return its generated Firebase key."""
    user_id = _identifier(user_id, "user_id")
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    text = text.strip()
    if not text or len(text) > MAX_TEXT_LENGTH:
        raise ValueError(f"text must contain 1-{MAX_TEXT_LENGTH} characters")
    now = _timestamp()
    key = await store.push("requests", {
        "user_id": user_id,
        "text": text,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "reviewed_by": None,
        "reviewed_at": None,
        "review_note": None,
    })
    if not isinstance(key, str) or not key:
        raise RuntimeError("Firebase did not return a request key")
    return key


async def get_request(request_id):
    return await store.get(f"requests/{_request_id(request_id)}")


async def list_requests(status=None, limit=50):
    """Return newest-first requests, capped at 100, optionally filtered by status."""
    if status is not None and status not in STATUSES:
        raise ValueError("unsupported request status")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
    if hasattr(store, "ref"):
        query = store.ref("requests").order_by_child("status").equal_to(status).limit_to_last(limit) if status else store.ref("requests").order_by_child("created_at").limit_to_last(limit)
        records = await __import__("asyncio").to_thread(query.get) or {}
    else:  # Lightweight in-memory test doubles may not expose RTDB query builders.
        records = await store.get("requests") or {}
    if not isinstance(records, dict):
        return []
    values = [dict(value, request_id=key) for key, value in records.items()
              if isinstance(value, dict) and (status is None or value.get("status") == status)]
    values.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return values[:limit]


async def list_user_requests(user_id, limit=10):
    """Return a bounded newest-first list for one user, without reading the root."""
    user_id = _identifier(user_id, "user_id")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    query = store.ref("requests").order_by_child("user_id").equal_to(user_id).limit_to_last(limit)
    records = await __import__("asyncio").to_thread(query.get)
    values = [dict(value, request_id=key) for key, value in (records or {}).items() if isinstance(value, dict)]
    return sorted(values, key=lambda item: item.get("created_at", ""), reverse=True)


async def update_request_status(request_id, status, reviewed_by, note=None):
    """Set review status and audit fields; caller must authorize the reviewer."""
    request_id = _request_id(request_id)
    if status not in STATUSES:
        raise ValueError("unsupported request status")
    reviewer = _identifier(reviewed_by, "reviewed_by")
    if note is not None:
        if not isinstance(note, str) or len(note.strip()) > MAX_NOTE_LENGTH:
            raise ValueError(f"note must be a string of at most {MAX_NOTE_LENGTH} characters")
        note = note.strip() or None
    now = _timestamp()
    def apply(current):
        if not isinstance(current, dict) or current.get("status") != "pending":
            return current
        return {**current, "status": status, "updated_at": now, "reviewed_at": now,
                "reviewed_by": reviewer, "review_note": note}
    if hasattr(store, "transaction"):
        updated = await store.transaction(f"requests/{request_id}", apply)
    else:  # Small in-memory test doubles without transactions.
        existing = await store.get(f"requests/{request_id}")
        updated = apply(existing)
        if updated is not existing and isinstance(updated, dict):
            await store.update(f"requests/{request_id}", {k: updated[k] for k in ("status", "updated_at", "reviewed_at", "reviewed_by", "review_note")})
    if not isinstance(updated, dict):
        raise LookupError("request not found")
    if updated.get("status") != status or updated.get("reviewed_by") != reviewer:
        raise ValueError("only pending requests can be reviewed")
    return updated
