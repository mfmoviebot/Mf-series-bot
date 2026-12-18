# MF Auto Filter Bot

Initial modular implementation for a Telegram auto-filter bot.

## Implemented in this starter build
- Pyrogram bot startup and MongoDB Atlas connection.
- Multiple database channels stored in MongoDB (no `DATABASE_CHANNEL_ID` ENV).
- Admin commands to add, list, enable, disable and remove channel configurations.
- Automatic indexing of documents, videos, audio and animations posted in configured channels.
- Basic filename parser for SxxEyy, 1x05 and Season/Episode patterns.
- Basic text search with search-history recording.
- Cached Telegram media delivery using stored file IDs.
- Render Web Service HTTP `/health` endpoint.

## Requirements
- Python 3.10+
- Telegram API credentials from https://my.telegram.org
- Bot token from @BotFather
- MongoDB Atlas database
- Bot must be an administrator in every database channel it indexes.

## Environment variables
Required:
- `API_ID`
- `API_HASH`
- `BOT_TOKEN`
- `MONGO_URI`
- `ADMIN_IDS` (comma-separated Telegram user IDs)

Optional:
- `OWNER_ID`
- `DATABASE_NAME` (default `mf_autofilter`)
- `PORT` (Render supplies this)
- `LOG_LEVEL`

Do not add `DATABASE_CHANNEL_ID`. Add channels through the bot using `/addchannel CHANNEL_ID`.

## Run locally
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
# Fill .env, then load it using your deployment environment or a dotenv runner.
python bot.py
```

## Admin commands
- `/admin`
- `/addchannel -1001234567890`
- `/channels`
- `/enablechannel -1001234567890`
- `/disablechannel -1001234567890`
- `/delchannel -1001234567890`
- `/stats` is available through the Admin menu.

The bot must be added as an administrator to a channel before it can index new channel posts. Add one channel at a time and verify it appears in `/channels`.

## Render deployment
Create a **Web Service** connected to this GitHub repository:
- Build command: `pip install -r requirements.txt`
- Start command: `python bot.py`
- Health check path: `/health`

Set environment variables in Render Dashboard. Never commit `.env`, bot tokens, API hashes, MongoDB credentials or session files.

## Important scope note
This is the first runnable foundation, not the complete final feature set. Advanced season/quality/episode inline navigation, backward history scanner, payments, PRO/MAX/ULTRA subscriptions, referrals, backups/restore, bulk operations, multilingual UI, typo-tolerant search, request workflow, monitoring and scheduled jobs still need implementation and testing before production use. The current search and admin flows are intentionally basic.
