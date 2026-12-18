"""MF Auto Filter Bot process: Telegram client and Render health server."""
import asyncio
import logging
import os
import signal
from aiohttp import web
from pyrogram import Client
from config import load_config
from firebase_config import initialize_firebase
from plugins import start, search, channel_index, admin, requests, history_scanner, premium, referral
from database.firebase import FirebaseStore
from helpers.command_menu import install_command_menu

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("mfbot")
store = FirebaseStore()


async def main():
    cfg = load_config()
    initialize_firebase(cfg)
    app = Client("mf-auto-filter-bot", api_id=cfg.api_id, api_hash=cfg.api_hash, bot_token=cfg.bot_token)
    start.register(app)
    search.register(app)
    channel_index.register(app)
    admin.register(app, cfg)
    requests.register(app, cfg)
    history_scanner.register(app, cfg)
    premium.register(app, cfg)
    referral.register(app, cfg)

    state = {"telegram_ready": False, "started_at": None}
    webapp = web.Application()

    async def health(_):
        return web.json_response({"status": "ok", "telegram_connected": state["telegram_ready"]})

    async def ready(_):
        if not state["telegram_ready"]:
            return web.json_response({"status": "not_ready", "telegram_connected": False}, status=503)
        try:
            await store.get("system_status/health_probe")
        except Exception:
            return web.json_response({"status": "not_ready", "firebase_connected": False}, status=503)
        return web.json_response({"status": "ready", "telegram_connected": True, "firebase_connected": True})

    webapp.router.add_get("/health", health)
    webapp.router.add_get("/ready", ready)
    runner = web.AppRunner(webapp, shutdown_timeout=10)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", cfg.port)
    await site.start()
    log.info("Health server listening on port %s", cfg.port)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    try:
        await app.start()
        try:
            await install_command_menu(app)
            log.info("Telegram command menus updated")
        except Exception as exc:
            log.error("Telegram command menu update failed (%s)", type(exc).__name__)
        state["telegram_ready"] = True
        from datetime import datetime, timezone
        state["started_at"] = datetime.now(timezone.utc).isoformat()
        log.info("Telegram bot started")
        await stop.wait()
    finally:
        state["telegram_ready"] = False
        if app.is_connected:
            await app.stop()
        await runner.cleanup()
        log.info("Bot stopped gracefully")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
