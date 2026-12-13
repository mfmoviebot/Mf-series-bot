# MF SERIES BOT

A Telegram series-file catalogue bot using Firebase Realtime Database (RTDB) for its catalogue, admin list, channel settings, and timed deletion queue. Users search a series title, select an inline result, satisfy the force-join check, and receive the registered Telegram file. Delivered file messages are scheduled for deletion after 10 minutes.

Only add/share files you own or are authorized to distribute.

## Firebase and Render setup

1. In Firebase Console, create/select your project and create a **Realtime Database**. Copy its Database URL (shown on the Realtime Database page).
2. Open **Project settings → Service accounts → Firebase Admin SDK → Generate new private key**. This downloads a service-account JSON file. Do not upload it to GitHub or send it in chat.
3. In Render, add these environment values:
   - `TELEGRAM_BOT_TOKEN`: token from @BotFather
   - `FIREBASE_SERVICE_ACCOUNT_JSON`: the full contents of the downloaded service-account JSON, stored as a secret
   - `FIREBASE_DATABASE_URL`: the RTDB URL copied from Firebase Console
4. Deploy the worker. Its first startup prints a one-time admin claim code in Render logs. Privately send `/claim <code>` to the bot; the sender becomes owner admin. Do not share the code.

Firebase Admin credentials and the RTDB URL are both required: the service-account JSON authenticates the bot, while the URL points it at the correct database. The JSON key is secret; never commit it. Telegram API ID and API hash are not needed for Telegram Bot API operations.

## Bot commands

- `/claim <code>` — first admin setup
- `/add <series title>` — then send/forward an authorized document, video, audio, or animation
- `/cancel` — cancel pending add
- `/list [keyword]` — list active catalogue files
- `/delete <database key>` — hide a file from search
- `/set_storage <channel ID or off>` — archive new uploads to an optional Telegram channel
- `/set_join <channel ID or off> [join URL]` — force-join channel configuration
- `/config` — show channel settings
- `/admin_add <numeric user ID>` / `/admin_remove <numeric user ID>` — manage admins
- `/admins`, `/stats`, `/admin`, `/help`

Add the bot as administrator to both configured channels as applicable: it needs posting permission in the storage channel and membership visibility in the force-join channel.

## Notes

RTDB paths: `/files`, `/admins`, `/config`, and `/deletions`. Title search scans up to 3,000 catalogue records for case-insensitive substring matches, suitable for a modest catalogue. Timed deletions are persisted in RTDB and retried by the worker loop. Telegram may make a message unavailable earlier, so deletion is best-effort.
