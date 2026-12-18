"""Telegram command menus for every implemented user/admin slash command."""
from pyrogram.types import BotCommand


_COMMANDS = {
    "en": [
        ("start", "Open the user panel"),
        ("menu", "Open the user panel"),
        ("help", "Show command help"),
        ("admin", "Open the admin panel (admins)"),
        ("addchannel", "Add a verified database channel (admins)"),
        ("channels", "List database channels (admins)"),
        ("listchannels", "List database channels (admins)"),
        ("request", "Request a movie or series"),
        ("myrequests", "View your media requests"),
        ("request_queue", "Review pending requests (admins)"),
        ("history", "Scan channel history (admins)"),
        ("history_status", "View scan status (admins)"),
        ("history_cancel", "Cancel a history scan (admins)"),
        ("history_resume", "Resume a history scan (admins)"),
        ("history_logs", "View history scan logs (admins)"),
        ("searchhistory", "View your recent searches"),
        ("clearhistory", "Clear your search history"),
        ("recent", "View recently selected titles"),
        ("plans", "View premium plans"),
        ("premium", "View premium plans"),
        ("pay", "Submit a payment reference"),
        ("setplan", "Configure a premium plan (admins)"),
        ("payment_instructions", "Set payment instructions (admins)"),
        ("payments", "Review pending payments (admins)"),
        ("review_payment", "Review a payment reference (admins)"),
        ("referral", "Get your referral link"),
        ("referrals", "View referral statistics (admins)"),
    ],
    "ml": [
        ("start", "பயனர் மெனுவைத் திறக்க"),
        ("menu", "பயனர் மெனுவைத் திறக்க"),
        ("help", "கட்டளை உதவியைக் காண"),
        ("admin", "நிர்வாக மெனு (நிர்வாகிகள்)"),
        ("addchannel", "டேட்டாபேஸ் சேனலைச் சேர்க்க (நிர்வாகிகள்)"),
        ("channels", "சேனல்களைப் பட்டியலிட (நிர்வாகிகள்)"),
        ("listchannels", "சேனல்களைப் பட்டியலிட (நிர்வாகிகள்)"),
        ("request", "திரைப்படம் அல்லது தொடரைக் கோர"),
        ("myrequests", "உங்கள் கோரிக்கைகளைக் காண"),
        ("request_queue", "கோரிக்கைகளைப் பரிசீலிக்க (நிர்வாகிகள்)"),
        ("history", "சேனல் வரலாற்றை scan செய்ய (நிர்வாகிகள்)"),
        ("history_status", "Scan நிலையைப் பார்க்க (நிர்வாகிகள்)"),
        ("history_cancel", "History scan-ஐ நிறுத்த (நிர்வாகிகள்)"),
        ("history_resume", "History scan-ஐத் தொடர (நிர்வாகிகள்)"),
        ("history_logs", "Scan பதிவுகளைக் காண (நிர்வாகிகள்)"),
        ("searchhistory", "சமீபத் தேடல்களைக் காண"),
        ("clearhistory", "தேடல் வரலாற்றை அழிக்க"),
        ("recent", "சமீபத்தில் தேர்ந்தெடுத்தவற்றைக் காண"),
        ("plans", "Premium திட்டங்களைக் காண"),
        ("premium", "Premium திட்டங்களைக் காண"),
        ("pay", "கட்டண reference-ஐ சமர்ப்பிக்க"),
        ("setplan", "Premium திட்டத்தை அமைக்க (நிர்வாகிகள்)"),
        ("payment_instructions", "கட்டண வழிமுறைகளை அமைக்க (நிர்வாகிகள்)"),
        ("payments", "கட்டணங்களைப் பரிசீலிக்க (நிர்வாகிகள்)"),
        ("review_payment", "கட்டண reference-ஐ பரிசீலிக்க (நிர்வாகிகள்)"),
        ("referral", "Referral இணைப்பைப் பெற"),
        ("referrals", "Referral புள்ளிவிவரங்களைக் காண (நிர்வாகிகள்)"),
    ],
}


def build_commands(language="en"):
    """Return BotCommand objects for the requested supported language."""
    selected = _COMMANDS.get(language, _COMMANDS["en"])
    return [BotCommand(command, description) for command, description in selected]


async def install_command_menu(client):
    """Replace default and Malayalam BotFather menus with the current handlers."""
    await client.set_bot_commands(build_commands("en"))
    await client.set_bot_commands(build_commands("ml"), language_code="ml")
