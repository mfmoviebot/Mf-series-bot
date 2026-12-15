# MF SERIES BOT

Python Telegram catalogue bot using Firebase Realtime Database. It supports searchable file listings, inline delivery, force-join verification, Premium controls, user broadcasts, timed message deletion, multi-channel archives, and a resumable local history importer.

Only catalogue media that you own or are authorized to distribute.

## Hosted bot setup

Render variables: `TELEGRAM_BOT_TOKEN`, `FIREBASE_SERVICE_ACCOUNT_JSON` (secret), `FIREBASE_DATABASE_URL`, and `ADMIN_IDS` (comma-separated Telegram IDs). The Firebase service-account JSON is not stored in the repository. The hosted bot uses the Telegram Bot API and does not need a Telegram account API ID, API hash, or StringSession.

The worker listens on Render's `PORT` with `/health`. `/ping` confirms the bot is responding. Without a bot token, the health endpoint remains active but polling is disabled.

## User commands

- `/start` — start the bot and opt in to broadcasts
- `/ping` — check whether the bot is online
- `/my_plan` — view the current plan and daily usage
- `/buy_premium` — view Premium price and contact details
- `/stop` — opt out of broadcasts
- Send a series title — search the catalogue; results show ten per page

Titles are normalized for case, spaces, and punctuation. For example, `merry berry love S01 E01` matches a stored filename such as `merry.berry.love.S01E01.mkv`. The scalable index searches title prefixes, so start the query with the series title.

## Admin commands

- `/admin` or `/help` — show admin commands
- `/claim <one-time code>` — optional first-admin setup if Render `ADMIN_IDS` is not configured
- `/add <series title>` — then send or forward a supported file
- `/list [keyword]` and `/delete <RTDB key>` — manage catalogue entries
- `/set_storage <channel ID>` — set the primary archive destination while retaining other registered channels
- `/storage_add <channel ID>` — register another archive/source channel
- `/storage_remove <channel ID>` — unregister a channel
- `/storage_channels` — list all registered channels
- `/set_storage off` — clear all registered archive channels
- `/reindex_catalog` and `/catalog_index` — build/resume and check the scalable search index
- `/import_storage` — select one or more registered channels for local history import
- `/finish_import` or `/cancel` — close or stop the active import
- `/status`, `/config`, `/stats` — inspect settings and metrics
- `/set_join`, `/forcejoin` — configure the required membership gate
- `/broadcast <text>`, `/admin_add <ID>`, `/admin_remove <ID>`, `/admins` — user and admin controls
- `/get_premium`, `/premium_users`, `/edit_premium`, `/remove_premium`, `/set_premium_price`, `/set_premium_contact` — Premium management
- `/set_start <text|default>` and `/set_movie_button <username or URL|off>` — customize the start screen
- `/bot_off` and `/bot_on` — enable or disable maintenance mode

Telegram channel IDs are negative numeric IDs, such as `-1001234567890`. The bot must be a channel administrator to catalogue new posts automatically. `/add` copies uploads to the primary registered channel and stores the catalogue record in Firebase.

## Build the catalogue index

The bot's original search scanned only the first 3,000 catalogue records. The new index stores one normalized title entry per catalogue file and a separate file-ID lookup in Realtime Database. Search reads are bounded to at most 500 matching files, even when many files share a title. Duplicate checks use the file-ID lookup.

Run `/reindex_catalog` once before a large history import. The job reads records in batches, saves its cursor, and resumes after an interruption. Search remains available during the build, but only the first 3,000 catalogue records are scanned until indexing finishes. Confirm completion with `/catalog_index` before importing history.

## Import old channel history from your own device

The Telegram Bot API does not provide old channel history. The optional Telethon utility uses your Telegram account locally to read history, then forwards supported file posts to the bot. Register each source channel with `/storage_add` first. Your Telegram account must have access to each source channel. Keep the bot running and start `/import_storage` in a private chat before forwarding.

You can run the importer on an Android phone in Termux; a laptop is not required. Enter the API ID locally. The API hash, phone number, login code, and any two-step verification password are entered into hidden prompts. They and the temporary session stay in process memory. They are not sent to the bot or saved to Firebase, GitHub, or the checkpoint. Never share an account StringSession in a chat.

In Termux, install Python and Git, then clone the repository and install the optional dependency:

```sh
pkg update
pkg install python git
git clone https://github.com/mfmoviebot/Mf-series-bot.git
cd Mf-series-bot
python -m pip install -r requirements-importer.txt
```

On Linux or macOS, install the dependency with:

```sh
python3 -m pip install -r requirements-importer.txt
```

Run a dry scan first. Choose the registered channel IDs when prompted. This reads history but does not forward files or change the checkpoint:

```sh
python import_archive.py --phone-login
```

After checking the dry-run output, start `/import_storage` in a private chat with the bot and select the same registered channel IDs. Run the importer with execution enabled and type `IMPORT` at its confirmation prompt:

```sh
python import_archive.py --phone-login --execute
```

If you already have a StringSession, omit `--phone-login`; the script will ask for it in a hidden local prompt instead.

The importer reads each channel oldest to newest, waits at least three seconds between files, pauses for Telegram flood-waits, and saves local progress to `telegram_import_checkpoint.json`. Rerun the same command after interruption to resume. At that pace, 200,000 file posts take about seven days, before flood-waits and non-file history are counted. It may forward a file again after an abrupt stop; the bot skips catalogue duplicates using the indexed Telegram file-ID lookup.

The bot stores the selected channels and progress in Firebase. A bot process restart does not erase the import session; after the bot is responding again, the local importer can resume from its checkpoint. Keep the bot running during import. The session remains active until `/finish_import` or `/cancel`.

If the bot host is unavailable, pause the local importer. Telegram keeps pending Bot API updates for no longer than 24 hours ([Bot API update delivery](https://core.telegram.org/bots/api#receiving-updates)). Resume after the bot is responding again.

Protected-content posts may not be forwardable. The importer does not download media or bypass Telegram restrictions. A bulk import has not been run as part of these code changes.

## Data and privacy

User records, catalogue entries, indexes, channel settings, admins, import sessions, and deletion jobs are stored in Firebase Realtime Database. The local importer checkpoint contains message IDs and counts only. Add local credentials and checkpoint files are excluded from Git.

All messages sent by the bot, including search pages, command replies, broadcasts, and delivered media, are queued for deletion after 15 minutes. Telegram bots cannot delete messages sent by users in a private chat.
