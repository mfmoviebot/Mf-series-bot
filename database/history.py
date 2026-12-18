"""Firebase persistence helpers for resumable Telegram history scans."""
from datetime import datetime, timezone

from database.firebase import FirebaseStore

store = FirebaseStore()


def utcnow():
    return datetime.now(timezone.utc).isoformat()


async def get_scan(channel_id):
    return await store.get(f"history_scans/{channel_id}")


async def save_scan(channel_id, values):
    values = {**values, "updated_at": utcnow()}
    await store.update(f"history_scans/{channel_id}", values)


async def add_log(channel_id, message):
    return await store.push(f"history_logs/{channel_id}", {"message": message, "created_at": utcnow()})


async def get_logs(channel_id, limit=10):
    data = await store.get(f"history_logs/{channel_id}") or {}
    entries = sorted(data.values(), key=lambda x: x.get("created_at", ""))
    return entries[-max(1, min(int(limit), 50)):]
