"""Referral codes use Telegram deep links; attribution is recorded once in Firebase."""
from pyrogram import filters
from database.referrals import attribute_referral, get_referral_count
from database.users import get_user
from helpers.permissions import require_admin, PermissionDenied


def register(app, cfg):
    @app.on_message(filters.command("referral"))
    async def referral_link(_, message):
        if not message.from_user:
            return
        me = await app.get_me()
        link = f"https://t.me/{me.username}?start=ref_{message.from_user.id}"
        count = await get_referral_count(str(message.from_user.id))
        await message.reply_text(f"Your referral link:\n{link}\nSuccessful attributed signups: {count}")

    @app.on_message(filters.command("referrals"))
    async def referral_stats(_, message):
        if not message.from_user:
            return
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await message.reply_text("Not authorized.")
        from database.firebase import FirebaseStore
        rows = await FirebaseStore().get("referrals") or {}
        await message.reply_text(f"Recorded referral attributions: {len(rows) if isinstance(rows, dict) else 0}")


async def record_start_referral(user_id, source, *, already_registered=False):
    """Attribute only a first-time, valid, non-self referral code."""
    if already_registered or not isinstance(source, str) or not source.startswith("ref_"):
        return False
    raw = source[4:]
    if not raw.isdigit():
        return False
    referrer = int(raw)
    if referrer == int(user_id):
        return False
    existing = await get_user(user_id)
    if not isinstance(existing, dict):
        return False
    # register_user sets referral_source only for a new record; attribution's unique
    # referred-user path prevents repeat claims even if /start is replayed.
    if existing.get("referral_source") != source:
        return False
    try:
        await attribute_referral(referrer, int(user_id))
        return True
    except ValueError:
        return False
