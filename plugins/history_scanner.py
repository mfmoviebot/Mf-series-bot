"""Admin-controlled, checkpointed indexing of historical Telegram channel media.

Scanning uses Pyrogram's async ``get_chat_history`` iterator. It does not bypass
Telegram access restrictions, recover deleted posts, or guarantee instant stop of
an in-flight Telegram/Firebase request.
"""
import asyncio
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from pyrogram import filters

from database.firebase import FirebaseStore
from database.history import add_log, get_logs, get_scan, save_scan
from helpers.parser import parse_filename
from helpers.validators import valid_file_message
from database.files import index_file
from helpers.permissions import is_admin as has_admin_access

log = logging.getLogger(__name__)
store = FirebaseStore()


def _media_record(message, media):
    uid = getattr(media, "file_unique_id", None)
    if not uid:
        return None
    name = getattr(media, "file_name", None) or f"{getattr(media, 'file_id', 'media')}.bin"
    return {
        **parse_filename(name),
        "file_id": media.file_id,
        "file_unique_id": uid,
        "file_size": getattr(media, "file_size", None),
        "mime_type": getattr(media, "mime_type", None),
        "media_type": "document" if getattr(message, "document", None) else "video" if getattr(message, "video", None) else "audio",
        "source_channel_id": message.chat.id,
        "source_message_id": message.id,
        "indexed_at": datetime.now(timezone.utc).isoformat(),
    }


def channel_reference(value):
    """Normalize t.me post URLs, usernames, or raw IDs for ``get_chat``."""
    value = value.strip()
    if value.startswith(("https://", "http://")):
        parsed = urlparse(value)
        host = parsed.netloc.lower().split(":", 1)[0]
        parts = [part for part in parsed.path.split("/") if part]
        if host not in ("t.me", "www.t.me", "telegram.me", "www.telegram.me"):
            return value
        if parts and parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
            return int("-100" + parts[1])
        if parts and parts[0] not in ("joinchat", "+") and not parts[0].startswith("+"):
            return "@" + parts[0].lstrip("@")
        return value
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    return value if value.startswith("@") else "@" + value


class HistoryScanner:
    """Owns one cancellable scan per channel for this process."""
    def __init__(self, client, persistence=store):
        self.client = client
        self.store = persistence
        self.tasks = {}
        self.cancel_events = {}

    async def start(self, chat, resume=False):
        cid = str(chat.id)
        running = self.tasks.get(cid)
        if running and not running.done():
            return False, "A scan is already running for this channel."
        previous = await get_scan(cid) if resume else None
        offset_id = int((previous or {}).get("checkpoint_message_id") or 0)
        self.cancel_events[cid] = asyncio.Event()
        await save_scan(cid, {"channel_id": chat.id, "title": getattr(chat, "title", str(chat.id)), "status": "running", "checkpoint_message_id": offset_id, "processed": int((previous or {}).get("processed") or 0), "indexed": int((previous or {}).get("indexed") or 0), "started_by": (previous or {}).get("started_by"), "error": None})
        self.tasks[cid] = asyncio.create_task(self._run(chat, offset_id))
        return True, "History scan started. Use /history_status to check progress."

    async def cancel(self, channel_id):
        cid = str(channel_id)
        event = self.cancel_events.get(cid)
        task = self.tasks.get(cid)
        if not task or task.done() or event is None:
            return False
        event.set()
        return True

    async def _run(self, chat, offset_id):
        cid = str(chat.id)
        event = self.cancel_events[cid]
        state = await get_scan(cid) or {}
        processed = int(state.get("processed") or 0)
        indexed = int(state.get("indexed") or 0)
        checkpoint = offset_id
        since_checkpoint = 0
        try:
            # Pyrogram exposes history as an async iterator; offset_id resumes before
            # the last durably checkpointed message (newer messages aren't rescanned).
            async for message in self.client.get_chat_history(chat.id, offset_id=offset_id):
                if event.is_set():
                    await save_scan(cid, {"status": "cancelled", "checkpoint_message_id": checkpoint, "processed": processed, "indexed": indexed})
                    await add_log(cid, f"Cancelled at message {checkpoint}; processed={processed}, indexed={indexed}.")
                    return
                processed += 1
                checkpoint = int(message.id)
                media = valid_file_message(message)
                if media:
                    record = _media_record(message, media)
                    if record:
                        try:
                            async def persist():
                                return await index_file(record["file_unique_id"], record, persistence=self.store)
                            inserted = await self.store.retry(persist, attempts=3)
                            if inserted:
                                indexed += 1
                                if record.get("classification") == "pending":
                                    await self.store.set(f"pending_reviews/{record['file_unique_id']}", {"file_unique_id": record["file_unique_id"], "source": {"channel_id": message.chat.id, "message_id": message.id}, "original_filename": record.get("original_filename"), "record": record})
                        except Exception as exc:
                            log.warning("History item persistence failed for channel %s message %s: %s", cid, message.id, exc)
                            await add_log(cid, f"Failed to index message {message.id} after 3 attempts: {type(exc).__name__}")
                since_checkpoint += 1
                if since_checkpoint >= 25:
                    await save_scan(cid, {"status": "running", "checkpoint_message_id": checkpoint, "processed": processed, "indexed": indexed})
                    since_checkpoint = 0
            status = "completed"
            await save_scan(cid, {"status": status, "checkpoint_message_id": checkpoint, "processed": processed, "indexed": indexed, "completed_at": datetime.now(timezone.utc).isoformat()})
            await add_log(cid, f"Completed history scan; processed={processed}, newly indexed={indexed}.")
        except asyncio.CancelledError:
            await save_scan(cid, {"status": "cancelled", "checkpoint_message_id": checkpoint, "processed": processed, "indexed": indexed})
            raise
        except Exception as exc:
            log.exception("History scan failed for channel %s", cid)
            await save_scan(cid, {"status": "failed", "checkpoint_message_id": checkpoint, "processed": processed, "indexed": indexed, "error": type(exc).__name__})
            await add_log(cid, f"Scan failed at message {checkpoint}: {type(exc).__name__}.")


def register(app, cfg):
    scanner = HistoryScanner(app)

    async def is_admin(user):
        return bool(user and await has_admin_access(user.id, cfg.owner_id, cfg.admin_ids))

    async def allowed(message):
        if await is_admin(getattr(message, "from_user", None)):
            return True
        await message.reply_text("Not authorized.")
        return False

    async def resolve(chat_ref):
        return await app.get_chat(channel_reference(chat_ref))

    @app.on_message(filters.command("history"))
    async def history(_, message):
        if not await allowed(message):
            return
        args = getattr(message, "command", [])
        if len(args) < 2:
            return await message.reply_text("Usage: /history <channel link, @username, or channel ID>")
        try:
            chat = await resolve(args[1])
            channels = await store.get("database_channels") or {}
            if str(chat.id) not in channels:
                return await message.reply_text("Channel is not configured in the bot's database channel list. Add it with /addchannel first.")
            if not channels[str(chat.id)].get("enabled", True):
                return await message.reply_text("History scan is unavailable while this channel is disabled.")
            ok, text = await scanner.start(chat)
            if ok:
                state = await get_scan(str(chat.id)) or {}
                await save_scan(str(chat.id), {"started_by": message.from_user.id if message.from_user else None})
            await message.reply_text(text)
        except Exception:
            await message.reply_text("Could not access that channel. The bot must have permission to read its history.")

    @app.on_message(filters.command("history_status"))
    async def status(_, message):
        if not await allowed(message): return
        args = getattr(message, "command", [])
        if len(args) > 1:
            try: chat = await resolve(args[1]); scans = {str(chat.id): await get_scan(str(chat.id))}
            except Exception: return await message.reply_text("Could not resolve channel.")
        else:
            scans = await store.get("history_scans") or {}
        if not scans:
            return await message.reply_text("No history scan records.")
        text = "\n".join(f"{v.get('title', cid)} ({cid}): {v.get('status', 'unknown')} · processed {v.get('processed', 0)} · indexed {v.get('indexed', 0)} · checkpoint {v.get('checkpoint_message_id', 0)}" for cid, v in scans.items() if v)
        await message.reply_text(text or "No history scan records.")

    @app.on_message(filters.command("history_cancel"))
    async def cancel(_, message):
        if not await allowed(message): return
        args = getattr(message, "command", [])
        if len(args) < 2: return await message.reply_text("Usage: /history_cancel <channel link, @username, or channel ID>")
        try: chat = await resolve(args[1])
        except Exception: return await message.reply_text("Could not resolve channel.")
        done = await scanner.cancel(chat.id)
        await message.reply_text("Cancellation requested; the scan will stop at the next message boundary." if done else "No active scan for that channel in this bot process.")

    @app.on_message(filters.command("history_resume"))
    async def resume(_, message):
        if not await allowed(message): return
        args = getattr(message, "command", [])
        if len(args) < 2: return await message.reply_text("Usage: /history_resume <channel link, @username, or channel ID>")
        try:
            chat = await resolve(args[1])
            state = await get_scan(str(chat.id))
            if not state or state.get("status") not in ("cancelled", "failed", "running"):
                return await message.reply_text("No resumable scan checkpoint exists.")
            ok, text = await scanner.start(chat, resume=True)
            if ok: await save_scan(str(chat.id), {"started_by": message.from_user.id if message.from_user else None})
            await message.reply_text(text)
        except Exception: await message.reply_text("Could not resume history scan; verify bot access and try again.")

    @app.on_message(filters.command("history_logs"))
    async def logs(_, message):
        if not await allowed(message): return
        args = getattr(message, "command", [])
        if len(args) < 2: return await message.reply_text("Usage: /history_logs <channel link, @username, or channel ID>")
        try: chat = await resolve(args[1])
        except Exception: return await message.reply_text("Could not resolve channel.")
        entries = await get_logs(chat.id, 10)
        text = "\n".join(f"{x.get('created_at', '')}: {x.get('message', '')}" for x in entries)
        await message.reply_text(text or "No history scan logs.")

    return scanner
