"""MF SERIES BOT — Realtime-Database-backed searchable Telegram file catalogue."""
from __future__ import annotations

import asyncio
import html
import hashlib
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import firebase_admin
from firebase_admin import credentials, db as firebase_db
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError, RetryAfter
from telegram.ext import (
    Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, TypeHandler, filters,
)

LOG = logging.getLogger("mf-series-bot")
DELETE_AFTER_SECONDS = 900
SEARCH_PAGE_SIZE = 10
SEARCH_MAX_RESULTS = 500
SEARCH_SESSION_TTL = 3600
SEARCH_SESSION_LIMIT = 50
FREE_DAILY_FILE_LIMIT = 10
FREE_QUOTA_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
DEFAULT_START_MESSAGE = (
    "✨ <b>Welcome to MF Series</b> ✨\n\n"
    "Your series-file concierge is ready. Send a series title and I’ll find matching files for you.\n\n"
    "📌 <b>Your plan</b>\n"
    "Free access includes 10 file deliveries per day. Premium removes the daily limit and unlocks <b>Send All</b> for the current results page.\n\n"
    "Choose any result to receive it. If channel membership is required, join the channel and verify your access. Delivered files are automatically removed after 15 minutes.\n\n"
    "Whenever you’re ready, send a series title."
)
DEFAULT_MOVIE_BOT_URL = "https://t.me/mf_movie_bor"


FIREBASE_APP = None


def init_realtime_database():
    """Initialize Firebase Admin using a service-account secret and RTDB URL."""
    global FIREBASE_APP
    if firebase_admin._apps:
        FIREBASE_APP = firebase_admin.get_app()
        return FIREBASE_APP
    raw = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    database_url = os.getenv("FIREBASE_DATABASE_URL", "").strip()
    if not raw:
        raise SystemExit("Set FIREBASE_SERVICE_ACCOUNT_JSON in Render environment variables.")
    if not database_url:
        raise SystemExit("Set FIREBASE_DATABASE_URL to your Firebase Realtime Database URL.")
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit("FIREBASE_SERVICE_ACCOUNT_JSON must contain valid service-account JSON.") from exc
    FIREBASE_APP = firebase_admin.initialize_app(
        credentials.Certificate(info), {"databaseURL": database_url}
    )
    return FIREBASE_APP


def ref(db, path: str):
    return firebase_db.reference(path.strip("/"), app=db)


def cfg(db, key: str, default: str = "") -> str:
    value = ref(db, f"config/{key}").get()
    if isinstance(value, dict):
        value = value.get("value", default)
    return str(value) if value not in (None, "") else default


def set_cfg(db, key: str, value: str) -> None:
    ref(db, f"config/{key}").set(value)


def get_removed_text(db) -> list[str]:
    value = ref(db, "config/remove_text").get()
    if isinstance(value, dict):
        value = [value[key] for key in sorted(value, key=lambda key: str(key))]
    elif isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            continue
        item = item.strip()
        key = item.casefold()
        if item and key not in seen:
            result.append(item)
            seen.add(key)
    return result


def add_removed_text(db, text: str) -> bool:
    text = text.strip()
    terms = get_removed_text(db)
    if any(term.casefold() == text.casefold() for term in terms):
        return False
    terms.append(text)
    ref(db, "config/remove_text").set(terms)
    return True


def edit_removed_text(db, old_text: str, new_text: str) -> bool:
    terms = get_removed_text(db)
    index = next((i for i, term in enumerate(terms) if term.casefold() == old_text.casefold()), None)
    if index is None:
        return False
    terms.pop(index)
    new_text = new_text.strip()
    if new_text and not any(term.casefold() == new_text.casefold() for term in terms):
        terms.insert(index, new_text)
    ref(db, "config/remove_text").set(terms)
    return True


def filter_display_text(db, text: str) -> str:
    """Remove configured literal terms from user-visible titles, not stored titles."""
    result = str(text or "")
    for term in sorted(get_removed_text(db), key=len, reverse=True):
        result = re.sub(re.escape(term), "", result, flags=re.IGNORECASE)
    result = re.sub(r"\s+", " ", result)
    result = re.sub(r"\s+([,.;:!?])", r"\1", result)
    result = result.strip(" \t\r\n._-–—|@")
    return result or "File"


def force_join_required(db) -> bool:
    channel = cfg(db, "force_join_channel_id")
    enabled = cfg(db, "force_join_enabled", "true" if channel else "false").lower()
    return bool(channel) and enabled in {"1", "true", "yes", "on"}


def admin_exists(db, user_id: int) -> bool:
    return ref(db, f"admins/{user_id}").get() is not None


def is_admin(db, user_id: int) -> bool:
    return admin_exists(db, user_id)


def is_premium(db, user_id: int) -> bool:
    record = ref(db, f"premium/{user_id}").get()
    try:
        return isinstance(record, dict) and float(record.get("expires_at", 0)) > time.time()
    except (TypeError, ValueError):
        return False


def grant_premium(db, user_id: int, days: int, granted_by: int) -> float:
    expires_at = time.time() + days * 86400
    ref(db, f"premium/{user_id}").set({
        "user_id": user_id,
        "expires_at": expires_at,
        "duration_days": days,
        "granted_by": granted_by,
        "granted_at": time.time(),
    })
    return expires_at


def active_premium_users(db) -> list[dict]:
    premiums = ref(db, "premium").get() or {}
    users = ref(db, "users").get() or {}
    if not isinstance(premiums, dict):
        return []
    if not isinstance(users, dict):
        users = {}
    now = time.time()
    active = []
    for raw_id, record in premiums.items():
        if not isinstance(record, dict):
            continue
        try:
            expires_at = float(record.get("expires_at", 0))
        except (TypeError, ValueError):
            continue
        if expires_at <= now:
            continue
        user_id = str(record.get("user_id", raw_id))
        profile = users.get(user_id, {})
        profile = profile if isinstance(profile, dict) else {}
        active.append({
            "user_id": user_id,
            "username": str(profile.get("username", "")),
            "first_name": str(profile.get("first_name", "")),
            "expires_at": expires_at,
        })
    return sorted(active, key=lambda row: row["expires_at"])


def set_premium_expiration(db, user_id: int, expires_at: float, edited_by: int) -> bool:
    premium_ref = ref(db, f"premium/{user_id}")
    record = premium_ref.get()
    if not isinstance(record, dict):
        return False
    premium_ref.update({
        "expires_at": float(expires_at),
        "edited_by": edited_by,
        "edited_at": datetime.now(timezone.utc).isoformat(),
    })
    return True


def remove_premium(db, user_id: int) -> bool:
    premium_ref = ref(db, f"premium/{user_id}")
    if premium_ref.get() is None:
        return False
    premium_ref.delete()
    return True


def reserve_daily_file(db, user_id: int) -> bool:
    day = datetime.now(FREE_QUOTA_TIMEZONE).date().isoformat()
    decision = {"allowed": False}

    def reserve(current):
        current = current if isinstance(current, dict) and current.get("date") == day else {"date": day, "count": 0}
        count = int(current.get("count", 0) or 0)
        if count >= FREE_DAILY_FILE_LIMIT:
            decision["allowed"] = False
            return current
        decision["allowed"] = True
        return {"date": day, "count": count + 1}

    result = ref(db, f"daily_downloads/{user_id}").transaction(reserve)
    return decision["allowed"] and isinstance(result, dict) and result.get("date") == day


def release_daily_file(db, user_id: int) -> None:
    day = datetime.now(FREE_QUOTA_TIMEZONE).date().isoformat()

    def release(current):
        if not isinstance(current, dict) or current.get("date") != day:
            return current
        return {"date": day, "count": max(0, int(current.get("count", 0) or 0) - 1)}

    ref(db, f"daily_downloads/{user_id}").transaction(release)


def daily_file_count(db, user_id: int) -> int:
    record = ref(db, f"daily_downloads/{user_id}").get()
    day = datetime.now(FREE_QUOTA_TIMEZONE).date().isoformat()
    if not isinstance(record, dict) or record.get("date") != day:
        return 0
    try:
        return max(0, int(record.get("count", 0) or 0))
    except (TypeError, ValueError):
        return 0


def maintenance_enabled(db) -> bool:
    return cfg(db, "bot_maintenance_mode", "false").casefold() in {"1", "true", "yes", "on"}


def normalize_search_text(value: str) -> str:
    """Ignore separators so filename punctuation and query spacing both match."""
    return "".join(character for character in str(value).casefold() if character.isalnum())


def query_catalog(db, query: str):
    # Realtime Database has no substring search; scan a bounded catalogue.
    data = ref(db, "files").get() or {}
    needle = normalize_search_text(query)
    found = []
    if isinstance(data, dict):
        for item_id, item in list(data.items())[:3000]:
            if isinstance(item, dict) and item.get("active", True) and needle in normalize_search_text(item.get("title", "")):
                item = dict(item)
                item["id"] = item_id
                found.append(item)
    found.sort(key=lambda item: item.get("title", "").casefold())
    return found[:SEARCH_MAX_RESULTS]


def get_file(db, item_id: str):
    item = ref(db, f"files/{item_id}").get()
    return item if isinstance(item, dict) and item.get("active", True) else None


def save_file(db, title: str, media_type: str, file_id: str, added_by: int, file_size: int = 0) -> str:
    item_ref = ref(db, "files").push()
    item_ref.set({
        "title": title,
        "media_type": media_type,
        "file_id": file_id,
        "file_size": int(file_size or 0),
        "added_by": added_by,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "active": True,
    })
    increment_counter(db, "total_file_receives")
    return item_ref.key


def file_id_exists(db, file_id: str) -> bool:
    """Avoid cataloguing the same Telegram file twice when it is forwarded again."""
    data = ref(db, "files").get() or {}
    if not isinstance(data, dict):
        return False
    return any(isinstance(item, dict) and item.get("file_id") == file_id for item in data.values())


def message_media(message):
    if message.document:
        return "document", message.document.file_id, message.document.file_name, message.document.file_size
    if message.video:
        return "video", message.video.file_id, message.video.file_name, message.video.file_size
    if message.audio:
        return "audio", message.audio.file_id, message.audio.file_name, message.audio.file_size
    if message.animation:
        return "animation", message.animation.file_id, message.animation.file_name, message.animation.file_size
    return None, None, None, 0


def format_file_size(size: int) -> str:
    if not size or size < 0:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.0f}{unit}"
        value /= 1000
    return "?"


async def search_button_label(context: ContextTypes.DEFAULT_TYPE, db, row: dict) -> str:
    size = int(row.get("file_size", 0) or 0)
    if not size:
        try:
            remote_file = await context.bot.get_file(row["file_id"])
            size = int(remote_file.file_size or 0)
            if size and row.get("id"):
                await asyncio.to_thread(ref(db, f"files/{row['id']}").update, {"file_size": size})
        except TelegramError:
            LOG.info("Could not retrieve size for catalogue item %s", row.get("id"))
    title = await asyncio.to_thread(
        filter_display_text, db, str(row.get("title", "File")).replace("\n", " ")
    )
    return f"[{format_file_size(size)}] {title}"[:64]


def list_files(db, keyword: str = ""):
    data = ref(db, "files").get() or {}
    rows = []
    needle = keyword.casefold()
    if isinstance(data, dict):
        for item_id, item in list(data.items())[:3000]:
            if isinstance(item, dict) and item.get("active", True) and (not needle or needle in str(item.get("title", "")).casefold()):
                rows.append((item_id, item))
    rows.sort(key=lambda pair: pair[1].get("title", "").casefold())
    return rows[:50]


def count_docs(db, collection: str) -> int:
    data = ref(db, collection).get() or {}
    return len(data) if isinstance(data, dict) else 0


def seed_render_admins(db) -> int:
    """Seed allowlisted numeric Telegram IDs configured in Render ADMIN_IDS."""
    added = 0
    for part in os.getenv("ADMIN_IDS", "").split(","):
        value = part.strip()
        if not value.isdigit():
            continue
        user_id = int(value)
        if ref(db, f"admins/{user_id}").get() is None:
            ref(db, f"admins/{user_id}").set({
                "user_id": user_id,
                "role": "owner",
                "source": "render_env",
                "added_at": datetime.now(timezone.utc).isoformat(),
            })
            added += 1
    return added


def register_user(db, user, chat) -> None:
    if not user or not chat or chat.type != "private":
        return
    ref(db, f"users/{user.id}").set({
        "user_id": user.id,
        "chat_id": chat.id,
        "username": user.username or "",
        "first_name": user.first_name or "",
        "last_active": datetime.now(timezone.utc).isoformat(),
    })


def user_chat_ids(db):
    data = ref(db, "users").get() or {}
    if not isinstance(data, dict):
        return []
    return [item.get("chat_id", int(uid)) for uid, item in data.items() if isinstance(item, dict)]


def remove_user(db, user_id: int) -> None:
    ref(db, f"users/{user_id}").delete()


def increment_counter(db, name: str) -> None:
    ref(db, f"stats/{name}").transaction(lambda current: int(current or 0) + 1)


def record_start(db) -> None:
    increment_counter(db, "total_starts")


def record_search(db, query: str) -> None:
    cleaned = " ".join(query.split())
    if not cleaned:
        return
    increment_counter(db, "total_searches")
    key = hashlib.sha256(cleaned.casefold().encode("utf-8")).hexdigest()[:24]
    def update_top(current):
        current = current if isinstance(current, dict) else {}
        return {"query": cleaned, "count": int(current.get("count", 0)) + 1}
    ref(db, f"stats/top_searches/{key}").transaction(update_top)


def record_delivery(db) -> None:
    increment_counter(db, "total_deliveries")


def get_status_metrics(db):
    files = ref(db, "files").get() or {}
    users = ref(db, "users").get() or {}
    stats = ref(db, "stats").get() or {}
    if not isinstance(files, dict): files = {}
    if not isinstance(users, dict): users = {}
    if not isinstance(stats, dict): stats = {}
    active_files = sum(1 for item in files.values() if isinstance(item, dict) and item.get("active", True))
    tops = stats.get("top_searches", {})
    top_rows = list(tops.values()) if isinstance(tops, dict) else []
    top_rows = [row for row in top_rows if isinstance(row, dict)]
    top_rows.sort(key=lambda row: int(row.get("count", 0)), reverse=True)
    return {
        "users": len(users),
        "files": len(files),
        "active_files": active_files,
        "searches": int(stats.get("total_searches", 0)),
        "receives": int(stats.get("total_file_receives", 0)),
        "deliveries": int(stats.get("total_deliveries", 0)),
        "starts": int(stats.get("total_starts", 0)),
        "top_searches": top_rows[:5],
    }


def set_admin(db, user_id: int, details: dict) -> None:
    ref(db, f"admins/{user_id}").set(details)


def remove_admin(db, user_id: int) -> None:
    ref(db, f"admins/{user_id}").delete()


def get_admin_ids(db):
    data = ref(db, "admins").get() or {}
    return list(data.keys()) if isinstance(data, dict) else []


def deactivate_file(db, item_id: str) -> bool:
    item_ref = ref(db, f"files/{item_id}")
    if not item_ref.get():
        return False
    item_ref.update({"active": False})
    return True


def create_deletion(db, chat_id: int, message_id: int) -> None:
    ref(db, "deletions").push().set({
        "chat_id": chat_id,
        "message_id": message_id,
        "delete_at": time.time() + DELETE_AFTER_SECONDS,
        "done": False,
    })


def due_deletions(db):
    data = ref(db, "deletions").get() or {}
    now = time.time()
    result = []
    if isinstance(data, dict):
        for doc_id, item in data.items():
            if isinstance(item, dict) and not item.get("done") and float(item.get("delete_at", 0)) <= now:
                item = dict(item)
                item["id"] = doc_id
                result.append(item)
                if len(result) >= 1000:
                    break
    return result


def finish_deletion(db, doc_id: str) -> None:
    ref(db, f"deletions/{doc_id}").delete()


async def schedule_message_cleanup(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    try:
        await asyncio.to_thread(
            create_deletion,
            context.application.bot_data["db"],
            message.chat_id,
            message.message_id,
        )
    except Exception:
        LOG.exception("Could not schedule bot message cleanup for %s", message.message_id)


async def reply_with_cleanup(message, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
    sent = await message.reply_text(*args, **kwargs)
    await schedule_message_cleanup(context, sent)
    return sent


async def send_to_chat_with_cleanup(context: ContextTypes.DEFAULT_TYPE, **kwargs):
    sent = await context.bot.send_message(**kwargs)
    await schedule_message_cleanup(context, sent)
    return sent


async def maintenance_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    db = context.application.bot_data["db"]
    if await asyncio.to_thread(is_admin, db, user.id):
        return
    if not await asyncio.to_thread(maintenance_enabled, db):
        return
    if update.callback_query:
        await update.callback_query.answer("We’re carrying out a quick update. Please try again shortly.", show_alert=True)
    elif update.effective_message:
        await reply_with_cleanup(update.effective_message, context, "We’re carrying out a quick update. Please try again shortly.")
    raise ApplicationHandlerStop


async def require_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    db = context.application.bot_data["db"]
    if user and await asyncio.to_thread(is_admin, db, user.id):
        return True
    if update.effective_message:
        await reply_with_cleanup(update.effective_message, context, "⛔ Admin only.")
    return False


def admin_help() -> str:
    return (
        "<b>Admin commands</b>\n"
        "/claim &lt;one-time code&gt; — first-admin setup (code is in Render logs)\n"
        "/add &lt;series title&gt; — then send/forward a file\n"
        "/cancel — cancel pending add\n"
        "/list [keyword] — list active catalogue files\n"
        "/delete &lt;document ID&gt; — remove a file from search\n"
        "/remove_text [text] — save text/usernames to hide from result buttons and captions\n"
        "/edit_text [old text | new text] — edit or remove a saved hidden-text term\n"
        "/set_join &lt;channel ID&gt; [join URL] — set the required channel\n"
        "/forcejoin on|off|set &lt;channel ID&gt; [join URL] — toggle/configure join gate\n"
        "/set_storage or /dbchannel &lt;channel ID or off&gt; — file archive channel\n"
        "/set_start &lt;welcome text|default&gt; — edit the /start welcome message\n"
        "/set_movie_button &lt;@username or Telegram link or off&gt; — edit the green Movie Bot button\n"
        "/broadcast &lt;message&gt; — send to users who started the bot\n"
        "/premium_users — count and list active Premium accounts\n"
        "/edit_premium — change an account's Premium expiry date\n"
        "/remove_premium &lt;Telegram user ID&gt; — remove Premium access\n"
        "/config /status — inspect settings and bot/database health\n"
        "/admin_add &lt;Telegram user ID&gt; /admin_remove &lt;ID&gt;\n"
        "/admins /stats; users can /stop to opt out"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = context.application.bot_data["db"]
    await asyncio.to_thread(register_user, db, update.effective_user, update.effective_chat)
    await asyncio.to_thread(record_start, db)
    welcome = await asyncio.to_thread(cfg, db, "start_welcome_text", "")
    movie_url = await asyncio.to_thread(cfg, db, "movie_button_url", DEFAULT_MOVIE_BOT_URL)
    body = DEFAULT_START_MESSAGE if not welcome else (
        "✨ <b>Welcome to MF SERIES BOT</b> ✨\n\n" + html.escape(welcome)
    )
    keyboard = None
    if movie_url and movie_url.lower() != "off":
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("Movie Bot", url=movie_url, style="success")
        ]])
    await reply_with_cleanup(update.message, context, body, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_with_cleanup(update.message, context, "✅ MF SERIES BOT is online and responding.")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = "Send me a series title and I’ll search the catalogue. Use /my_plan to review your plan, or /buy_premium to see Premium details."
    if update.effective_user and await asyncio.to_thread(
        is_admin, context.application.bot_data["db"], update.effective_user.id
    ):
        text += "\n\n" + admin_help()
        text += "\n/get_premium — grant Premium to a user for a number of days"
        text += "\n/set_premium_price &lt;price&gt; /set_premium_contact &lt;@username&gt; — configure purchase details"
        text += "\n/bot_off /bot_on — enable or disable maintenance mode"
    await reply_with_cleanup(update.message, context, text, parse_mode=ParseMode.HTML)


async def handle_premium_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow_key = next((key for key in ("premium_grant_flow", "premium_edit_flow") if context.user_data.get(key)), None)
    if not flow_key:
        return False
    pending = context.user_data[flow_key]
    user = update.effective_user
    message = update.effective_message
    if not user or not await asyncio.to_thread(is_admin, context.application.bot_data["db"], user.id):
        context.user_data.pop(flow_key, None)
        return False
    value = (message.text or "").strip() if message else ""
    if pending.get("state") == "user_id":
        if not value.isdigit() or int(value) <= 0:
            await reply_with_cleanup(message, context, "Enter a valid numeric Telegram user ID, or use /cancel.")
            return True
        if flow_key == "premium_edit_flow":
            record = await asyncio.to_thread(lambda: ref(context.application.bot_data["db"], f"premium/{int(value)}").get())
            if not isinstance(record, dict):
                await reply_with_cleanup(message, context, "No Premium record exists for that user ID. Try another ID or use /cancel.")
                return True
        pending["user_id"] = int(value)
        if flow_key == "premium_edit_flow":
            pending["state"] = "expiry_date"
            await reply_with_cleanup(message, context, "Enter the new expiry date as YYYY-MM-DD. It will remain active through that date in India time.")
        else:
            pending["state"] = "days"
            await reply_with_cleanup(message, context, "How many days should Premium access last? Enter a whole number of days.")
        return True
    if flow_key == "premium_edit_flow" and pending.get("state") == "expiry_date":
        try:
            date_value = datetime.strptime(value, "%Y-%m-%d").date()
            if date_value.isoformat() != value:
                raise ValueError("Use the YYYY-MM-DD format")
            expires_at = datetime.combine(date_value, datetime.max.time(), FREE_QUOTA_TIMEZONE).timestamp()
        except ValueError:
            await reply_with_cleanup(message, context, "Use the date format YYYY-MM-DD, for example 2027-01-31.")
            return True
        if expires_at <= time.time():
            await reply_with_cleanup(message, context, "Choose a future date so the Premium plan remains active.")
            return True
        pending["expires_at"] = expires_at
        pending["state"] = "confirm"
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("OK", callback_data="peditconfirm", style="success"),
            InlineKeyboardButton("Cancel", callback_data="peditcancel", style="danger"),
        ]])
        await reply_with_cleanup(
            message, context,
            f"Set user <code>{pending['user_id']}</code>'s Premium expiry to <b>{date_value.isoformat()}</b> (India time)?",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
        return True
    if pending.get("state") == "days":
        if not value.isdigit() or not 1 <= int(value) <= 36500:
            await reply_with_cleanup(message, context, "Enter a number of days from 1 to 36500, or use /cancel.")
            return True
        pending["days"] = int(value)
        pending["state"] = "confirm"
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("OK", callback_data="pconfirm", style="success"),
            InlineKeyboardButton("Cancel", callback_data="pcancel", style="danger"),
        ]])
        await reply_with_cleanup(
            message, context,
            f"Grant Premium to user <code>{pending['user_id']}</code> for <b>{pending['days']} days</b>?",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
        return True
    return True


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await handle_text_filter_input(update, context):
        return
    if await handle_premium_input(update, context):
        return
    await asyncio.to_thread(register_user, context.application.bot_data["db"], update.effective_user, update.effective_chat)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    query = (update.message.text or "").strip()
    if not query or query.startswith("/"):
        return
    db = context.application.bot_data["db"]
    await asyncio.to_thread(record_search, db, query)
    rows = await asyncio.to_thread(query_catalog, db, query)
    if not rows:
        await reply_with_cleanup(update.message, context, f"I couldn’t find a matching file for <b>{html.escape(query)}</b>. Try another title or spelling.", parse_mode=ParseMode.HTML)
        return
    token = create_search_session(context, update.effective_user.id, query, rows)
    text, keyboard = await make_search_page(context, db, query, rows, token, 0, update.effective_user.id)
    await reply_with_cleanup(update.message, context, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def handle_text_filter_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("text_filter_flow")
    if not flow:
        return False
    message = update.effective_message
    user = update.effective_user
    db = context.application.bot_data["db"]
    if not user or not await asyncio.to_thread(is_admin, db, user.id):
        context.user_data.pop("text_filter_flow", None)
        return False
    value = (message.text or "").strip() if message else ""
    if not value or len(value) > 128:
        await reply_with_cleanup(message, context, "Enter non-empty text up to 128 characters, or use /cancel.")
        return True

    state = flow.get("state")
    if state == "add":
        added = await asyncio.to_thread(add_removed_text, db, value)
        context.user_data.pop("text_filter_flow", None)
        text = f"Saved <code>{html.escape(value)}</code> for removal from result buttons and file captions." if added else "That text is already in the removal list."
        await reply_with_cleanup(message, context, text, parse_mode=ParseMode.HTML)
        return True

    if state == "edit_old":
        terms = await asyncio.to_thread(get_removed_text, db)
        old = next((term for term in terms if term.casefold() == value.casefold()), None)
        if old is None:
            current = ", ".join(terms) if terms else "(empty)"
            await reply_with_cleanup(message, context, f"That text is not saved. Current removal list: {html.escape(current)}. Enter an exact saved text, or use /cancel.", parse_mode=ParseMode.HTML)
            return True
        flow.update({"state": "edit_new", "old_text": old})
        await reply_with_cleanup(message, context, f"Send the replacement text for <code>{html.escape(old)}</code>. To remove it instead, use /edit_text <code>{html.escape(old)}</code> | and leave the part after | blank.", parse_mode=ParseMode.HTML)
        return True

    if state == "edit_new":
        old = flow["old_text"]
        changed = await asyncio.to_thread(edit_removed_text, db, old, value)
        context.user_data.pop("text_filter_flow", None)
        text = f"Updated removal text from <code>{html.escape(old)}</code> to <code>{html.escape(value)}</code>." if changed else "That saved text could not be found; no change was made."
        await reply_with_cleanup(message, context, text, parse_mode=ParseMode.HTML)
        return True
    context.user_data.pop("text_filter_flow", None)
    return False


def create_search_session(context: ContextTypes.DEFAULT_TYPE, user_id: int, query: str, rows: list) -> str:
    sessions = context.application.bot_data.setdefault("search_sessions", {})
    now = time.time()
    for key, session in list(sessions.items()):
        if float(session.get("expires_at", 0)) <= now:
            sessions.pop(key, None)
    while len(sessions) >= SEARCH_SESSION_LIMIT:
        sessions.pop(next(iter(sessions)))
    token = secrets.token_urlsafe(6)
    sessions[token] = {
        "user_id": user_id,
        "query": query,
        "rows": rows,
        "expires_at": now + SEARCH_SESSION_TTL,
    }
    return token


async def make_search_page(context: ContextTypes.DEFAULT_TYPE, db, query: str, rows: list, token: str, offset: int, user_id: int):
    page_rows = rows[offset:offset + SEARCH_PAGE_SIZE]
    labels = await asyncio.gather(*(search_button_label(context, db, row) for row in page_rows))
    keyboard = [[InlineKeyboardButton(
        label,
        callback_data=f"file:{row['id']}",
        style="primary",
    )] for row, label in zip(page_rows, labels)]
    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(
            "⬅ Previous", callback_data=f"page:{token}:{offset - SEARCH_PAGE_SIZE}", style="primary"
        ))
    if offset + SEARCH_PAGE_SIZE < len(rows):
        nav.append(InlineKeyboardButton(
            "Next ➡", callback_data=f"page:{token}:{offset + SEARCH_PAGE_SIZE}", style="primary"
        ))
    if nav:
        keyboard.append(nav)
    if page_rows:
        keyboard.append([InlineKeyboardButton("Send All", callback_data=f"all:{token}:{offset}", style="success")])
    page_number = offset // SEARCH_PAGE_SIZE + 1
    page_count = (len(rows) + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE
    text = (
        f"I found {len(rows)} {'result' if len(rows) == 1 else 'results'} for <b>{html.escape(query)}</b> "
        f"(page {page_number}/{page_count}). Choose a file below, or tap <b>Send All</b>. "
        "Premium is required for Send All."
    )
    return text, InlineKeyboardMarkup(keyboard)


def join_keyboard(context: ContextTypes.DEFAULT_TYPE, item_id: str) -> InlineKeyboardMarkup:
    db = context.application.bot_data["db"]
    url = cfg(db, "force_join_url")
    buttons = []
    if url:
        buttons.append([InlineKeyboardButton("Join main channel", url=url, style="success")])
    buttons.append([InlineKeyboardButton("✅ I joined — verify", callback_data=f"check:{item_id}", style="primary")])
    buttons.append([InlineKeyboardButton("✖ Cancel", callback_data=f"cancel:{item_id}", style="danger")])
    return InlineKeyboardMarkup(buttons)


async def user_joined(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    db = context.application.bot_data["db"]
    channel = cfg(db, "force_join_channel_id")
    if not await asyncio.to_thread(force_join_required, db):
        return True
    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
        return str(member.status) in {"member", "administrator", "creator", "owner"} or bool(
            getattr(member, "is_member", False)
        )
    except TelegramError:
        LOG.exception("Membership check failed for force-join channel %s", channel)
        return False


async def send_catalog_file(query, context: ContextTypes.DEFAULT_TYPE, item_id: str) -> bool:
    db = context.application.bot_data["db"]
    item = await asyncio.to_thread(get_file, db, item_id)
    if not item:
        await reply_with_cleanup(query.message, context, "That file is no longer available. Choose another result and I’ll help you find it.")
        return False
    kind = item.get("media_type")
    if kind not in {"document", "video", "audio", "animation"}:
        await reply_with_cleanup(query.message, context, "I can’t deliver this file type yet. Please contact an admin for help.")
        return False
    user_id = query.from_user.id
    premium = await asyncio.to_thread(is_premium, db, user_id)
    reserved_quota = False
    if not premium:
        reserved_quota = await asyncio.to_thread(reserve_daily_file, db, user_id)
        if not reserved_quota:
            await reply_with_cleanup(
                query.message, context,
                f"You’ve reached today’s free limit of {FREE_DAILY_FILE_LIMIT} files. Premium removes the daily download limit; use /buy_premium to view the details.",
            )
            return False
    chat_id = query.message.chat_id
    display_title = await asyncio.to_thread(filter_display_text, db, item.get("title", "Series"))
    args = {
        "chat_id": chat_id,
        "caption": f"{display_title}\n\nEnjoy your file. This delivery will be removed automatically after 15 minutes.",
    }
    try:
        action = ChatAction.UPLOAD_VIDEO if kind in {"video", "animation"} else ChatAction.UPLOAD_DOCUMENT
        await context.bot.send_chat_action(chat_id=chat_id, action=action)
        if kind == "document":
            sent = await context.bot.send_document(document=item["file_id"], **args)
        elif kind == "video":
            sent = await context.bot.send_video(video=item["file_id"], **args)
        elif kind == "audio":
            sent = await context.bot.send_audio(audio=item["file_id"], **args)
        elif kind == "animation":
            sent = await context.bot.send_animation(animation=item["file_id"], **args)
        await asyncio.to_thread(record_delivery, db)
        await asyncio.to_thread(create_deletion, db, chat_id, sent.message_id)
        return True
    except TelegramError:
        LOG.exception("Failed sending catalogue document %s", item_id)
        if reserved_quota:
            await asyncio.to_thread(release_daily_file, db, user_id)
        await reply_with_cleanup(query.message, context, "Could not send that file. Please tell an admin.")
        return False


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await asyncio.to_thread(register_user, context.application.bot_data["db"], query.from_user, query.message.chat)
    try:
        action, separator, payload = query.data.partition(":")
    except (AttributeError, TypeError):
        await query.answer()
        return
    if action == "page":
        try:
            token, raw_offset = payload.rsplit(":", 1)
            offset = max(0, int(raw_offset))
        except (ValueError, AttributeError):
            await query.answer("This search page is invalid.", show_alert=True)
            return
        session = context.application.bot_data.get("search_sessions", {}).get(token)
        if not session or float(session.get("expires_at", 0)) <= time.time():
            await query.answer("Search expired. Send the series name again.", show_alert=True)
            return
        if session.get("user_id") != query.from_user.id:
            await query.answer("This search belongs to another user.", show_alert=True)
            return
        await query.answer()
        try:
            text, markup = await make_search_page(
                context, context.application.bot_data["db"], session["query"],
                session["rows"], token, offset, query.from_user.id,
            )
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except TelegramError:
            LOG.exception("Could not update paginated search results")
            await reply_with_cleanup(query.message, context, "Could not refresh these results. Search again.")
        return

    if action == "all":
        try:
            token, raw_offset = payload.rsplit(":", 1)
            offset = max(0, int(raw_offset))
        except (ValueError, AttributeError):
            await query.answer("This search page is invalid.", show_alert=True)
            return
        session = context.application.bot_data.get("search_sessions", {}).get(token)
        if not session or float(session.get("expires_at", 0)) <= time.time():
            await query.answer("Search expired. Send the series name again.", show_alert=True)
            return
        if session.get("user_id") != query.from_user.id:
            await query.answer("This search belongs to another user.", show_alert=True)
            return
        if not await asyncio.to_thread(is_premium, context.application.bot_data["db"], query.from_user.id):
            await query.answer("Purchase Premium to use Send All. Use /buy_premium for details.", show_alert=True)
            return
        await query.answer("Sending this page's files...")
        page_rows = session["rows"][offset:offset + SEARCH_PAGE_SIZE]
        if page_rows and await asyncio.to_thread(force_join_required, context.application.bot_data["db"]):
            if not await user_joined(context, query.from_user.id):
                await reply_with_cleanup(
                    query.message, context,
                    "Please join the required main channel and then verify your membership.",
                    reply_markup=join_keyboard(context, page_rows[0]["id"]),
                )
                return
        for index, row in enumerate(page_rows):
            await send_catalog_file(query, context, row["id"])
            if index + 1 < len(page_rows):
                await asyncio.sleep(3)
        return

    if action in {"pconfirm", "pcancel"}:
        await query.answer()
        if not await asyncio.to_thread(is_admin, context.application.bot_data["db"], query.from_user.id):
            await query.edit_message_text("⛔ Admin only.")
            return
        pending = context.user_data.get("premium_grant_flow", {})
        if action == "pcancel":
            context.user_data.pop("premium_grant_flow", None)
            await query.edit_message_text("Premium activation cancelled.")
            return
        if pending.get("state") != "confirm":
            await query.edit_message_text("This Premium confirmation has expired. Start again with /get_premium.")
            return
        user_id = int(pending["user_id"])
        days = int(pending["days"])
        db = context.application.bot_data["db"]
        expires_at = await asyncio.to_thread(grant_premium, db, user_id, days, query.from_user.id)
        context.user_data.pop("premium_grant_flow", None)
        try:
            await context.bot.send_message(chat_id=user_id, text="Your Premium access is now active. Enjoy unlimited downloads and Send All.")
            notice = f"Premium is active for <code>{user_id}</code> for {days} days."
        except TelegramError:
            LOG.info("Could not DM Premium activation to user %s", user_id)
            notice = f"Premium is active for <code>{user_id}</code> for {days} days, but the user could not be notified. They may need to start the bot first."
        notice += f"\nExpires: {datetime.fromtimestamp(expires_at, FREE_QUOTA_TIMEZONE).strftime('%Y-%m-%d %H:%M IST')}"
        await query.edit_message_text(notice, parse_mode=ParseMode.HTML)
        return

    if action in {"peditconfirm", "peditcancel"}:
        await query.answer()
        if not await asyncio.to_thread(is_admin, context.application.bot_data["db"], query.from_user.id):
            await query.edit_message_text("This control is available to bot admins only.")
            return
        pending = context.user_data.get("premium_edit_flow", {})
        if action == "peditcancel":
            context.user_data.pop("premium_edit_flow", None)
            await query.edit_message_text("Premium expiry update cancelled. No account changes were made.")
            return
        if pending.get("state") != "confirm":
            await query.edit_message_text("This expiry confirmation has expired. Start again with /edit_premium.")
            return
        db = context.application.bot_data["db"]
        user_id = int(pending["user_id"])
        expires_at = float(pending["expires_at"])
        updated = await asyncio.to_thread(set_premium_expiration, db, user_id, expires_at, query.from_user.id)
        context.user_data.pop("premium_edit_flow", None)
        if not updated:
            await query.edit_message_text("That Premium record no longer exists; no change was made.")
            return
        expiry_text = datetime.fromtimestamp(expires_at, FREE_QUOTA_TIMEZONE).strftime("%Y-%m-%d %H:%M IST")
        try:
            await context.bot.send_message(chat_id=user_id, text=f"Your Premium plan expiry has been updated to {expiry_text}.")
            notice = f"Premium expiry for <code>{user_id}</code> updated to <b>{expiry_text}</b>. The user was notified."
        except TelegramError:
            LOG.info("Could not DM updated Premium expiry to user %s", user_id)
            notice = f"Premium expiry for <code>{user_id}</code> updated to <b>{expiry_text}</b>. The user could not be notified; they may need to start the bot first."
        await query.edit_message_text(notice, parse_mode=ParseMode.HTML)
        return

    if action == "premcancel":
        await query.answer()
        if not await asyncio.to_thread(is_admin, context.application.bot_data["db"], query.from_user.id):
            await query.edit_message_text("This control is available to bot admins only.")
            return
        await query.edit_message_text("Premium removal cancelled. The account is unchanged.")
        return

    if action == "premremove":
        await query.answer()
        if not await asyncio.to_thread(is_admin, context.application.bot_data["db"], query.from_user.id):
            await query.edit_message_text("This control is available to bot admins only.")
            return
        if not payload.isdigit():
            await query.edit_message_text("Invalid Premium account ID.")
            return
        user_id = int(payload)
        removed = await asyncio.to_thread(remove_premium, context.application.bot_data["db"], user_id)
        if not removed:
            await query.edit_message_text("No Premium record was found; nothing was removed.")
            return
        try:
            await context.bot.send_message(chat_id=user_id, text="Your Premium access has ended.")
            notice = f"Premium access removed for user <code>{user_id}</code>. The user was notified."
        except TelegramError:
            LOG.info("Could not DM Premium removal to user %s", user_id)
            notice = f"Premium access removed for user <code>{user_id}</code>. The user could not be notified."
        await query.edit_message_text(notice, parse_mode=ParseMode.HTML)
        return

    await query.answer()
    item_id = payload
    if action == "cancel":
        await reply_with_cleanup(query.message, context, "File request cancelled.")
        return
    if action not in {"file", "check"}:
        return
    db = context.application.bot_data["db"]
    item = await asyncio.to_thread(get_file, db, item_id)
    if not item:
        await reply_with_cleanup(query.message, context, "That file is no longer available. Choose another result and I’ll help you find it.")
        return
    channel_required = await asyncio.to_thread(force_join_required, db)
    if channel_required and not await user_joined(context, query.from_user.id):
        await reply_with_cleanup(
            query.message, context,
            "Join the main channel, then verify your membership here to continue.",
            reply_markup=join_keyboard(context, item_id),
        )
        return
    await send_catalog_file(query, context, item_id)


async def claim_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For security, send the claim command to me in a private chat.")
        return
    code = " ".join(context.args).strip()
    app = context.application
    db = app.bot_data["db"]
    lock = app.bot_data["claim_lock"]
    if not code or not secrets.compare_digest(code, app.bot_data.get("setup_code", "")):
        await reply_with_cleanup(update.message, context, "Invalid setup code. The first-admin code is shown in Render logs at startup.")
        return
    async with lock:
        if await asyncio.to_thread(count_docs, db, "admins"):
            app.bot_data["setup_code"] = ""
            await reply_with_cleanup(update.message, context, "An admin is already configured. Ask an existing admin to add you.")
            return
        user = update.effective_user
        await asyncio.to_thread(
            set_admin, db, user.id,
            {"user_id": user.id, "added_at": datetime.now(timezone.utc).isoformat(), "role": "owner"},
        )
        app.bot_data["setup_code"] = ""
    await reply_with_cleanup(update.message, context, "You are now the owner admin. Use /admin for controls.")


async def add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    title = " ".join(context.args).strip()
    if not title:
        await reply_with_cleanup(update.message, context, "Usage: /add <series title>, then send or forward the file.")
        return
    context.user_data["pending_add_title"] = title
    await reply_with_cleanup(update.message, context,
        f"Send or forward the authorized file for <b>{html.escape(title)}</b>. "
        "Supported: document, video, audio, animation. /cancel stops.", parse_mode=ParseMode.HTML,
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    context.user_data.pop("pending_add_title", None)
    cancelled_text_flow = context.user_data.pop("text_filter_flow", None) is not None
    cancelled_premium_flow = False
    for key in ("premium_grant_flow", "premium_edit_flow"):
        if context.user_data.pop(key, None) is not None:
            cancelled_premium_flow = True
    if cancelled_text_flow:
        await reply_with_cleanup(update.message, context, "Text-filter update cancelled. No changes were made.")
        return
    if cancelled_premium_flow:
        await reply_with_cleanup(update.message, context, "Premium update cancelled. No account changes were made.")
        return
    await reply_with_cleanup(update.message, context, "Add cancelled.")


async def get_premium_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For security, use /get_premium in a private chat with the bot.")
        return
    context.user_data.pop("premium_edit_flow", None)
    context.user_data["premium_grant_flow"] = {"state": "user_id"}
    await reply_with_cleanup(update.message, context, "Enter the numeric Telegram user ID to receive Premium, or use /cancel.")


async def premium_users_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /premium_users in a private chat with the bot.")
        return
    rows = await asyncio.to_thread(active_premium_users, context.application.bot_data["db"])
    await reply_with_cleanup(update.message, context, f"Active Premium members: {len(rows)}")
    if not rows:
        await reply_with_cleanup(update.message, context, "There are no active Premium accounts right now.")
        return
    page_lines = []
    page_length = 0
    index = 0
    for row in rows:
        username = row["username"].strip().replace("\n", " ")
        first_name = row["first_name"].strip().replace("\n", " ")
        identity = f"@{username}" if username else (first_name or "Telegram user")
        expires = datetime.fromtimestamp(row["expires_at"], FREE_QUOTA_TIMEZONE).strftime("%Y-%m-%d %H:%M IST")
        line = f"{index + 1}. {identity} · ID {row['user_id']} · expires {expires}"
        if page_lines and page_length + len(line) + 1 > 3500:
            await reply_with_cleanup(update.message, context, "\n".join(page_lines))
            page_lines = []
            page_length = 0
        page_lines.append(line)
        page_length += len(line) + 1
        index += 1
    if page_lines:
        await reply_with_cleanup(update.message, context, "\n".join(page_lines))


async def edit_premium_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /edit_premium in a private chat with the bot.")
        return
    context.user_data.pop("premium_grant_flow", None)
    context.user_data["premium_edit_flow"] = {"state": "user_id"}
    await reply_with_cleanup(update.message, context, "Enter the Telegram user ID whose Premium expiry date you want to change, or use /cancel.")


async def remove_premium_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /remove_premium in a private chat with the bot.")
        return
    if len(context.args) != 1 or not context.args[0].isdigit() or int(context.args[0]) <= 0:
        await reply_with_cleanup(update.message, context, "Usage: /remove_premium <Telegram user ID>")
        return
    user_id = int(context.args[0])
    record = await asyncio.to_thread(lambda: ref(context.application.bot_data["db"], f"premium/{user_id}").get())
    if not isinstance(record, dict):
        await reply_with_cleanup(update.message, context, f"No Premium record was found for user {user_id}.")
        return
    expires_at = float(record.get("expires_at", 0) or 0)
    expiry_text = datetime.fromtimestamp(expires_at, FREE_QUOTA_TIMEZONE).strftime("%Y-%m-%d %H:%M IST") if expires_at else "unknown"
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("Remove Premium", callback_data=f"premremove:{user_id}", style="danger"),
        InlineKeyboardButton("Cancel", callback_data="premcancel", style="primary"),
    ]])
    await reply_with_cleanup(
        update.message, context,
        f"Remove Premium access for user <code>{user_id}</code>? Current expiry: <b>{expiry_text}</b>.",
        parse_mode=ParseMode.HTML, reply_markup=keyboard,
    )


async def buy_premium_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = context.application.bot_data["db"]
    price = await asyncio.to_thread(cfg, db, "premium_price", "")
    username = await asyncio.to_thread(cfg, db, "premium_contact_username", "")
    if not price or not username:
        missing = []
        if not price:
            missing.append("price")
        if not username:
            missing.append("admin username")
        text = "Premium details are being prepared. Please check back soon."
    else:
        clean_username = username.lstrip("@")
        text = (
            f"✨ <b>Premium access</b>\n"
            f"Price: <b>{html.escape(price)}</b>\n"
            f"To get started, contact <a href=\"https://t.me/{html.escape(clean_username)}\">@{html.escape(clean_username)}</a>.\n"
            "Payment is arranged directly with the admin, who activates your plan after confirming it."
        )
    await reply_with_cleanup(update.effective_message, context, text, parse_mode=ParseMode.HTML)


async def my_plan_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    db = context.application.bot_data["db"]
    if await asyncio.to_thread(is_premium, db, user.id):
        record = await asyncio.to_thread(lambda: ref(db, f"premium/{user.id}").get())
        expires_at = float(record.get("expires_at", 0)) if isinstance(record, dict) else 0
        days_left = max(1, int((expires_at - time.time() + 86399) // 86400))
        expires_text = datetime.fromtimestamp(expires_at, FREE_QUOTA_TIMEZONE).strftime("%Y-%m-%d %H:%M IST")
        text = f"✨ <b>Your plan: Premium</b>\nValid until: {expires_text}\nDays remaining: {days_left}\nDaily downloads: Unlimited\nSend All: Available"
    else:
        used = await asyncio.to_thread(daily_file_count, db, user.id)
        remaining = max(0, FREE_DAILY_FILE_LIMIT - used)
        text = (
            "<b>Your plan: Free</b>\n"
            f"Today's downloads: {used}/{FREE_DAILY_FILE_LIMIT}\n"
            f"Remaining today: {remaining}\n"
            "Your allowance resets at midnight India time. Premium adds unlimited downloads and Send All; use /buy_premium to see the details."
        )
    await reply_with_cleanup(update.effective_message, context, text, parse_mode=ParseMode.HTML)


async def set_premium_price_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    price = " ".join(context.args).strip()
    if not price:
        await reply_with_cleanup(update.message, context, "Usage: /set_premium_price <price, including currency>")
        return
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "premium_price", price)
    await reply_with_cleanup(update.message, context, f"Premium price saved: <b>{html.escape(price)}</b>", parse_mode=ParseMode.HTML)


async def set_premium_contact_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /set_premium_contact <@username>")
        return
    username = context.args[0].lstrip("@")
    if not 5 <= len(username) <= 32 or not all(character.isascii() and (character.isalnum() or character == "_") for character in username):
        await reply_with_cleanup(update.message, context, "Enter a valid Telegram username, with or without @.")
        return
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "premium_contact_username", username)
    await reply_with_cleanup(update.message, context, f"Premium contact saved: @{html.escape(username)}")


async def receive_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = context.application.bot_data["db"]
    message = update.effective_message
    media_type, file_id, file_name, file_size = message_media(message)
    if not file_id:
        return

    storage_channel = cfg(db, "storage_channel_id")
    if storage_channel and str(message.chat_id) == storage_channel:
        # The bot must be an administrator in the archive channel to receive
        # channel_post updates. Ignore the bot's own /add copy messages.
        if message.from_user and message.from_user.is_bot:
            return
        if file_id in context.application.bot_data.setdefault("archive_copy_ids", set()):
            return
        if await asyncio.to_thread(file_id_exists, db, file_id):
            LOG.info("Skipped duplicate archive file post in %s", storage_channel)
            return
        title = (message.caption or "").strip()
        if not title and file_name:
            title = os.path.splitext(file_name)[0].strip()
        if not title:
            title = "Untitled file"
        added_by = message.from_user.id if message.from_user else 0
        doc_id = await asyncio.to_thread(save_file, db, title, media_type, file_id, added_by, file_size or 0)
        LOG.info("Catalogued file forwarded to archive channel %s as %s", storage_channel, doc_id)
        return

    title = (context.user_data or {}).get("pending_add_title")
    user = update.effective_user
    if not title or not user or not await asyncio.to_thread(is_admin, db, user.id):
        return
    if storage_channel:
        context.application.bot_data.setdefault("archive_copy_ids", set()).add(file_id)
        try:
            await context.bot.copy_message(
                chat_id=storage_channel, from_chat_id=message.chat_id, message_id=message.message_id
            )
        except TelegramError:
            LOG.exception("Could not archive uploaded file to storage channel %s", storage_channel)
            await reply_with_cleanup(message, context, "Could not copy the file to the configured storage channel; catalogue unchanged.")
            return
    doc_id = await asyncio.to_thread(save_file, db, title, media_type, file_id, user.id, file_size or 0)
    context.user_data.pop("pending_add_title", None)
    await reply_with_cleanup(message, context, f"Added <b>{html.escape(title)}</b> to Firebase catalogue (ID <code>{doc_id}</code>).", parse_mode=ParseMode.HTML)


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    rows = await asyncio.to_thread(list_files, db, " ".join(context.args).strip())
    if not rows:
        await reply_with_cleanup(update.message, context, "No active catalogue files.")
        return
    lines = [f"<code>{doc_id}</code> · {html.escape(item.get('title', ''))} · {item.get('media_type', '')}" for doc_id, item in rows]
    await reply_with_cleanup(update.message, context, "<b>Active catalogue files</b>\n" + "\n".join(lines), parse_mode=ParseMode.HTML)


async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args:
        await reply_with_cleanup(update.message, context, "Usage: /delete <document ID>")
        return
    removed = await asyncio.to_thread(deactivate_file, context.application.bot_data["db"], context.args[0])
    if not removed:
        await reply_with_cleanup(update.message, context, "Catalogue item not found.")
        return
    await reply_with_cleanup(update.message, context, "Item removed from search.")


async def remove_text_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /remove_text in a private chat with the bot.")
        return
    context.user_data.pop("text_filter_flow", None)
    value = " ".join(context.args).strip()
    if not value:
        context.user_data["text_filter_flow"] = {"state": "add"}
        await reply_with_cleanup(update.message, context, "Send the exact text or username to hide from result buttons and delivered captions. Use /cancel to stop.")
        return
    if len(value) > 128:
        await reply_with_cleanup(update.message, context, "Removal text must be 128 characters or fewer.")
        return
    added = await asyncio.to_thread(add_removed_text, context.application.bot_data["db"], value)
    text = f"Saved <code>{html.escape(value)}</code> for removal from result buttons and file captions." if added else "That text is already in the removal list."
    await reply_with_cleanup(update.message, context, text, parse_mode=ParseMode.HTML)


async def edit_text_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /edit_text in a private chat with the bot.")
        return
    context.user_data.pop("text_filter_flow", None)
    raw = " ".join(context.args).strip()
    if not raw:
        terms = await asyncio.to_thread(get_removed_text, context.application.bot_data["db"])
        context.user_data["text_filter_flow"] = {"state": "edit_old"}
        current = ", ".join(terms) if terms else "(empty)"
        await reply_with_cleanup(update.message, context, f"Saved removal text: {html.escape(current)}\nEnter the exact text to edit, or use /cancel.", parse_mode=ParseMode.HTML)
        return
    old_text, separator, new_text = raw.partition("|")
    old_text, new_text = old_text.strip(), new_text.strip()
    if not separator or not old_text or len(old_text) > 128 or len(new_text) > 128:
        await reply_with_cleanup(update.message, context, "Usage: /edit_text <old text> | <new text>. Leave the new text blank to remove the old term.")
        return
    changed = await asyncio.to_thread(edit_removed_text, context.application.bot_data["db"], old_text, new_text)
    if not changed:
        await reply_with_cleanup(update.message, context, f"<code>{html.escape(old_text)}</code> is not in the removal list.", parse_mode=ParseMode.HTML)
        return
    if new_text:
        text = f"Updated removal text from <code>{html.escape(old_text)}</code> to <code>{html.escape(new_text)}</code>."
    else:
        text = f"Removed <code>{html.escape(old_text)}</code> from the removal list."
    await reply_with_cleanup(update.message, context, text, parse_mode=ParseMode.HTML)


async def set_storage_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /set_storage <channel ID or off>")
        return
    value = "" if context.args[0].lower() == "off" else context.args[0]
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "storage_channel_id", value)
    await reply_with_cleanup(update.message, context,
        "Storage channel disabled." if not value else
        "Storage channel saved. Make the bot an administrator there so it can read channel posts and catalogue forwarded files."
    )


async def set_start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text:
        await reply_with_cleanup(update.message, context, "Usage: /set_start <welcome text>\nUse /set_start default to restore the default welcome.")
        return
    value = "" if text.casefold() == "default" else text
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "start_welcome_text", value)
    await reply_with_cleanup(update.message, context, "Default welcome restored." if not value else "Start welcome text updated.")


async def set_movie_button_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /set_movie_button <@username or https://t.me/username or off>")
        return
    target = context.args[0].strip()
    if target.casefold() == "off":
        value = "off"
    elif target.startswith("@"):
        username = target[1:]
        if not (5 <= len(username) <= 32 and username.isascii() and username.replace("_", "").isalnum()):
            await reply_with_cleanup(update.message, context, "That does not look like a valid Telegram username.")
            return
        value = f"https://t.me/{username}"
    elif target.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")) and target.split("/", 3)[-1]:
        value = target
    else:
        await reply_with_cleanup(update.message, context, "Send a Telegram @username, a t.me link, or off.")
        return
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "movie_button_url", value)
    await reply_with_cleanup(update.message, context, "Movie Bot button disabled." if value == "off" else "Green Movie Bot button link updated.")


async def set_join_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or len(context.args) not in {1, 2}:
        await reply_with_cleanup(update.message, context, "Usage: /set_join <channel ID or off> [Telegram join URL]")
        return
    db = context.application.bot_data["db"]
    channel = "" if context.args[0].lower() == "off" else context.args[0]
    url = context.args[1] if len(context.args) == 2 else ""
    if url and not url.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")):
        await reply_with_cleanup(update.message, context, "Join URL must be a Telegram link.")
        return
    if not channel:
        await asyncio.to_thread(set_cfg, db, "force_join_enabled", "false")
        await reply_with_cleanup(update.message, context, "Force-join is off. Saved channel and link are kept; use /forcejoin on to re-enable.")
        return
    await asyncio.to_thread(set_cfg, db, "force_join_channel_id", channel)
    if url:
        await asyncio.to_thread(set_cfg, db, "force_join_url", url)
    await asyncio.to_thread(set_cfg, db, "force_join_enabled", "true")
    await reply_with_cleanup(update.message, context, "Force-join channel saved and enabled. Bot must be admin there to verify membership.")


async def forcejoin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args:
        await reply_with_cleanup(update.message, context, "Usage: /forcejoin on | /forcejoin off | /forcejoin set <channel ID> [join URL]")
        return
    db = context.application.bot_data["db"]
    mode = context.args[0].lower()
    if mode == "off":
        await asyncio.to_thread(set_cfg, db, "force_join_enabled", "false")
        await reply_with_cleanup(update.message, context, "Force-join is now OFF. Saved channel settings remain available.")
        return
    if mode == "on":
        channel = await asyncio.to_thread(cfg, db, "force_join_channel_id")
        if not channel:
            await reply_with_cleanup(update.message, context, "No force-join channel saved. Use /forcejoin set <channel ID> [join URL] first.")
            return
        await asyncio.to_thread(set_cfg, db, "force_join_enabled", "true")
        await reply_with_cleanup(update.message, context, f"Force-join is now ON for {html.escape(channel)}.")
        return
    if mode == "set":
        if len(context.args) not in {2, 3}:
            await reply_with_cleanup(update.message, context, "Usage: /forcejoin set <channel ID> [join URL]")
            return
        channel = context.args[1]
        url = context.args[2] if len(context.args) == 3 else ""
        if url and not url.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")):
            await reply_with_cleanup(update.message, context, "Join URL must be a Telegram link.")
            return
        await asyncio.to_thread(set_cfg, db, "force_join_channel_id", channel)
        if url:
            await asyncio.to_thread(set_cfg, db, "force_join_url", url)
        await asyncio.to_thread(set_cfg, db, "force_join_enabled", "true")
        await reply_with_cleanup(update.message, context, "Force-join channel saved and enabled. Make the bot a channel admin to verify members.")
        return
    await reply_with_cleanup(update.message, context, "Use /forcejoin on, /forcejoin off, or /forcejoin set <channel ID> [join URL].")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    try:
        force_enabled = await asyncio.to_thread(force_join_required, db)
        channel = await asyncio.to_thread(cfg, db, "force_join_channel_id", "not set")
        storage = await asyncio.to_thread(cfg, db, "storage_channel_id", "not set")
        metrics = await asyncio.to_thread(get_status_metrics, db)
        top = metrics["top_searches"]
        top_text = "\n".join(
            f"{index}. {html.escape(str(row.get('query', '')))} — {int(row.get('count', 0))}"
            for index, row in enumerate(top, 1)
        ) or "No searches recorded yet"
        text = (
            "<b>MF SERIES BOT status</b>\n"
            "Bot process: online\nRealtime Database: connected\n"
            f"Total users: {metrics['users']}\n"
            f"Total files: {metrics['files']} ({metrics['active_files']} active)\n"
            f"Total searches: {metrics['searches']}\n"
            f"Files received: {metrics['receives']}\n"
            f"Files delivered: {metrics['deliveries']}\n"
            f"/start commands: {metrics['starts']}\n"
            f"Force join: {'ON' if force_enabled else 'OFF'} ({html.escape(channel or 'not set')})\n"
            f"Database/archive channel: {html.escape(storage or 'not set')}\n"
            f"<b>Top 5 searches</b>\n{top_text}"
        )
    except Exception:
        LOG.exception("Status check failed")
        text = "Bot process: online\nRealtime Database: unavailable"
    await reply_with_cleanup(update.message, context, text, parse_mode=ParseMode.HTML)


async def config_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    storage = await asyncio.to_thread(cfg, db, "storage_channel_id", "not set")
    join = await asyncio.to_thread(cfg, db, "force_join_channel_id", "not set")
    url = await asyncio.to_thread(cfg, db, "force_join_url", "not set")
    await reply_with_cleanup(update.message, context,
        f"Storage channel ID: <code>{html.escape(storage or 'not set')}</code>\n"
        f"Force-join channel ID: <code>{html.escape(join or 'not set')}</code>\n"
        f"Force-join URL: {html.escape(url or 'not set')}", parse_mode=ParseMode.HTML,
    )


async def admin_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await reply_with_cleanup(update.message, context, "Usage: /admin_add <numeric Telegram user ID>")
        return
    uid = int(context.args[0])
    await asyncio.to_thread(
        set_admin, context.application.bot_data["db"], uid,
        {"user_id": uid, "added_by": update.effective_user.id, "added_at": datetime.now(timezone.utc).isoformat(), "role": "admin"},
    )
    await reply_with_cleanup(update.message, context, f"Admin {uid} added.")


async def admin_remove_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await reply_with_cleanup(update.message, context, "Usage: /admin_remove <numeric Telegram user ID>")
        return
    uid = int(context.args[0])
    if uid == update.effective_user.id:
        await reply_with_cleanup(update.message, context, "You cannot remove your own admin access with this command.")
        return
    await asyncio.to_thread(remove_admin, context.application.bot_data["db"], uid)
    await reply_with_cleanup(update.message, context, f"Admin {uid} removed if present.")


async def admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    ids = await asyncio.to_thread(get_admin_ids, db)
    await reply_with_cleanup(update.message, context, "Admins: " + (", ".join(ids) or "none"))


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    total = await asyncio.to_thread(count_docs, db, "files")
    await reply_with_cleanup(update.message, context, f"Catalogue records: {total}\nDeletion queue is stored in Realtime Database.")


async def bot_off_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    await asyncio.to_thread(set_cfg, context.application.bot_data["db"], "bot_maintenance_mode", "true")
    await reply_with_cleanup(update.message, context, "Maintenance mode is ON. Non-admin users will be asked to wait.")


async def bot_on_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    await asyncio.to_thread(set_cfg, db, "bot_maintenance_mode", "false")
    chats = await asyncio.to_thread(user_chat_ids, db)
    sent = failed = 0
    for chat_id in chats:
        try:
            await send_to_chat_with_cleanup(context, chat_id=int(chat_id), text="The bot is now active.")
            sent += 1
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 1)
            try:
                await send_to_chat_with_cleanup(context, chat_id=int(chat_id), text="The bot is now active.")
                sent += 1
            except TelegramError:
                failed += 1
        except TelegramError:
            failed += 1
        await asyncio.sleep(0.05)
    await reply_with_cleanup(update.message, context, f"Bot is active. Notification sent: {sent}; failed: {failed}.")


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text:
        await reply_with_cleanup(update.message, context, "Usage: /broadcast <message text>")
        return
    db = context.application.bot_data["db"]
    chats = await asyncio.to_thread(user_chat_ids, db)
    sent = failed = 0
    for chat_id in chats:
        try:
            await send_to_chat_with_cleanup(context, chat_id=int(chat_id), text=text)
            sent += 1
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 1)
            try:
                await send_to_chat_with_cleanup(context, chat_id=int(chat_id), text=text)
                sent += 1
            except TelegramError:
                failed += 1
        except TelegramError:
            failed += 1
        await asyncio.sleep(0.05)
    await reply_with_cleanup(update.message, context, f"Broadcast finished. Sent: {sent}; failed: {failed}.")


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user:
        await asyncio.to_thread(remove_user, context.application.bot_data["db"], user.id)
    await reply_with_cleanup(update.message, context, "You have been removed from bot broadcasts. Send /start to opt in again.")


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
    try:
        await app.bot.set_my_commands([
            BotCommand("start", "Start the bot"),
            BotCommand("help", "Show help and available commands"),
            BotCommand("ping", "Check whether the bot is online"),
            BotCommand("buy_premium", "View Premium price and contact details"),
            BotCommand("my_plan", "Show your current plan and download usage"),
            BotCommand("admin", "Show admin controls"),
            BotCommand("claim", "Claim first-admin setup access"),
            BotCommand("add", "Add a file to the catalogue"),
            BotCommand("cancel", "Cancel a pending admin operation"),
            BotCommand("list", "List catalogue files"),
            BotCommand("delete", "Remove a catalogue file"),
            BotCommand("remove_text", "Hide unwanted text in file results and captions"),
            BotCommand("edit_text", "Edit or remove hidden-text terms"),
            BotCommand("set_storage", "Set the archive channel"),
            BotCommand("dbchannel", "Set the archive channel"),
            BotCommand("set_start", "Set the welcome message"),
            BotCommand("set_movie_button", "Set the Movie Bot link"),
            BotCommand("set_join", "Configure required channel join"),
            BotCommand("forcejoin", "Control required channel join"),
            BotCommand("status", "Show bot and database status"),
            BotCommand("broadcast", "Send a message to bot users"),
            BotCommand("stop", "Opt out of bot broadcasts"),
            BotCommand("config", "Show bot configuration"),
            BotCommand("get_premium", "Grant Premium to a user (admin)"),
            BotCommand("set_premium_price", "Set Premium price (admin)"),
            BotCommand("set_premium_contact", "Set Premium contact username (admin)"),
            BotCommand("premium_users", "List active Premium accounts (admin)"),
            BotCommand("edit_premium", "Change a Premium expiry date (admin)"),
            BotCommand("remove_premium", "Remove Premium access (admin)"),
            BotCommand("bot_off", "Enable maintenance mode (admin)"),
            BotCommand("bot_on", "Disable maintenance mode (admin)"),
            BotCommand("admin_add", "Add an admin"),
            BotCommand("admin_remove", "Remove an admin"),
            BotCommand("admins", "List admins"),
            BotCommand("stats", "Show bot statistics"),
        ])
    except TelegramError:
        LOG.exception("Could not set Telegram bot command menu")
    app.create_task(deletion_worker(app), name="realtime-database-timed-message-deletion")


def start_health_server() -> None:
    """Bind an HTTP health endpoint required by Render Web Services."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/health"):
                self.send_error(404)
                return
            body = b"MF SERIES BOT is healthy\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            LOG.info("health %s", fmt % args)

    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, name="health-http", daemon=True).start()
    LOG.info("Health endpoint listening on port %s", port)


def main() -> None:
    start_health_server()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        LOG.error("TELEGRAM_BOT_TOKEN is missing; health endpoint is online but bot polling is disabled.")
        while True:
            time.sleep(60)
    db = init_realtime_database()
    seeded = seed_render_admins(db)
    if seeded:
        LOG.info("Seeded %d admin ID(s) from Render ADMIN_IDS", seeded)
    app = Application.builder().token(token).post_init(post_init).build()
    app.bot_data["db"] = db
    app.bot_data["claim_lock"] = asyncio.Lock()
    app.add_handler(TypeHandler(Update, maintenance_gate), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ping", ping_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("admin", help_command))
    app.add_handler(CommandHandler("claim", claim_command))
    app.add_handler(CommandHandler("buy_premium", buy_premium_command))
    app.add_handler(CommandHandler("my_plan", my_plan_command))
    app.add_handler(CommandHandler("add", add_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("get_premium", get_premium_command))
    app.add_handler(CommandHandler("set_premium_price", set_premium_price_command))
    app.add_handler(CommandHandler("set_premium_contact", set_premium_contact_command))
    app.add_handler(CommandHandler("premium_users", premium_users_command))
    app.add_handler(CommandHandler("edit_premium", edit_premium_command))
    app.add_handler(CommandHandler("remove_premium", remove_premium_command))
    app.add_handler(CommandHandler("bot_off", bot_off_command))
    app.add_handler(CommandHandler("bot_on", bot_on_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(CommandHandler("remove_text", remove_text_command))
    app.add_handler(CommandHandler("edit_text", edit_text_command))
    app.add_handler(CommandHandler("set_storage", set_storage_command))
    app.add_handler(CommandHandler("dbchannel", set_storage_command))
    app.add_handler(CommandHandler("set_start", set_start_command))
    app.add_handler(CommandHandler("set_movie_button", set_movie_button_command))
    app.add_handler(CommandHandler("set_join", set_join_command))
    app.add_handler(CommandHandler("forcejoin", forcejoin_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("stop", stop_command))
    app.add_handler(CommandHandler("config", config_command))
    app.add_handler(CommandHandler("admin_add", admin_add_command))
    app.add_handler(CommandHandler("admin_remove", admin_remove_command))
    app.add_handler(CommandHandler("admins", admins_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CallbackQueryHandler(callbacks, pattern=r"^(?:(file|check|cancel|page|all|premremove):|(pconfirm|pcancel|peditconfirm|peditcancel|premcancel)$)"))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.AUDIO | filters.ANIMATION, receive_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    LOG.info("Starting MF SERIES BOT with Firebase Realtime Database catalogue")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # HTTPX logs full Bot API URLs at INFO, which contain the Telegram token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    main()
