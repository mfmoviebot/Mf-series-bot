"""Telegram commands and review controls for Firebase-backed title requests."""
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import requests as request_db
from database.users import touch_user
from helpers.permissions import require_admin, PermissionDenied


def register(app, cfg):
    @app.on_message(filters.command("request"))
    async def request(_, message):
        if not message.from_user:
            return
        await touch_user(message.from_user)
        text = " ".join(message.command[1:]).strip() if len(message.command) > 1 else ""
        if not text:
            return await message.reply_text("Usage: /request <movie or series title>")
        try:
            key = await request_db.create_request(message.from_user.id, text)
        except ValueError as exc:
            return await message.reply_text(str(exc))
        await message.reply_text(f"Request received (#{key}). Status: pending.")

    @app.on_message(filters.command("myrequests"))
    async def my_requests(_, message):
        if not message.from_user:
            return
        rows = await request_db.list_user_requests(message.from_user.id, limit=10)
        if not rows:
            return await message.reply_text("You have no requests yet.")
        body = "\n".join(f"• {row['text']} — {row['status']}" for row in rows)
        await message.reply_text("Your recent requests:\n" + body)

    @app.on_message(filters.command("request_queue"))
    async def request_queue(_, message):
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
        except (PermissionDenied, AttributeError):
            return await message.reply_text("Not authorized.")
        rows = await request_db.list_requests(status="pending", limit=10)
        if not rows:
            return await message.reply_text("No pending requests.")
        for row in rows:
            key = row["request_id"]
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("Approve", callback_data=f"req:approved:{key}"),
                InlineKeyboardButton("Reject", callback_data=f"req:rejected:{key}"),
            ]])
            await message.reply_text(f"Request #{key} from {row['user_id']}: {row['text']}", reply_markup=keyboard)

    @app.on_callback_query(filters.regex(r"^req:(approved|rejected):([A-Za-z0-9_-]{1,40})$"))
    async def review(_, query):
        try:
            await require_admin(query.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await query.answer("Not authorized", show_alert=True)
        status, request_id = query.matches[0].group(1), query.matches[0].group(2)
        try:
            row = await request_db.update_request_status(request_id, status, query.from_user.id)
        except (LookupError, ValueError) as exc:
            return await query.answer(str(exc), show_alert=True)
        label = "Approved" if status == "approved" else "Rejected"
        await query.message.edit_text(f"{label}: {row['text']} (request #{request_id})")
        try:
            await app.send_message(row["user_id"], f"Your request ‘{row['text']}’ was {status}.")
        except Exception:
            pass  # The request state is already saved; inaccessible users do not undo review.
        await query.answer(label)
