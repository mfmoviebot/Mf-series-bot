"""MF SERIES BOT — Firestore-backed searchable Telegram file catalogue."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

LOG = logging.getLogger("mf-series-bot")
DELETE_AFTER_SECONDS = 600


def init_firestore():
    """Initialize Firebase Admin from a service-account JSON secret in Render."""
    if firebase_admin._apps:
        return firestore.client()
    raw = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise SystemExit("Set FIREBASE_SERVICE_ACCOUNT_JSON in Render environment variables.")
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit("FIREBASE_SERVICE_ACCOUNT_JSON must contain valid service-account JSON.") from exc
    app = firebase_admin.initialize_app(credentials.Certificate(info))
    return firestore.client(app=app)


def cfg(db, key: str, default: str = "") -> str:
    doc = db.collection("config").document(key).get()
    return str(doc.to_dict().get("value", default)) if doc.exists else default


def set_cfg(db, key: str, value: str) -> None:
    db.collection("config").document(key).set({"value": value, "updated_at": firestore.SERVER_TIMESTAMP})


def admin_exists(db, user_id: int) -> bool:
    return db.collection("admins").document(str(user_id)).get().exists


def is_admin(db, user_id: int) -> bool:
    return admin_exists(db, user_id)


def query_catalog(db, query: str):
    # Firestore does not provide substring matching; this bounded scan is suitable
    # for a small/medium catalogue. Use a dedicated search service at larger scale.
    docs = db.collection("files").where("active", "==", True).limit(3000).stream()
    needle = query.casefold()
    found = []
    for doc in docs:
        item = doc.to_dict()
        if needle in str(item.get("title", "")).casefold():
            item["id"] = doc.id
            found.append(item)
    found.sort(key=lambda item: item.get("title", "").casefold())
    return found[:20]


def get_file(db, item_id: str):
    snap = db.collection("files").document(item_id).get()
    if not snap.exists:
        return None
    item = snap.to_dict()
    return item if item.get("active", True) else None


def save_file(db, title: str, media_type: str, file_id: str, added_by: int) -> str:
    ref = db.collection("files").document()
    ref.set({
        "title": title,
        "media_type": media_type,
        "file_id": file_id,
        "added_by": added_by,
        "created_at": firestore.SERVER_TIMESTAMP,
        "active": True,
    })
    return ref.id


def list_files(db, keyword: str = ""):
    docs = db.collection("files").where("active", "==", True).limit(3000).stream()
    rows = []
    for doc in docs:
        item = doc.to_dict()
        if not keyword or keyword.casefold() in str(item.get("title", "")).casefold():
            rows.append((doc.id, item))
    rows.sort(key=lambda pair: pair[1].get("title", "").casefold())
    return rows[:50]


def count_docs(db, collection: str) -> int:
    return sum(1 for _ in db.collection(collection).limit(10000).stream())


def create_deletion(db, chat_id: int, message_id: int) -> None:
    db.collection("deletions").add({
        "chat_id": chat_id,
        "message_id": message_id,
        "delete_at": datetime.now(timezone.utc) + timedelta(seconds=DELETE_AFTER_SECONDS),
        "done": False,
    })


def due_deletions(db):
    docs = db.collection("deletions").where("done", "==", False).limit(200).stream()
    now = datetime.now(timezone.utc)
    result = []
    for doc in docs:
        item = doc.to_dict()
        at = item.get("delete_at")
        if at and at <= now:
            item["id"] = doc.id
            result.append(item)
    return result


def finish_deletion(db, doc_id: str) -> None:
    db.collection("deletions").document(doc_id).update({"done": True})


async def require_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    db = context.application.bot_data["db"]
    if user and await asyncio.to_thread(is_admin, db, user.id):
        return True
    if update.effective_message:
        await update.effective_message.reply_text("⛔ Admin only.")
    return False


def admin_help() -> str:
    return (
        "<b>Admin commands</b>\n"
        "/claim &lt;one-time code&gt; — first-admin setup (code is in Render logs)\n"
        "/add &lt;series title&gt; — then send/forward a file\n"
        "/cancel — cancel pending add\n"
        "/list [keyword] — list active catalogue files\n"
        "/delete &lt;document ID&gt; — remove a file from search\n"
        "/set_storage &lt;channel ID or off&gt; — archive incoming files to a channel\n"
        "/set_join &lt;channel ID or off&gt; [join URL] — force-join configuration\n"
        "/config — show non-secret settings\n"
        "/admin_add &lt;Telegram user ID&gt; /admin_remove &lt;ID&gt;\n"
        "/admins /stats"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "<b>Welcome to MF SERIES BOT</b>\n\nSend a series title to search the catalogue. "
        "Choose an inline button to request a file. If required, join the main channel first. "
        "Delivered file messages are scheduled for deletion after 10 minutes.",
        parse_mode=ParseMode.HTML,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = "Send a series title to search. Use /start to begin."
    if update.effective_user and await asyncio.to_thread(
        is_admin, context.application.bot_data["db"], update.effective_user.id
    ):
        text += "\n\n" + admin_help()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = (update.message.text or "").strip()
    if not query or query.startswith("/"):
        return
    rows = await asyncio.to_thread(query_catalog, context.application.bot_data["db"], query)
    if not rows:
        await update.message.reply_text(f"No files found for <b>{html.escape(query)}</b>.", parse_mode=ParseMode.HTML)
        return
    keyboard = [[InlineKeyboardButton(
        f"{row.get('title', 'Series')} · {row.get('media_type', 'file')}",
        callback_data=f"file:{row['id']}",
    )] for row in rows]
    await update.message.reply_text(
        f"Found {len(rows)} result(s) for <b>{html.escape(query)}</b>. Choose a file:",
        parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(keyboard),
    )


def join_keyboard(context: ContextTypes.DEFAULT_TYPE, item_id: str) -> InlineKeyboardMarkup:
    db = context.application.bot_data["db"]
    url = cfg(db, "force_join_url")
    buttons = []
    if url:
        buttons.append([InlineKeyboardButton("Join main channel", url=url)])
    buttons.append([InlineKeyboardButton("✅ I joined — verify", callback_data=f"check:{item_id}")])
    return InlineKeyboardMarkup(buttons)


async def user_joined(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    db = context.application.bot_data["db"]
    channel = cfg(db, "force_join_channel_id")
    if not channel:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
        return str(member.status) in {"member", "administrator", "creator", "owner"} or bool(
            getattr(member, "is_member", False)
        )
    except TelegramError:
        LOG.exception("Membership check failed for force-join channel %s", channel)
        return False


async def send_catalog_file(query, context: ContextTypes.DEFAULT_TYPE, item_id: str) -> None:
    db = context.application.bot_data["db"]
    item = await asyncio.to_thread(get_file, db, item_id)
    if not item:
        await query.message.reply_text("That catalogue file is no longer available.")
        return
    chat_id = query.message.chat_id
    args = {
        "chat_id": chat_id,
        "caption": f"{item.get('title', 'Series')}\n\nThis file message will be deleted in 10 minutes.",
    }
    try:
        kind = item.get("media_type")
        if kind == "document":
            sent = await context.bot.send_document(document=item["file_id"], **args)
        elif kind == "video":
            sent = await context.bot.send_video(video=item["file_id"], **args)
        elif kind == "audio":
            sent = await context.bot.send_audio(audio=item["file_id"], **args)
        elif kind == "animation":
            sent = await context.bot.send_animation(animation=item["file_id"], **args)
        else:
            await query.message.reply_text("Unsupported file type; contact an admin.")
            return
        await asyncio.to_thread(create_deletion, db, chat_id, sent.message_id)
    except TelegramError:
        LOG.exception("Failed sending catalogue document %s", item_id)
        await query.message.reply_text("Could not send that file. Please tell an admin.")


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        action, item_id = query.data.split(":", 1)
    except (AttributeError, ValueError):
        return
    if action not in {"file", "check"}:
        return
    db = context.application.bot_data["db"]
    item = await asyncio.to_thread(get_file, db, item_id)
    if not item:
        await query.message.reply_text("That catalogue file is no longer available.")
        return
    channel = cfg(db, "force_join_channel_id")
    if channel and not await user_joined(context, query.from_user.id):
        await query.message.reply_text(
            "Please join the required main channel and then verify your membership.",
            reply_markup=join_keyboard(context, item_id),
        )
        return
    await send_catalog_file(query, context, item_id)


async def claim_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    code = " ".join(context.args).strip()
    app = context.application
    db = app.bot_data["db"]
    lock = app.bot_data["claim_lock"]
    if not code or not secrets.compare_digest(code, app.bot_data.get("setup_code", "")):
        await update.message.reply_text("Invalid setup code. The first-admin code is shown in Render logs at startup.")
        return
    async with lock:
        if await asyncio.to_thread(count_docs, db, "admins"):
            app.bot_data["setup_code"] = ""
            await update.message.reply_text("An admin is already configured. Ask an existing admin to add you.")
            return
        user = update.effective_user
        await asyncio.to_thread(
            db.collection("admins").document(str(user.id)).set,
            {"user_id": user.id, "added_at": firestore.SERVER_TIMESTAMP, "role": "owner"},
        )
        app.bot_data["setup_code"] = ""
    await update.message.reply_text("You are now the owner admin. Use /admin for controls.")


async def add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    title = " ".join(context.args).strip()
    if not title:
        await update.message.reply_text("Usage: /add <series title>, then send or forward the file.")
        return
    context.user_data["pending_add_title"] = title
    await update.message.reply_text(
        f"Send or forward the authorized file for <b>{html.escape(title)}</b>. "
        "Supported: document, video, audio, animation. /cancel stops.", parse_mode=ParseMode.HTML,
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    context.user_data.pop("pending_add_title", None)
    await update.message.reply_text("Add cancelled.")


async def receive_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    title = context.user_data.get("pending_add_title")
    user = update.effective_user
    db = context.application.bot_data["db"]
    if not title or not user or not await asyncio.to_thread(is_admin, db, user.id):
        return
    message = update.effective_message
    media_type, file_id = None, None
    if message.document:
        media_type, file_id = "document", message.document.file_id
    elif message.video:
        media_type, file_id = "video", message.video.file_id
    elif message.audio:
        media_type, file_id = "audio", message.audio.file_id
    elif message.animation:
        media_type, file_id = "animation", message.animation.file_id
    if not file_id:
        await message.reply_text("Unsupported file type. Send a document, video, audio, or animation.")
        return
    storage_channel = cfg(db, "storage_channel_id")
    if storage_channel:
        try:
            await context.bot.copy_message(
                chat_id=storage_channel, from_chat_id=message.chat_id, message_id=message.message_id
            )
        except TelegramError:
            LOG.exception("Could not archive uploaded file to storage channel %s", storage_channel)
            await message.reply_text("Could not copy the file to the configured storage channel; catalogue unchanged.")
            return
    doc_id = await asyncio.to_thread(save_file, db, title, media_type, file_id, user.id)
    context.user_data.pop("pending_add_title", None)
    await message.reply_text(f"Added <b>{html.escape(title)}</b> to Firebase catalogue (ID <code>{doc_id}</code>).", parse_mode=ParseMode.HTML)


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    rows = await asyncio.to_thread(list_files, db, " ".join(context.args).strip())
    if not rows:
        await update.message.reply_text("No active catalogue files.")
        return
    lines = [f"<code>{doc_id}</code> · {html.escape(item.get('title', ''))} · {item.get('media_type', '')}" for doc_id, item in rows]
    await update.message.reply_text("<b>Active catalogue files</b>\n" + "\n".join(lines), parse_mode=ParseMode.HTML)


async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /delete <document ID>")
        return
    ref = context.application.bot_data["db"].collection("files").document(context.args[0])
    snap = await asyncio.to_thread(ref.get)
    if not snap.exists:
        await update.message.reply_text("Catalogue item not found.")
        return
    await asyncio.to_thread(ref.update, {"active": False})
    await update.message.reply_text("Item removed from search.")


async def set_storage_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await update.message.reply_text("Usage: /set_storage <channel ID or off>")
        return
    value = "" if context.args[0].lower() == "off" else context.args[0]
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "storage_channel_id", value)
    await update.message.reply_text(
        "Storage channel disabled." if not value else
        "Storage channel saved. Add the bot there with permission to post messages."
    )


async def set_join_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or len(context.args) not in {1, 2}:
        await update.message.reply_text("Usage: /set_join <channel ID or off> [Telegram join URL]")
        return
    db = context.application.bot_data["db"]
    channel = "" if context.args[0].lower() == "off" else context.args[0]
    url = context.args[1] if len(context.args) == 2 else ""
    if url and not url.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")):
        await update.message.reply_text("Join URL must be a Telegram link.")
        return
    await asyncio.to_thread(set_cfg, db, "force_join_channel_id", channel)
    if url:
        await asyncio.to_thread(set_cfg, db, "force_join_url", url)
    if not channel:
        await asyncio.to_thread(set_cfg, db, "force_join_url", "")
    await update.message.reply_text(
        "Force-join disabled." if not channel else
        "Force-join channel saved. Add the bot as channel administrator so it can verify membership."
    )


async def config_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    storage = await asyncio.to_thread(cfg, db, "storage_channel_id", "not set")
    join = await asyncio.to_thread(cfg, db, "force_join_channel_id", "not set")
    url = await asyncio.to_thread(cfg, db, "force_join_url", "not set")
    await update.message.reply_text(
        f"Storage channel ID: <code>{html.escape(storage or 'not set')}</code>\n"
        f"Force-join channel ID: <code>{html.escape(join or 'not set')}</code>\n"
        f"Force-join URL: {html.escape(url or 'not set')}", parse_mode=ParseMode.HTML,
    )


async def admin_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /admin_add <numeric Telegram user ID>")
        return
    uid = int(context.args[0])
    await asyncio.to_thread(
        context.application.bot_data["db"].collection("admins").document(str(uid)).set,
        {"user_id": uid, "added_by": update.effective_user.id, "added_at": firestore.SERVER_TIMESTAMP, "role": "admin"},
    )
    await update.message.reply_text(f"Admin {uid} added.")


async def admin_remove_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /admin_remove <numeric Telegram user ID>")
        return
    uid = int(context.args[0])
    if uid == update.effective_user.id:
        await update.message.reply_text("You cannot remove your own admin access with this command.")
        return
    await asyncio.to_thread(context.application.bot_data["db"].collection("admins").document(str(uid)).delete)
    await update.message.reply_text(f"Admin {uid} removed if present.")


async def admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    docs = await asyncio.to_thread(lambda: list(db.collection("admins").stream()))
    await update.message.reply_text("Admins: " + (", ".join(doc.id for doc in docs) or "none"))


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    total = await asyncio.to_thread(count_docs, db, "files")
    await update.message.reply_text(f"Catalogue records: {total}\nDeletion queue is stored in Firestore.")


async def deletion_worker(app: Application) -> None:
    db = app.bot_data["db"]
    while True:
        rows = await asyncio.to_thread(due_deletions, db)
        for item in rows:
            try:
                await app.bot.delete_message(chat_id=item["chat_id"], message_id=item["message_id"])
            except TelegramError:
                LOG.info("Message %s unavailable for timed deletion", item.get("message_id"))
            try:
                await asyncio.to_thread(finish_deletion, db, item["id"])
            except Exception:
                LOG.exception("Could not mark deletion task complete")
        await asyncio.sleep(15)


async def post_init(app: Application) -> None:
    db = app.bot_data["db"]
    if await asyncio.to_thread(count_docs, db, "admins") == 0:
        code = secrets.token_urlsafe(10)
        app.bot_data["setup_code"] = code
        LOG.warning("FIRST ADMIN SETUP: DM the bot /claim %s (one-time code; do not share)", code)
    else:
        app.bot_data["setup_code"] = ""
    app.create_task(deletion_worker(app), name="firestore-timed-message-deletion")


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN environment variable.")
    db = init_firestore()
    app = Application.builder().token(token).post_init(post_init).build()
    app.bot_data["db"] = db
    app.bot_data["claim_lock"] = asyncio.Lock()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("admin", help_command))
    app.add_handler(CommandHandler("claim", claim_command))
    app.add_handler(CommandHandler("add", add_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(CommandHandler("set_storage", set_storage_command))
    app.add_handler(CommandHandler("set_join", set_join_command))
    app.add_handler(CommandHandler("config", config_command))
    app.add_handler(CommandHandler("admin_add", admin_add_command))
    app.add_handler(CommandHandler("admin_remove", admin_remove_command))
    app.add_handler(CommandHandler("admins", admins_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CallbackQueryHandler(callbacks, pattern=r"^(file|check):"))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.AUDIO | filters.ANIMATION, receive_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    LOG.info("Starting MF SERIES BOT with Firestore catalogue")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    main()
