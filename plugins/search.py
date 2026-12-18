"""User search, result navigation, single-file delivery, and history commands."""
from datetime import datetime, timezone
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.firebase import FirebaseStore
from database.files import find_title_candidates
from database.users import touch_user
from helpers.search import rank
from helpers.cache import TTLCache

store = FirebaseStore()
cache = TTLCache(ttl=25, maxsize=256)


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def register(app):
    @app.on_message(filters.command("searchhistory"))
    async def search_history(_, message):
        if not message.from_user:
            return
        data = await store.get(f"search_history/{message.from_user.id}") or {}
        rows = sorted((v for v in data.values() if isinstance(v, dict)), key=lambda x: x.get("created_at", ""), reverse=True)[:10]
        await message.reply_text("Recent searches:\n" + "\n".join(f"• {x.get('query', '')}" for x in rows) if rows else "No saved search history.")

    @app.on_message(filters.command("clearhistory"))
    async def clear_history(_, message):
        if not message.from_user:
            return
        await store.delete(f"search_history/{message.from_user.id}")
        await message.reply_text("Your search history was cleared.")

    @app.on_message(filters.command("recent"))
    async def recently_viewed(_, message):
        if not message.from_user:
            return
        data = await store.get(f"recently_viewed/{message.from_user.id}") or {}
        rows = sorted((v for v in data.values() if isinstance(v, dict)), key=lambda x: x.get("viewed_at", ""), reverse=True)[:10]
        await message.reply_text("Recently viewed:\n" + "\n".join(f"• {x.get('title', 'Media')}" for x in rows) if rows else "Nothing viewed recently.")

    @app.on_message(filters.text & ~filters.command(["start", "help", "admin", "channels", "listchannels", "addchannel", "request", "myrequests", "request_queue", "history", "history_status", "history_cancel", "history_resume", "history_logs", "searchhistory", "clearhistory", "recent", "plans", "premium", "pay", "payments", "payment_instructions", "review_payment", "setplan", "referral", "referrals"]))
    async def search_titles(_, message):
        if not message.from_user:
            return
        query = message.text.strip()
        if len(query) < 2 or len(query) > 120:
            return
        await touch_user(message.from_user)
        cache_key = query.casefold()
        candidates = cache.get(cache_key)
        if candidates is None:
            candidates = await find_title_candidates(query, limit=60)
            cache.set(cache_key, candidates)
        results = rank(query, candidates, limit=8)
        await store.push(f"search_history/{message.from_user.id}", {"query": query, "search_type": "all", "created_at": _timestamp(), "result_count": len(results)})
        if not results:
            return await message.reply_text("No likely title match found. Try another spelling or a shorter title.")
        buttons = []
        for item in results:
            title = item.get("search_title") or item.get("movie_title") or item.get("series_name") or item.get("original_filename") or "Media"
            file_uid = item.get("file_unique_id") or item.get("id")
            if not file_uid or len(str(file_uid)) > 45:
                continue
            buttons.append([InlineKeyboardButton(f"{title[:52]} · {int(item.get('score', 0)*100)}%", callback_data=f"file:{file_uid}")])
        if not buttons:
            return await message.reply_text("Matching entries have incomplete file references and need administrator review.")
        await message.reply_text("Select a matching title:", reply_markup=InlineKeyboardMarkup(buttons))

    @app.on_callback_query(filters.regex(r"^file:([A-Za-z0-9_-]{1,45})$"))
    async def deliver_file(_, query):
        file_uid = query.matches[0].group(1)
        record = await store.get(f"files/{file_uid}")
        if not isinstance(record, dict):
            return await query.answer("This file is no longer indexed.", show_alert=True)
        channel = record.get("source_channel_id")
        message_id = record.get("source_message_id")
        if channel is None or message_id is None:
            return await query.answer("The source message reference is missing.", show_alert=True)
        title = record.get("movie_title") or record.get("series_name") or record.get("original_filename") or "Media"
        try:
            await app.copy_message(query.message.chat.id, int(channel), int(message_id))
            await store.push(f"recently_viewed/{query.from_user.id}", {"file_unique_id": file_uid, "title": title, "viewed_at": _timestamp()})
            await store.push(f"usage_stats/user_deliveries/{query.from_user.id}", {"file_unique_id": file_uid, "created_at": _timestamp()})
            await query.answer("Sent")
        except Exception:
            await query.answer("Telegram could not access the original message. Ask an admin to re-index it.", show_alert=True)
