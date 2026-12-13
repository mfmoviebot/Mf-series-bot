"""MF SERIES BOT — searchable Telegram file catalogue with admin controls."""
from __future__ import annotations

import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "catalog.sqlite3")))
DELETE_AFTER_SECONDS = 10 * 60
LOG = logging.getLogger("mf-series-bot")
ADMIN_IDS = {
    int(part.strip())
    for part in os.getenv("ADMIN_IDS", "").split(",")
    if part.strip().isdigit()
}


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def init_db() -> None:
    with connect_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                media_type TEXT NOT NULL,
                file_id TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_files_title ON files(title COLLATE NOCASE);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS delivery_deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                delete_at TEXT NOT NULL,
                done INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        # Bootstrap environment-provided Render settings without overwriting admin updates.
        for key, value in (("join_channel", os.getenv("FORCE_JOIN_CHANNEL", "")),
                           ("join_url", os.getenv("FORCE_JOIN_URL", ""))):
            if value:
                db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, value))


def get_setting(key: str, default: str = "") -> str:
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with connect_db() as db:
        db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def require_admin(update: Update) -> bool:
    user = update.effective_user
    if user and is_admin(user.id):
        return True
    if update.effective_message:
        await update.effective_message.reply_text("⛔ This command is for bot admins only.")
    return False


def admin_help() -> str:
    return (
        "<b>Admin controls</b>\n"
        "/add &lt;series title&gt; — then send/forward a file to add it\n"
        "/cancel — cancel an add operation\n"
        "/list [keyword] — list saved items\n"
        "/delete &lt;id&gt; — remove an item from search\n"
        "/setjoin &lt;@channel or ID&gt; &lt;join URL&gt; — configure required channel\n"
        "/channel — show join-channel settings\n"
        "/stats — catalogue and bot stats\n\n"
        "Supported uploads: document, video, audio, or animation."
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "<b>Welcome to MF SERIES BOT</b>\n\n"
        "Type a series name to search the catalogue. Choose a result button to request its file.\n"
        "Files are available only after joining the required channel and are removed from this chat after 10 minutes.",
        parse_mode=ParseMode.HTML,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = "Send a series title to search. Use /start to begin."
    if update.effective_user and is_admin(update.effective_user.id):
        text += "\n\n" + admin_help()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = (update.message.text or "").strip()
    if not query or query.startswith("/"):
        return
    with connect_db() as db:
        rows = db.execute(
            "SELECT id,title,media_type FROM files WHERE active=1 AND title LIKE ? "
            "ORDER BY title COLLATE NOCASE LIMIT 20",
            (f"%{query}%",),
        ).fetchall()
    if not rows:
        await update.message.reply_text(
            f"No files found for <b>{html.escape(query)}</b>.", parse_mode=ParseMode.HTML
        )
        return
    buttons = [
        [InlineKeyboardButton(f"{row['title']} · {row['media_type']}", callback_data=f"file:{row['id']}")]
        for row in rows
    ]
    await update.message.reply_text(
        f"Found {len(rows)} result(s) for <b>{html.escape(query)}</b>. Choose a file:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


def join_keyboard(file_id: int) -> InlineKeyboardMarkup:
    join_url = get_setting("join_url")
    buttons = []
    if join_url:
        buttons.append([InlineKeyboardButton("Join main channel", url=join_url)])
    buttons.append([InlineKeyboardButton("✅ I joined — verify", callback_data=f"check:{file_id}")])
    return InlineKeyboardMarkup(buttons)


async def is_joined(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    channel = get_setting("join_channel")
    if not channel:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
        status = str(member.status)
        return status in {"member", "administrator", "creator", "owner"} or bool(
            getattr(member, "is_member", False)
        )
    except TelegramError:
        LOG.exception("Unable to verify membership for configured channel %s", channel)
        return False


async def deliver_file(query, context: ContextTypes.DEFAULT_TYPE, file_id: int) -> None:
    with connect_db() as db:
        row = db.execute("SELECT * FROM files WHERE id=? AND active=1", (file_id,)).fetchone()
    if not row:
        await query.edit_message_text("That catalogue item is no longer available.")
        return
    user_id = query.from_user.id
    if get_setting("join_channel") and not await is_joined(context, user_id):
        await query.message.reply_text(
            "Please join the required main channel, then press verify to receive the file.",
            reply_markup=join_keyboard(file_id),
        )
        return

    chat_id = query.message.chat_id
    title = row["title"]
    media_type = row["media_type"]
    kwargs = {"chat_id": chat_id, "caption": f"{title}\n\nThis file message will be deleted in 10 minutes."}
    try:
        if media_type == "document":
            sent = await context.bot.send_document(document=row["file_id"], **kwargs)
        elif media_type == "video":
            sent = await context.bot.send_video(video=row["file_id"], **kwargs)
        elif media_type == "audio":
            sent = await context.bot.send_audio(audio=row["file_id"], **kwargs)
        elif media_type == "animation":
            sent = await context.bot.send_animation(animation=row["file_id"], **kwargs)
        else:
            await query.message.reply_text("Unsupported file type. Please contact an admin.")
            return
        delete_at = (datetime.now(timezone.utc) + timedelta(seconds=DELETE_AFTER_SECONDS)).isoformat()
        with connect_db() as db:
            db.execute(
                "INSERT INTO delivery_deletions(chat_id,message_id,delete_at) VALUES(?,?,?)",
                (chat_id, sent.message_id, delete_at),
            )
        await query.answer("File sent. It will be deleted in 10 minutes.", show_alert=True)
    except TelegramError:
        LOG.exception("File delivery failed for catalogue item %s", file_id)
        await query.message.reply_text("Could not send that file. Please tell an admin.")


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        action, value = query.data.split(":", 1)
        file_id = int(value)
    except (ValueError, AttributeError):
        return
    if action == "file":
        if get_setting("join_channel") and not await is_joined(context, query.from_user.id):
            await query.message.reply_text(
                "To get this file, join the main channel and then verify your membership.",
                reply_markup=join_keyboard(file_id),
            )
            return
        await deliver_file(query, context, file_id)
    elif action == "check":
        if not get_setting("join_channel") or await is_joined(context, query.from_user.id):
            await deliver_file(query, context, file_id)
        else:
            await query.message.reply_text(
                "I can't see that you've joined yet. Join the channel and try verification again.",
                reply_markup=join_keyboard(file_id),
            )


async def add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    title = " ".join(context.args).strip()
    if not title:
        await update.message.reply_text("Usage: /add <series title>, then send or forward the file.")
        return
    context.user_data["pending_add_title"] = title
    await update.message.reply_text(
        f"Now send or forward the file for <b>{html.escape(title)}</b>.\n"
        "Supported: document, video, audio, animation. Use /cancel to stop.",
        parse_mode=ParseMode.HTML,
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    context.user_data.pop("pending_add_title", None)
    await update.message.reply_text("Add operation cancelled.")


async def receive_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    title = context.user_data.get("pending_add_title")
    if not title or not update.effective_user or not is_admin(update.effective_user.id):
        return
    message = update.effective_message
    file_id = None
    media_type = None
    if message.document:
        file_id, media_type = message.document.file_id, "document"
    elif message.video:
        file_id, media_type = message.video.file_id, "video"
    elif message.audio:
        file_id, media_type = message.audio.file_id, "audio"
    elif message.animation:
        file_id, media_type = message.animation.file_id, "animation"
    if not file_id:
        await message.reply_text("That file type isn't supported. Send a document, video, audio, or animation.")
        return
    with connect_db() as db:
        cursor = db.execute(
            "INSERT INTO files(title,media_type,file_id,added_by,created_at) VALUES(?,?,?,?,?)",
            (title, media_type, file_id, update.effective_user.id, datetime.now(timezone.utc).isoformat()),
        )
        item_id = cursor.lastrowid
    context.user_data.pop("pending_add_title", None)
    await message.reply_text(f"Added catalogue item #{item_id}: {html.escape(title)} ({media_type}).", parse_mode=ParseMode.HTML)


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    keyword = " ".join(context.args).strip()
    with connect_db() as db:
        if keyword:
            rows = db.execute(
                "SELECT id,title,media_type FROM files WHERE active=1 AND title LIKE ? ORDER BY id DESC LIMIT 50",
                (f"%{keyword}%",),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id,title,media_type FROM files WHERE active=1 ORDER BY id DESC LIMIT 50"
            ).fetchall()
    if not rows:
        await update.message.reply_text("No active items found.")
        return
    lines = [f"#{r['id']} · {html.escape(r['title'])} · {r['media_type']}" for r in rows]
    await update.message.reply_text("<b>Catalogue items</b>\n" + "\n".join(lines), parse_mode=ParseMode.HTML)


async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /delete <id>")
        return
    with connect_db() as db:
        cursor = db.execute("UPDATE files SET active=0 WHERE id=? AND active=1", (int(context.args[0]),))
    await update.message.reply_text("Item removed from search." if cursor.rowcount else "Active item not found.")


async def setjoin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if len(context.args) != 2:
        await update.message.reply_text("Usage: /setjoin <@channel or numeric channel ID> <public/invite join URL>")
        return
    channel, url = context.args
    if not url.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")):
        await update.message.reply_text("Join URL should be a Telegram link, for example https://t.me/yourchannel")
        return
    set_setting("join_channel", channel)
    set_setting("join_url", url)
    await update.message.reply_text(
        "Required channel saved. Make the bot an administrator in that channel so it can verify membership."
    )


async def channel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    channel = get_setting("join_channel")
    url = get_setting("join_url")
    await update.message.reply_text(
        f"Required channel: {html.escape(channel or 'not configured')}\nJoin link: {html.escape(url or 'not configured')}",
        parse_mode=ParseMode.HTML,
    )


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    with connect_db() as db:
        total = db.execute("SELECT COUNT(*) AS n FROM files WHERE active=1").fetchone()["n"]
        queued = db.execute("SELECT COUNT(*) AS n FROM delivery_deletions WHERE done=0").fetchone()["n"]
    await update.message.reply_text(f"Active catalogue files: {total}\nPending timed deletions: {queued}")


async def deletion_worker(app: Application) -> None:
    while True:
        now = datetime.now(timezone.utc).isoformat()
        with connect_db() as db:
            due = db.execute(
                "SELECT id,chat_id,message_id FROM delivery_deletions WHERE done=0 AND delete_at<=? LIMIT 100",
                (now,),
            ).fetchall()
        for row in due:
            try:
                await app.bot.delete_message(chat_id=row["chat_id"], message_id=row["message_id"])
            except TelegramError:
                # Mark complete to avoid an endless retry if the message was removed already.
                LOG.info("Timed deletion could not remove message %s; marking complete", row["message_id"])
            with connect_db() as db:
                db.execute("UPDATE delivery_deletions SET done=1 WHERE id=?", (row["id"],))
        await asyncio.sleep(15)


async def post_init(app: Application) -> None:
    app.create_task(deletion_worker(app), name="timed-message-deletion-worker")


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN environment variable.")
    if not ADMIN_IDS:
        LOG.warning("ADMIN_IDS is empty; no Telegram user can use admin commands.")
    init_db()
    app = Application.builder().token(token).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("admin", help_command))
    app.add_handler(CommandHandler("add", add_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(CommandHandler("setjoin", setjoin_command))
    app.add_handler(CommandHandler("channel", channel_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CallbackQueryHandler(button_handler, pattern=r"^(file|check):\d+$"))
    file_filter = filters.Document.ALL | filters.VIDEO | filters.AUDIO | filters.ANIMATION
    app.add_handler(MessageHandler(file_filter, receive_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    LOG.info("Starting MF SERIES BOT polling worker")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    main()
