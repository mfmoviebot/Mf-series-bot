import asyncio
import logging
from datetime import datetime, timezone
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from helpers.security import is_admin

log = logging.getLogger(__name__)

def register_command_handlers(app, db):
    def admin_filter(_, __, message):
        return bool(message.from_user and is_admin(message.from_user.id))
    admin_only = filters.create(admin_filter)

    @app.on_message(filters.private & filters.command("start"))
    async def start(_, message):
        user_id = message.from_user.id if message.from_user else None
        log.info("Received /start from Telegram user_id=%s", user_id)
        await message.reply_text(
            "Welcome to **MF Auto Filter Bot**\n\nSearch indexed files using `/search title`.\nUse /help to see commands."
        )
        if user_id is not None:
            try:
                await asyncio.to_thread(
                    db.users.update_one,
                    {"user_id": user_id},
                    {"$set": {"user_id": user_id, "last_seen": datetime.now(timezone.utc)}},
                    upsert=True,
                )
            except Exception:
                log.exception("Could not register user during /start; reply was already sent")

    @app.on_message(filters.private & filters.command("help"))
    async def help_cmd(_, message):
        await message.reply_text(
            "**User Commands**\\n/search title - Search files\\n\\n"
            "**Admin Commands**\\n/admin - Admin menu\\n/addchannel CHANNEL_ID\\n/channels\\n"
            "/delchannel CHANNEL_ID\\n/enablechannel CHANNEL_ID\\n/disablechannel CHANNEL_ID"
        )

    @app.on_message(filters.private & filters.command("admin") & admin_only)
    async def admin_menu(_, message):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("Database Channels", callback_data="adm_channels")],
            [InlineKeyboardButton("Bot Statistics", callback_data="adm_stats")],
        ])
        await message.reply_text("**MF Auto Filter Admin Panel**", reply_markup=keyboard)

    @app.on_callback_query(filters.regex("^adm_channels$"))
    async def admin_channels(_, query):
        if not is_admin(query.from_user.id):
            return await query.answer("Not authorized", show_alert=True)
        rows = list(db.channels.find({}, {"_id": 0}).sort("added_at", -1).limit(30))
        if not rows:
            text = "No database channels added yet.\\nUse /addchannel CHANNEL_ID"
        else:
            text = "**Database Channels**\\n" + "\\n".join(
                f"• `{x['channel_id']}` — {'Enabled' if x.get('enabled') else 'Disabled'}"
                for x in rows
            )
        await query.message.edit_text(text)
        await query.answer()

    @app.on_callback_query(filters.regex("^adm_stats$"))
    async def admin_stats(_, query):
        if not is_admin(query.from_user.id):
            return await query.answer("Not authorized", show_alert=True)
        await query.message.edit_text(
            f"**Statistics**\\nFiles: {db.files.count_documents({})}\\n"
            f"Channels: {db.channels.count_documents({})}\\nUsers: {db.users.count_documents({})}"
        )
        await query.answer()

    @app.on_message(filters.private & filters.command("addchannel") & admin_only)
    async def add_channel(client, message):
        if len(message.command) < 2:
            return await message.reply_text("Usage: `/addchannel -1001234567890`")
        raw = message.command[1].strip()
        try:
            chat = await client.get_chat(raw)
            me = await client.get_me()
            member = await client.get_chat_member(chat.id, me.id)
            if member.status not in ("administrator", "creator"):
                return await message.reply_text("Please promote the bot to channel admin first.")
            db.channels.update_one(
                {"channel_id": chat.id},
                {"$set": {"title": chat.title or str(chat.id), "username": chat.username,
                          "enabled": True, "updated_at": datetime.now(timezone.utc)},
                 "$setOnInsert": {"added_at": datetime.now(timezone.utc), "indexed_count": 0}},
                upsert=True,
            )
            await message.reply_text(f"✅ Added database channel: **{chat.title or chat.id}**\\nID: `{chat.id}`")
        except Exception as e:
            await message.reply_text(f"Could not add channel. Check the ID and bot admin access.\\n`{type(e).__name__}`")

    @app.on_message(filters.private & filters.command("channels") & admin_only)
    async def list_channels(_, message):
        rows = list(db.channels.find({}).sort("added_at", -1))
        if not rows:
            return await message.reply_text("No channels configured.")
        lines = ["**Database Channels**"]
        for row in rows:
            lines.append(f"• `{row['channel_id']}` | {row.get('title','Unknown')} | {'ON' if row.get('enabled') else 'OFF'} | Files: {row.get('indexed_count',0)}")
        await message.reply_text("\\n".join(lines))

    async def set_channel_state(message, enabled):
        if len(message.command) < 2:
            return await message.reply_text("Provide a channel ID.")
        try:
            cid = int(message.command[1])
            result = db.channels.update_one({"channel_id": cid}, {"$set": {"enabled": enabled}})
            await message.reply_text("Updated." if result.matched_count else "Channel not found.")
        except ValueError:
            await message.reply_text("Invalid channel ID.")

    @app.on_message(filters.private & filters.command("enablechannel") & admin_only)
    async def enable_channel(_, message):
        await set_channel_state(message, True)

    @app.on_message(filters.private & filters.command("disablechannel") & admin_only)
    async def disable_channel(_, message):
        await set_channel_state(message, False)

    @app.on_message(filters.private & filters.command("delchannel") & admin_only)
    async def delete_channel(_, message):
        if len(message.command) < 2:
            return await message.reply_text("Usage: `/delchannel CHANNEL_ID`")
        try:
            cid = int(message.command[1])
            result = db.channels.delete_one({"channel_id": cid})
            await message.reply_text(
                "Channel configuration removed. Existing indexed file records were kept."
                if result.deleted_count else "Channel not found."
            )
        except ValueError:
            await message.reply_text("Invalid channel ID.")

    @app.on_message(filters.private & filters.command("search"))
    async def search(_, message):
        if len(message.command) < 2:
            return await message.reply_text("Usage: `/search title`")
        query = " ".join(message.command[1:]).strip()
        db.search_history.insert_one({"user_id": message.from_user.id, "query": query, "created_at": datetime.now(timezone.utc)})
        cursor = db.files.find(
            {"$text": {"$search": query}, "status": "active"},
            {"score": {"$meta": "textScore"}}
        ).sort([("score", {"$meta": "textScore"})]).limit(10)
        results = list(cursor)
        if not results:
            results = list(db.files.find({"title": {"$regex": query, "$options": "i"}, "status": "active"}).limit(10))
        if not results:
            return await message.reply_text("No matching files found.")
        buttons = []
        for item in results:
            label = item.get("file_name", "File")[:55]
            buttons.append([InlineKeyboardButton(label, callback_data=f"getfile:{item['_id']}")])
        await message.reply_text(f"Search results for **{query}**:", reply_markup=InlineKeyboardMarkup(buttons))

    @app.on_callback_query(filters.regex(r"^getfile:"))
    async def send_file(_, query):
        from bson import ObjectId
        try:
            item_id = ObjectId(query.data.split(":", 1)[1])
            item = db.files.find_one({"_id": item_id, "status": "active"})
            if not item:
                return await query.answer("File is no longer available.", show_alert=True)
            await query.answer()
            await query.message.reply_cached_media(item["file_id"], caption=item.get("file_name", ""))
        except Exception:
            await query.answer("Could not send this file.", show_alert=True)
