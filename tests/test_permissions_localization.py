import asyncio

import pytest

from helpers import localization, permissions


def test_permission_helpers_config_and_registry(monkeypatch):
    assert asyncio.run(permissions.is_admin(10, 10, set()))
    assert asyncio.run(permissions.is_admin(20, 10, {20}))
    assert not asyncio.run(permissions.is_admin(30, 10, set()))

    async def registry(uid, owner):
        return uid == 30 or uid == owner

    monkeypatch.setattr(permissions, "_registry_is_admin", registry)
    assert asyncio.run(permissions.is_admin(30, 10))
    with pytest.raises(permissions.PermissionDenied):
        asyncio.run(permissions.require_admin(31, 10, set()))
    assert asyncio.run(permissions.require_admin(10, 10))


def test_localization_uses_language_and_english_fallback():
    assert localization.translate("start", "en") == "Welcome to MF AUTO FILTER BOT."
    assert localization.translate("no_results", "ml") == "ഫലങ്ങളൊന്നും കണ്ടെത്തിയില്ല."
    assert localization.normalize_locale("ML-in") == "ml"
    assert localization.translate("no_results", "not-a-real-locale") == "No match found."
    assert localization.get_locale("not-a-real-locale") == localization.get_locale("en")


def test_translation_interpolation_and_non_string_values(monkeypatch):
    monkeypatch.setattr(localization, "_load", lambda lang: {"hello": "Hi {name}", "n": 4})
    assert localization.translate("hello", "en", name="Ada") == "Hi Ada"
    assert localization.translate("hello", "en") == "Hi {name}"
    assert localization.translate("n", "en") == "4"
