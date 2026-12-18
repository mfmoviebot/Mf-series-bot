"""Reusable server-side authorization helpers."""
from database.admins import is_admin as _registry_is_admin


class PermissionDenied(PermissionError):
    """Raised when an operation is attempted without administrator access."""


async def is_admin(user_id, owner_id, admin_ids=None):
    """Check owner/configured IDs or the Firebase admin registry.

    Configured IDs remain valid; Firebase records are also checked so an owner can
    add or revoke administrators without replacing Render environment values.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return False
    if isinstance(owner_id, bool) or not isinstance(owner_id, int) or owner_id <= 0:
        raise ValueError("owner_id must be a positive integer")
    if user_id == owner_id:
        return True
    if admin_ids is not None and user_id in admin_ids:
        return True
    return await _registry_is_admin(user_id, owner_id)


async def require_admin(user_id, owner_id, admin_ids=None):
    """Raise PermissionDenied unless user_id has administrator authority."""
    if not await is_admin(user_id, owner_id, admin_ids):
        raise PermissionDenied("administrator permission required")
    return True
