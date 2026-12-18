from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.channels import list_channels

def register(app, cfg):
    def admin(uid): return uid==cfg.owner_id or uid in cfg.admin_ids
    @app.on_message(filters.command("admin"))
    async def panel(_, message):
        if not admin(message.from_user.id): return
        await message.reply_text("MF Auto Filter Admin Panel",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Database channels",callback_data="adm:channels")]]))
    @app.on_callback_query(filters.regex(r"^adm:channels$"))
    async def channels(_, query):
        if not admin(query.from_user.id): return await query.answer("Unauthorized",show_alert=True)
        data=await list_channels()
        text="\n".join(f"{v.get('title')} — {k} ({'enabled' if v.get('enabled',True) else 'disabled'})" for k,v in data.items()) or "No channels configured. Add bot as admin and use /addchannel <id> in a future setup."
        await query.message.edit_text(text)
    @app.on_message(filters.command("addchannel"))
    async def add_channel(_, message):
        if not admin(message.from_user.id): return
        if len(message.command)<2:return await message.reply_text("Usage: /addchannel <channel_id or @username> (bot must be channel admin).")
        try:
            chat=await app.get_chat(message.command[1]); member=await app.get_chat_member(chat.id,"me")
            if member.status not in ("administrator","owner"): return await message.reply_text("Bot must be an administrator in that channel.")
            from database.channels import save_channel
            await save_channel(chat.id,chat.title or str(chat.id),chat.username,True)
            await message.reply_text(f"Channel enabled for indexing: {chat.title} ({chat.id})")
        except Exception: await message.reply_text("Could not verify that channel. Check the ID/link and ensure the bot has access.")
    @app.on_message(filters.command("channels"))
    async def show_channels(_, message):
        if not admin(message.from_user.id):return
        data=await list_channels()
        await message.reply_text("\n".join(f"{k}: {v.get('title')}" for k,v in data.items()) or "No channels configured.")
