import asyncio, logging, os
from aiohttp import web
from pyrogram import Client
from config import load_config
from firebase_config import initialize_firebase
from plugins import start, search, channel_index, admin

logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),format="%(asctime)s %(levelname)s %(name)s %(message)s")
log=logging.getLogger("mfbot")
async def main():
    cfg=load_config(); initialize_firebase(cfg)
    app=Client("mf-auto-filter-bot",api_id=cfg.api_id,api_hash=cfg.api_hash,bot_token=cfg.bot_token)
    start.register(app); search.register(app); channel_index.register(app); admin.register(app,cfg)
    webapp=web.Application()
    async def health(_): return web.json_response({"status":"ok"})
    webapp.router.add_get("/health",health)
    runner=web.AppRunner(webapp); await runner.setup()
    site=web.TCPSite(runner,"0.0.0.0",cfg.port); await site.start()
    log.info("Health server listening on port %s",cfg.port)
    try:
        await app.start(); log.info("Telegram bot started"); await asyncio.Event().wait()
    finally:
        if app.is_connected: await app.stop()
        await runner.cleanup()
if __name__=="__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
