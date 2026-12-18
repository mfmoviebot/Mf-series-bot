import asyncio
import logging
import os
from aiohttp import web
from pyrogram import Client, filters, idle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import Config
from database.mongodb import Database
from helpers.filename_parser import parse_filename
from plugins.commands import register_command_handlers
from plugins.indexer import register_indexer

logging.basicConfig(
    level=getattr(logging, Config.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("mf-auto-filter")

Config.validate()
db = Database(Config.MONGO_URI, Config.DATABASE_NAME)
app = Client(
    "mf_auto_filter_bot",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    bot_token=Config.BOT_TOKEN,
    workdir=Config.WORKDIR,
)

async def health(request):
    mongo_ok = db.ping()
    payload = {
        "status": "ok" if mongo_ok else "degraded",
        "service": "MF Auto Filter Bot",
        "telegram": bool(app.is_connected),
        "mongodb": mongo_ok,
    }
    return web.json_response(payload, status=200 if mongo_ok else 503)

async def home(request):
    return web.Response(text="MF Auto Filter Bot is running.")

async def start_web_server():
    web_app = web.Application()
    web_app.router.add_get("/", home)
    web_app.router.add_get("/health", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", Config.PORT)
    await site.start()
    log.info("HTTP health server listening on port %s", Config.PORT)
    return runner

async def main():
    db.ensure_indexes()
    register_command_handlers(app, db)
    register_indexer(app, db)

    runner = await start_web_server()
    try:
        await app.start()
        me = await app.get_me()
        log.info("Bot started as @%s", me.username)
        await idle()
    finally:
        if app.is_connected:
            await app.stop()
        await runner.cleanup()
        db.close()

if __name__ == "__main__":
    asyncio.run(main())
