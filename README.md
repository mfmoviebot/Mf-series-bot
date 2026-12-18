# MF AUTO FILTER BOT

Python 3.11.11 · Pyrogram · Firebase Realtime Database · aiohttp · Render

This is an actively developed Firebase-based Telegram media index bot. The code now includes protected Firebase initialization, user profiles, multi-channel live indexing, filename parsing, bounded title lookup, file delivery by copying a source Telegram message, search/recent history, request review, referral attribution, manual payment submissions and administrator approval, subscription activation, channel management, checkpointed history scan commands, encrypted selected-path backup utilities, persistent scheduler primitives, and `/health` plus `/ready` endpoints.

This implementation is still not the complete 42-part master specification. The project does not yet implement the full Send All queue, full admin settings/editor UI, force-subscribe management, complete movie/series/episode catalog UX, broadcast manager, subscription expiry scheduler/alerts, referral reward configuration, backup UI or external secure backup storage, broken-file detection, complete audit/log dashboards, or secure String Session Manager. These features are not represented as finished. See the command list and limitations below.

## Configuration and security

Set `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID`, `FIREBASE_DATABASE_URL`, and one of `FIREBASE_SERVICE_ACCOUNT` or `FIREBASE_SERVICE_ACCOUNT_FILE`. `FIREBASE_SERVICE_ACCOUNT` accepts JSON or Base64-encoded JSON. The file-based option is for local development only; keep that file outside Git. Optional variables are comma-separated `ADMIN_IDS`, `LOG_CHANNEL_ID`, and `PORT` (default `10000`). Never commit Telegram or Firebase credentials, session strings, or backup files. The Realtime Database rules deny all client-side reads and writes; privileged access is performed by the server-side Admin SDK.

## Run locally

```sh
python3.11 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python bot.py
```

The app binds its HTTP server to `0.0.0.0:$PORT`; `/health` is liveness and `/ready` checks Telegram plus Firebase readiness. It handles SIGTERM/SIGINT and shuts down both clients cleanly.

## User commands

- `/start` or `/menu`: register the user and open the menu.
- Send a movie or series title: search the bounded Firebase title index and select a result to copy the original channel message.
- `/request <title>` and `/myrequests`: create and view media requests.
- `/searchhistory`, `/clearhistory`, and `/recent`: manage user search/recent history.
- `/plans` and `/pay <plan> <transaction_reference>`: view configured plans and submit a transaction reference for manual review.
- `/referral`: get a referral link and attributed signup count.
- `/help`: show command help. Telegram's command menu is synced on startup in English and Malayalam and includes each implemented user and admin slash command.

## Admin commands

Owner ID, `ADMIN_IDS`, and active records in Firebase `/admins` are authorized. `/admin` opens channel/indexing controls. `/addchannel <channel ID or @username>` verifies that the bot is a channel administrator. `/channels` and `/listchannels` list configured channels. Inline channel actions enable/disable or remove configuration; removing a channel does not remove indexed records. `/history <channel link|username|ID>`, `/history_status`, `/history_cancel <channel>`, `/history_resume <channel>`, and `/history_logs <channel>` operate on channel history scans. `/request_queue` opens request reviews. `/setplan <PRO|MAX|ULTRA> <price> <currency> <duration_days>` configures a plan and `/payment_instructions <text>` sets the manual instructions. `/payments` opens pending payments for manual approval; approval activates the configured plan, while screenshots alone are never treated as verification. `/review_payment <approve|reject> <reference>` reviews long payment references. `/referrals` shows referral attribution count. Admin checks are performed server-side.

## Firebase setup

Create a Realtime Database and a dedicated service account. Set its database URL and service-account JSON in Render environment secrets. Deploy `firebase/database.rules.json` using Firebase Console or Firebase CLI after checking the target project. `firebase/database_structure.md` documents the paths. `.indexOn` fields are included with the security rules; Admin SDK access bypasses client rules. The bot uses Firebase paths including `/users`, `/database_channels`, `/files`, `/file_unique_ids`, `/search_index`, `/pending_reviews`, `/history_scans`, `/requests`, `/premium_plans`, `/payments`, `/subscriptions`, `/referrals`, `/search_history`, and `/recently_viewed`.

Backup utilities encrypt selected Firebase path data with a Fernet key supplied by the caller; the key and backup bytes are not stored in Firebase. They are not yet wired to an Admin Panel or a separate private object store. Restoring is per-path rather than a single all-or-nothing database transaction.

## Render and GitHub

The repository's Render Web Service runs `python bot.py` with Python 3.11.11 and checks `/health`. Configure secrets in Render Environment; do not upload service-account JSON to GitHub. GitHub branch `main` is the deployed source. Keep Render environment variables server-side and rotate credentials if they are exposed.

## Tests and verification

Run `python -m compileall -q .` and `PYTHONPATH=. python -m pytest -q`. Unit tests use mocked Firebase/Telegram interfaces where applicable. The current suite has been run against the sandbox Python runtime (Python 3.12), not the Render 3.11 runtime; it does not constitute live Firebase CRUD/index, Telegram bot, or every-callback acceptance testing. The previously deployed baseline's `/health` endpoint was verified HTTP 200. A subsequent code update must be deployed and health-checked separately before claiming it live.
