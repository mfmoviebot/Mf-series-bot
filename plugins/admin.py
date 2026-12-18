"""Owner/admin controls for channel indexing configuration."""
import time
from pyrogram import StopPropagation, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.channels import list_channels, save_channel, remove_channel
from database.firebase import FirebaseStore
from datetime import datetime, timezone
from helpers.permissions import is_admin as has_admin_access

store = FirebaseStore()


def register(app, cfg):
    pending_add_channel = {}

    async def is_admin(uid):
        return await has_admin_access(uid, cfg.owner_id, cfg.admin_ids)

    async def add_verified_channel(message, reference):
        if not reference or len(reference) > 256 or any(ch.isspace() for ch in reference):
            return await message.reply_text("Send one channel ID (for example, -1001234567890) or public username (for example, @mychannel).")
        try:
            chat = await app.get_chat(reference)
            member = await app.get_chat_member(chat.id, "me")
            status = str(member.status).lower().split(".")[-1]
            if status not in ("administrator", "owner", "creator"):
                return await message.reply_text("Add the bot as a channel administrator first, then try again.")
            await save_channel(chat.id, chat.title or str(chat.id), chat.username, True)
            await store.update("channel_indexing/" + str(chat.id), {"enabled": True, "last_configured_at": datetime.now(timezone.utc).isoformat()})
            await message.reply_text(f"Channel verified and enabled for indexing: {chat.title} ({chat.id})")
        except Exception:
            await message.reply_text("Could not verify this channel. Check its ID/username and make sure the bot is an administrator there.")

    async def reject(query):
        await query.answer("Not authorized", show_alert=True)

    @app.on_message(filters.command("admin"))
    async def panel(_, message):
        if not message.from_user or not await is_admin(message.from_user.id):
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("Database channels", callback_data="adm:channels")],
            [InlineKeyboardButton("Indexing dashboard", callback_data="adm:stats")],
            [InlineKeyboardButton("Close", callback_data="adm:close")],
        ])
        await message.reply_text("MF AUTO FILTER BOT — Admin Panel", reply_markup=keyboard)

    @app.on_callback_query(filters.regex(r"^adm:(channels|stats|close)$"))
    async def panel_actions(_, query):
        if not await is_admin(query.from_user.id):
            return await reject(query)
        action = query.matches[0].group(1)
        if action == "close":
            await query.message.delete()
            return await query.answer()
        if action == "stats":
            files = await store.get("usage_stats/indexing") or {}
            channels = await list_channels()
            text = ("Indexing Dashboard\n"
                    f"Active channels: {sum(bool(v.get('enabled', True)) for v in channels.values())}\n"
                    f"Indexed count: {files.get('indexed', '—')}\n"
                    f"Pending review: {files.get('pending', '—')}\n"
                    f"Failed: {files.get('failed', '—')}\n"
                    f"Last indexed: {files.get('last_indexed_at', '—')}")
            return await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Back", callback_data="adm:channels")]]))
        data = await list_channels()
        buttons = []
        for cid, channel in sorted(data.items(), key=lambda x: x[1].get("title", "").lower()):
            state = "Enabled" if channel.get("enabled", True) else "Disabled"
            buttons.append([InlineKeyboardButton(f"{channel.get('title', cid)} · {state}", callback_data=f"adm:toggle:{cid}")])
            buttons.append([InlineKeyboardButton(f"Remove {channel.get('title', cid)}", callback_data=f"adm:remove:{cid}")])
        buttons.append([InlineKeyboardButton("Refresh", callback_data="adm:channels"), InlineKeyboardButton("Back", callback_data="adm:home")])
        text = "Database channels\nUse /addchannel -1001234567890 or /addchannel @mychannel. You can also send /addchannel first and then send the ID or username. Toggle or remove a channel below; removing it keeps indexed files."
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons))
        await query.answer()

    @app.on_callback_query(filters.regex(r"^adm:home$"))
    async def back_home(_, query):
        if not await is_admin(query.from_user.id):
            return await reject(query)
        await query.message.edit_text("MF AUTO FILTER BOT — Admin Panel", reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("Database channels", callback_data="adm:channels")],
            [InlineKeyboardButton("Indexing dashboard", callback_data="adm:stats")],
        ]))
        await query.answer()

    @app.on_callback_query(filters.regex(r"^adm:(toggle|remove):(-?\d+)$"))
    async def channel_action(_, query):
        if not await is_admin(query.from_user.id):
            return await reject(query)
        action, cid = query.matches[0].group(1), query.matches[0].group(2)
        channels = await list_channels()
        current = channels.get(cid)
        if not current:
            await query.answer("Channel no longer exists", show_alert=True)
            return
        if action == "remove":
            await remove_channel(cid)  # Indexed file records intentionally remain.
            await query.answer("Channel removed; indexed files were retained.")
        else:
            await save_channel(int(cid), current.get("title", cid), current.get("username"), not current.get("enabled", True))
            await query.answer("Channel status updated")
        # Render the updated listing inline without depending on a second click.
        channels = await list_channels()
        buttons = []
        for key, item in sorted(channels.items(), key=lambda x: x[1].get("title", "").lower()):
            label = "Enabled" if item.get("enabled", True) else "Disabled"
            buttons.append([InlineKeyboardButton(f"{item.get('title', key)} · {label}", callback_data=f"adm:toggle:{key}")])
            buttons.append([InlineKeyboardButton(f"Remove {item.get('title', key)}", callback_data=f"adm:remove:{key}")])
        buttons.append([InlineKeyboardButton("Back", callback_data="adm:home")])
        await query.message.edit_reply_markup(InlineKeyboardMarkup(buttons))

    @app.on_message(filters.command("addchannel"))
    async def add_channel(_, message):
        if not message.from_user or not await is_admin(message.from_user.id):
            return
        if len(message.command) < 2:
            pending_add_channel[message.from_user.id] = time.monotonic() + 600
            return await message.reply_text("Send the channel ID (for example, -1001234567890) or public username (for example, @mychannel) in your next message. The bot must be a channel administrator.")
        await add_verified_channel(message, message.command[1].strip())

    @app.on_message(filters.text, group=-1)
    async def add_channel_reply(_, message):
        if not message.from_user:
            return
        expires_at = pending_add_channel.get(message.from_user.id)
        if not expires_at:
            return
        if time.monotonic() >= expires_at:
            pending_add_channel.pop(message.from_user.id, None)
            return
        if not message.text or message.text.lstrip().startswith("/"):
            return
        pending_add_channel.pop(message.from_user.id, None)
        if not await is_admin(message.from_user.id):
            await message.reply_text("Not authorized.")
            raise StopPropagation
        await add_verified_channel(message, message.text.strip())
        raise StopPropagation

    @app.on_message(filters.command(["channels", "listchannels"]))
    async def show_channels(_, message):
        if not message.from_user or not await is_admin(message.from_user.id):
            return
        data = await list_channels()
        text = "\n".join(f"{key}: {v.get('title', 'Untitled')} — {'enabled' if v.get('enabled', True) else 'disabled'}" for key, v in data.items())
        await message.reply_text(text or "No database channels configured.")
