"""Firebase-backed administrator registry; owner authority remains configuration-based."""
from database.firebase import FirebaseStore

store = FirebaseStore()


def _uid(value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("user_id must be a positive integer")
    return value


async def list_admins():
    """Return administrator Telegram IDs as integers."""
    records = await store.get("admins") or {}
    if not isinstance(records, dict):
        return set()
    result = set()
    for key, value in records.items():
        if isinstance(value, dict) and value.get("active") is False:
            continue
        raw_uid = value.get("user_id", key) if isinstance(value, dict) else key
        try:
            uid = int(raw_uid)
        except (TypeError, ValueError):
            continue
        if uid > 0:
            result.add(uid)
    return result


async def is_admin(user_id, owner_id):
    user_id, owner_id = _uid(user_id), _uid(owner_id)
    return user_id == owner_id or user_id in await list_admins()


async def add_admin(user_id, added_by):
    """Grant admin access and record the configuring owner/admin's ID."""
    user_id, added_by = _uid(user_id), _uid(added_by)
    await store.set(f"admins/{user_id}", {"user_id": user_id, "added_by": added_by})


async def remove_admin(user_id, owner_id):
    """Revoke an admin; the configured owner cannot be removed."""
    user_id, owner_id = _uid(user_id), _uid(owner_id)
    if user_id == owner_id:
        raise ValueError("the configured owner cannot be removed")
    await store.delete(f"admins/{user_id}")
