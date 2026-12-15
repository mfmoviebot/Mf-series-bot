"""MF SERIES BOT — Realtime-Database-backed searchable Telegram file catalogue."""
from __future__ import annotations

import asyncio
import html
import hashlib
import json
import logging
import os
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
CATALOG_SCAN_FALLBACK_LIMIT = 3000
CATALOG_REINDEX_BATCH_SIZE = 250
MAX_INDEX_PREFIX_BYTES = 600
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
    cleaned = path.strip("/")
    return firebase_db.reference(cleaned or None, app=db)


def cfg(db, key: str, default: str = "") -> str:
    value = ref(db, f"config/{key}").get()
    if isinstance(value, dict):
        value = value.get("value", default)
    return str(value) if value not in (None, "") else default


def set_cfg(db, key: str, value: str) -> None:
    ref(db, f"config/{key}").set(value)


def get_storage_channels(db) -> list[str]:
    """Return configured archive channel IDs, including the legacy primary setting."""
    channels = set()
    saved = ref(db, "storage_channels").get() or {}
    if isinstance(saved, dict):
        for key, value in saved.items():
            if value:
                channel_id = str(value.get("channel_id", key)) if isinstance(value, dict) else str(key)
                channels.add(channel_id)
    legacy_primary = cfg(db, "storage_channel_id").strip()
    if legacy_primary and legacy_primary.casefold() != "off":
        channels.add(legacy_primary)
    primary = legacy_primary if legacy_primary in channels else ""
    return ([primary] if primary else []) + sorted(channels - ({primary} if primary else set()))


def get_primary_storage_channel(db) -> str:
    legacy_primary = cfg(db, "storage_channel_id").strip()
    channels = get_storage_channels(db)
    if legacy_primary in channels:
        return legacy_primary
    return channels[0] if channels else ""


def normalize_channel_id(raw_value: str) -> str:
    channel_id = int(str(raw_value).strip())
    if channel_id >= 0:
        raise ValueError("Telegram channel IDs must be negative numeric IDs")
    return str(channel_id)


def add_storage_channel_id(db, raw_value: str, make_primary: bool = False) -> str:
    channel_id = normalize_channel_id(raw_value)
    ref(db, f"storage_channels/{channel_id}").set({
        "channel_id": channel_id,
        "added_at": datetime.now(timezone.utc).isoformat(),
    })
    current_primary = cfg(db, "storage_channel_id").strip()
    if make_primary or not current_primary or current_primary.casefold() == "off":
        set_cfg(db, "storage_channel_id", channel_id)
    return channel_id


def remove_storage_channel_id(db, raw_value: str) -> bool:
    channel_id = normalize_channel_id(raw_value)
    legacy_primary = cfg(db, "storage_channel_id")
    saved_ref = ref(db, f"storage_channels/{channel_id}")
    existed = saved_ref.get() is not None or legacy_primary == channel_id
    saved_ref.delete()
    if legacy_primary == channel_id:
        set_cfg(db, "storage_channel_id", "")
        remaining = get_storage_channels(db)
        if remaining:
            set_cfg(db, "storage_channel_id", remaining[0])
    return existed


def clear_storage_channels(db) -> None:
    ref(db, "storage_channels").delete()
    set_cfg(db, "storage_channel_id", "")


def storage_import_ref(db, user_id: int):
    return ref(db, f"system/storage_imports/{user_id}")


def get_storage_import(db, user_id: int):
    value = storage_import_ref(db, user_id).get()
    return value if isinstance(value, dict) and value.get("status") == "active" else None


def is_catalog_index_ready(db) -> bool:
    return bool(ref(db, "system/search_index_state/ready").get())


def read_catalog_batch(db, cursor: str = "") -> list[tuple[str, dict]]:
    query = ref(db, "files").order_by_key()
    if cursor:
        query = query.start_at(cursor)
    data = query.limit_to_first(CATALOG_REINDEX_BATCH_SIZE + 1).get() or {}
    if not isinstance(data, dict):
        return []
    rows = [(str(key), value) for key, value in data.items() if str(key) > cursor and isinstance(value, dict)]
    return rows[:CATALOG_REINDEX_BATCH_SIZE]


def catalogue_index_updates(rows: list[tuple[str, dict]]) -> tuple[dict, int, int]:
    updates = {}
    records = 0
    active_records = 0
    for item_id, item in rows:
        records += 1
        title = str(item.get("title", ""))
        normalized_title = normalize_search_text(title)
        is_active = item.get("active", True) is not False
        active_records += int(is_active)
        if normalized_title:
            updates[f"search_titles/{title_index_key(normalized_title, item_id)}"] = {
                "title": title,
                "catalogue_id": item_id,
                "file_id": str(item.get("file_id", "")),
                "media_type": str(item.get("media_type", "document")),
                "file_size": int(item.get("file_size", 0) or 0),
                "active": is_active,
            }
        file_id = str(item.get("file_id", ""))
        if file_id:
            digest = hashlib.sha256(file_id.encode("utf-8")).hexdigest()
            updates[f"file_id_lookup/{digest}"] = item_id
    return updates, records, active_records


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


def index_title_prefix(normalized_title: str) -> str:
    encoded = normalized_title.encode("utf-8")[:MAX_INDEX_PREFIX_BYTES]
    while encoded:
        try:
            return encoded.decode("utf-8")
        except UnicodeDecodeError:
            encoded = encoded[:-1]
    return ""


def title_index_key(normalized_title: str, item_id: str) -> str:
    return f"{index_title_prefix(normalized_title)}_{item_id}"


def query_catalog(db, query: str):
    needle = normalize_search_text(query)
    if not needle:
        return []
    index_needle = index_title_prefix(needle)
    found = []
    if is_catalog_index_ready(db):
        matches = (
            ref(db, "search_titles")
            .order_by_key()
            .start_at(index_needle)
            .end_at(index_needle + "\uf8ff")
            .limit_to_first(SEARCH_MAX_RESULTS)
            .get()
            or {}
        )
        if isinstance(matches, dict):
            for title_key, item in matches.items():
                if isinstance(item, dict) and str(title_key).startswith(index_needle) and item.get("active", True):
                    row = dict(item)
                    row["id"] = str(item.get("catalogue_id", ""))
                    found.append(row)
    else:
        # Keep the current search working during the one-time index build, but
        # bound the Firebase read so a large catalogue is never fetched whole.
        data = (
            ref(db, "files")
            .order_by_key()
            .limit_to_first(CATALOG_SCAN_FALLBACK_LIMIT)
            .get()
            or {}
        )
        if isinstance(data, dict):
            for item_id, item in data.items():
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
    item = {
        "title": title,
        "media_type": media_type,
        "file_id": file_id,
        "file_size": int(file_size or 0),
        "added_by": added_by,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "active": True,
    }
    item_id = item_ref.key
    normalized_title = normalize_search_text(title)
    updates = {
        f"files/{item_id}": item,
        f"file_id_lookup/{hashlib.sha256(file_id.encode('utf-8')).hexdigest()}": item_id,
    }
    if normalized_title:
        updates[f"search_titles/{title_index_key(normalized_title, item_id)}"] = {
            "title": title,
            "catalogue_id": item_id,
            "file_id": file_id,
            "media_type": media_type,
            "file_size": int(file_size or 0),
            "active": True,
        }
    ref(db, "").update(updates)
    increment_counter(db, "total_file_receives")
    increment_counter(db, "total_file_records")
    increment_counter(db, "active_file_count")
    return item_id


def file_id_exists(db, file_id: str) -> bool:
    """Avoid cataloguing the same Telegram file twice when it is forwarded again."""
    digest = hashlib.sha256(file_id.encode("utf-8")).hexdigest()
    if ref(db, f"file_id_lookup/{digest}").get() is not None:
        return True
    if is_catalog_index_ready(db):
        return False
    # The lookup is being built in batches. Keep the temporary fallback bounded
    # rather than downloading the entire catalogue on every incoming file.
    data = (
        ref(db, "files")
        .order_by_key()
        .limit_to_first(CATALOG_SCAN_FALLBACK_LIMIT)
        .get()
        or {}
    )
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


def forwarded_channel_id(message) -> str:
    """Return the source channel ID for a forwarded channel post, if present."""
    origin = getattr(message, "forward_origin", None)
    channel = getattr(origin, "chat", None)
    channel_id = getattr(channel, "id", None)
    return str(channel_id) if channel_id is not None else ""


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
                item_id = row["id"]
                normalized_title = normalize_search_text(row.get("title", ""))
                updates = {f"files/{item_id}/file_size": size}
                if normalized_title:
                    updates[f"search_titles/{title_index_key(normalized_title, item_id)}/file_size"] = size
                await asyncio.to_thread(ref(db, "").update, updates)
        except TelegramError:
            LOG.info("Could not retrieve size for catalogue item %s", row.get("id"))
    title = str(row.get("title", "File")).replace("\n", " ").strip()
    return f"[{format_file_size(size)}] {title}"[:64]


def list_files(db, keyword: str = ""):
    rows = []
    needle = normalize_search_text(keyword)
    if needle and is_catalog_index_ready(db):
        index_needle = index_title_prefix(needle)
        data = (
            ref(db, "search_titles")
            .order_by_key()
            .start_at(index_needle)
            .end_at(index_needle + "\uf8ff")
            .limit_to_first(50)
            .get()
            or {}
        )
        if isinstance(data, dict):
            for item in data.values():
                if isinstance(item, dict) and item.get("active", True):
                    rows.append((str(item.get("catalogue_id", "")), item))
    else:
        data = (
            ref(db, "files")
            .order_by_key()
            .limit_to_first(CATALOG_SCAN_FALLBACK_LIMIT)
            .get()
            or {}
        )
        raw_needle = keyword.casefold()
        if isinstance(data, dict):
            for item_id, item in data.items():
                if isinstance(item, dict) and item.get("active", True) and (not raw_needle or raw_needle in str(item.get("title", "")).casefold()):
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
    users = ref(db, "users").get() or {}
    stats = ref(db, "stats").get() or {}
    if not isinstance(users, dict): users = {}
    if not isinstance(stats, dict): stats = {}
    tops = stats.get("top_searches", {})
    top_rows = list(tops.values()) if isinstance(tops, dict) else []
    top_rows = [row for row in top_rows if isinstance(row, dict)]
    top_rows.sort(key=lambda row: int(row.get("count", 0)), reverse=True)
    return {
        "users": len(users),
        "files": int(stats.get("total_file_records", 0) or 0),
        "active_files": int(stats.get("active_file_count", 0) or 0),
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
    item = item_ref.get()
    if not item or item.get("active", True) is False:
        return False
    updates = {f"files/{item_id}/active": False}
    normalized_title = normalize_search_text(item.get("title", ""))
    if normalized_title:
        updates[f"search_titles/{title_index_key(normalized_title, item_id)}/active"] = False
    ref(db, "").update(updates)
    ref(db, "stats/active_file_count").transaction(lambda value: max(0, int(value or 0) - 1))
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
        "/import_storage — select registered archive channel(s) for local history import\n"
        "/finish_import — finish an archive backfill session\n"
        "/reindex_catalog /catalog_index — build or check the scalable search index\n"
        "/list [keyword] — list active catalogue files\n"
        "/delete &lt;document ID&gt; — remove a file from search\n"
        "/set_join &lt;channel ID&gt; [join URL] — set the required channel\n"
        "/forcejoin on|off|set &lt;channel ID&gt; [join URL] — toggle/configure join gate\n"
        "/set_storage &lt;channel ID or off&gt; — set primary archive channel; off clears all\n"
        "/storage_add &lt;channel ID&gt; /storage_remove &lt;channel ID&gt;\n"
        "/storage_channels — list configured archive channels\n"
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
    if await handle_storage_import_setup(update, context):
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
    args = {
        "chat_id": chat_id,
        "caption": f"{item.get('title', 'Series')}\n\nEnjoy your file. This delivery will be removed automatically after 15 minutes.",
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
    if context.user_data.get("storage_import_flow"):
        await reply_with_cleanup(update.message, context, "Finish or cancel the archive import before starting a single-file addition.")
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


async def import_storage_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, start /import_storage in a private chat with the bot.")
        return
    user = update.effective_user
    saved_flow = await asyncio.to_thread(get_storage_import, context.application.bot_data["db"], user.id) if user else None
    if saved_flow:
        context.user_data["storage_import_flow"] = saved_flow
        await reply_with_cleanup(update.message, context, "An archive import is already active and saved in Firebase. Continue the local importer or use /finish_import or /cancel.")
        return
    if context.user_data.get("storage_import_flow") or context.user_data.get("storage_import_setup"):
        await reply_with_cleanup(update.message, context, "An archive import is already in progress. Use /finish_import to close it or /cancel to stop it.")
        return
    if context.user_data.get("pending_add_title"):
        await reply_with_cleanup(update.message, context, "Finish or cancel the current /add operation before starting an archive import.")
        return
    db = context.application.bot_data["db"]
    if not await asyncio.to_thread(is_catalog_index_ready, db):
        await reply_with_cleanup(update.message, context, "Build the searchable catalogue index first with /reindex_catalog. Check progress using /catalog_index. Bulk import is disabled until the index is ready.")
        return
    channels = await asyncio.to_thread(get_storage_channels, db)
    if not channels:
        await reply_with_cleanup(update.message, context, "No archive source is registered. Add one first with /storage_add <channel ID>.")
        return
    if context.args:
        raw_ids = " ".join(context.args).replace(",", " ").split()
        await begin_storage_import(update.message, context, raw_ids)
        return
    context.user_data["storage_import_setup"] = {"started_at": time.time()}
    await reply_with_cleanup(update.message, context,
        f"Which registered archive channel(s) should the local history importer read? Send one or more of the {len(channels)} registered channel IDs, separated by spaces or commas. Use /storage_channels to list them.\n\n"
        "After the bot confirms the selection, run the local Telethon importer on your own computer. The StringSession is entered there only; never send it to this bot.",
        parse_mode=ParseMode.HTML,
    )


async def begin_storage_import(message, context: ContextTypes.DEFAULT_TYPE, raw_ids: list[str]) -> bool:
    db = context.application.bot_data["db"]
    registered = set(await asyncio.to_thread(get_storage_channels, db))
    try:
        selected = list(dict.fromkeys(normalize_channel_id(value) for value in raw_ids))
    except ValueError:
        await reply_with_cleanup(message, context, "Channel IDs must be negative numeric Telegram IDs, such as -1001234567890.")
        return False
    if not selected:
        await reply_with_cleanup(message, context, "Send at least one registered channel ID.")
        return False
    unknown = [channel_id for channel_id in selected if channel_id not in registered]
    if unknown:
        await reply_with_cleanup(message, context, "These channels are not registered: " + ", ".join(unknown) + ". Add them with /storage_add first.")
        return False
    now = time.time()
    user = message.from_user
    if not user:
        await reply_with_cleanup(message, context, "Could not identify the admin starting this import.")
        return False
    context.user_data.pop("storage_import_setup", None)
    flow = {
        "started_at": now,
        "last_activity": now,
        "user_id": user.id,
        "channel_ids": selected,
        "imported": 0,
        "skipped": 0,
        "status": "active",
    }
    await asyncio.to_thread(storage_import_ref(db, user.id).set, flow)
    context.user_data["storage_import_flow"] = flow
    selected_text = ", ".join(selected)
    await reply_with_cleanup(message, context,
        f"Archive import is ready for: {html.escape(selected_text)}. Start the local importer and forward history to this private chat. The bot saves the session in Firebase so it can resume after a restart. It stays active until /finish_import or /cancel.",
        parse_mode=ParseMode.HTML,
    )
    return True


async def handle_storage_import_setup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    pending = (context.user_data or {}).get("storage_import_setup")
    if not pending:
        return False
    message = update.effective_message
    user = update.effective_user
    if not message or not user or not await asyncio.to_thread(is_admin, context.application.bot_data["db"], user.id):
        context.user_data.pop("storage_import_setup", None)
        return True
    if message.chat.type != "private":
        await reply_with_cleanup(message, context, "For privacy, choose archive channels in a private chat with the bot.")
        return True
    raw_ids = (message.text or "").replace(",", " ").split()
    if not raw_ids:
        await reply_with_cleanup(message, context, "Send one or more negative numeric registered channel IDs, or use /cancel.")
        return True
    await begin_storage_import(message, context, raw_ids)
    return True


async def finish_import_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, use /finish_import in a private chat with the bot.")
        return
    flow = context.user_data.pop("storage_import_flow", None)
    user = update.effective_user
    if user:
        saved_flow = await asyncio.to_thread(get_storage_import, context.application.bot_data["db"], user.id)
        if saved_flow:
            flow = saved_flow
            await asyncio.to_thread(storage_import_ref(context.application.bot_data["db"], user.id).delete)
    context.user_data.pop("storage_import_setup", None)
    if not flow:
        await reply_with_cleanup(update.message, context, "There is no archive import in progress.")
        return
    await reply_with_cleanup(
        update.message, context,
        f"Archive import finished: {flow.get('imported', 0)} files added, {flow.get('skipped', 0)} duplicates or unrelated items skipped.",
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    cancelled = []
    if context.user_data.pop("pending_add_title", None) is not None:
        cancelled.append("File addition cancelled.")
    for key in ("premium_grant_flow", "premium_edit_flow"):
        if context.user_data.pop(key, None) is not None:
            cancelled.append("Premium update cancelled; no account changes were made.")
    import_flow = context.user_data.pop("storage_import_flow", None)
    import_setup = context.user_data.pop("storage_import_setup", None)
    user = update.effective_user
    if user:
        saved_flow = await asyncio.to_thread(get_storage_import, context.application.bot_data["db"], user.id)
        if saved_flow:
            import_flow = saved_flow
            await asyncio.to_thread(storage_import_ref(context.application.bot_data["db"], user.id).delete)
    if import_flow is not None:
        cancelled.append(
            f"Archive import stopped: {import_flow.get('imported', 0)} files added, {import_flow.get('skipped', 0)} duplicates or unrelated items skipped."
        )
    if import_setup is not None:
        cancelled.append("Archive channel selection cancelled.")
    if not cancelled:
        cancelled.append("There is no pending admin operation to cancel.")
    await reply_with_cleanup(update.message, context, "\n".join(cancelled))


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

    storage_channels = await asyncio.to_thread(get_storage_channels, db)
    primary_storage_channel = storage_channels[0] if storage_channels else ""
    import_flow = (context.user_data or {}).get("storage_import_flow")
    if message.chat.type == "private" and update.effective_user:
        saved_flow = await asyncio.to_thread(get_storage_import, db, update.effective_user.id)
        if saved_flow:
            import_flow = saved_flow
            context.user_data["storage_import_flow"] = saved_flow
        elif import_flow:
            context.user_data.pop("storage_import_flow", None)
            import_flow = None
    if import_flow and message.chat.type == "private":
        user = update.effective_user
        if not user or not await asyncio.to_thread(is_admin, db, user.id):
            context.user_data.pop("storage_import_flow", None)
            return
        source_channel = forwarded_channel_id(message)
        if not source_channel or source_channel not in import_flow.get("channel_ids", []):
            import_flow["skipped"] = int(import_flow.get("skipped", 0)) + 1
            await reply_with_cleanup(message, context, "Please forward a file from one of the selected archive channels while the import session is active. This item was not added.")
            return
        import_flow["last_activity"] = time.time()
        import_ref = storage_import_ref(db, user.id)
        if await asyncio.to_thread(file_id_exists, db, file_id):
            import_flow["skipped"] = int(import_flow.get("skipped", 0)) + 1
            await asyncio.to_thread(import_ref.update, {
                "skipped": import_flow["skipped"],
                "last_activity": import_flow["last_activity"],
            })
        else:
            title = (message.caption or "").strip()
            if not title and file_name:
                title = os.path.splitext(file_name)[0].strip()
            if not title:
                title = "Untitled file"
            doc_id = await asyncio.to_thread(save_file, db, title, media_type, file_id, user.id, file_size or 0)
            import_flow["imported"] = int(import_flow.get("imported", 0)) + 1
            await asyncio.to_thread(import_ref.update, {
                "imported": import_flow["imported"],
                "last_activity": import_flow["last_activity"],
            })
            LOG.info("Imported forwarded archive item %s as catalogue record %s", file_id, doc_id)
        handled = int(import_flow.get("imported", 0)) + int(import_flow.get("skipped", 0))
        if handled % 10 == 0:
            await reply_with_cleanup(
                message, context,
                f"Archive import progress: {import_flow.get('imported', 0)} added, {import_flow.get('skipped', 0)} skipped. Continue forwarding, or use /finish_import when done.",
            )
        return

    if str(message.chat_id) in storage_channels:
        # The bot must be an administrator in the archive channel to receive
        # channel_post updates. Ignore the bot's own /add copy messages.
        if message.from_user and message.from_user.is_bot:
            return
        if file_id in context.application.bot_data.setdefault("archive_copy_ids", set()):
            return
        if await asyncio.to_thread(file_id_exists, db, file_id):
            LOG.info("Skipped duplicate archive file post in %s", message.chat_id)
            return
        title = (message.caption or "").strip()
        if not title and file_name:
            title = os.path.splitext(file_name)[0].strip()
        if not title:
            title = "Untitled file"
        added_by = message.from_user.id if message.from_user else 0
        doc_id = await asyncio.to_thread(save_file, db, title, media_type, file_id, added_by, file_size or 0)
        LOG.info("Catalogued file posted in archive channel %s as %s", message.chat_id, doc_id)
        return

    title = (context.user_data or {}).get("pending_add_title")
    user = update.effective_user
    if not title or not user or not await asyncio.to_thread(is_admin, db, user.id):
        return
    if primary_storage_channel:
        context.application.bot_data.setdefault("archive_copy_ids", set()).add(file_id)
        try:
            await context.bot.copy_message(
                chat_id=primary_storage_channel, from_chat_id=message.chat_id, message_id=message.message_id
            )
        except TelegramError:
            LOG.exception("Could not archive uploaded file to storage channel %s", primary_storage_channel)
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


async def set_storage_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /set_storage <channel ID or off>")
        return
    db = context.application.bot_data["db"]
    if context.args[0].lower() == "off":
        await asyncio.to_thread(clear_storage_channels, db)
        await reply_with_cleanup(update.message, context, "All archive channels have been removed from the registry.")
        return
    try:
        channel_id = await asyncio.to_thread(add_storage_channel_id, db, context.args[0], True)
    except ValueError:
        await reply_with_cleanup(update.message, context, "Use a negative numeric Telegram channel ID, such as -1001234567890, or /set_storage off.")
        return
    await reply_with_cleanup(update.message, context,
        f"Primary archive channel set to <code>{html.escape(channel_id)}</code>. Existing archive channels remain registered. Make the bot an administrator in each channel to auto-catalogue new posts.",
        parse_mode=ParseMode.HTML,
    )


async def storage_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /storage_add <negative numeric channel ID>")
        return
    db = context.application.bot_data["db"]
    try:
        channel_id = await asyncio.to_thread(add_storage_channel_id, db, context.args[0])
    except ValueError:
        await reply_with_cleanup(update.message, context, "Use a negative numeric Telegram channel ID, for example -1001234567890.")
        return
    await reply_with_cleanup(update.message, context, f"Archive channel <code>{html.escape(channel_id)}</code> added. The bot must be an administrator there to watch new posts.", parse_mode=ParseMode.HTML)


async def storage_remove_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if len(context.args) != 1:
        await reply_with_cleanup(update.message, context, "Usage: /storage_remove <negative numeric channel ID>")
        return
    db = context.application.bot_data["db"]
    try:
        channel_id = normalize_channel_id(context.args[0])
    except ValueError:
        await reply_with_cleanup(update.message, context, "Use a negative numeric Telegram channel ID.")
        return
    removed = await asyncio.to_thread(remove_storage_channel_id, db, channel_id)
    await reply_with_cleanup(update.message, context,
        f"Archive channel <code>{html.escape(channel_id)}</code> removed." if removed else
        f"Archive channel <code>{html.escape(channel_id)}</code> was not in the registry.",
        parse_mode=ParseMode.HTML,
    )


async def storage_channels_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    db = context.application.bot_data["db"]
    channels = await asyncio.to_thread(get_storage_channels, db)
    primary = await asyncio.to_thread(get_primary_storage_channel, db)
    if not channels:
        await reply_with_cleanup(update.message, context, "No archive channels are configured. Use /set_storage or /storage_add.")
        return
    chunks = []
    current = []
    length = len("<b>Archive channels</b>\n")
    for channel_id in channels:
        line = f"{'Primary · ' if channel_id == primary else ''}<code>{html.escape(channel_id)}</code>"
        if current and length + len(line) + 1 > 3500:
            chunks.append("<b>Archive channels</b>\n" + "\n".join(current))
            current = []
            length = len("<b>Archive channels</b>\n")
        current.append(line)
        length += len(line) + 1
    if current:
        chunks.append("<b>Archive channels</b>\n" + "\n".join(current))
    for chunk in chunks:
        await reply_with_cleanup(update.message, context, chunk, parse_mode=ParseMode.HTML)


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
        storage_channels = await asyncio.to_thread(get_storage_channels, db)
        index_state = await asyncio.to_thread(lambda: ref(db, "system/search_index_state").get() or {})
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
            f"Archive channels: {len(storage_channels)} (primary: {html.escape(storage_channels[0] if storage_channels else 'not set')})\n"
            f"Catalogue index: {'ready' if isinstance(index_state, dict) and index_state.get('ready') else 'building' if isinstance(index_state, dict) and index_state.get('running') else 'not ready'}\n"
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
    storage_channels = await asyncio.to_thread(get_storage_channels, db)
    join = await asyncio.to_thread(cfg, db, "force_join_channel_id", "not set")
    url = await asyncio.to_thread(cfg, db, "force_join_url", "not set")
    await reply_with_cleanup(update.message, context,
        f"Primary archive channel: <code>{html.escape(storage_channels[0] if storage_channels else 'not set')}</code>\n"
        f"Registered archive channels: {len(storage_channels)}\n"
        f"Force-join channel ID: <code>{html.escape(join or 'not set')}</code>\n"
        f"Force-join URL: {html.escape(url or 'not set')}", parse_mode=ParseMode.HTML,
    )


async def rebuild_catalog_index(app: Application, notify_chat_id: int) -> None:
    db = app.bot_data["db"]
    state_ref = ref(db, "system/search_index_state")
    try:
        state = await asyncio.to_thread(state_ref.get) or {}
        if not isinstance(state, dict):
            state = {}
        if state.get("ready"):
            await app.bot.send_message(chat_id=notify_chat_id, text="The catalogue search index is already ready.")
            return
        cursor = str(state.get("cursor", ""))
        files_indexed = int(state.get("files_indexed", 0) or 0)
        active_indexed = int(state.get("active_indexed", 0) or 0)
        await asyncio.to_thread(state_ref.update, {
            "ready": False,
            "running": True,
            "last_error": "",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        while True:
            rows = await asyncio.to_thread(read_catalog_batch, db, cursor)
            if not rows:
                break
            updates, record_count, active_count = catalogue_index_updates(rows)
            if updates:
                await asyncio.to_thread(ref(db, "").update, updates)
            cursor = rows[-1][0]
            files_indexed += record_count
            active_indexed += active_count
            await asyncio.to_thread(state_ref.update, {
                "cursor": cursor,
                "files_indexed": files_indexed,
                "active_indexed": active_indexed,
                "ready": False,
                "running": True,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            if files_indexed and files_indexed % 25000 == 0:
                await app.bot.send_message(chat_id=notify_chat_id, text=f"Catalogue index progress: {files_indexed:,} files indexed.")
        await asyncio.to_thread(ref(db, "stats").update, {
            "total_file_records": files_indexed,
            "active_file_count": active_indexed,
        })
        await asyncio.to_thread(state_ref.update, {
            "ready": True,
            "running": False,
            "cursor": "",
            "files_indexed": files_indexed,
            "active_indexed": active_indexed,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        await app.bot.send_message(
            chat_id=notify_chat_id,
            text=f"Catalogue index is ready: {files_indexed:,} records indexed, {active_indexed:,} active.",
        )
    except Exception as exc:
        LOG.exception("Catalogue search index rebuild failed")
        try:
            await asyncio.to_thread(state_ref.update, {
                "ready": False,
                "running": False,
                "last_error": str(exc)[:500],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            await app.bot.send_message(
                chat_id=notify_chat_id,
                text="Catalogue indexing paused after an error. Progress is saved; run /reindex_catalog to resume.",
            )
        except Exception:
            LOG.exception("Could not report catalogue index failure")


async def reindex_catalog_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_with_cleanup(update.message, context, "For privacy, run /reindex_catalog in a private chat.")
        return
    db = context.application.bot_data["db"]
    state = await asyncio.to_thread(lambda: ref(db, "system/search_index_state").get() or {})
    if isinstance(state, dict) and state.get("ready"):
        await reply_with_cleanup(update.message, context, f"Catalogue search is indexed for {int(state.get('files_indexed', 0) or 0):,} files.")
        return
    task = context.application.bot_data.get("catalog_reindex_task")
    if task and not task.done():
        await reply_with_cleanup(update.message, context, "Catalogue indexing is already running; progress is saved automatically.")
        return
    await reply_with_cleanup(update.message, context, "Starting/resuming the catalogue index build. Search remains available while indexing runs.")
    context.application.bot_data["catalog_reindex_task"] = context.application.create_task(
        rebuild_catalog_index(context.application, update.effective_chat.id),
        name="rebuild-realtime-database-catalogue-index",
    )


async def catalog_index_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    state = await asyncio.to_thread(lambda: ref(context.application.bot_data["db"], "system/search_index_state").get() or {})
    if not isinstance(state, dict):
        state = {}
    if state.get("ready"):
        text = f"Catalogue search index: ready ({int(state.get('files_indexed', 0) or 0):,} records)."
    elif state.get("running"):
        text = f"Catalogue search index: building ({int(state.get('files_indexed', 0) or 0):,} records processed)."
    elif state.get("last_error"):
        text = f"Catalogue search index: paused after an error. Run /reindex_catalog to resume."
    else:
        text = "Catalogue search index: not built. Run /reindex_catalog before bulk import."
    await reply_with_cleanup(update.message, context, text)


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
            BotCommand("import_storage", "Import old archive files (admin)"),
            BotCommand("finish_import", "Finish archive import (admin)"),
            BotCommand("reindex_catalog", "Build/resume the catalogue index (admin)"),
            BotCommand("catalog_index", "Check catalogue index progress (admin)"),
            BotCommand("cancel", "Cancel a pending admin operation"),
            BotCommand("list", "List catalogue files"),
            BotCommand("delete", "Remove a catalogue file"),
            BotCommand("set_storage", "Set the archive channel"),
            BotCommand("dbchannel", "Set the archive channel"),
            BotCommand("storage_add", "Register another archive channel"),
            BotCommand("storage_remove", "Unregister an archive channel"),
            BotCommand("storage_channels", "List registered archive channels"),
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
    app.add_handler(CommandHandler("import_storage", import_storage_command))
    app.add_handler(CommandHandler("finish_import", finish_import_command))
    app.add_handler(CommandHandler("reindex_catalog", reindex_catalog_command))
    app.add_handler(CommandHandler("catalog_index", catalog_index_status_command))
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
    app.add_handler(CommandHandler("set_storage", set_storage_command))
    app.add_handler(CommandHandler("dbchannel", set_storage_command))
    app.add_handler(CommandHandler("storage_add", storage_add_command))
    app.add_handler(CommandHandler("storage_remove", storage_remove_command))
    app.add_handler(CommandHandler("storage_channels", storage_channels_command))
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
