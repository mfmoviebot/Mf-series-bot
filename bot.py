"""MF SERIES BOT — Telegram series search powered by TVmaze."""
import html
import logging
import os

import httpx
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
LOG = logging.getLogger("mf-series-bot")
TVMAZE = "https://api.tvmaze.com"


def plain(value: str | None, fallback: str = "Not available") -> str:
    return html.escape(value or fallback)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Hi! I'm <b>MF SERIES BOT</b> 📺\n\n"
        "Send me a TV series name to search.\n"
        "Example: <code>Breaking Bad</code>\n\n"
        "Use /help to see commands.",
        parse_mode=ParseMode.HTML,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "<b>MF SERIES BOT commands</b>\n"
        "/start — start the bot\n"
        "/help — show this help\n\n"
        "Or simply send a series title to search.",
        parse_mode=ParseMode.HTML,
    )


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = (update.message.text or "").strip()
    if not query:
        return
    status = await update.message.reply_text("🔎 Searching series…")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(f"{TVMAZE}/search/shows", params={"q": query})
            response.raise_for_status()
            results = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        LOG.warning("TVmaze search failed: %s", exc)
        await status.edit_text("Sorry, I couldn't search right now. Please try again shortly.")
        return

    if not results:
        await status.edit_text(f"No series found for <b>{html.escape(query)}</b>. Try another title.", parse_mode=ParseMode.HTML)
        return

    messages = []
    for item in results[:5]:
        show = item.get("show", {})
        name = plain(show.get("name"))
        genres = ", ".join(show.get("genres") or []) or "Not listed"
        premiered = plain(show.get("premiered"), "Unknown")
        ended = plain(show.get("ended"), "Ongoing / unknown")
        rating = (show.get("rating") or {}).get("average")
        rating_text = str(rating) if rating is not None else "Not rated"
        summary = show.get("summary") or "No summary available."
        # Remove TVmaze's HTML markup, then escape it before Telegram HTML formatting.
        import re
        summary = html.unescape(re.sub(r"<[^>]*>", "", summary))
        summary = html.escape(" ".join(summary.split()))
        if len(summary) > 500:
            summary = summary[:497].rsplit(" ", 1)[0] + "…"
        url = show.get("url")
        link = f'<a href="{html.escape(url, quote=True)}">View on TVmaze</a>' if url else ""
        messages.append(
            f"<b>{name}</b>\n"
            f"⭐ Rating: {html.escape(rating_text)} / 10\n"
            f"🎭 Genres: {html.escape(genres)}\n"
            f"📅 {premiered} – {ended}\n"
            f"{summary}\n{link}"
        )
    await status.edit_text("\n\n────────────\n\n".join(messages), parse_mode=ParseMode.HTML, disable_web_page_preview=True)


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in your environment before starting the bot.")
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    LOG.info("MF SERIES BOT is starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
