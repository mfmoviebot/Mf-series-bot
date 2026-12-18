import logging
from datetime import datetime, timezone
from pyrogram import filters
from helpers.filename_parser import parse_filename

log = logging.getLogger(__name__)

def extract_media(message):
    if message.document:
        m = message.document
        return m.file_id, m.file_unique_id, m.file_name or "document", m.file_size, m.mime_type, "document"
    if message.video:
        m = message.video
        return m.file_id, m.file_unique_id, m.file_name or "video", m.file_size, m.mime_type, "video"
    if message.audio:
        m = message.audio
        return m.file_id, m.file_unique_id, m.file_name or m.title or "audio", m.file_size, m.mime_type, "audio"
    if message.animation:
        m = message.animation
        return m.file_id, m.file_unique_id, m.file_name or "animation", m.file_size, m.mime_type, "animation"
    return None

def register_indexer(app, db):
    @app.on_message(filters.channel, group=10)
    async def channel_auto_index(client, message):
        channel_id = message.chat.id
        channel = db.channels.find_one({"channel_id": channel_id, "enabled": True})
        if not channel:
            return
        media = extract_media(message)
        if not media:
            return
        file_id, unique_id, file_name, size, mime, media_type = media
        parsed = parse_filename(file_name)
        doc = {
            **parsed,
            "file_id": file_id,
            "file_unique_id": unique_id,
            "file_size": size or 0,
            "mime_type": mime,
            "media_type": media_type,
            "source_channel_id": channel_id,
            "source_message_id": message.id,
            "indexed_at": datetime.now(timezone.utc),
            "status": "active",
        }
        try:
            db.files.update_one(
                {"file_unique_id": unique_id, "source_channel_id": channel_id, "source_message_id": message.id},
                {"$setOnInsert": doc},
                upsert=True,
            )
            db.channels.update_one({"channel_id": channel_id}, {"$inc": {"indexed_count": 1}, "$set": {"last_indexed_at": datetime.now(timezone.utc)}})
            log.info("Indexed %s from %s/%s", file_name, channel_id, message.id)
        except Exception:
            log.exception("Failed to index channel message %s/%s", channel_id, message.id)
