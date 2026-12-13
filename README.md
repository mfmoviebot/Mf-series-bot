# MF SERIES BOT

A Telegram series-file catalogue bot using Firebase Firestore for its catalogue, admin list, force-join settings, storage-channel setting, and timed deletion queue. Users search a series title, select an inline result, satisfy the force-join check, and receive the registered Telegram file. Delivered file messages are scheduled for deletion after 10 minutes.

Only upload/share files you own or are authorized to distribute. This bot does not fetch media from the internet.

## Required setup

1. Create the bot using [@BotFather](https://t.me/BotFather).
2. Create a Firebase project and enable **Cloud Firestore**.
3. Create a Firebase service account with Firestore access. Add its JSON as the Render secret `FIREBASE_SERVICE_ACCOUNT_JSON`.
4. Set `TELEGRAM_BOT_TOKEN` and `FIREBASE_SERVICE_ACCOUNT_JSON` in Render. Do not commit either secret to GitHub.
5. Deploy the Render Blueprint. On first startup, open the private Render worker logs to see the one-time admin claim code. In a private chat with the bot, send `/claim <code>`. The first claimant becomes the owner admin; the code is invalidated. Keep the code private.

Firebase Admin credentials are required for secure server-side Firestore access. Telegram Bot API ID and API hash are not used by this Bot API implementation; they are needed only for Telegram MTProto/user-client workflows. Do not add them unless a separate authorized feature requires them.

## Admin bot commands

- `/admin` or `/help` — show admin command list
- `/claim <code>` — one-time first admin setup
- `/add <series title>` — then send/forward an authorized document, video, audio, or animation
- `/cancel` — cancel pending file registration
- `/list [keyword]` — browse the active Firestore catalogue
- `/delete <document ID>` — hide an item from search
- `/set_storage <channel ID or off>` — archive new uploads to a Telegram storage channel (bot must be able to post there)
- `/set_join <channel ID or off> [join URL]` — configure required join channel
- `/config` — inspect non-secret channel settings
- `/admin_add <numeric user ID>` / `/admin_remove <numeric user ID>` — manage admins
- `/admins` and `/stats`

For force-join checks, add the bot as an administrator of the required channel. Use a numeric channel ID such as `-100...` when possible. The storage channel is optional; if configured, the bot copies registered uploads to it as an archive. The catalogue stores file IDs in Firestore.

## Data notes

Firestore collection names: `files`, `admins`, `config`, and `deletions`. Search uses a bounded scan (up to 3,000 records) and substring matching; very large catalogues should use a dedicated search index. Firestore deletion records persist across worker restarts. Telegram deletion is best-effort because Telegram may make messages unavailable sooner or a user may remove them first.

## Local run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="your-token"
export FIREBASE_SERVICE_ACCOUNT_JSON='{"type":"service_account", ...}'
python bot.py
```
