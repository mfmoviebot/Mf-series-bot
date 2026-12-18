"""User entry point and functional inline user panel."""
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.users import register_user, get_user, set_language
from database import requests as request_db
from database.firebase import FirebaseStore
from helpers.localization import translate

store = FirebaseStore()


def menu(language="en"):
    labels = {
        "en": [["Search", "My Requests"], ["Search History", "Recently Viewed"], ["Referral", "Language"], ["Help", "About"]],
        "ml": [["തിരയുക", "എന്റെ അഭ്യർത്ഥനകൾ"], ["தேடல் வரலாறு", "சமீபத்தில் பார்த்தவை"], ["பரிந்துரை", "ഭാഷ"], ["உதவி", "பற்றி"]],
    }.get(language, [])
    callback = {
        "Search": "user:search", "തിരയുക": "user:search",
        "My Requests": "user:requests", "എന്റെ അഭ്യർത്ഥനകൾ": "user:requests",
        "Search History": "user:history", "தேடல் வரலாறு": "user:history",
        "Recently Viewed": "user:recent", "சமீபத்தில் பார்த்தவை": "user:recent",
        "Referral": "user:referral", "பரிந்துரை": "user:referral",
        "Language": "user:language", "ഭാഷ": "user:language",
        "Help": "user:help", "உதவி": "user:help", "About": "user:about", "பற்றி": "user:about",
    }
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=callback[label]) for label in row] for row in labels])


def register(app):
    async def send_menu(message, referral_source=None):
        prior = await get_user(message.from_user.id)
        profile = await register_user(message.from_user, referral_source=referral_source)
        if referral_source and not prior:
            from plugins.referral import record_start_referral
            await record_start_referral(message.from_user.id, referral_source)
        language = profile.get("language", "en")
        first = message.from_user.first_name or "there"
        welcome = translate("start", language, name=first)
        await message.reply_text(
            f"{welcome}\nUser: {first} · ID: {message.from_user.id}\nLanguage: {'Malayalam' if language == 'ml' else 'English'}",
            reply_markup=menu(language),
        )

    @app.on_message(filters.command(["start", "menu"]))
    async def start(_, message):
        args = getattr(message, "command", [])
        referral = args[1] if len(args) > 1 and args[1].startswith("ref_") else None
        await send_menu(message, referral)

    @app.on_message(filters.command("help"))
    async def help_cmd(_, message):
        profile = await get_user(message.from_user.id) if message.from_user else None
        lang = (profile or {}).get("language", "en")
        text = "Send a title to search. Commands: /start, /request <title>, /myrequests, /searchhistory, /clearhistory, /recent, /plans, /pay. Admins: /admin, /addchannel, /history, /history_status."
        if lang == "ml":
            text = "திரைப்படம்/தொடர் பெயரை அனுப்பித் தேடுங்கள். கட்டளைகள்: /start, /request <பெயர்>, /myrequests, /searchhistory, /clearhistory, /recent."
        await message.reply_text(text)

    @app.on_callback_query(filters.regex(r"^user:(search|requests|history|recent|referral|language|help|about)$"))
    async def user_action(_, query):
        profile = await get_user(query.from_user.id) or {}
        action = query.matches[0].group(1)
        if action == "search":
            await query.answer("Send a movie or series title as a message.", show_alert=True)
        elif action == "requests":
            rows = await request_db.list_user_requests(query.from_user.id, limit=10)
            text = "Your requests:\n" + "\n".join(f"• {r['text']} — {r['status']}" for r in rows) if rows else "You have no requests. Submit with /request <title>."
            await query.message.reply_text(text)
            await query.answer()
        elif action == "history":
            rows = await store.get(f"search_history/{query.from_user.id}") or {}
            items = sorted((x for x in rows.values() if isinstance(x, dict)), key=lambda x: x.get("created_at", ""), reverse=True)[:10]
            text = "Search history:\n" + "\n".join(f"• {x.get('query', '')}" for x in items) if items else "No search history."
            await query.message.reply_text(text + "\nUse /clearhistory to erase it.")
            await query.answer()
        elif action == "recent":
            rows = await store.get(f"recently_viewed/{query.from_user.id}") or {}
            items = sorted((x for x in rows.values() if isinstance(x, dict)), key=lambda x: x.get("viewed_at", ""), reverse=True)[:10]
            text = "Recently viewed:\n" + "\n".join(f"• {x.get('title', 'Media')}" for x in items) if items else "Nothing viewed yet."
            await query.message.reply_text(text)
            await query.answer()
        elif action == "referral":
            me = await app.get_me()
            from database.referrals import get_referral_count
            count = await get_referral_count(str(query.from_user.id))
            await query.message.reply_text(f"Your referral link: https://t.me/{me.username}?start=ref_{query.from_user.id}\nAttributed signups: {count}")
            await query.answer()
        elif action == "language":
            await query.message.reply_text("Choose language / மொழியைத் தேர்ந்தெடுக்கவும்:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("English", callback_data="lang:en"), InlineKeyboardButton("മലയാളം", callback_data="lang:ml")]]))
            await query.answer()
        elif action == "help":
            await query.message.reply_text("Send a title to search. Use /request <title> to request media; /myrequests to review your requests.")
            await query.answer()
        else:
            await query.message.reply_text("MF AUTO FILTER BOT — Movie and series index search. Search and delivery depend on configured database channels.")
            await query.answer()

    @app.on_callback_query(filters.regex(r"^lang:(en|ml)$"))
    async def choose_language(_, query):
        language = query.matches[0].group(1)
        await set_language(query.from_user.id, language)
        await query.message.edit_text("Language saved. Use /start to open the panel.")
        await query.answer("Saved")
