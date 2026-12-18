from database.firebase import FirebaseStore
from datetime import datetime, timezone
store=FirebaseStore()
def utcnow(): return datetime.now(timezone.utc).isoformat()
async def list_channels(): return await store.get("database_channels") or {}
async def save_channel(channel_id, title, username=None, enabled=True):
    key=str(channel_id)
    await store.update("database_channels/"+key, {"channel_id":int(channel_id),"title":title,"username":username,"enabled":enabled,"updated_at":utcnow()})
async def remove_channel(channel_id): await store.delete("database_channels/"+str(channel_id))
