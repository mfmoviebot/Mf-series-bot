"""Idempotent channel media indexing into Firebase."""
from pyrogram import filters
from database.firebase import FirebaseStore
from helpers.parser import parse_filename
from helpers.validators import valid_file_message
from datetime import datetime, timezone
store=FirebaseStore()
def register(app):
    @app.on_message(filters.channel)
    async def index(_, message):
        channels=await store.get("database_channels") or {}
        channel=channels.get(str(message.chat.id))
        if not channel or not channel.get("enabled",True): return
        media=valid_file_message(message)
        if not media:return
        uid=media.file_unique_id
        existing=await store.get("file_unique_ids/"+uid)
        if existing:return
        name=getattr(media,"file_name",None) or f"{getattr(media,'file_id','media')}.bin"
        parsed=parse_filename(name)
        record={**parsed,"file_id":media.file_id,"file_unique_id":uid,"file_size":media.file_size,"mime_type":getattr(media,"mime_type",None),"media_type":"document" if message.document else "video" if message.video else "audio","source_channel_id":message.chat.id,"source_message_id":message.id,"indexed_at":datetime.now(timezone.utc).isoformat()}
        # Atomic multi-location write: dedupe key and file record become visible together.
        await store.update("", {f"files/{uid}":record,f"file_unique_ids/{uid}":uid})
