#!/usr/bin/env python3
"""Forward registered Telegram channel file history to MF Series Bot.

Credentials are requested interactively and are never written to the checkpoint.
The default mode only scans history; forwarding requires --execute and typing IMPORT.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
import time
from pathlib import Path

try:
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError, SessionPasswordNeededError
    from telethon.sessions import StringSession
except ImportError:
    print("Telethon is missing. Install the optional importer dependencies with: pip install -r requirements-importer.txt", file=sys.stderr)
    raise SystemExit(2)

CHECKPOINT_VERSION = 1
SAVE_EVERY_MESSAGES = 50


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="actually forward files (dry-run is the default)")
    parser.add_argument("--phone-login", action="store_true", help="sign in locally with phone/code instead of entering an existing StringSession")
    parser.add_argument("--checkpoint", default="telegram_import_checkpoint.json", help="local resume file (default: %(default)s)")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many file messages per channel; 0 means no limit")
    parser.add_argument("--delay", type=float, default=3.0, help="minimum seconds between forwarded files (default: %(default)s)")
    return parser.parse_args()


def load_checkpoint(path: Path) -> dict:
    if not path.exists():
        return {"version": CHECKPOINT_VERSION, "channels": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Cannot read checkpoint {path}: {exc}")
    if not isinstance(data, dict) or data.get("version") != CHECKPOINT_VERSION or not isinstance(data.get("channels"), dict):
        raise SystemExit(f"Unsupported or invalid checkpoint format: {path}")
    return data


def save_checkpoint(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def get_channel_ids() -> list[str]:
    raw = input("Registered archive channel ID(s), separated by commas: ").strip()
    channels = list(dict.fromkeys(value.strip() for value in raw.replace(" ", ",").split(",") if value.strip()))
    if not channels:
        raise SystemExit("Enter at least one channel ID.")
    for channel_id in channels:
        try:
            if int(channel_id) >= 0:
                raise ValueError
        except ValueError:
            raise SystemExit(f"Invalid channel ID {channel_id!r}; use a negative numeric Telegram channel ID.")
    return channels


def is_supported_file(message) -> bool:
    # The bot accepts document, video, audio and animation updates. Telethon
    # represents all of those as a Telegram document; photos are not catalogued.
    return getattr(message, "document", None) is not None


async def forward_with_flood_wait(client, destination, message, source) -> None:
    while True:
        try:
            await client.forward_messages(destination, message, from_peer=source)
            return
        except FloodWaitError as exc:
            wait_seconds = int(getattr(exc, "seconds", 1)) + 1
            print(f"Telegram requested a flood-wait of {wait_seconds}s; waiting before retrying message {message.id}.", flush=True)
            await asyncio.sleep(wait_seconds)


async def run(args: argparse.Namespace) -> None:
    api_id_raw = input("Telegram API ID: ").strip()
    try:
        api_id = int(api_id_raw)
        if api_id <= 0:
            raise ValueError
    except ValueError:
        raise SystemExit("API ID must be a positive integer.")
    api_hash = getpass.getpass("Telegram API hash (hidden): ").strip()
    session_string = ""
    phone = ""
    if args.phone_login:
        phone = getpass.getpass("Telegram phone number with country code (hidden): ").strip()
        if not api_hash or not phone:
            raise SystemExit("API hash and phone number are required.")
    else:
        session_string = getpass.getpass("Telegram account StringSession (hidden; never share it): ").strip()
        if not api_hash or not session_string:
            raise SystemExit("API hash and StringSession are required.")
    destination_name = input("Bot username or chat ID (the bot must already be started): ").strip()
    if not destination_name:
        raise SystemExit("Enter the bot username or chat ID.")
    channel_ids = get_channel_ids()
    if args.delay < 3 or args.delay > 60:
        raise SystemExit("For safe importing, delay must be between 3 and 60 seconds.")
    if args.limit < 0:
        raise SystemExit("Limit cannot be negative.")

    checkpoint_path = Path(args.checkpoint).expanduser().resolve()
    checkpoint = load_checkpoint(checkpoint_path)
    mode = "FORWARDING" if args.execute else "DRY RUN"
    print(f"Mode: {mode}. Sources: {', '.join(channel_ids)}. Checkpoint: {checkpoint_path}")
    print("Account credentials and session data remain on this device and are never saved to Firebase or the checkpoint.")
    if args.execute:
        confirmation = input("This will forward channel posts to the bot account. Type IMPORT to continue: ").strip()
        if confirmation != "IMPORT":
            raise SystemExit("Confirmation did not match; nothing was forwarded.")

    client_session = StringSession() if args.phone_login else StringSession(session_string)
    client = TelegramClient(client_session, api_id, api_hash)
    # Drop the local reference as soon as the Telethon session has been built.
    session_string = ""
    try:
        await client.connect()
        if args.phone_login:
            sent_code = await client.send_code_request(phone)
            phone_code = getpass.getpass("Telegram verification code (hidden; enter it only here): ").strip()
            try:
                await client.sign_in(phone=phone, code=phone_code, phone_code_hash=sent_code.phone_code_hash)
            except SessionPasswordNeededError:
                password = getpass.getpass("Telegram two-step verification password (hidden): ").strip()
                await client.sign_in(password=password)
                password = ""
            phone_code = ""
        if not await client.is_user_authorized():
            raise SystemExit("Telegram account authorization failed. No credential was saved.")
        # Populate Telethon's entity cache so numeric channel IDs can be resolved.
        await client.get_dialogs()
        destination = await client.get_entity(int(destination_name) if destination_name.lstrip("-").isdigit() else destination_name)

        for channel_id in channel_ids:
            source = await client.get_entity(int(channel_id))
            progress = checkpoint["channels"].setdefault(channel_id, {"last_message_id": 0, "scanned": 0, "forwarded": 0, "skipped": 0})
            try:
                last_message_id = max(0, int(progress.get("last_message_id", 0)))
            except (TypeError, ValueError):
                last_message_id = 0
            pending_checkpoint = 0
            scanned_this_run = 0
            files_this_run = 0
            print(f"\nChannel {channel_id}: resuming after message {last_message_id}.", flush=True)

            async for message in client.iter_messages(source, reverse=True, min_id=last_message_id):
                if not args.execute:
                    scanned_this_run += 1
                    progress["last_message_id"] = message.id
                    progress["scanned"] = int(progress.get("scanned", 0)) + 1
                    if is_supported_file(message):
                        files_this_run += 1
                        progress["skipped"] = int(progress.get("skipped", 0)) + 1
                    if scanned_this_run % 1000 == 0:
                        print(f"Dry run: scanned {scanned_this_run:,} messages; found {files_this_run:,} supported files.", flush=True)
                    if args.limit and files_this_run >= args.limit:
                        break
                    continue

                if is_supported_file(message):
                    await forward_with_flood_wait(client, destination, message, source)
                    files_this_run += 1
                    progress["forwarded"] = int(progress.get("forwarded", 0)) + 1
                    progress["last_message_id"] = message.id
                    progress["scanned"] = int(progress.get("scanned", 0)) + 1
                    scanned_this_run += 1
                    save_checkpoint(checkpoint_path, checkpoint)
                    pending_checkpoint = 0
                    if args.delay:
                        await asyncio.sleep(args.delay)
                    if scanned_this_run % 1000 == 0:
                        print(f"Channel {channel_id}: scanned {scanned_this_run:,}; forwarded {files_this_run:,} files.", flush=True)
                    if args.limit and files_this_run >= args.limit:
                        break
                    continue
                else:
                    progress["skipped"] = int(progress.get("skipped", 0)) + 1
                progress["last_message_id"] = message.id
                progress["scanned"] = int(progress.get("scanned", 0)) + 1
                scanned_this_run += 1
                pending_checkpoint += 1
                if pending_checkpoint >= SAVE_EVERY_MESSAGES:
                    save_checkpoint(checkpoint_path, checkpoint)
                    pending_checkpoint = 0
                if scanned_this_run % 1000 == 0:
                    print(f"Channel {channel_id}: scanned {scanned_this_run:,}; forwarded {files_this_run:,} files.", flush=True)
                if args.limit and files_this_run >= args.limit:
                    break

            if args.execute:
                save_checkpoint(checkpoint_path, checkpoint)
            print(f"Channel {channel_id}: this run scanned {scanned_this_run:,} messages and {'found' if not args.execute else 'forwarded'} {files_this_run:,} supported files.", flush=True)

        if not args.execute:
            print("Dry run complete. No messages were forwarded and no resume position was changed.")
            print("After checking the channels, start /import_storage with the same registered IDs, then rerun with --execute and confirm IMPORT.")
        else:
            print(f"Forwarding complete. Local resume data is in {checkpoint_path}.")
            print("Use /finish_import with the bot after the selected channel histories finish.")
    finally:
        await client.disconnect()


def main() -> None:
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        print("\nInterrupted. Saved checkpoints can be resumed by running the command again.", file=sys.stderr)
        raise SystemExit(130)


if __name__ == "__main__":
    main()
