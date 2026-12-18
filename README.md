# MF AUTO FILTER BOT (Firebase Realtime Database)

Python 3.11.11 / Pyrogram / Firebase Admin SDK / aiohttp. This repository contains a runnable baseline with Firebase initialization, channel media indexing with deduplication, filename parsing, simple search ranking, channel-management commands, `/start`, `/help`, and `/health`.

## Security and setup

Create a Firebase Realtime Database and a least-privilege service account. Set `FIREBASE_DATABASE_URL` to the database URL and `FIREBASE_SERVICE_ACCOUNT` to the service account JSON string or Base64-encoded JSON. Never commit the credential. The uploaded credential file, if provided, must remain outside the repository; rotate/revoke it if it was exposed to any unintended party. The included database rules deny client-side reads and writes; Admin SDK uses server-side credentials and is not constrained by client rules.

Required variables: `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID`, `FIREBASE_DATABASE_URL`, `FIREBASE_SERVICE_ACCOUNT`. Optional: comma-separated `ADMIN_IDS`, `LOG_CHANNEL_ID`, `PORT` (default 10000).

Install and run:

```sh
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python bot.py
```

Add the bot to a Telegram channel as administrator, then as an authorized admin use `/addchannel <channel_id or @username>`. Indexed media metadata goes to `/files` with a deduplication key at `/file_unique_ids`. `/admin` opens the currently implemented inline channel listing. Send a title to search. `/health` returns HTTP JSON.

## Render and GitHub

Push this repository to a private GitHub repository; enable automatic deploy in Render and configure the environment variables in the Render dashboard. `render.yaml` deliberately marks secrets as `sync: false`. Do not add the Firebase service-account JSON file to Git. Render uses Python 3.11.11 and exposes the aiohttp health endpoint.

## Firebase

Deploy `firebase/database.rules.json` and `firebase/database.indexes.json` as part of Firebase configuration. Index definitions support the associated paths; the current baseline search uses a purpose-built `/search_index/{first_letter}` lookup path but does not yet populate it automatically.

## Implemented vs not yet complete

Implemented core scaffold is not the entire feature list in the supplied master prompt. Full admin modules, history scan/resume, populated smart-search indexes, movie/series selection UI, premium/subscriptions, referrals, payment review, requests, broadcast, backups, broken-file audits, localization integration, and comprehensive callback workflows are not implemented and are not claimed as working. Firebase and Telegram live integration tests require valid deployment credentials and configured bot/channel access. Run `pytest` for the included pure unit tests.
