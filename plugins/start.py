from pyrogram import filters
from database.users import touch_user

def register(app):
    @app.on_message(filters.command("start"))
    async def start(_, message):
        await touch_user(message.from_user)
        await message.reply_text("Welcome to MF AUTO FILTER BOT. Send a movie or series title to search the indexed library. Use /help for commands.")
    @app.on_message(filters.command("help"))
    async def help_cmd(_, message):
        await message.reply_text("Commands: /start, /help, /request, /myrequests, /clearhistory. Search by sending a movie or series title.")
