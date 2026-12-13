# MF SERIES BOT

A Telegram series-file catalogue bot using Firebase Realtime Database (RTDB) for its catalogue, admin list, channel settings, and timed deletion queue. It runs as a Render Web Service with a small `/health` endpoint while Telegram bot polling runs in the same process.

Only add/share files you own or are authorized to distribute.

## Firebase and Render setup

1. In Firebase Console, create/select the project and create a **Realtime Database**. Copy its Database URL (this project currently reports `https://mf-series-bot-db-default-rtdb.firebaseio.com`).
2. Open **Project settings → Service accounts → Firebase Admin SDK → Generate new private key**. This downloads the service-account JSON. Keep it secret.
3. In Render, set `TELEGRAM_BOT_TOKEN`, `FIREBASE_SERVICE_ACCOUNT_JSON` (the full JSON contents), and `FIREBASE_DATABASE_URL` as environment values; keep the service-account JSON secret. The Render Blueprint declares these settings.
4. Deploy the Web Service. Its first startup prints a one-time owner claim code in Render logs. Privately DM `/claim <code>` to the bot.

The service-account JSON is needed for secure Firebase Admin access; the RTDB URL identifies the database. Neither should be committed to GitHub. Telegram API ID/hash are not needed for Bot API workflows. If the Telegram token has not been entered, Render's health endpoint stays up but bot polling remains disabled until it is added.

## Bot commands

- `/claim <code>` — first admin setup
- `/add <series title>` — then send/forward an authorized document, video, audio, or animation
- `/cancel` — cancel pending add
- `/list [keyword]` — list active catalogue files
- `/delete <database key>` — hide a file from search
- `/set_storage <channel ID or off>` — archive uploads to an optional Telegram channel
- `/set_join <channel ID or off> [join URL]` — force-join channel configuration
- `/config` — show channel settings
- `/admin_add <numeric user ID>` / `/admin_remove <numeric user ID>` — manage admins
- `/admins`, `/stats`, `/admin`, `/help`

Paths: `/files`, `/admins`, `/config`, and `/deletions`. Search scans up to 3,000 records for case-insensitive substring matching. Timed deletion is best-effort, scheduled for 10 minutes after delivery.
