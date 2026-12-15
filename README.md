# MF SERIES BOT

Python Telegram catalogue bot using Firebase Realtime Database. It supports title search with ten results per page, inline file choices, force-join verification, user broadcasts, 15-minute auto-deletion of bot messages/files, and a Render health endpoint.

Only share media you own or are authorized to distribute.

## Render/Firebase

Render variables: `TELEGRAM_BOT_TOKEN`, `FIREBASE_SERVICE_ACCOUNT_JSON` (secret), `FIREBASE_DATABASE_URL`, and `ADMIN_IDS` (comma-separated Telegram IDs). First startup imports the listed IDs into `/admins` in Realtime Database. The Firebase service-account JSON is not stored in the repository. Telegram API ID/hash are not needed for Bot API operations.

The worker listens on Render's `PORT` with `/health`. Search shows a typing indicator, and document/video/animation delivery shows an upload action. `/ping` confirms the Telegram bot is responding. Without a Telegram token, the HTTP health endpoint remains active but polling is disabled.

## User commands

- `/start` — start/opt into bot and broadcasts
- `/ping` — confirm bot is online
- `/stop` — opt out of broadcast messages
- Send a series title — search catalogue; results show ten per page with Previous/Next buttons

## Admin commands

- `/admin` or `/help` — command help
- `/claim <one-time code>` — optional first-admin setup if no Render `ADMIN_IDS` is configured
- `/add <series title>` — then send/forward a document, video, audio, or animation; upload is stored in `/files` in RTDB automatically
- `/cancel`
- `/import_storage` — start a private, admin-only backfill session for older archive-channel posts; forward those posts to the bot, then use `/finish_import` (or `/cancel`)
- `/finish_import` — report the imported/skipped totals and close the backfill session
- `/list [keyword]`
- `/delete <RTDB key>`
- `/set_storage <channel ID or off>` or `/dbchannel <channel ID or off>` — configure database/archive channel; bot must be an administrator there to receive posts. Forward/upload files directly into this channel to auto-add them to RTDB; caption is used as title, otherwise the filename is used
- Telegram’s Bot API cannot fetch a channel’s old message history on demand. To backfill existing posts, use `/import_storage` in a private chat and manually forward the old posts from the configured archive channel to the bot. It accepts only forwarded posts from that channel, skips files already in the catalogue, and expires after two hours. New files posted in the configured archive channel continue to be added automatically.
- `/set_start <welcome text>` — change the welcome copy shown by `/start`; `/set_start default` restores the default
- `/set_movie_button <@username or Telegram link or off>` — change or disable the green `Movie Bot` button shown by `/start`; defaults to `@mf_movie_bor`
- `/set_join <channel ID or off> [join URL]` or `/forcejoin ...` — required channel; bot must be admin to verify membership
- `/broadcast <text>` — send to users who have started the bot
- `/admin_add <Telegram user ID>` / `/admin_remove <ID>`
- `/admins`, `/config`, `/stats`

Private users are recorded under `/users`; catalogue entries, config, admins, and deletion jobs are stored under `/files`, `/config`, `/admins`, and `/deletions`. RTDB title search scans up to 3,000 records. Broadcast users can opt out with `/stop`.

All messages sent by the bot, including search pages, command replies, broadcasts, and delivered media, are queued for deletion after 15 minutes. Telegram bots cannot delete messages sent by users in a private chat, so users' own messages are not auto-deleted.

Additional admin controls: `/status` checks process/RTDB and reports channel state; `/forcejoin on` enables the saved gate, `/forcejoin off` disables it without erasing the channel, and `/forcejoin set <channel ID> [join URL]` updates and enables it. `/set_join off` also disables the gate while preserving the saved channel. Render `ADMIN_IDS` values are automatically synchronized into RTDB admins at startup.

`/status` also reports unique private users, total and active files, total searches, files received, files delivered, `/start` uses, force-join/storage settings, and the five most searched normalized terms. Counters/rankings are kept under `/stats` in RTDB.

Inline controls use Telegram Bot API 9.4 styles: result choices and membership verification are blue (`primary`), channel join and the start-page `Movie Bot` button are green (`success`), and cancel is red (`danger`). Search-result buttons display `[file size] filename` (for example, `[155MB] Marco_2024`); older records have their Telegram file size fetched and cached on first search. The `style` field was added in the official Bot API 9.4 changelog.
