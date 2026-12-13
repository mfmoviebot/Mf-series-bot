# MF SERIES BOT

A Python Telegram bot that searches television series and returns ratings, genres, dates, a short summary, and a TVmaze link. Search data comes from the public [TVmaze API](https://www.tvmaze.com/api); no TVmaze API key is required.

## Create the Telegram bot

1. Open Telegram and message [@BotFather](https://t.me/BotFather).
2. Send `/newbot`, choose the display name **MF SERIES BOT**, and choose a unique username ending in `bot` (for example, `MFSeriesSearchBot`, if available).
3. Copy the token BotFather provides. Do not post it publicly or commit it to GitHub.

## Run locally

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="your-token"  # Windows PowerShell: $env:TELEGRAM_BOT_TOKEN="your-token"
python bot.py
```

In Telegram, open your bot, press **Start**, then send a series title. The bot also supports `/start` and `/help`.

## Deploy

Run `python bot.py` on a host that can keep a Python process running, and set `TELEGRAM_BOT_TOKEN` as a private environment variable in that host's settings. Never add the real token to `.env.example`, source code, logs, or GitHub.

## Data and attribution

Search results are provided by TVmaze. This project is not affiliated with Telegram or TVmaze. It searches for series metadata and does not provide episodes or video streams.
