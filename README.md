# MF SERIES BOT

A Telegram series-file catalogue bot written in Python. Users search by series title, choose an inline button, join a required channel, and receive a catalogue file in their private chat. The bot attempts to delete the delivered file message after 10 minutes.

Only add and share files you own or are authorized to distribute. This bot is a catalogue/delivery tool; it does not fetch series files from the internet.

## Admin setup

1. Create the bot through [@BotFather](https://t.me/BotFather), then keep its token private.
2. Find your Telegram numeric user ID (for example, via `@userinfobot`).
3. Set `TELEGRAM_BOT_TOKEN` and `ADMIN_IDS` (comma-separated user IDs) as environment variables.
4. Optionally set `FORCE_JOIN_CHANNEL` (e.g. `@MyChannel`) and `FORCE_JOIN_URL` before launch. Alternatively use `/setjoin <@channel or ID> <Telegram join URL>` after launch.
5. Add the bot as an administrator of the required channel so Telegram permits membership checks.

Admin commands:

- `/admin` or `/help` — command guide
- `/add <series title>` — then send/forward a document, video, audio file, or animation to register it
- `/cancel` — cancel a pending add
- `/list [keyword]` — list registered items
- `/delete <id>` — hide an item from search
- `/setjoin <channel> <join URL>` — set/update force-join channel
- `/channel` — inspect force-join settings
- `/stats` — catalogue and pending deletion counts

Regular users send a series title, choose an inline result, join the channel if prompted, then tap **I joined — verify**. The file message is scheduled for deletion after 10 minutes. Telegram bots can delete their own messages in private chats; if a user manually deletes the message or Telegram makes it unavailable sooner, the scheduled delete is harmlessly skipped.

## Local run

Python 3.10+ is recommended.

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="your-token"
export ADMIN_IDS="123456789"
python bot.py
```

For local testing, SQLite creates `data/catalog.sqlite3` automatically.

## Deploy on Render

The included `render.yaml` defines a persistent background worker and disk. Connect the GitHub repository in Render and deploy the Blueprint. Add the Telegram token and admin IDs in the Render environment settings; never commit real credentials. Configure the persistent disk for the SQLite database. A Render API key is not needed for a dashboard/Blueprint deployment; it is only needed for API-based deployment automation.

## Notes

- Force-join verification requires the bot to be an administrator in the channel.
- The required channel can be public or private (use the appropriate channel ID and invite link).
- Admin permissions are based on Telegram numeric IDs in `ADMIN_IDS`.
- Files are stored by Telegram `file_id` in SQLite; the bot does not download their contents to disk.
