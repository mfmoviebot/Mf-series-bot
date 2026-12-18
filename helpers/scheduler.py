"""Firebase-persisted scheduled-task primitives; this module starts no workers/loops."""
import uuid
from datetime import datetime, timezone
from typing import Any

from database.firebase import FirebaseStore

store = FirebaseStore()


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("datetime values must be timezone-aware")
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return _utc(value).isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return _utc(parsed)


async def create_task(task: dict[str, Any], *, run_at: datetime, task_id: str | None = None) -> str:
    """Persist a pending task to run at a UTC instant; task_id may be supplied for idempotency."""
    due = _utc(run_at)
    identifier = task_id or uuid.uuid4().hex
    ref_path = f"scheduled_tasks/{identifier}"
    payload = {"payload": task, "status": "pending", "run_at": _iso(due),
               "created_at": _iso(), "attempts": 0}
    def insert(current):
        return current if current is not None else payload
    result = await store.transaction(ref_path, insert)
    if result != payload:
        raise ValueError(f"scheduled task already exists: {identifier}")
    return identifier


async def list_tasks(*, status: str | None = None, due_before: datetime | None = None) -> list[dict[str, Any]]:
    """List persisted tasks, optionally filtered by status and inclusive UTC due cutoff."""
    records = await store.get("scheduled_tasks") or {}
    cutoff = _utc(due_before) if due_before is not None else None
    result = []
    for identifier, record in records.items():
        if not isinstance(record, dict):
            continue
        if status is not None and record.get("status") != status:
            continue
        if cutoff is not None and _parse(record["run_at"]) > cutoff:
            continue
        result.append({"id": identifier, **record})
    return sorted(result, key=lambda item: (item["run_at"], item["id"]))


async def claim_task(task_id: str, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Atomically claim one due pending task. Returns task record on success, else None."""
    instant = _utc(now)
    claimed_at = _iso(instant)
    claim_token = uuid.uuid4().hex
    def claim(current):
        if not isinstance(current, dict) or current.get("status") != "pending":
            return current
        try:
            if _parse(current["run_at"]) > instant:
                return current
        except (KeyError, TypeError, ValueError):
            return current
        return {**current, "status": "running", "claimed_at": claimed_at, "claim_token": claim_token,
                "attempts": int(current.get("attempts", 0)) + 1}
    updated = await store.transaction(f"scheduled_tasks/{task_id}", claim)
    if isinstance(updated, dict) and updated.get("claim_token") == claim_token:
        return {"id": task_id, **updated}
    return None


async def complete_task(task_id: str, *, result: Any = None, now: datetime | None = None) -> bool:
    """Atomically mark a running task complete; returns False if it was not claimable/running."""
    completed_at = _iso(now)
    def complete(current):
        if not isinstance(current, dict) or current.get("status") != "running":
            return current
        updated = {**current, "status": "completed", "completed_at": completed_at}
        if result is not None:
            updated["result"] = result
        return updated
    old = await store.get(f"scheduled_tasks/{task_id}")
    if not isinstance(old, dict) or old.get("status") != "running":
        return False
    updated = await store.transaction(f"scheduled_tasks/{task_id}", complete)
    return isinstance(updated, dict) and updated.get("status") == "completed" and updated.get("completed_at") == completed_at


async def fail_task(task_id: str, *, error: str, retry_at: datetime | None = None,
                    now: datetime | None = None) -> bool:
    """Atomically fail a running task, optionally returning it to pending at a UTC retry time."""
    failed_at = _iso(now)
    due = _iso(retry_at) if retry_at is not None else None
    def fail(current):
        if not isinstance(current, dict) or current.get("status") != "running":
            return current
        updated = {**current, "status": "pending" if due else "failed",
                   "last_error": str(error), "failed_at": failed_at}
        if due:
            updated["run_at"] = due
            updated["retry_at"] = due
        return updated
    old = await store.get(f"scheduled_tasks/{task_id}")
    if not isinstance(old, dict) or old.get("status") != "running":
        return False
    current = await store.transaction(f"scheduled_tasks/{task_id}", fail)
    expected = "pending" if due else "failed"
    return isinstance(current, dict) and current.get("status") == expected and current.get("failed_at") == failed_at
