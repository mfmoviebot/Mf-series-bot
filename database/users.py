from database.firebase import FirebaseStore
from datetime import datetime, timezone
store=FirebaseStore()
async def touch_user(user):
    now=datetime.now(timezone.utc).isoformat()
    await store.update(f"users/{user.id}", {"user_id":user.id,"first_name":user.first_name or "","username":user.username,"last_seen":now})
async def is_admin(uid, admins, owner): return uid==owner or uid in admins
