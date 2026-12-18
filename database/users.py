"""Firebase user profile persistence."""
from datetime import datetime, timezone
from database.firebase import FirebaseStore

store = FirebaseStore()


def utcnow():
    return datetime.now(timezone.utc).isoformat()


async def register_user(user, *, language=None, referral_source=None):
    """Create/update profile without resetting an existing language or referral attribution."""
    now = utcnow()
    uid = str(int(user.id))
    user_data = {
        "user_id": int(user.id),
        "first_name": getattr(user, "first_name", None) or "",
        "last_name": getattr(user, "last_name", None) or "",
        "username": getattr(user, "username", None),
        "last_seen": now,
    }

    def merge(current):
        current = dict(current or {})
        first_use = not current.get("registered_at")
        current.update(user_data)
        current.setdefault("registered_at", now)
        current.setdefault("status", "active")
        current.setdefault("language", language or "en")
        if first_use and referral_source:
            current["referral_source"] = str(referral_source)[:128]
        return current

    return await store.transaction("users/" + uid, merge)


async def touch_user(user):
    return await register_user(user)


async def get_user(user_id):
    return await store.get(f"users/{int(user_id)}")


async def set_language(user_id, language):
    if language not in {"en", "ml"}:
        raise ValueError("unsupported language")
    await store.update(f"users/{int(user_id)}", {"language": language, "updated_at": utcnow()})


async def is_admin(uid, admins, owner):
    return uid == owner or uid in admins
