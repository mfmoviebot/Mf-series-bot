"""Manual subscription purchase and review flow; payment proofs are never auto-approved."""
from datetime import datetime, timedelta, timezone
from pyrogram import filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import payments, premium
from database.firebase import FirebaseStore
from helpers.permissions import require_admin, PermissionDenied

store = FirebaseStore()


def register(app, cfg):
    @app.on_message(filters.command("setplan"))
    async def set_plan(_, message):
        if not message.from_user:
            return
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await message.reply_text("Not authorized.")
        if len(message.command) != 5:
            return await message.reply_text("Usage: /setplan <PRO|MAX|ULTRA> <price> <currency> <duration_days>")
        name = message.command[1].upper()
        if name not in {"PRO", "MAX", "ULTRA"}:
            return await message.reply_text("Plan must be PRO, MAX, or ULTRA.")
        try:
            price = float(message.command[2]); days = int(message.command[4])
            if not (0 <= price <= 1_000_000) or not (1 <= days <= 3650):
                raise ValueError
        except ValueError:
            return await message.reply_text("Price must be 0–1,000,000 and duration must be 1–3650 days.")
        await store.update(f"premium_plans/{name}", {"name": name, "price": price, "currency": message.command[3].upper(), "duration_days": days, "enabled": True, "updated_at": datetime.now(timezone.utc).isoformat(), "updated_by": message.from_user.id})
        await message.reply_text(f"Plan {name} saved: {price} {message.command[3].upper()} / {days} days.")

    @app.on_message(filters.command("payment_instructions"))
    async def payment_instructions(_, message):
        if not message.from_user:
            return
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await message.reply_text("Not authorized.")
        text = " ".join(message.command[1:]).strip()
        if not text:
            existing = await store.get("settings/payment_instructions") or "Not configured."
            return await message.reply_text(f"Current payment instructions:\n{existing}\n\nSet with /payment_instructions <instructions>")
        if len(text) > 1500:
            return await message.reply_text("Instructions must be 1,500 characters or fewer.")
        await store.set("settings/payment_instructions", text)
        await message.reply_text("Payment instructions saved.")

    @app.on_message(filters.command(["plans", "premium"]))
    async def plans(_, message):
        plans = await store.get("premium_plans") or {}
        active = [(key, item) for key, item in plans.items() if isinstance(item, dict) and item.get("enabled", True)]
        if not active:
            return await message.reply_text("No subscription plans are currently configured.")
        instructions = await store.get("settings/payment_instructions") or "Contact the bot owner for payment instructions."
        lines = [f"{key}: {item.get('price', '—')} {item.get('currency', '')} · {item.get('duration_days', '—')} days" for key, item in active]
        await message.reply_text("Plans:\n" + "\n".join(lines) + "\n\n" + str(instructions) + "\nAfter paying, submit: /pay <plan> <transaction_reference>")

    @app.on_message(filters.command("pay"))
    async def submit(_, message):
        if not message.from_user or len(message.command) != 3:
            return await message.reply_text("Usage: /pay <plan> <transaction_reference>. Submit a reference that an administrator can independently verify.")
        requested_plan, reference = message.command[1].upper(), message.command[2]
        plans = await store.get("premium_plans") or {}
        plan_id = requested_plan if requested_plan in plans else requested_plan.lower()
        plan = plans.get(plan_id)
        if not isinstance(plan, dict) or not plan.get("enabled", True):
            return await message.reply_text("That plan is not available. Use /plans.")
        try:
            amount = float(plan["price"])
            currency = str(plan.get("currency", "USD"))
            await payments.submit_payment(reference, message.from_user.id, amount=amount, currency=currency, plan_id=plan_id)
        except (KeyError, TypeError, ValueError) as exc:
            return await message.reply_text(f"Could not submit payment reference: {exc}")
        await message.reply_text("Payment reference submitted for administrator review. A screenshot alone is not treated as proof of payment.")

    @app.on_message(filters.command("payments"))
    async def payment_queue(_, message):
        if not message.from_user:
            return
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await message.reply_text("Not authorized.")
        rows = await payments.list_payments(status="pending")
        if not rows:
            return await message.reply_text("No pending payment submissions.")
        for ref, item in list(rows.items())[:10]:
            text = f"Payment {ref}\nUser: {item.get('user_id')}\nPlan: {item.get('plan_id', 'unknown')}\nAmount: {item.get('amount')} {item.get('currency')}\nReference: {item.get('transaction_id')}"
            if len(ref) <= 30:
                keyboard = InlineKeyboardMarkup([[
                    InlineKeyboardButton("Approve + activate", callback_data=f"pay:yes:{ref}"),
                    InlineKeyboardButton("Reject", callback_data=f"pay:no:{ref}"),
                ]])
                await message.reply_text(text, reply_markup=keyboard)
            else:
                await message.reply_text(text + f"\nReview with /review_payment <approve|reject> {ref}")

    async def review_payment(ref, approved, admin_id):
        item = await payments.get_payment(ref)
        if not isinstance(item, dict):
            raise LookupError("payment not found")
        plan_id = item.get("plan_id")
        plan = (await store.get("premium_plans/" + str(plan_id))) if plan_id else None
        if approved and not isinstance(plan, dict):
            raise ValueError("the referenced plan no longer exists; configure it before approval")
        days = int(plan.get("duration_days", 0)) if approved else 0
        if approved and not 1 <= days <= 3650:
            raise ValueError("plan duration_days must be between 1 and 3650")
        updated = await payments.review_payment(ref, approved=approved, reviewed_by=admin_id)
        if approved:
            expires_at = datetime.now(timezone.utc) + timedelta(days=days)
            await premium.activate_subscription(item["user_id"], expires_at=expires_at, approved_by=admin_id, payment_id=ref)
            await store.update("premium_users/" + str(item["user_id"]), {"plan": plan_id, "status": "active", "expires_at": expires_at.isoformat(), "updated_at": datetime.now(timezone.utc).isoformat()})
        return updated

    @app.on_callback_query(filters.regex(r"^pay:(yes|no):([A-Za-z0-9_-]{1,30})$"))
    async def payment_decision(_, query):
        try:
            await require_admin(query.from_user.id, cfg.owner_id, cfg.admin_ids)
        except PermissionDenied:
            return await query.answer("Not authorized", show_alert=True)
        decision, ref = query.matches[0].group(1), query.matches[0].group(2)
        approved = decision == "yes"
        try:
            item = await review_payment(ref, approved, query.from_user.id)
        except (ValueError, LookupError) as exc:
            return await query.answer(str(exc)[:180], show_alert=True)
        await query.message.edit_text(f"Payment {ref}: {item['status']}" + ("; subscription activated." if approved else "."))
        try:
            await app.send_message(int(item["user_id"]), "Payment approved; premium access is active." if approved else "Payment was rejected. Contact support if you believe this is an error.")
        except Exception:
            pass
        await query.answer("Reviewed")

    @app.on_message(filters.command("review_payment"))
    async def review_command(_, message):
        if not message.from_user or len(message.command) != 3 or message.command[1].lower() not in {"approve", "reject"}:
            return await message.reply_text("Usage: /review_payment <approve|reject> <transaction_reference>")
        try:
            await require_admin(message.from_user.id, cfg.owner_id, cfg.admin_ids)
            approved = message.command[1].lower() == "approve"
            item = await review_payment(message.command[2], approved, message.from_user.id)
        except PermissionDenied:
            return await message.reply_text("Not authorized.")
        except (ValueError, LookupError) as exc:
            return await message.reply_text(str(exc))
        await message.reply_text(f"Payment {item['transaction_id']}: {item['status']}")
